"""P0 scientific-review views for the DOMINGRIX app (read-only, standard library only).

Three read-only services built *only* from existing artifacts; nothing here changes
extraction, verification or reproducibility, and nothing is ever written:

* **Authorized PDFs** — a PDF may be served only if it is listed for that paper
  (official corpus: the document inventory exposed by ``ResultsRepository``;
  uploaded analyses: the job's own ``job.json``), resolves inside that paper's
  folder and starts with the ``%PDF-`` signature. Anything else is refused, which
  rules out path traversal and access to unlisted files.
* **Extraction diagnostics** — per document, straight from the Phase 4 artifact
  (reader status, detected sections, claims, rejected candidates, unreliable spans,
  warnings). Page and character counts are *not* stored in Phase 4, so they are
  obtained by re-reading the PDF read-only with ``document_reader.read_document``,
  and only when its SHA-256 still equals the hash recorded in Phase 4.
* **Verdict panel** — Phase 5 verdicts grouped as Verified / Contradicted /
  Cannot be assessed, each with its verification scope, reasoning, exact
  provenance, evidence and checks, plus the separate Phase 6 status.
"""

from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path
import threading
from typing import Any, Callable, Iterable, Mapping
from urllib.parse import quote

from src.artifact_store import ARTIFACT_TYPE_PHASE4_CLAIMS, ArtifactStoreError, load_artifact
from src.document_inventory import DEFAULT_PAPERS_REL_DIR

PAPERS_REL = DEFAULT_PAPERS_REL_DIR.as_posix()
PDF_MAGIC = b"%PDF-"
VERDICT_GROUPS = ("Verified", "Contradicted", "Cannot be assessed")

# Explicit description of what each Phase 5 verification scope actually checked
# (constants from src/evidence_verifier.py). Unknown scopes are passed through raw.
SCOPE_DESCRIPTIONS: dict[str, str] = {
    "published_report_consistency_verification": (
        "Consistency with values published by the authors (tables/figures transcribed from the article). "
        "It does not re-analyse data and is not a scientific reproduction."),
    "author_processed_data_verification": (
        "Comparison against data already processed by the authors (summary/derived tables). "
        "Raw data were not re-analysed; this is not a full reproduction."),
    "independent_raw_data_verification": (
        "Comparison against raw observation-level data available in the project."),
    "internal_arithmetic_consistency": (
        "Internal arithmetic consistency of the numbers reported in the article only."),
    "unverified": "No check could be executed for this claim.",
}


# ---------------------------------------------------------------------------
# Authorized PDFs
# ---------------------------------------------------------------------------


def safe_relative(rel: str) -> str | None:
    """Normalises a paper-relative POSIX path, or ``None`` if it could escape."""
    if not rel or "\\" in rel or "\x00" in rel or ":" in rel or rel.startswith("/"):
        return None
    parts = rel.split("/")  # literal split: no normalisation of "a//b" or "./a"
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts)


def official_pdf_files(repo: Any, paper_id: str) -> list[str]:
    """Paper-relative paths of the PDFs listed for ``paper_id`` in the official inventory."""
    paper = repo.get_paper(paper_id)
    if paper is None:
        return []
    prefix = f"{PAPERS_REL}/{paper_id}/"
    out = []
    for doc in paper.get("documents") or []:
        rel = str(doc.get("relative_path") or "")
        if rel.startswith(prefix) and rel.lower().endswith(".pdf"):
            out.append(rel[len(prefix):])
    return sorted(set(out))


def job_pdf_files(job: Mapping[str, Any], paper_id: str) -> list[str]:
    """Paper-relative paths of the PDFs a job stored for ``paper_id`` (from its ``job.json``)."""
    for paper in job.get("papers") or []:
        if paper.get("paper_id") == paper_id:
            return sorted({str(f.get("stored_as")) for f in paper.get("files") or []
                           if str(f.get("stored_as") or "").lower().endswith(".pdf")})
    return []


def job_paper_ids(job: Mapping[str, Any]) -> list[str]:
    return [str(p.get("paper_id")) for p in job.get("papers") or [] if p.get("paper_id")]


