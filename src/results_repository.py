"""Phase 7 read-only results repository for DOMINGRIX AI.

Builds an immutable, in-memory snapshot of the current scientific results for the
frontend, joining:
- Phase 4 claims and dataset references,
- Phase 5 evidence verification,
- Phase 6 reproducibility (statuses, dimensions, checks, ``assessment_scope``),
- the document inventory.

Selection of the current Phase 6 run never guesses:
- only run indexes with the current schema (``PHASE6_SCHEMA_VERSION``) qualify;
  superseded 1.0.0 artifacts are ignored;
- the run index must not be stale against the current Phase 6 code;
- exactly one candidate may remain, otherwise loading fails explicitly.

All integrity checks reuse ``artifact_store.load_artifact`` and the Phase 6 store
(``load_phase6_artifact`` / ``check_phase6_staleness``). Nothing is ever written.

Views keep three concerns apart so the UI cannot conflate them:
``verification`` (Phase 5 verdicts), ``reproducibility`` (Phase 6 scientific
status and scope) and ``provenance`` (source-hash checks, which verify data
origin, not science).
"""

from __future__ import annotations

from collections import Counter
import copy
from dataclasses import dataclass
import json
import re
from pathlib import Path
from typing import Any, Mapping

from src.artifact_store import (
    ARTIFACT_TYPE_PHASE4_CLAIMS,
    ARTIFACT_TYPE_PHASE5_VERIFICATION,
    ArtifactStoreError,
    load_artifact,
)
from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_loader import iter_phase4_claims, join_claims
from src.reproducibility_store import (
    ARTIFACT_TYPE_PHASE6_PAPER,
    ARTIFACT_TYPE_PHASE6_RUN_INDEX,
    PHASE6_SCHEMA_VERSION,
    ReproducibilityStoreError,
    check_phase6_staleness,
    load_phase6_artifact,
    phase6_output_dir,
)
from src.reproducibility_types import ReproducibilityDimension, ReproducibilityStatus
from src.reproduction_kernels import CATEGORY_PROVENANCE, SCIENTIFIC_SCOPE_RANK

PHASE5_VERDICTS = ("Verified", "Contradicted", "Cannot be assessed")
# Index prefix of a paper folder ("01_", "U01_"); dropped from the display title only.
_INDEX_PREFIX = re.compile(r"^[A-Za-z]?\d{1,3}_(?=.)")


class ResultsRepositoryError(Exception):
    """The current results cannot be served safely."""


class NoCurrentRunError(ResultsRepositoryError):
    pass


