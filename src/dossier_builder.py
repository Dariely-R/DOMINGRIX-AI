"""P3: builds one paper dossier (JSON) from existing artifacts (DOSSIER_SPEC.md rev. 2).

Inputs are read-only: the current Phase 4/5/6 artifacts (through ``ResultsRepository``
and the artifact stores' integrity checks), ``outputs/document_inventory.json``,
``sources.csv`` and the original documents (for citation validation). Nothing is
regenerated and nothing is written here; ``collection_summary`` publishes the files.

The JSON is the single source of the Markdown (``dossier_render``).
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from src.artifact_store import (
    ARTIFACT_TYPE_PHASE4_CLAIMS,
    ARTIFACT_TYPE_PHASE5_VERIFICATION,
    load_artifact,
    serialize_canonical_json,
)
from src.dossier_citations import (
    CitationRegistry,
    CitationValidationError,
    SourceReader,
    claim_citation,
    evidence_citation,
    mention_citation,
    validate_citation,
)
from src import dossier_rules as rules
from src.json_schema_subset import SchemaRegistry, SchemaValidationError
from src.reproducibility_loader import iter_phase4_claims, join_claims
from src.reproducibility_store import ARTIFACT_TYPE_PHASE6_PAPER, load_phase6_artifact
from src.results_repository import ResultsRepository

SCHEMA_DIR_REL = Path("docs") / "dossier"
DOSSIER_SCHEMA = "dossier.schema.json"
COLLECTION_SCHEMA = "collection_summary.schema.json"
GENERATOR_MODULES = (
    "src/dossier_rules.py",
    "src/dossier_citations.py",
    "src/dossier_builder.py",
    "src/dossier_render.py",
    "src/json_schema_subset.py",
    "src/deliverables_io.py",
    "src/collection_summary.py",
)
EXCLUDED_FROM_HASH = ("content_hash", "generated_at")


class DossierBuildError(Exception):
    """The dossier cannot be produced faithfully; nothing must be written for this paper."""


# ---------------------------------------------------------------------------
# Hashing (T-HASH): same canonical serializer as artifact_store; generated_at excluded
# ---------------------------------------------------------------------------


def compute_content_hash(envelope: Mapping[str, Any]) -> str:
    hashable = {k: v for k, v in envelope.items() if k not in EXCLUDED_FROM_HASH}
    return hashlib.sha256(serialize_canonical_json(hashable).encode("utf-8")).hexdigest()


def verify_content_hash(envelope: Mapping[str, Any]) -> None:
    if envelope.get("content_hash") != compute_content_hash(envelope):
        raise DossierBuildError("content_hash does not match the canonical content (tampered or corrupted).")


def serialize(envelope: Mapping[str, Any]) -> bytes:
    return serialize_canonical_json(envelope).encode("utf-8")


def load_deliverable(path: Path, *, registry: SchemaRegistry | None = None,
                     schema_name: str = "dossier.schema.json") -> dict[str, Any]:
    """Strict loader: rejects invalid JSON, schema violations and any content_hash mismatch."""
    from src.artifact_store import parse_strict_json

    data = parse_strict_json(Path(path).read_text(encoding="utf-8"))
    try:
        (registry or schema_registry()).validate(data, schema_name)
    except SchemaValidationError as exc:
        raise DossierBuildError(f"{path}: schema validation failed: {exc}") from exc
    verify_content_hash(data)
    return data


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def generator_record(project_root: Path) -> dict[str, Any]:
    root = Path(project_root)
    modules = {}
    for rel in GENERATOR_MODULES:
        p = root / rel
        if not p.is_file():  # synthetic test roots fall back to this package's own files
            p = Path(__file__).resolve().parent.parent / rel
        modules[rel] = _sha256_file(p)
    return {"engine": rules.GENERATOR_ENGINE, "modules": modules}


def schema_registry(project_root: Path | None = None) -> SchemaRegistry:
    base = Path(project_root) if project_root else Path(__file__).resolve().parent.parent
    directory = base / SCHEMA_DIR_REL
    if not (directory / DOSSIER_SCHEMA).is_file():
        directory = Path(__file__).resolve().parent.parent / SCHEMA_DIR_REL
    return SchemaRegistry.from_directory(directory)


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


@dataclass
class PaperInputs:
    paper_id: str
    phase4: Mapping[str, Any]
    phase5: Mapping[str, Any]
    phase6: Mapping[str, Any]
    phase4_path: str
    phase5_path: str
    phase6_path: str
    inventory_entry: Mapping[str, Any]
    papers_root: str
    sources_rows: Mapping[str, Mapping[str, str]]  # keyed by "<paper folder>/<relative path>"
    run_index: Mapping[str, str]  # {"path", "content_hash"}
    document_inventory_sha256: str
    sources_csv_sha256: str | None


@dataclass
class CollectionInputs:
    project_root: Path
    run_index: Mapping[str, str]
    papers: list[PaperInputs]
    repository: ResultsRepository | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def load_collection_inputs(project_root: Path) -> CollectionInputs:
    """Loads the current, fresh run via ``ResultsRepository`` (fails if stale or ambiguous)."""
    root = Path(project_root).resolve()
    repo = ResultsRepository.load(project_root=root, verify_freshness=True)
    run = repo.run_info()
    inventory_path = root / "outputs" / "document_inventory.json"
    inventory_bytes = inventory_path.read_bytes()
    import json

    inventory = json.loads(inventory_bytes.decode("utf-8"))
    by_pid = {p["paper_id"]: p for p in inventory.get("papers", [])}
    sources_entry = next((f for f in inventory.get("collection_root_files", []) if f.get("name") == "sources.csv"), None)
    sources_rows: dict[str, dict[str, str]] = {}
    sources_sha = None
    if sources_entry:
        sp = root / sources_entry["relative_path"]
        raw = sp.read_bytes()
        sources_sha = hashlib.sha256(raw).hexdigest()
        for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
            sources_rows[row["file"]] = row
    papers = []
    for summary in repo.list_papers():
        pid = summary["paper_id"]
        arts = summary["artifacts"]
        p6 = load_phase6_artifact(root / arts["phase6"]["path"], expected_artifact_type=ARTIFACT_TYPE_PHASE6_PAPER)
        p4 = load_artifact(root / arts["phase4"]["path"], expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
                           project_root=root)
        p5 = load_artifact(root / arts["phase5"]["path"], expected_artifact_type=ARTIFACT_TYPE_PHASE5_VERIFICATION,
                           project_root=root)
        for env, key in ((p4, "phase4"), (p5, "phase5"), (p6, "phase6")):
            if env["content_hash"] != arts[key]["content_hash"]:
                raise DossierBuildError(f"{pid}: {key} artifact changed while loading.")
        papers.append(PaperInputs(
            paper_id=pid, phase4=p4, phase5=p5, phase6=p6,
            phase4_path=arts["phase4"]["path"], phase5_path=arts["phase5"]["path"], phase6_path=arts["phase6"]["path"],
            inventory_entry=by_pid.get(pid) or {}, papers_root=inventory.get("papers_root", ""),
            sources_rows=sources_rows,
            run_index={"path": run["run_index_path"], "content_hash": run["run_index_content_hash"]},
            document_inventory_sha256=hashlib.sha256(inventory_bytes).hexdigest(),
            sources_csv_sha256=sources_sha,
        ))
    return CollectionInputs(project_root=root, run_index=papers[0].run_index if papers else {}, papers=papers,
                            repository=repo)


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


def _claim_ref(claim_id: str) -> str:
    return claim_id.rsplit("::", 1)[-1]


_INDEX_PREFIX = re.compile(r"^[A-Za-z]?\d{1,3}_(?=.)")


def _paper_label(paper_id: str) -> str:
    # Drop only an index prefix ("01_", "U01_"); "Smith_2020" keeps its first word.
    return _INDEX_PREFIX.sub("", paper_id).replace("_", " ")


def _natural_c(number: str) -> int:
    return int(number[1:])


class _Builder:
    def __init__(self, inputs: PaperInputs, reader: SourceReader, language: str, project_root: Path):
        self.i = inputs
        self.reader = reader
        self.lang = language
        self.root = project_root
        self.cat = rules.catalogue(language)
        self.reg = CitationRegistry()
        self.pid = inputs.paper_id

    def t(self, template_id: str, **values: Any) -> dict[str, Any]:
        return rules.render_template(self.lang, template_id, **values)

    # -- joins ---------------------------------------------------------------
    def join(self) -> None:
        claims = iter_phase4_claims(self.i.phase4)
        joined = join_claims(claims, (self.i.phase5.get("payload") or {}).get("results", []))
        if not joined.ok:
            raise DossierBuildError(f"{self.pid}: claim join failed: {'; '.join(joined.problems())}")
        p6 = self.i.phase6["payload"]
        self.repro = {r["claim_uid"]: r for r in p6["claim_results"]}
        self.p4 = {j.claim_uid: j.phase4_claim for j in joined.joined}
        self.p5 = {j.claim_uid: j.phase5_result for j in joined.joined}
        if set(self.repro) != set(self.p4):
            raise DossierBuildError(f"{self.pid}: Phase 6 claims do not match the Phase 4/5 claims.")
        self.checks = {c["check_id"]: c for c in p6["checks"]}
        self.order = sorted(self.p4, key=lambda u: _claim_ref(self.p4[u]["claim_id"]))
        self.ref = {u: _claim_ref(self.p4[u]["claim_id"]) for u in self.p4}

    def split_checks(self, uid: str) -> tuple[list[dict], list[dict]]:
        sci, prov = [], []
        for cid in self.repro[uid].get("check_ids", []):
            c = self.checks[cid]
            ref = {k: c.get(k) for k in ("check_id", "category", "dimension", "status", "description", "explanation",
                                           "reported", "reproduced")}
            ref["limitations"] = list(c.get("limitations") or [])
            (prov if c.get("category") == rules.CATEGORY_PROVENANCE else sci).append(ref)
        return sci, prov

    # -- sections ------------------------------------------------------------
    def build(self) -> dict[str, Any]:
        self.join()
        selected = rules.select_principal_claims(self.p4[u] for u in self.p4)
        self.principal = {c["claim_uid"]: f"C{n}" for n, (c, _) in enumerate(selected, start=1)}

        principal_claims = []
        for n, (c, rule) in enumerate(selected, start=1):
            principal_claims.append({
                "number": f"C{n}", "claim_ref": self.ref[c["claim_uid"]], "claim_uid": c["claim_uid"],
                "category": c["category"], "selection_rule": rule,
                "citation_id": self.reg.add(claim_citation(c, self.reader)),
                "is_ambiguous": c.get("is_ambiguous"), "uncertainty_reasons": list(c.get("uncertainty_reasons") or []),
            })
        self.evidence_cits: dict[str, list[str]] = {}
        claim_assessments = [self.assessment(pc["claim_uid"], pc["number"]) for pc in principal_claims]
        code_check = self.code_check()
        all_claims = []
        for uid in self.order:
            r5, rep = self.p5[uid], self.repro[uid]
            all_claims.append({
                "claim_ref": self.ref[uid], "claim_uid": uid, "category": self.p4[uid]["category"],
                "citation_id": self.reg.add(claim_citation(self.p4[uid], self.reader)),
                "phase5_verdict": r5["verdict"], "verification_scope": r5["verification_scope"],
                "phase6_status": rep["status"], "phase6_status_label": rules.phase6_status_label(rep["status"]),
                "highest_executed_scope": (rep.get("assessment_scope") or {}).get("highest_executed_scope"),
                "principal_number": self.principal.get(uid),
            })
        gaps, problems, notes = self.issues()
        p6_notes = self.phase6_notes()
        questions, overflow = self.questions(gaps, problems)
        recommendation = self.recommendation(gaps, problems)
        payload = {
            "paper": self.paper_block(),
            "summary": None,
            "principal_claims": principal_claims,
            "claim_assessments": claim_assessments,
            "data_check": self.data_check(),
            "code_check": code_check,
            "information_gaps": gaps,
            "reporting_problems": problems,
            "scope_and_pipeline_notes": notes,
            "unclassified_phase6_notes": p6_notes,
            "author_questions": questions,
            "author_questions_overflow": overflow,
            "editorial_recommendation": recommendation,
            "all_claims": all_claims,
            "citations": self.reg.citations,
            "limitations": [self.t(f"LIM-0{n}") for n in range(1, 9)] + [self.t("REC-NOTE-2")],
        }
        payload["summary"] = self.summary(payload)
        envelope = {
            "artifact_type": rules.ARTIFACT_TYPE_DOSSIER,
            "schema_version": rules.SCHEMA_VERSION,
            "rules_version": rules.RULES_VERSION,
            "language": self.lang,
            "generator": generator_record(self.root),
            "inputs": {
                "run_index": dict(self.i.run_index),
                "phase4": {"path": self.i.phase4_path, "content_hash": self.i.phase4["content_hash"]},
                "phase5": {"path": self.i.phase5_path, "content_hash": self.i.phase5["content_hash"]},
                "phase6": {"path": self.i.phase6_path, "content_hash": self.i.phase6["content_hash"]},
                "document_inventory_sha256": self.i.document_inventory_sha256,
                "sources_csv_sha256": self.i.sources_csv_sha256,
            },
            "payload": payload,
        }
        envelope["content_hash"] = compute_content_hash(envelope)
        return envelope

    def file_ref(self, f: Mapping[str, Any]) -> dict[str, Any]:
        rel = f["relative_path"]
        return {"path": rel, "format": f.get("file_format") or "", "sha256": self.reader.sha256(rel),
                "size_bytes": f.get("size_bytes")}

    def inventory_files(self) -> list[Mapping[str, Any]]:
        return sorted(self.i.inventory_entry.get("files", []), key=lambda f: f["relative_path"])

    def paper_block(self) -> dict[str, Any]:
        files = self.inventory_files()
        return {
            "paper_id": self.pid, "paper_label": _paper_label(self.pid), "label_basis": "folder_name",
            "documents": [self.file_ref(f) for f in files if f.get("document_role") != "data"],
            "datasets": [self.file_ref(f) for f in files if f.get("document_role") == "data"],
        }

    def assessment(self, uid: str, number: str) -> dict[str, Any]:
        r5, rep = self.p5[uid], self.repro[uid]
        cits = []
        for ev in r5.get("matched_evidence") or []:
            cid = self.reg.add(evidence_citation(ev, self.reader))
            if cid not in cits:
                cits.append(cid)
        self.evidence_cits[uid] = cits
        sci, prov = self.split_checks(uid)
        status = rep["status"]
        dims = [{
            "dimension": d["dimension"], "status": d["status"],
            "display_label": rules.dimension_display_label(status, d, sci),
            "checks_performed": d["checks_performed"], "checks_passed": d["checks_passed"],
            "explanation": d["explanation"],
        } for d in rep.get("dimensions", [])]
        limitations = []
        if status == "NOT_ASSESSABLE":
            limitations.append(self.t("NA-01"))
        seen: set[str] = set()
        f5 = f"phase5.results[claim_uid={uid}]"
        for i, text in enumerate(r5.get("limitations_and_assumptions") or []):
            if text not in seen:
                seen.add(text)
                limitations.append(rules.verbatim_block(text, f"{f5}.limitations_and_assumptions[{i}]"))
        for i, text in enumerate(r5.get("unavailable_data") or []):
            if text not in seen:
                seen.add(text)
                limitations.append(rules.verbatim_block(text, f"{f5}.unavailable_data[{i}]"))
        for c in sci:
            for i, text in enumerate(c["limitations"]):
                if text not in seen:
                    seen.add(text)
                    limitations.append(rules.verbatim_block(text, f"phase6.checks[{c['check_id']}].limitations[{i}]"))
        return {
            "number": number, "claim_uid": uid,
            "verification": {
                "verdict": r5["verdict"], "verification_scope": r5["verification_scope"],
                "evidence_strength": r5.get("evidence_strength"), "independence": r5.get("independence"),
                "verdict_confidence_level": (r5.get("confidence") or {}).get("level"),
                "reasoning_summary": rules.verbatim_block(r5.get("reasoning_summary") or "", f"{f5}.reasoning_summary"),
                "evidence_citation_ids": cits,
            },
            "reproducibility": {
                "status": status, "status_label": rules.phase6_status_label(status),
                "assessment_scope": dict(rep["assessment_scope"]), "dimensions": dims,
                "scientific_checks": sci, "provenance_checks": prov,
            },
            "limitations": limitations,
        }

    def data_check(self) -> dict[str, Any]:
        used: dict[str, set[str]] = defaultdict(set)
        for uid in self.order:
            for ev in self.p5[uid].get("matched_evidence") or []:
                used[ev["source_file"]].add(self.ref[uid])
        materials = []
        prefix = self.i.papers_root.rstrip("/") + "/"
        for f in self.inventory_files():
            if f.get("document_role") != "data":
                continue
            rel = f["relative_path"]
            src_row = self.i.sources_rows.get(rel[len(prefix):] if rel.startswith(prefix) else rel)
            materials.append({"file": self.file_ref(f),
                              "material_type": src_row.get("material_type") if src_row else None,
                              "used_as_evidence_by": sorted(used.get(rel, set()))})
        p6sum = self.i.phase6["payload"]["summary"]["checks_by_category"]
        sci_summary = {}
        for cat, counts in sorted(p6sum.items()):
            if cat == rules.CATEGORY_PROVENANCE:
                continue
            if cat not in rules.SCIENTIFIC_CATEGORIES:
                raise DossierBuildError(f"{self.pid}: unknown Phase 6 check category {cat!r}")
            sci_summary[cat] = dict(sorted(counts.items()))
        prov_checks = [c for c in self.checks.values() if c.get("category") == rules.CATEGORY_PROVENANCE]
        return {
            "data_materials": materials,
            "scientific_checks_summary": sci_summary,
            "provenance": {"notice": self.t("PROV-01"),
                           "checks_by_status": dict(sorted(Counter(c["status"] for c in prov_checks).items()))},
        }

    def code_check(self) -> dict[str, Any]:
        files = self.inventory_files()
        code = [f for f in files if Path(f["relative_path"]).suffix.lower() in rules.CODE_EXTENSIONS]
        package = [f for f in files if Path(f["relative_path"]).suffix.lower() in
                   rules.PACKAGE_DATA_EXTENSIONS + rules.PACKAGE_DOC_EXTENSIONS
                   or Path(f["relative_path"]).name in rules.PACKAGE_DOC_NAMES]
        if code:
            state = "CODE_AVAILABLE_NOT_EXECUTED"
            statement = self.t("CODE-02", code_files=", ".join(f["relative_path"] for f in code))
        else:
            state, statement = "CODE_ABSENT", self.t("CODE-01")
        mentions = []
        for f in files:
            if f.get("file_format") != "PDF":
                continue
            rel = f["relative_path"]
            try:
                pages = self.reader.pdf_pages(rel)
            except CitationValidationError:
                # Unreadable PDF (e.g. corrupted): it has no text to scan for code-availability
                # mentions. Skipping it here keeps one bad file from aborting the whole dossier;
                # citations themselves are still validated strictly elsewhere.
                continue
            sha = self.reader.sha256(rel)
            for page in pages:
                text = page.text
                spans = set()
                for m in rules.CODE_AVAILABILITY_PATTERN.finditer(text):
                    start = text.rfind("\n", 0, m.start()) + 1
                    end = text.find("\n", m.end())
                    spans.add((start, len(text) if end < 0 else end))
                for start, end in sorted(spans):
                    cid = self.reg.add(mention_citation(rel, sha, page.page_number, start, end, self.reader))
                    mentions.append({"citation_id": cid, "status": "mentioned_not_retrieved"})
        return {"state": state, "statement": statement, "code_files": [self.file_ref(f) for f in code],
                "package_materials": [self.file_ref(f) for f in package], "availability_mentions": mentions}

    # -- §4 classification -----------------------------------------------------
    def issues(self) -> tuple[list[dict], list[dict], list[dict]]:
        groups: dict[tuple, dict[str, Any]] = {}

        def add(group: str, phase: str, code: str, dataset: str | None, field: str, uid: str, verbatim: list[str]):
            key = (group, code, dataset)
            g = groups.setdefault(key, {"group": group, "phases": set(), "source_code": code, "fields": set(),
                                        "verbatim": [], "dataset_or_check": dataset, "uids": []})
            g["phases"].add(phase)
            g["fields"].add(field)
            if uid not in g["uids"]:
                g["uids"].append(uid)
            for v in verbatim:
                if v not in g["verbatim"]:
                    g["verbatim"].append(v)

        for uid in self.order:
            c4, r5 = self.p4[uid], self.p5[uid]
            gap = r5.get("assessment_gap_reason")
            group = rules.classify_gap_reason(gap)
            if group:
                add(group, "phase5", gap, self._gap_dataset(uid) if group == "information_gap" else None,
                    "phase5.results[].assessment_gap_reason", uid, list(r5.get("unavailable_data") or []))
            for raw in c4.get("uncertainty_reasons") or []:
                add("scope_or_pipeline_note", "phase4", rules.uncertainty_code(raw), None,
                    "phase4.claims[].uncertainty_reasons", uid, [raw])
            for raw in r5.get("uncertainty_flags") or []:
                add("scope_or_pipeline_note", "phase5", rules.uncertainty_code(raw), None,
                    "phase5.results[].uncertainty_flags", uid, [raw])
            if r5.get("verdict") == "Contradicted":
                add("reporting_problem", "phase5", "Contradicted", None, "phase5.results[].verdict", uid,
                    [r5.get("reasoning_summary") or ""])
            for cat in r5.get("discrepancy_categories") or []:
                if cat != "none":
                    add("reporting_problem", "phase5", cat, None, "phase5.results[].discrepancy_categories", uid, [cat])
            sci, _ = self.split_checks(uid)
            for chk in sci:
                if chk["status"] == "NOT_REPRODUCED":
                    add("reporting_problem", "phase6", "NOT_REPRODUCED", chk["check_id"],
                        f"phase6.checks[{chk['check_id']}].status", uid, [chk.get("explanation") or ""])

        out = {"information_gap": [], "reporting_problem": [], "scope_or_pipeline_note": []}
        prefix = {"information_gap": "GAP", "reporting_problem": "REP", "scope_or_pipeline_note": "NOTE"}
        for key in sorted(groups, key=lambda k: (k[0], k[1], k[2] or "", self.ref[groups[k]["uids"][0]])):
            g = groups[key]
            issue = {
                "issue_id": "", "group": g["group"],
                "source_phase": "phase4" if "phase4" in g["phases"] else sorted(g["phases"])[0],
                "source_code": g["source_code"], "source_field": " | ".join(sorted(g["fields"])),
                "verbatim": g["verbatim"], "dataset_or_check": g["dataset_or_check"],
                "claim_uids": g["uids"],
                "affects_principal": sorted({self.principal[u] for u in g["uids"] if u in self.principal},
                                            key=_natural_c),
            }
            out[g["group"]].append(issue)
        for group, items in out.items():
            for n, issue in enumerate(items, start=1):
                issue["issue_id"] = f"{prefix[group]}-{n:03d}"
        return out["information_gap"], out["reporting_problem"], out["scope_or_pipeline_note"]

    def _gap_dataset(self, uid: str) -> str | None:
        prov = self.p4[uid].get("provenance") or {}
        if prov.get("document_role") == "data":
            return prov.get("source_file")
        structured = sorted({ev["source_file"] for ev in self.p5[uid].get("matched_evidence") or []
                             if ev.get("source_type") == "structured_evidence"})
        return structured[0] if structured else None

    def phase6_notes(self) -> list[dict[str, Any]]:
        notes = []
        for cid in sorted(self.checks):
            c = self.checks[cid]
            if c.get("category") == rules.CATEGORY_PROVENANCE or c.get("status") != "NOT_ASSESSABLE":
                continue
            uids = [u for u in c.get("claim_uids", []) if u in self.p4]
            if not uids:
                continue
            notes.append({"note_id": f"P6N-{len(notes) + 1:03d}", "check_id": cid, "category": c["category"],
                          "dimension": c["dimension"], "status": "NOT_ASSESSABLE",
                          "verbatim_explanation": c.get("explanation") or "",
                          "claim_uids": sorted(uids, key=lambda u: self.ref[u]), "classification": "unclassified"})
        return notes

    # -- §5.1 questions --------------------------------------------------------
    def _claims_label(self, uids: list[str], issue_id: str) -> str:
        labels = [self.principal.get(u) or self.ref[u] for u in
                  sorted(uids, key=lambda u: (u not in self.principal,
                                              _natural_c(self.principal[u]) if u in self.principal else 0,
                                              self.ref[u]))]
        if len(labels) <= 6:
            return ", ".join(labels)
        return f"{', '.join(labels[:6])} and {len(labels) - 6} other claims (see {issue_id})"

    def questions(self, gaps: list[dict], problems: list[dict]) -> tuple[list[dict], dict[str, Any]]:
        def key(issue):
            return (-len(issue["claim_uids"]), self.ref[issue["claim_uids"][0]])
        ordered = (sorted(problems, key=key) + sorted([g for g in gaps if g["affects_principal"]], key=key)
                   + sorted([g for g in gaps if not g["affects_principal"]], key=key))
        questions = []
        for issue in ordered[:rules.MAX_AUTHOR_QUESTIONS]:
            questions.append(self.question(issue, len(questions) + 1))
        rest = [i["issue_id"] for i in ordered[rules.MAX_AUTHOR_QUESTIONS:]]
        overflow = {"count": len(rest), "issue_ids": rest, "reason": "question_limit_reached" if rest else "none"}
        return questions, overflow

    def question(self, issue: Mapping[str, Any], n: int) -> dict[str, Any]:
        code = issue["source_code"]
        claims = self._claims_label(issue["claim_uids"], issue["issue_id"])
        not_identified = self.cat["labels"]["L-NOT-IDENTIFIED"]
        if issue["group"] == "reporting_problem":
            block = self.t("Q-DISC-01", **self._discrepancy_values(issue))
        elif code == "missing_underlying_data":
            example = issue["verbatim"][0] if issue["verbatim"] else not_identified
            block = self.t("Q-DATA-01", claims=claims, unavailable_data=example)
        elif code == "related_table_lacks_required_variables":
            block = self.t("Q-VARS-01", claims=claims, dataset=issue["dataset_or_check"] or not_identified)
        elif code == "analysis_not_reproducible_from_summary_data":
            block = self.t("Q-ANALYSIS-01", claims=claims)
        elif code == "compound_claim_partially_unverifiable":
            n_units = sum(len(self.p5[u].get("unassessed_subclaim_ids") or []) for u in issue["claim_uids"])
            block = self.t("Q-COMPOUND-01", claims=claims, n_units=n_units)
        else:
            raise DossierBuildError(f"{self.pid}: no question template for {code!r}")
        return {"question_id": f"AQ-{n:02d}", "template_id": block["template_id"], "text": block["text"],
                "issue_ids": [issue["issue_id"]], "claim_uids": list(issue["claim_uids"])}

    def _discrepancy_values(self, issue: Mapping[str, Any]) -> dict[str, str]:
        import json

        not_identified = self.cat["labels"]["L-NOT-IDENTIFIED"]
        uid = issue["claim_uids"][0]
        claim_cit = next(c["citation_id"] for c in self.reg.citations
                         if c["source_file"] == self.p4[uid]["provenance"]["source_file"]
                         and c["quote"] == self.p4[uid]["verbatim_text"])
        ev = self.evidence_cits.get(uid) or []
        reported = observed = not_identified
        if issue["source_phase"] == "phase6" and issue["dataset_or_check"] in self.checks:
            chk = self.checks[issue["dataset_or_check"]]
            reported = json.dumps(chk.get("reported"), sort_keys=True, ensure_ascii=False)
            observed = json.dumps(chk.get("reproduced"), sort_keys=True, ensure_ascii=False)
        else:
            failed = [c for c in self.p5[uid].get("checks") or [] if c.get("passed") is False]
            if failed:
                reported = failed[0].get("claimed_expression") or not_identified
                observed = json.dumps(failed[0].get("observed_or_computed_value"), sort_keys=True, ensure_ascii=False)
        return {"claim_citation": f"[{claim_cit}]",
                "evidence_citation": ", ".join(f"[{c}]" for c in ev) if ev else not_identified,
                "reported": reported, "observed": observed}

    # -- §5.2 recommendation ---------------------------------------------------
    def recommendation(self, gaps: list[dict], problems: list[dict]) -> dict[str, Any]:
        category, justification = rules.recommendation_category(problems, gaps)
        by_id = {i["issue_id"]: i for i in gaps + problems}
        uids = []
        for iid in justification:
            for u in by_id[iid]["claim_uids"]:
                if u not in uids:
                    uids.append(u)
        levels = [rules.claim_support_level(self.p5[u], self.split_checks(u)[0]) for u in uids]
        basis = rules.support_basis(category, levels)
        if category == "ADDITIONAL_MATERIALS_REQUESTED":
            principals = sorted({c for iid in justification for c in by_id[iid]["affects_principal"]}, key=_natural_c)
            statement = self.t("REC-02", principals=", ".join(principals))
        else:
            statement = self.t(rules.RULE_BY_CATEGORY[category])
        confidence = []
        for iid in justification:
            phase = "phase6" if by_id[iid]["source_phase"] == "phase6" else "phase5"
            levels_seen = sorted({(self.p5[u].get("confidence") or {}).get("level") or "" for u in by_id[iid]["claim_uids"]})
            for level in levels_seen:
                confidence.append({"issue_id": iid, "phase": phase, "level": level or None})
        return {"category": category, "rule_id": rules.RULE_BY_CATEGORY[category], "statement": statement,
                "justification_issue_ids": justification, "support_basis": basis,
                "per_item_verdict_confidence": confidence, "note": self.t("REC-NOTE")}

    # -- §3.1 summary ----------------------------------------------------------
    def summary(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        claims = payload["all_claims"]
        verdicts = Counter(c["phase5_verdict"] for c in claims)
        scopes = Counter(c["verification_scope"] for c in claims if c["phase5_verdict"] == "Verified")
        statuses = Counter(c["phase6_status"] for c in claims)
        sentences = [
            self.t("SUM-01", paper_label=payload["paper"]["paper_label"],
                   n_documents=len(payload["paper"]["documents"]), n_datasets=len(payload["paper"]["datasets"]),
                   n_claims=len(claims), n_principal=len(payload["principal_claims"])),
            self.t("SUM-02", n_verified=verdicts["Verified"],
                   verified_scopes=", ".join(f"{s} {n}" for s, n in sorted(scopes.items()))
                   or self.cat["labels"]["L-NONE"],
                   n_contradicted=verdicts["Contradicted"], n_cannot=verdicts["Cannot be assessed"]),
            self.t("SUM-03", n_partial=statuses["PARTIALLY_REPRODUCED"], n_not_assessable=statuses["NOT_ASSESSABLE"],
                   n_not_reproduced=statuses["NOT_REPRODUCED"]),
        ]
        if all(not (self.repro[u].get("assessment_scope") or {}).get("original_analysis_reproduced") for u in self.order):
            sentences.append(self.t("SUM-04"))
        gap_claims = Counter()
        for g in payload["information_gaps"]:
            gap_claims[g["source_code"]] += len(g["claim_uids"])
        if gap_claims:
            code, n = sorted(gap_claims.items(), key=lambda kv: (-kv[1], kv[0]))[0]
            sentences.append(self.t("SUM-05", gap_code=code, gap_claims=n))
        else:
            sentences.append(self.t("SUM-06"))
        sentences.append(self.t("SUM-07", category=payload["editorial_recommendation"]["category"]))
        return make_summary(sentences)


def make_summary(sentences: list[dict[str, Any]]) -> dict[str, Any]:
    """R-12: ≤150 words or failure (never truncated)."""
    count = rules.word_count(" ".join(s["text"] for s in sentences))
    if count > rules.MAX_SUMMARY_WORDS:
        raise DossierBuildError(f"Summary has {count} words (> {rules.MAX_SUMMARY_WORDS}); refusing to truncate.")
    return {"sentences": sentences, "word_count": count}


def build_dossier(inputs: PaperInputs, *, reader: SourceReader, language: str = rules.DEFAULT_LANGUAGE,
                  project_root: Path) -> dict[str, Any]:
    rules.catalogue(language)  # D1: an unapproved catalogue is refused as such, before any work
    try:
        return _Builder(inputs, reader, language, Path(project_root)).build()
    except (CitationValidationError, rules.DossierRuleError) as exc:
        raise DossierBuildError(f"{inputs.paper_id}: {exc}") from exc


# ---------------------------------------------------------------------------
# Final validation before anything is written
# ---------------------------------------------------------------------------


def _text_blocks(obj: Any):
    if isinstance(obj, dict):
        if "text" in obj and ("template_id" in obj or "source_field" in obj):
            yield obj
        for v in obj.values():
            yield from _text_blocks(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _text_blocks(v)


def validate_dossier(dossier: Mapping[str, Any], *, reader: SourceReader, registry: SchemaRegistry,
                     markdown: str | None = None) -> None:
    """Schema, content_hash, citations against originals, references and rules. Raises on any failure."""
    try:
        registry.validate(dossier, DOSSIER_SCHEMA)
    except SchemaValidationError as exc:
        raise DossierBuildError(f"Schema validation failed: {exc}") from exc
    verify_content_hash(dossier)
    p = dossier["payload"]
    cit_ids = [c["citation_id"] for c in p["citations"]]
    if len(set(cit_ids)) != len(cit_ids):
        raise DossierBuildError("Duplicate citation ids.")
    try:
        for c in p["citations"]:
            validate_citation(c, reader)
    except CitationValidationError as exc:
        raise DossierBuildError(f"Citation validation failed: {exc}") from exc
    # VAL-08: every question, issue and recommendation links to existing claims/issues.
    uids = {c["claim_uid"] for c in p["all_claims"]}
    issues = {i["issue_id"]: i for k in ("information_gaps", "reporting_problems", "scope_and_pipeline_notes")
              for i in p[k]}
    for i in issues.values():
        if not set(i["claim_uids"]) <= uids:
            raise DossierBuildError(f"VAL-08: issue {i['issue_id']} references unknown claims.")
    for q in p["author_questions"]:
        if not set(q["claim_uids"]) <= uids or not set(q["issue_ids"]) <= set(issues):
            raise DossierBuildError(f"VAL-08: question {q['question_id']} has broken references.")
    rec = p["editorial_recommendation"]
    if not set(rec["justification_issue_ids"]) <= set(issues):
        raise DossierBuildError("VAL-08: recommendation references unknown issues.")
    if rec["support_basis"] not in rules.ALLOWED_SUPPORT_BASIS[rec["category"]]:
        raise DossierBuildError("support_basis not allowed for category (§5.2.1).")
    # R-18: every question-eligible issue is either asked or listed in the overflow.
    eligible = {i["issue_id"] for i in p["information_gaps"] + p["reporting_problems"]}
    asked = {iid for q in p["author_questions"] for iid in q["issue_ids"]}
    overflow = set(p["author_questions_overflow"]["issue_ids"])
    if asked | overflow != eligible or asked & overflow or p["author_questions_overflow"]["count"] != len(overflow):
        raise DossierBuildError("R-18: some question-eligible issue is neither asked nor in the overflow.")
    # R-09: questions only from gaps/problems; R-19: Phase 6 notes never trigger questions.
    for q in p["author_questions"]:
        for iid in q["issue_ids"]:
            if iid.startswith("NOTE-"):
                raise DossierBuildError("R-09: question generated from a scope note.")
    # R-12
    text = " ".join(s["text"] for s in p["summary"]["sentences"])
    if rules.word_count(text) != p["summary"]["word_count"] or p["summary"]["word_count"] > rules.MAX_SUMMARY_WORDS:
        raise DossierBuildError("R-12: summary word_count mismatch or over the limit.")
    # R-16 on all template-generated text.
    for block in _text_blocks(p):
        if "template_id" in block:
            rules.assert_no_editorial_terms(block["text"], block["template_id"])
    for q in p["author_questions"]:
        rules.assert_no_editorial_terms(q["text"], q["question_id"])
    # Every citation is used somewhere in the JSON (VAL-07 is re-checked on the Markdown).
    used = set()
    for pc in p["principal_claims"]:
        used.add(pc["citation_id"])
    for a in p["claim_assessments"]:
        used.update(a["verification"]["evidence_citation_ids"])
    for m in p["code_check"]["availability_mentions"]:
        used.add(m["citation_id"])
    for c in p["all_claims"]:
        used.add(c["citation_id"])
    if used != set(cit_ids):
        raise DossierBuildError("VAL-07: citations and their uses do not match.")
    if markdown is not None:
        md_ids = set(re.findall(r"\[(Q-\d{4})\]", markdown))
        if md_ids != set(cit_ids):
            raise DossierBuildError("VAL-07: Markdown citation references do not match the citation table.")
        if dossier["content_hash"] not in markdown:
            raise DossierBuildError("Markdown does not carry the JSON content_hash.")