def resolve_authorized_pdf(project_root: Path, paper_id: str, rel: str, allowed: Iterable[str]) -> Path | None:
    """Returns the PDF file only if it is listed, inside the paper folder and a real PDF."""
    clean = safe_relative(rel)
    if clean is None or clean not in set(allowed) or not clean.lower().endswith(".pdf"):
        return None
    if safe_relative(paper_id) is None or "/" in paper_id:
        return None
    paper_dir = (project_root / DEFAULT_PAPERS_REL_DIR / paper_id).resolve()
    target = (paper_dir / clean).resolve()
    if not target.is_relative_to(paper_dir) or not target.is_file():
        return None
    try:
        with open(target, "rb") as fh:
            if fh.read(len(PDF_MAGIC)) != PDF_MAGIC:
                return None
    except OSError:
        return None
    return target


def pdf_url(pdf_base: str, paper_id: str, rel: str) -> str:
    return f"{pdf_base}/{quote(paper_id, safe='')}/{quote(rel, safe='/')}"


def _paper_rel(source_file: str | None, paper_id: str) -> str | None:
    prefix = f"{PAPERS_REL}/{paper_id}/"
    if source_file and source_file.startswith(prefix):
        return source_file[len(prefix):]
    return None


def _pdf_link(source_file: str | None, page: Any, paper_id: str, pdf_files: set[str], pdf_base: str,
              page_counts: Mapping[str, tuple[str, int]] | None = None, source_sha256: str | None = None):
    """Link to an authorized PDF page. The recorded page is kept as-is; ``page_in_range`` is
    ``False`` when it exceeds the page count of the *same* file version (the reference's
    SHA-256 must equal the file on disk) and ``None`` when that cannot be established."""
    rel = _paper_rel(source_file, paper_id)
    if rel is None or rel not in pdf_files:
        return None
    page_n = page if isinstance(page, int) and not isinstance(page, bool) and page >= 1 else None
    file_sha, file_count = (page_counts or {}).get(rel, (None, None))
    count = file_count if source_sha256 and file_sha and source_sha256 == file_sha else None
    in_range = None if page_n is None or not isinstance(count, int) else page_n <= count
    return {"url": pdf_url(pdf_base, paper_id, rel), "file": rel, "page": page_n,
            "page_count": count if isinstance(count, int) else None, "page_in_range": in_range}


# ---------------------------------------------------------------------------
# Extraction diagnostics
# ---------------------------------------------------------------------------

_READ_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_READ_LOCK = threading.Lock()


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _default_reader(path: Path):
    from src.document_reader import read_document  # imported lazily: optional pypdf dependency

    return read_document(path)


def _read_metrics(project_root: Path, paper_id: str, doc: Mapping[str, Any],
                  reader: Callable[[Path], Any]) -> dict[str, Any]:
    """Page/char counts from a read-only re-read; never guessed."""
    source = str(doc.get("source_file") or "")
    if not source.lower().endswith(".pdf"):
        return {"status": "not_pdf"}
    paper_dir = (project_root / DEFAULT_PAPERS_REL_DIR / paper_id).resolve()
    path = (project_root / source).resolve()
    if not path.is_relative_to(paper_dir) or not path.is_file():
        return {"status": "file_missing"}
    expected = str(doc.get("source_sha256") or "")
    sha = _sha256(path)
    if not expected or sha != expected:
        return {"status": "source_changed"}
    key = (str(path), sha)
    with _READ_LOCK:
        cached = _READ_CACHE.get(key)
    if cached is not None:
        return dict(cached)
    try:
        result = reader(path)
    except Exception as exc:  # the reader is external code; report, do not guess
        return {"status": "read_failed", "error": type(exc).__name__}
    meta = dict(getattr(result, "format_metadata", None) or {})
    metrics = {
        "status": "ok" if getattr(result, "success", False) else "read_failed",
        "page_count": meta.get("page_count"),
        "extracted_page_count": meta.get("extracted_page_count"),
        "total_extracted_chars": meta.get("total_extracted_chars"),
        "has_extractable_text": meta.get("has_extractable_text"),
        "truncated": meta.get("truncated"),
        "source": "document_reader.read_document (read-only re-read; SHA-256 matches Phase 4)",
    }
    with _READ_LOCK:
        _READ_CACHE[key] = metrics
    return dict(metrics)