class AmbiguousRunError(ResultsRepositoryError):
    pass


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def find_current_run_index(
    *, project_root: Path | None = None, verify_freshness: bool = True
) -> tuple[Path, dict[str, Any]]:
    """Returns the single current Phase 6 run index (path, envelope)."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    folder = phase6_output_dir(root)
    candidates: list[tuple[Path, dict[str, Any]]] = []
    rejected: list[str] = []
    for path in sorted(folder.glob("run_index.*.json")) if folder.is_dir() else []:
        try:
            env = load_phase6_artifact(path, expected_artifact_type=ARTIFACT_TYPE_PHASE6_RUN_INDEX)
        except ReproducibilityStoreError as exc:
            rejected.append(f"{path.name}: invalid ({exc})")
            continue
        if env.get("schema_version") != PHASE6_SCHEMA_VERSION:
            rejected.append(f"{path.name}: superseded schema {env.get('schema_version')}")
            continue
        if verify_freshness:
            stale = check_phase6_staleness(env, project_root=root)
            if stale.is_stale:
                rejected.append(f"{path.name}: stale ({', '.join(stale.reasons)})")
                continue
        candidates.append((path, env))
    if not candidates:
        raise NoCurrentRunError(
            f"No current Phase 6 run index (schema {PHASE6_SCHEMA_VERSION}) in {folder}. "
            f"Rejected: {rejected or 'none found'}"
        )
    if len(candidates) > 1:
        raise AmbiguousRunError(
            "More than one current Phase 6 run index: " + ", ".join(p.name for p, _ in candidates)
        )
    return candidates[0]


# ---------------------------------------------------------------------------
# View builders (pure functions over loaded envelopes)
# ---------------------------------------------------------------------------


def _claim_ref(claim_id: str) -> str:
    return claim_id.rsplit("::", 1)[-1]


def _split_checks(check_ids: list[str], checks_by_id: Mapping[str, Mapping[str, Any]]):
    scientific, provenance = [], []
    for cid in check_ids:
        check = dict(checks_by_id[cid])
        if check.get("category") == CATEGORY_PROVENANCE:
            provenance.append(check)
        else:
            scientific.append(check)
    return scientific, provenance


def _verification_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    confidence = result.get("confidence") or {}
    return {
        "verdict": result.get("verdict"),
        "verification_scope": result.get("verification_scope"),
        "evidence_strength": result.get("evidence_strength"),
        "independence": result.get("independence"),
        "confidence_level": confidence.get("level"),
        "assessment_gap_reason": result.get("assessment_gap_reason"),
    }


def _reproducibility_summary(record: Mapping[str, Any]) -> dict[str, Any]:
    scope = record.get("assessment_scope") or {}
    return {
        "status": record.get("status"),
        "highest_executed_scope": scope.get("highest_executed_scope"),
        "executed_scopes": list(scope.get("executed_scopes", [])),
        "notice": scope.get("notice"),
        "recipe_ids": list(record.get("recipe_ids", [])),
    }


def build_paper_views(
    *,
    paper_id: str,
    phase4: Mapping[str, Any],
    phase5: Mapping[str, Any],
    phase6: Mapping[str, Any],
    phase6_path: str,
    phase4_path: str,
    phase5_path: str,
    inventory_entry: Mapping[str, Any] | None,
) -> dict[str, Any]:
    """Joins one paper's Phase 4/5/6 envelopes into frontend views."""
    join = join_claims(iter_phase4_claims(phase4), (phase5.get("payload") or {}).get("results", []))
    if not join.ok:
        raise ResultsRepositoryError(f"{paper_id}: claim join failed: {'; '.join(join.problems())}")
    p6 = phase6["payload"]
    repro_by_uid = {r["claim_uid"]: r for r in p6["claim_results"]}
    joined_uids = {j.claim_uid for j in join.joined}
    if set(repro_by_uid) != joined_uids:
        raise ResultsRepositoryError(f"{paper_id}: Phase 6 claims do not match the Phase 4/5 claims.")
    checks_by_id = {c["check_id"]: c for c in p6["checks"]}

    claims: dict[str, dict[str, Any]] = {}
    for joined in join.joined:
        p4c, p5r, rep = joined.phase4_claim, joined.phase5_result, repro_by_uid[joined.claim_uid]
        prov = p4c.get("provenance") or {}
        scientific, provenance = _split_checks(rep.get("check_ids", []), checks_by_id)
        summary = {
            "claim_ref": _claim_ref(joined.claim_id),
            "claim_id": joined.claim_id,
            "claim_uid": joined.claim_uid,
            "category": p4c.get("category"),
            "excerpt": p4c.get("display_excerpt"),
            "source_file": prov.get("source_file"),
            "page_number": prov.get("page_number"),
            "section": prov.get("section"),
            "verification": _verification_summary(p5r),
            "reproducibility": _reproducibility_summary(rep),
        }
        detail = copy.deepcopy(summary)
        detail.update({
            "verbatim_text": p4c.get("verbatim_text"),
            "provenance_location": prov,
            "stated_metrics": p4c.get("stated_metrics", []),
            "supporting_references": p4c.get("supporting_references", []),
            "uncertainty_reasons": p4c.get("uncertainty_reasons", []),
            "is_ambiguous": p4c.get("is_ambiguous"),
        })
        detail["verification"].update({
            "confidence": p5r.get("confidence"),
            "reasoning_summary": p5r.get("reasoning_summary"),
            "evidence": p5r.get("matched_evidence", []),
            "checks": p5r.get("checks", []),
            "atomic_results": p5r.get("atomic_results", []),
            "limitations_and_assumptions": p5r.get("limitations_and_assumptions", []),
            "unavailable_data": p5r.get("unavailable_data", []),
            "uncertainty_flags": p5r.get("uncertainty_flags", []),
            "discrepancy_categories": p5r.get("discrepancy_categories", []),
        })
        detail["reproducibility"].update({
            "dimensions": rep.get("dimensions", []),
            "assessment_scope": rep.get("assessment_scope"),
            "reasons": rep.get("reasons", []),
            "scientific_checks": scientific,
            "phase5_context": rep.get("phase5_context"),
        })
        detail["provenance"] = {
            "checks": provenance,
            "summary": (rep.get("assessment_scope") or {}).get("provenance_checks"),
            "note": "Provenance checks verify data origin (file hashes), not scientific reproducibility.",
        }
        claims[summary["claim_ref"]] = {"summary": summary, "detail": detail}

    datasets = [
        ref
        for doc in (phase4.get("payload") or {}).get("documents", [])
        for ref in doc.get("dataset_references", [])
    ]
    prov_checks = [c for c in p6["checks"] if c.get("category") == CATEGORY_PROVENANCE]
    p5_summary = (phase5.get("payload") or {}).get("summary") or {}
    p6_summary = p6["summary"]
    documents = [
        {k: f.get(k) for k in ("relative_path", "file_format", "document_role", "is_supplementary", "size_bytes")}
        for f in (inventory_entry or {}).get("files", [])
    ]
    paper = {
        "paper_id": paper_id,
        "title": _INDEX_PREFIX.sub("", paper_id).replace("_", " "),
        "counts": {
            "claims": len(claims),
            "datasets": len(datasets),
            "documents": len(documents),
        },
        "verification": {
            "by_verdict": p5_summary.get("by_verdict"),
            "by_verification_scope": p5_summary.get("by_verification_scope"),
            "by_assessment_gap_reason": p5_summary.get("by_assessment_gap_reason"),
        },
        "reproducibility": {
            "input_status": p6.get("input_status"),
            "claims_by_status": p6_summary.get("claims_by_status"),
            "claims_by_highest_executed_scope": p6_summary.get("claims_by_highest_executed_scope"),
            "checks_by_category": p6_summary.get("checks_by_category"),
            "recipes": [r["recipe_id"] for r in p6.get("recipes", [])],
            "interpretation_notice": p6_summary.get("interpretation_notice"),
        },
        "provenance": {
            "checks_by_status": dict(sorted(Counter(c["status"] for c in prov_checks).items())),
            "note": "Provenance checks verify data origin (file hashes), not scientific reproducibility.",
        },
        "artifacts": {
            "phase4": {"path": phase4_path, "content_hash": phase4.get("content_hash")},
            "phase5": {"path": phase5_path, "content_hash": phase5.get("content_hash")},
            "phase6": {"path": phase6_path, "content_hash": phase6.get("content_hash"),
                       "schema_version": phase6.get("schema_version")},
        },
    }
    return {
        "paper": paper,
        "documents": documents,
        "datasets": datasets,
        "claims": claims,
    }


