"""Uploaded-article analyses for DOMINGRIX AI (standard library only).

Each upload becomes an isolated *job workspace* ``workspace/analyses/<job_id>/``
that mirrors the project layout (``Data/AI_Robotix_Hackathon_Papers/<paper_id>/``)
and is used as ``project_root`` for the **existing, unchanged** pipeline:

    inventory -> Phase 4 (heuristic_v1, the default extractor) -> Phase 5 ->
    persistence -> Phase 6 -> ResultsRepository -> dossiers (English catalogue)

Nothing here re-implements analysis logic. The official ``Data/``, ``config/``,
``outputs/`` and ``deliverables/`` trees are never written: every pipeline step
receives the job root, and the persistence layer refuses writes outside
``<job_root>/outputs``. Dataset profiles are read from the official config
(read-only), so newly uploaded datasets are indexed but only profiled datasets
can feed Phase 6 recipes; code files are stored but not executed or analysed.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.parser import BytesHeaderParser
import json
import os
from pathlib import Path
import queue
import re
import secrets
import threading
import time
import traceback
import unicodedata
from typing import Any, Callable

from src.document_inventory import DEFAULT_PROJECT_ROOT, DEFAULT_PAPERS_REL_DIR

WORKSPACE_ROOT = DEFAULT_PROJECT_ROOT / "workspace" / "analyses"

MAX_UPLOAD_BYTES = 100 * 1024 * 1024  # whole request body
MAX_FILES = 40
MAX_ARTICLES = 5
MAX_TITLE_CHARS = 80

FIELD_EXTENSIONS: dict[str, frozenset[str]] = {
    "pdf": frozenset({".pdf"}),
    "supplements": frozenset({".pdf", ".md"}),
    "data": frozenset({".csv", ".xlsx", ".xls", ".rda", ".rd"}),
    "code": frozenset({".r", ".py", ".m", ".do", ".sas", ".jl", ".ipynb", ".txt", ".md", ".sh"}),
}
FIELD_SUBDIR = {"pdf": "", "supplements": "supplements", "data": "data", "code": "code"}

STEPS = ("queued", "inventory", "phase4", "phase5", "persist", "phase6", "dossiers", "done")
TERMINAL = {"done", "failed"}

_JOB_ID_RE = re.compile(r"^[0-9]{8}T[0-9]{6}-[0-9a-f]{6}$")
_FIELD_RE = re.compile(r"^article-([1-9][0-9]?)-(title|pdf|supplements|data|code)$")


class UploadError(ValueError):
    """Client error in an upload; ``status`` is the HTTP status to return."""

    def __init__(self, message: str, status: int = 400, code: str = "invalid_upload") -> None:
        super().__init__(message)
        self.status = status
        self.code = code


# ---------------------------------------------------------------------------
# Multipart parsing (Python 3.13+ has no ``cgi`` module)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Part:
    name: str
    filename: str | None
    data: bytes


def parse_multipart(content_type: str, body: bytes) -> list[Part]:
    """Parses a ``multipart/form-data`` body into parts (no temp files)."""
    match = re.match(r"\s*multipart/form-data\s*;(.*)$", content_type or "", re.I | re.S)
    if not match:
        raise UploadError("Expected multipart/form-data.", 415, "unsupported_media_type")
    bmatch = re.search(r'boundary="?([^";]+)"?', match.group(1), re.I)
    if not bmatch:
        raise UploadError("Missing multipart boundary.")
    delimiter = b"--" + bmatch.group(1).encode("latin-1")
    chunks = body.split(delimiter)
    if len(chunks) < 3 or not chunks[-1].startswith(b"--"):
        raise UploadError("Malformed multipart body.")
    parts: list[Part] = []
    header_parser = BytesHeaderParser()
    for chunk in chunks[1:-1]:
        if not chunk.startswith(b"\r\n") or not chunk.endswith(b"\r\n"):
            raise UploadError("Malformed multipart part.")
        raw = chunk[2:-2]
        head, sep, data = raw.partition(b"\r\n\r\n")
        if not sep:
            raise UploadError("Malformed multipart part headers.")
        headers = header_parser.parsebytes(head + b"\r\n\r\n")
        name = headers.get_param("name", header="content-disposition")
        if not name:
            raise UploadError("Multipart part without a field name.")
        filename = headers.get_param("filename", header="content-disposition")
        parts.append(Part(str(name), None if filename is None else str(filename), data))
    return parts


# ---------------------------------------------------------------------------
# Validation and placement
# ---------------------------------------------------------------------------


def safe_filename(raw: str) -> str:
    """Basename only, restricted charset, no leading dot."""
    base = re.split(r"[\\/]", raw or "")[-1]
    stem, dot, ext = base.rpartition(".")
    if not dot:
        stem, ext = base, ""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")[:80] or "file"
    ext = re.sub(r"[^A-Za-z0-9]+", "", ext)[:10].lower()
    return f"{stem}.{ext}" if ext else stem


def paper_slug(title: str) -> str:
    ascii_title = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^A-Za-z0-9]+", "_", ascii_title).strip("_")
    return slug[:60].strip("_") or "Uploaded_article"


@dataclass
class ArticleUpload:
    index: int
    title: str = ""
    files: dict[str, list[tuple[str, bytes]]] | None = None

    def add(self, field: str, filename: str, data: bytes) -> None:
        self.files = self.files or {}
        self.files.setdefault(field, []).append((filename, data))


def validate_upload(parts: list[Part]) -> list[ArticleUpload]:
    """Groups parts per article and enforces the limits; raises ``UploadError``."""
    articles: dict[int, ArticleUpload] = {}
    file_count = 0
    for part in parts:
        m = _FIELD_RE.match(part.name)
        if not m:
            raise UploadError(f"Unknown form field {part.name!r}.")
        index, field = int(m.group(1)), m.group(2)
        if index > MAX_ARTICLES:
            raise UploadError(f"At most {MAX_ARTICLES} articles per analysis.", code="too_many_articles")
        art = articles.setdefault(index, ArticleUpload(index))
        if field == "title":
            if part.filename is not None:
                raise UploadError("The title field must be text.")
            art.title = part.data.decode("utf-8", "replace").strip()[:MAX_TITLE_CHARS]
            continue
        if part.filename is None:
            raise UploadError(f"Field {part.name!r} must be a file.")
        if part.filename == "" and not part.data:
            continue  # empty <input type=file>
        file_count += 1
        if file_count > MAX_FILES:
            raise UploadError(f"At most {MAX_FILES} files per analysis.", code="too_many_files")
        name = safe_filename(part.filename)
        ext = Path(name).suffix.lower()
        if ext not in FIELD_EXTENSIONS[field]:
            allowed = ", ".join(sorted(FIELD_EXTENSIONS[field]))
            raise UploadError(f"{part.filename!r}: extension not allowed for {field} (allowed: {allowed}).",
                              code="extension_not_allowed")
        if not part.data:
            raise UploadError(f"{part.filename!r} is empty.", code="empty_file")
        if ext == ".pdf" and not part.data.startswith(b"%PDF-"):
            raise UploadError(f"{part.filename!r} is not a valid PDF file.", code="invalid_pdf")
        art.add(field, name, part.data)
    result = [a for a in sorted(articles.values(), key=lambda a: a.index) if a.files or a.title]
    if not result:
        raise UploadError("Upload at least one article PDF.", code="no_article")
    for art in result:
        pdfs = (art.files or {}).get("pdf", [])
        if len(pdfs) != 1:
            raise UploadError(f"Article {art.index}: exactly one main PDF is required.", code="missing_pdf")
    return result


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Pipeline (existing phases only)
# ---------------------------------------------------------------------------


def run_existing_pipeline(job_root: Path, on_step: Callable[[str], None]) -> dict[str, Any]:
    """Runs the unchanged phases with ``job_root`` as project root."""
    from src.artifact_store import persist_collection_artifacts
    from src.claim_extractor import ClaimExtractionConfig, extract_claims_for_collection
    from src.collection_summary import generate_deliverables
    from src.document_inventory import run_inventory
    from src.evidence_verifier import VerificationConfig, verify_collection
    from src.reproducibility_engine import run_collection

    on_step("inventory")
    run_inventory(project_root=job_root)
    on_step("phase4")
    claim_config = ClaimExtractionConfig(project_root=job_root)  # default extractor (heuristic_v1)
    claims = extract_claims_for_collection(config=claim_config)
    on_step("phase5")
    verification_config = VerificationConfig(project_root=job_root)
    verification = verify_collection(claims, config=verification_config)
    on_step("persist")
    persist_collection_artifacts(claims, verification, project_root=job_root,
                                 claim_config=claim_config, verification_config=verification_config)
    on_step("phase6")
    run_collection(project_root=job_root)
    on_step("dossiers")
    report = generate_deliverables(project_root=job_root, output_root=job_root / "deliverables", language="en")
    # Never hide a dossier that could not be generated: callers report these explicitly.
    return {"deliverables_dir": str(report.output_dir), "dossier_failures": dict(report.failures)}


# ---------------------------------------------------------------------------
# Job store
# ---------------------------------------------------------------------------


class AnalysisStore:
    """Creates job workspaces, runs them one at a time and serves their state."""

    def __init__(self, root: Path = WORKSPACE_ROOT, *,
                 pipeline: Callable[[Path, Callable[[str], None]], Any] = run_existing_pipeline,
                 start_worker: bool = True) -> None:
        self.root = Path(root)
        self._pipeline = pipeline
        self._lock = threading.Lock()
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._repos: dict[str, Any] = {}
        self._worker: threading.Thread | None = None
        self._recover_interrupted()
        if start_worker:
            self._worker = threading.Thread(target=self._work, name="domingrix-analyses", daemon=True)
            self._worker.start()

    # -- paths ---------------------------------------------------------------
    def job_dir(self, job_id: str) -> Path | None:
        if not _JOB_ID_RE.match(job_id or ""):
            return None
        path = self.root / job_id
        return path if (path / "job.json").is_file() else None

    def _read(self, job_dir: Path) -> dict[str, Any]:
        return json.loads((job_dir / "job.json").read_text(encoding="utf-8"))

    def _update(self, job_id: str, **changes: Any) -> dict[str, Any]:
        with self._lock:
            job_dir = self.root / job_id
            job = self._read(job_dir)
            job.update(changes)
            job["updated_at"] = _now()
            _write_json_atomic(job_dir / "job.json", job)
            return job

    def _recover_interrupted(self) -> None:
        if not self.root.is_dir():
            return
        for job_dir in self.root.iterdir():
            if not (job_dir / "job.json").is_file() or not _JOB_ID_RE.match(job_dir.name):
                continue
            try:
                job = self._read(job_dir)
            except (OSError, ValueError):
                continue
            if job.get("status") not in TERMINAL:
                self._update(job_dir.name, status="failed", error="Interrupted: the server stopped before this analysis finished.")

    # -- create --------------------------------------------------------------
    def create(self, articles: list[ArticleUpload]) -> dict[str, Any]:
        self.root.mkdir(parents=True, exist_ok=True)
        job_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}"
        job_dir = self.root / job_id
        job_dir.mkdir(exist_ok=False)
        papers_dir = job_dir / DEFAULT_PAPERS_REL_DIR
        papers_dir.mkdir(parents=True)
        papers = []
        used: set[str] = set()
        for n, art in enumerate(articles, start=1):
            pdf_name, _ = art.files["pdf"][0]
            title = art.title or Path(pdf_name).stem
            paper_id = f"U{n:02d}_{paper_slug(title)}"
            while paper_id in used:
                paper_id += "_x"
            used.add(paper_id)
            paper_dir = papers_dir / paper_id
            paper_dir.mkdir()
            stored: list[dict[str, Any]] = []
            for field, files in (art.files or {}).items():
                target_dir = paper_dir / FIELD_SUBDIR[field] if FIELD_SUBDIR[field] else paper_dir
                target_dir.mkdir(exist_ok=True)
                for name, data in files:
                    final = "paper.pdf" if field == "pdf" else name
                    target = target_dir / final
                    stem, suffix, k = target.stem, target.suffix, 1
                    while target.exists():
                        k += 1
                        target = target_dir / f"{stem}_{k}{suffix}"
                    with open(target, "xb") as fh:
                        fh.write(data)
                    stored.append({
                        "kind": field, "original_name": name, "size_bytes": len(data),
                        "stored_as": target.relative_to(paper_dir).as_posix(),
                        "analysed": field != "code",
                    })
            papers.append({"paper_id": paper_id, "title": title, "files": stored})
        job = {
            "job_id": job_id, "status": "queued", "step": "queued", "steps": list(STEPS),
            "created_at": _now(), "updated_at": _now(), "papers": papers, "error": None,
            "extractor": "heuristic_v1 (default)", "dossier_language": "en",
        }
        _write_json_atomic(job_dir / "job.json", job)
        self._queue.put(job_id)
        return job

    # -- run -----------------------------------------------------------------
    def run_job(self, job_id: str) -> None:
        job_dir = self.root / job_id
        started = time.monotonic()
        try:
            result = self._pipeline(job_dir, lambda step: self._update(job_id, status="running", step=step))
            summary = self._summarise(job_id)
            failures = (result or {}).get("dossier_failures") if isinstance(result, dict) else None
            if failures:
                summary["dossier_failures"] = {k: str(v)[:300] for k, v in failures.items()}
            self._update(job_id, status="done", step="done", summary=summary,
                         duration_seconds=round(time.monotonic() - started, 2))
        except Exception as exc:  # noqa: BLE001 — every failure is reported to the user
            traceback.print_exc()
            self._update(job_id, status="failed", error=f"{type(exc).__name__}: {str(exc)[:500]}",
                         duration_seconds=round(time.monotonic() - started, 2))

    def _work(self) -> None:
        while True:
            job_id = self._queue.get()
            try:
                self.run_job(job_id)
            finally:
                self._queue.task_done()

    def wait_idle(self) -> None:
        self._queue.join()

    def _summarise(self, job_id: str) -> dict[str, Any]:
        repo = self.repository(job_id, refresh=True)
        papers = repo.list_papers() if repo is not None else []
        return {
            "papers": len(papers),
            "claims": sum(p["counts"]["claims"] for p in papers),
            "dossier_files": len(self.list_dossiers(job_id)),
        }

    # -- read ----------------------------------------------------------------
    def get(self, job_id: str) -> dict[str, Any] | None:
        job_dir = self.job_dir(job_id)
        return None if job_dir is None else self._read(job_dir)

    def list(self) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        jobs = [self.get(p.name) for p in self.root.iterdir() if p.is_dir()]
        return sorted((j for j in jobs if j), key=lambda j: j["job_id"], reverse=True)

    def repository(self, job_id: str, *, refresh: bool = False):
        from src.results_repository import ResultsRepository

        job_dir = self.job_dir(job_id)
        if job_dir is None:
            return None
        if refresh or job_id not in self._repos:
            if not (job_dir / "outputs" / "phase6_reproducibility").is_dir():
                return None
            self._repos[job_id] = ResultsRepository.load(project_root=job_dir)
        return self._repos[job_id]

    def list_dossiers(self, job_id: str) -> list[dict[str, Any]]:
        job_dir = self.job_dir(job_id)
        return [] if job_dir is None else list_deliverable_files(job_dir / "deliverables")

    def read_dossier(self, job_id: str, rel: str) -> dict[str, Any] | None:
        job_dir = self.job_dir(job_id)
        return None if job_dir is None else read_deliverable_file(job_dir / "deliverables", rel)


# ---------------------------------------------------------------------------
# Deliverable files (read-only; also used for the official deliverables)
# ---------------------------------------------------------------------------

DELIVERABLE_SUFFIXES = {".md", ".json"}
MAX_DELIVERABLE_BYTES = 5 * 1024 * 1024


def list_deliverable_files(root: Path) -> list[dict[str, Any]]:
    if not root.is_dir():
        return []
    out = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in DELIVERABLE_SUFFIXES:
            out.append({"path": path.relative_to(root).as_posix(), "size_bytes": path.stat().st_size})
    return out


def read_deliverable_file(root: Path, rel: str) -> dict[str, Any] | None:
    if not rel or "\\" in rel or "\x00" in rel or not root.is_dir():
        return None
    base = root.resolve()
    target = (base / rel).resolve()
    if not target.is_relative_to(base) or not target.is_file() or target.suffix.lower() not in DELIVERABLE_SUFFIXES:
        return None
    if target.stat().st_size > MAX_DELIVERABLE_BYTES:
        return None
    return {"path": target.relative_to(base).as_posix(), "format": target.suffix.lower().lstrip("."),
            "content": target.read_text(encoding="utf-8")}