def extraction_diagnostics(project_root: Path, repo: Any, paper_id: str, *, pdf_base: str,
                           pdf_files: Iterable[str], reader: Callable[[Path], Any] | None = None) -> dict[str, Any] | None:
    paper = repo.get_paper(paper_id)
    if paper is None:
        return None
    p4_rel = ((paper.get("artifacts") or {}).get("phase4") or {}).get("path")
    if not p4_rel:
        return {"paper_id": paper_id, "available": False, "reason": "phase4_artifact_not_listed", "documents": []}
    try:
        art = load_artifact(project_root / p4_rel, expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
                            project_root=project_root)
    except (ArtifactStoreError, FileNotFoundError, OSError, ValueError) as exc:
        return {"paper_id": paper_id, "available": False, "reason": "phase4_artifact_unreadable",
                "error": type(exc).__name__, "documents": []}
    allowed = set(pdf_files)
    reader = reader or _default_reader
    documents = []
    for doc in (art.get("payload") or {}).get("documents") or []:
        # A field absent from the artifact is reported as None ("not available"), never as 0 / [].
        claims = doc.get("claims")
        rejected = doc.get("rejected_candidates")
        spans = doc.get("unreliable_spans")
        sections = doc.get("detected_sections")
        warnings = doc.get("warnings")
        source = doc.get("source_file")
        documents.append({
            "source_file": source,
            "file": _paper_rel(source, paper_id),
            "document_role": doc.get("document_role"),
            "reader_status": doc.get("reader_status"),
            "detected_sections": list(sections) if isinstance(sections, list) else None,
            "claims_extracted": len(claims) if isinstance(claims, list) else None,
            "rejected_candidates": len(rejected) if isinstance(rejected, list) else None,
            "rejected_reasons": dict(Counter(str(r.get("reason") or "unspecified") for r in rejected
                                             if isinstance(r, Mapping))) if isinstance(rejected, list) else None,
            "unreliable_spans": len(spans) if isinstance(spans, list) else None,
            "unreliable_reasons": dict(Counter(str(x.get("reason") or "unspecified") for x in spans
                                               if isinstance(x, Mapping))) if isinstance(spans, list) else None,
            "warnings": [str(w) for w in warnings] if isinstance(warnings, list) else None,
            "read_metrics": _read_metrics(project_root, paper_id, doc, reader),
            "pdf": _pdf_link(source, None, paper_id, allowed, pdf_base),
        })
    known = [d["claims_extracted"] for d in documents if d["claims_extracted"] is not None]
    complete = len(known) == len(documents)
    total = sum(known) if complete else None
    return {
        "paper_id": paper_id,
        "available": True,
        "extractor": (art.get("generator") or {}).get("backend"),
        "phase4_artifact": p4_rel,
        "phase4_content_hash": art.get("content_hash"),
        "total_claims": total,
        "claims_count_complete": complete,
        "zero_claims": complete and total == 0,
        "documents": documents,
    }


# ---------------------------------------------------------------------------
# Verdict panel
# ---------------------------------------------------------------------------

_EVIDENCE_KEYS = ("source_file", "document_role", "table_or_figure_id", "page_number", "section", "row_numbers",
                  "row_range", "worksheet_or_object", "columns_used", "excerpt_or_row_snapshot", "evidence_origin",
                  "source_type", "origin_classification_basis")
_CHECK_KEYS = ("check_id", "check_type", "claimed_expression", "observed_or_computed_value", "formula_or_rule",
               "passed", "procedure_executed", "discrepancy_category", "explanation", "independence")
_LOCATION_KEYS = ("source_file", "document_role", "page_number", "section", "raw_section_heading",
                  "table_or_figure_id", "row_number", "row_range", "worksheet_name", "char_start", "char_end")


def _pick(item: Mapping[str, Any], keys: Iterable[str]) -> dict[str, Any]:
    return {k: item.get(k) for k in keys}


def scope_status(scope: Any) -> str:
    """``described`` (known scope), ``unknown`` (recorded but not in the catalogue) or ``missing``."""
    if not scope:
        return "missing"
    return "described" if scope in SCOPE_DESCRIPTIONS else "unknown"