# ---------------------------------------------------------------------------
# Repository
# ---------------------------------------------------------------------------


META: dict[str, Any] = {
    "phase5_verdicts": list(PHASE5_VERDICTS),
    "phase6_statuses": [s.value for s in ReproducibilityStatus],
    "phase6_dimensions": [d.value for d in ReproducibilityDimension],
    "scientific_scopes": sorted(SCIENTIFIC_SCOPE_RANK, key=SCIENTIFIC_SCOPE_RANK.__getitem__),
    "provenance_category": CATEGORY_PROVENANCE,
    "notes": {
        "verification": "Phase 5 verdicts compare claims against available evidence.",
        "reproducibility": (
            "Phase 6 statuses come from independent recomputation. PARTIALLY_REPRODUCED never means "
            "the scientific claim was reproduced; always read assessment_scope."
        ),
        "provenance": "Provenance checks verify data origin (file hashes), not scientific reproducibility.",
    },
}


@dataclass(frozen=True)
class ResultsRepository:
    run: Mapping[str, Any]
    papers: Mapping[str, Mapping[str, Any]]

    @classmethod
    def load(
        cls, *, project_root: Path | None = None, verify_freshness: bool = True
    ) -> "ResultsRepository":
        root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
        index_path, index = find_current_run_index(project_root=root, verify_freshness=verify_freshness)
        inventory = _load_inventory(root)
        papers: dict[str, Mapping[str, Any]] = {}
        for entry in index.get("papers", []):
            pid = entry["paper_id"]
            rel = entry.get("artifact_path")
            if entry.get("input_status") != "VALID" or not rel:
                raise ResultsRepositoryError(f"{pid}: run index entry is not servable ({entry.get('input_status')}).")
            try:
                p6 = load_phase6_artifact(root / rel, expected_artifact_type=ARTIFACT_TYPE_PHASE6_PAPER)
            except ReproducibilityStoreError as exc:
                raise ResultsRepositoryError(f"{pid}: invalid Phase 6 artifact: {exc}") from exc
            if p6["content_hash"] != entry["content_hash"] or p6.get("schema_version") != PHASE6_SCHEMA_VERSION:
                raise ResultsRepositoryError(f"{pid}: Phase 6 artifact does not match the run index.")
            if verify_freshness:
                stale = check_phase6_staleness(p6, project_root=root)
                if stale.is_stale:
                    raise ResultsRepositoryError(f"{pid}: stale Phase 6 artifact: {', '.join(stale.reasons)}")
            upstream = p6["upstream"]
            try:
                p4 = load_artifact(root / upstream["phase4"]["artifact_path"],
                                   expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS, project_root=root)
                p5 = load_artifact(root / upstream["phase5"]["artifact_path"],
                                   expected_artifact_type=ARTIFACT_TYPE_PHASE5_VERIFICATION, project_root=root)
            except (ArtifactStoreError, FileNotFoundError, KeyError) as exc:
                raise ResultsRepositoryError(f"{pid}: cannot load upstream artifacts: {exc}") from exc
            if (p4["content_hash"], p5["content_hash"]) != (
                upstream["phase4"]["content_hash"], upstream["phase5"]["content_hash"]
            ):
                raise ResultsRepositoryError(f"{pid}: upstream artifacts changed since Phase 6 ran.")
            papers[pid] = build_paper_views(
                paper_id=pid, phase4=p4, phase5=p5, phase6=p6, phase6_path=rel,
                phase4_path=upstream["phase4"]["artifact_path"], phase5_path=upstream["phase5"]["artifact_path"],
                inventory_entry=inventory.get(pid),
            )
        run = {
            "run_index_path": _rel(index_path, root),
            "run_index_content_hash": index["content_hash"],
            "schema_version": index["schema_version"],
            "determinism": index.get("determinism"),
            "recipes": index.get("recipes", []),
            "freshness_verified": verify_freshness,
        }
        return cls(run=run, papers=papers)

    # Accessors return deep copies so callers can never mutate the snapshot.

    def run_info(self) -> dict[str, Any]:
        return copy.deepcopy(dict(self.run))

    def list_papers(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(self.papers[p]["paper"]) for p in sorted(self.papers)]

    def get_paper(self, paper_id: str) -> dict[str, Any] | None:
        views = self.papers.get(paper_id)
        if views is None:
            return None
        return copy.deepcopy({**views["paper"], "documents": views["documents"]})

    def list_claims(self, paper_id: str, **filters: str | None) -> list[dict[str, Any]] | None:
        views = self.papers.get(paper_id)
        if views is None:
            return None
        out = []
        for ref in sorted(views["claims"]):
            s = views["claims"][ref]["summary"]
            if filters.get("status") and s["reproducibility"]["status"] != filters["status"]:
                continue
            if filters.get("scope") and s["reproducibility"]["highest_executed_scope"] != filters["scope"]:
                continue
            if filters.get("verdict") and s["verification"]["verdict"] != filters["verdict"]:
                continue
            if filters.get("category") and s["category"] != filters["category"]:
                continue
            out.append(copy.deepcopy(s))
        return out

    def get_claim(self, paper_id: str, claim_key: str) -> dict[str, Any] | None:
        views = self.papers.get(paper_id)
        if views is None:
            return None
        entry = views["claims"].get(claim_key)
        if entry is None:
            entry = next((c for c in views["claims"].values() if c["summary"]["claim_uid"] == claim_key), None)
        return copy.deepcopy(entry["detail"]) if entry else None

    def list_datasets(self, paper_id: str) -> list[dict[str, Any]] | None:
        views = self.papers.get(paper_id)
        return None if views is None else copy.deepcopy(list(views["datasets"]))


def _load_inventory(root: Path) -> dict[str, Mapping[str, Any]]:
    path = root / "outputs" / "document_inventory.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResultsRepositoryError(f"Invalid document inventory: {exc}") from exc
    return {p["paper_id"]: p for p in data.get("papers", []) if isinstance(p, dict) and "paper_id" in p}