def review_claim(detail: Mapping[str, Any], paper_id: str, pdf_files: set[str], pdf_base: str,
                 page_counts: Mapping[str, tuple[str, int]] | None = None) -> dict[str, Any]:
    v = detail.get("verification") or {}
    loc = detail.get("provenance_location") or {}
    rep = detail.get("reproducibility") or {}
    scope = v.get("verification_scope")
    evidence = []
    for item in v.get("evidence") or []:
        ev = _pick(item, _EVIDENCE_KEYS)
        ev["pdf"] = _pdf_link(item.get("source_file"), item.get("page_number"), paper_id, pdf_files, pdf_base,
                              page_counts, item.get("source_sha256"))
        evidence.append(ev)
    source = loc.get("source_file") or detail.get("source_file")
    page = loc.get("page_number", detail.get("page_number"))
    return {
        "claim_ref": detail.get("claim_ref"),
        "claim_uid": detail.get("claim_uid"),
        "category": detail.get("category"),
        "text": detail.get("verbatim_text") or detail.get("excerpt"),
        "is_ambiguous": detail.get("is_ambiguous"),
        "uncertainty_reasons": list(detail.get("uncertainty_reasons") or []),
        "location": _pick({**loc, "source_file": source, "page_number": page}, _LOCATION_KEYS),
        "pdf": _pdf_link(source, page, paper_id, pdf_files, pdf_base, page_counts,
                         loc.get("source_sha256") if loc.get("source_file", source) == source else None),
        "verdict": v.get("verdict"),
        "scope": scope,
        "scope_status": scope_status(scope),
        "scope_description": SCOPE_DESCRIPTIONS.get(scope),
        "evidence_strength": v.get("evidence_strength"),
        "independence": v.get("independence"),
        "confidence_level": v.get("confidence_level"),
        "assessment_gap_reason": v.get("assessment_gap_reason"),
        "reasoning": v.get("reasoning_summary"),
        "limitations": list(v.get("limitations_and_assumptions") or []),
        "unavailable_data": list(v.get("unavailable_data") or []),
        "discrepancy_categories": list(v.get("discrepancy_categories") or []),
        "checks": [_pick(c, _CHECK_KEYS) for c in v.get("checks") or []],
        "evidence": evidence,
        "reproducibility": {k: rep.get(k) for k in ("status", "highest_executed_scope", "executed_scopes", "notice")},
    }


def _page_counts(project_root: Path | None, paper_id: str, allowed: set[str],
                 reader: Callable[[Path], Any] | None) -> dict[str, tuple[str, int]]:
    """``{file: (sha256 on disk, page count)}`` for authorized PDFs that could be read (read-only)."""
    if project_root is None:
        return {}
    paper_dir = (project_root / DEFAULT_PAPERS_REL_DIR / paper_id).resolve()
    out: dict[str, tuple[str, int]] = {}
    for rel in sorted(allowed):
        path = (paper_dir / rel).resolve()
        if not path.is_relative_to(paper_dir) or not path.is_file():
            continue
        sha = _sha256(path)
        m = _read_metrics(project_root, paper_id, {"source_file": f"{PAPERS_REL}/{paper_id}/{rel}",
                                                   "source_sha256": sha}, reader or _default_reader)
        if m.get("status") == "ok" and isinstance(m.get("page_count"), int):
            out[rel] = (sha, m["page_count"])
    return out


def review_payload(repo: Any, paper_id: str, *, pdf_base: str, pdf_files: Iterable[str],
                   project_root: Path | None = None, reader: Callable[[Path], Any] | None = None
                   ) -> dict[str, Any] | None:
    paper = repo.get_paper(paper_id)
    summaries = repo.list_claims(paper_id)
    if paper is None or summaries is None:
        return None
    allowed = set(pdf_files)
    details = [d for d in (repo.get_claim(paper_id, s["claim_ref"]) for s in summaries) if d is not None]
    page_counts = _page_counts(project_root, paper_id, allowed, reader)
    groups: dict[str, list[dict[str, Any]]] = {g: [] for g in VERDICT_GROUPS}
    other: list[dict[str, Any]] = []  # never hide an unexpected verdict
    for detail in details:
        item = review_claim(detail, paper_id, allowed, pdf_base, page_counts)
        (groups.get(item["verdict"]) if item["verdict"] in groups else other).append(item)
    return {
        "paper_id": paper_id,
        "title": paper.get("title"),
        "pdfs": [{"file": f, "url": pdf_url(pdf_base, paper_id, f), "page_count": (page_counts.get(f) or (None, None))[1]}
                 for f in sorted(allowed)],
        "counts": {g: len(groups[g]) for g in VERDICT_GROUPS} | {"other": len(other)},
        "groups": groups,
        "other": other,
        "scope_descriptions": SCOPE_DESCRIPTIONS,
        "notice": ("Phase 5 verdicts compare a claim with the evidence available in the project; "
                   "always read verification_scope. A Verified verdict is not a full scientific reproduction."),
    }
