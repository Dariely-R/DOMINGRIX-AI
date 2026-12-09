"""Stage 2 Reproducible JSON Persistence Layer for DOMINGRIX AI.

Persists Phase 4 (claim extraction) and Phase 5 (evidence verification) outputs
as validated, deterministic, provenance-preserving JSON artifacts under ``outputs/``,
plus a separate ``outputs/run_manifest.json`` that isolates runtime execution
timestamps and environment versions from deterministic report payloads.

Safety and scientific integrity guarantees:
- Validated dictionaries: upstream modules (``document_inventory``, ``document_reader``,
  ``claim_extractor``) remain untouched; payloads are validated structurally and
  scientifically on both save and load.
- Deterministic canonical JSON: ``sort_keys=True``, ``indent=2``, ``ensure_ascii=False``,
  ``allow_nan=False``, UTF-8 encoding, ``\\n`` line endings, tuples normalized to lists,
  and ``generated_at`` strictly excluded from deterministic Phase 4/5 artifacts.
- Path containment: refuses writes outside ``<project_root>/outputs/``, refuses writes
  targeting ``Data/``, and protects ``outputs/document_inventory.json`` from overwrite.
- Atomic writes: writes to a same-directory temporary file, flushes + ``os.fsync``,
  closes, and commits via ``os.replace`` with guaranteed cleanup on failure.
- Tamper & schema validation: verifies ``schema_version``, recomputes canonical
  ``content_hash``, verifies deterministic ``claim_uid`` hashes, and re-enforces
  Phase 4/5 scientific invariants (including overstated-scope and internal-consistency
  separation rules) on load.
- Staleness detection: detects source-file edits/deletions, generator/profile code
  changes, and upstream Phase 4 artifact changes.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
import hashlib
import hmac
from importlib import metadata as importlib_metadata
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Callable

from src.claim_extractor import (
    CLAIM_EXTRACTION_SCHEMA_VERSION,
    ClaimExtractionConfig,
    CollectionClaimsReport,
    FORBIDDEN_PHASE4_VERDICTS,
    PaperClaimsResult,
    VALID_CLAIM_CATEGORIES,
    VALID_EVIDENCE_REFERENCE_STATUSES,
    VERIFICATION_STATUS_NOT_VERIFIED,
)
from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
)
from src.evidence_verifier import (
    CONFIDENCE_HIGH,
    ConfidenceAssessment,
    CollectionVerificationReport,
    DEFAULT_PROFILES_REL_PATH,
    EVIDENCE_VERIFICATION_SCHEMA_VERSION,
    EvidenceProvenance,
    INDEPENDENCE_INDEPENDENT_SOURCE,
    INDEPENDENCE_INTERNAL_CONSISTENCY,
    INDEPENDENCE_NONE,
    PaperVerificationReport,
    VALID_CONFIDENCE_LEVELS,
    VALID_DISCREPANCY_CATEGORIES,
    VALID_EVIDENCE_STRENGTHS,
    VALID_FINAL_VERDICTS,
    VALID_INDEPENDENCE_MODES,
    VALID_VERIFICATION_SCOPES,
    VERDICT_CANNOT_BE_ASSESSED,
    VERDICT_CONTRADICTED,
    VERDICT_VERIFIED,
    VerificationConfig,
    _validate_scope_and_independence,
)

# Artifact types & schema versions
ARTIFACT_TYPE_PHASE4_CLAIMS = "phase4_paper_claims"
ARTIFACT_TYPE_PHASE5_VERIFICATION = "phase5_paper_verification"
ARTIFACT_TYPE_RUN_MANIFEST = "pipeline_run_manifest"

PHASE4_ARTIFACT_SCHEMA_VERSION = CLAIM_EXTRACTION_SCHEMA_VERSION  # "1.0.0"
PHASE5_ARTIFACT_SCHEMA_VERSION = EVIDENCE_VERIFICATION_SCHEMA_VERSION  # "1.1.0"
RUN_MANIFEST_SCHEMA_VERSION = "1.0.0"

SUPPORTED_SCHEMA_VERSIONS: dict[str, str] = {
    ARTIFACT_TYPE_PHASE4_CLAIMS: PHASE4_ARTIFACT_SCHEMA_VERSION,
    ARTIFACT_TYPE_PHASE5_VERIFICATION: PHASE5_ARTIFACT_SCHEMA_VERSION,
    ARTIFACT_TYPE_RUN_MANIFEST: RUN_MANIFEST_SCHEMA_VERSION,
}

DETERMINISTIC_ARTIFACT_TYPES: frozenset[str] = frozenset(
    {
        ARTIFACT_TYPE_PHASE4_CLAIMS,
        ARTIFACT_TYPE_PHASE5_VERIFICATION,
    }
)

# Default relative directories/files under <project_root>/outputs/
OUTPUTS_DIR_NAME = "outputs"
PHASE4_SUBDIR_NAME = "phase4_claims"
PHASE5_SUBDIR_NAME = "phase5_verification"
RUN_MANIFEST_FILENAME = "run_manifest.json"
PROTECTED_INVENTORY_FILENAME = "document_inventory.json"

_SAFE_PAPER_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")

_TRACKED_PACKAGES: tuple[str, ...] = (
    "openpyxl",
    "pypdf",
    "rdata",
    "xlrd",
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ArtifactStoreError(Exception):
    """Base exception for all persistence, security, and validation errors."""


class ArtifactPathSecurityError(ArtifactStoreError):
    """Raised when a target path escapes ``outputs/`` or touches protected files."""


class ArtifactSerializationError(ArtifactStoreError):
    """Raised when non-deterministic or non-finite values (NaN/Inf) are encountered."""


class ArtifactSchemaVersionError(ArtifactStoreError):
    """Raised when an artifact's ``artifact_type`` or ``schema_version`` is unsupported."""


class ArtifactTamperError(ArtifactStoreError):
    """Raised when an artifact's recomputed ``content_hash`` does not match."""


class ArtifactValidationError(ArtifactStoreError):
    """Raised when an artifact envelope or scientific payload violates invariants."""


# ---------------------------------------------------------------------------
# Dataclasses for Staleness & Run Summary
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StalenessReport:
    """Structured result of checking a persisted artifact against current disk state."""

    artifact_path: str
    artifact_type: str
    paper_id: str | None
    is_stale: bool
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_path": self.artifact_path,
            "artifact_type": self.artifact_type,
            "paper_id": self.paper_id,
            "is_stale": self.is_stale,
            "reasons": list(self.reasons),
        }


@dataclass(frozen=True)
class PersistedCollectionSummary:
    """Paths and content hashes emitted when persisting a full collection run."""

    phase4_paths: dict[str, Path]
    phase5_paths: dict[str, Path]
    manifest_path: Path
    manifest: dict[str, Any]


# ---------------------------------------------------------------------------
# Path Containment & Hashing Utilities
# ---------------------------------------------------------------------------


def _validate_paper_id_slug(paper_id: str) -> str:
    if (
        not isinstance(paper_id, str)
        or not paper_id
        or ".." in paper_id
        or "/" in paper_id
        or "\\" in paper_id
        or ":" in paper_id
        or not _SAFE_PAPER_SLUG_RE.match(paper_id)
    ):
        raise ArtifactPathSecurityError(
            f"Unsafe or invalid paper_id slug for artifact path: {paper_id!r}"
        )
    return paper_id


def _assert_safe_output_path(
    target_path: Path | str,
    project_root: Path | None = None,
) -> Path:
    """Ensures ``target_path`` resolves strictly inside ``<project_root>/outputs/``
    and never touches ``Data/`` or ``outputs/document_inventory.json``.
    """
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    outputs_root = (root / OUTPUTS_DIR_NAME).resolve()
    data_root = (root / "Data").resolve()
    protected_inventory = (outputs_root / PROTECTED_INVENTORY_FILENAME).resolve()

    raw_path = Path(target_path)
    candidate = raw_path if raw_path.is_absolute() else (root / raw_path)
    resolved = candidate.resolve()

    if resolved.is_relative_to(data_root):
        raise ArtifactPathSecurityError(
            f"Refusing to write inside research Data/ directory: '{resolved}'."
        )
    if not resolved.is_relative_to(outputs_root) or resolved == outputs_root:
        raise ArtifactPathSecurityError(
            f"Refusing to write artifact outside '{outputs_root}': '{resolved}'."
        )
    if resolved == protected_inventory:
        raise ArtifactPathSecurityError(
            f"Refusing to overwrite protected inventory artifact: '{protected_inventory}'."
        )
    return resolved


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _to_posix_relpath(path: Path, project_root: Path) -> str:
    try:
        return path.resolve().relative_to(project_root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def compute_claim_uid(provenance: dict[str, Any], verbatim_text: str) -> str:
    """Computes a deterministic SHA-256 UID linking a claim across pipeline stages."""
    parts = [
        str(provenance.get("paper_id") or ""),
        str(provenance.get("source_file") or ""),
        str(provenance.get("source_sha256") or ""),
        ""
        if provenance.get("page_number") is None
        else str(provenance.get("page_number")),
        ""
        if provenance.get("row_number") is None
        else str(provenance.get("row_number")),
        ""
        if provenance.get("char_start") is None
        else str(provenance.get("char_start")),
        ""
        if provenance.get("char_end") is None
        else str(provenance.get("char_end")),
        str(verbatim_text),
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Canonical JSON Serialization & Strict Parsing
# ---------------------------------------------------------------------------


def _canonicalize_value(value: Any, *, path: str = "$") -> Any:
    """Normalizes Python values into strict JSON-compatible primitives."""
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ArtifactSerializationError(
                f"Non-finite float ({value!r}) at {path} is forbidden in strict JSON."
            )
        return value
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, (list, tuple)):
        return [
            _canonicalize_value(item, path=f"{path}[{idx}]")
            for idx, item in enumerate(value)
        ]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            if not isinstance(k, str):
                raise ArtifactSerializationError(
                    f"Non-string dictionary key {k!r} at {path} is forbidden."
                )
            out[k] = _canonicalize_value(v, path=f"{path}.{k}")
        return out
    if is_dataclass(value) and not isinstance(value, type):
        if hasattr(value, "to_dict") and callable(value.to_dict):
            return _canonicalize_value(value.to_dict(), path=path)
        return _canonicalize_value(asdict(value), path=path)
    raise ArtifactSerializationError(
        f"Unsupported type {type(value).__name__} at {path} for canonical JSON."
    )


def _assert_no_forbidden_keys(
    value: Any,
    forbidden_keys: set[str],
    *,
    path: str = "$",
) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if k in forbidden_keys:
                raise ArtifactValidationError(
                    f"Forbidden non-deterministic key '{k}' found at {path}.{k}."
                )
            _assert_no_forbidden_keys(v, forbidden_keys, path=f"{path}.{k}")
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _assert_no_forbidden_keys(item, forbidden_keys, path=f"{path}[{idx}]")


def serialize_canonical_json(data: Any) -> str:
    """Serializes ``data`` into canonical UTF-8 JSON text with trailing ``\\n``."""
    canonical = _canonicalize_value(data)
    try:
        rendered = json.dumps(
            canonical,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
    except ValueError as exc:
        raise ArtifactSerializationError(
            f"Strict JSON serialization failed: {exc}"
        ) from exc
    return rendered + "\n"


def _reject_json_constant(token: str) -> Any:
    raise ArtifactValidationError(
        f"Non-standard JSON constant {token!r} (NaN/Infinity) is strictly rejected."
    )


def parse_strict_json(raw_text: str) -> dict[str, Any]:
    """Parses JSON text strictly, rejecting ``NaN``, ``Infinity``, and non-dict roots."""
    try:
        parsed = json.loads(raw_text, parse_constant=_reject_json_constant)
    except ArtifactValidationError:
        raise
    except json.JSONDecodeError as exc:
        raise ArtifactValidationError(f"Invalid JSON syntax: {exc}") from exc

    if not isinstance(parsed, dict):
        raise ArtifactValidationError(
            f"Artifact root must be a JSON object, got {type(parsed).__name__}."
        )
    return parsed


def compute_envelope_content_hash(envelope: dict[str, Any]) -> str:
    """Computes the deterministic SHA-256 ``content_hash`` over all envelope fields
    except ``content_hash`` itself.
    """
    hashable = {k: v for k, v in envelope.items() if k != "content_hash"}
    canonical_bytes = serialize_canonical_json(hashable).encode("utf-8")
    return hashlib.sha256(canonical_bytes).hexdigest()


# ---------------------------------------------------------------------------
# Atomic File Writer
# ---------------------------------------------------------------------------


def atomic_write_json(
    target_path: Path | str,
    envelope: dict[str, Any],
    *,
    project_root: Path | None = None,
    _fault_injector: Callable[[Path], None] | None = None,
) -> Path:
    """Atomically writes a canonical JSON envelope inside ``<project_root>/outputs/``."""
    safe_target = _assert_safe_output_path(target_path, project_root=project_root)
    encoded_bytes = serialize_canonical_json(envelope).encode("utf-8")

    safe_target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    tmp_handle = None
    try:
        tmp_handle = tempfile.NamedTemporaryFile(
            mode="wb",
            dir=safe_target.parent,
            prefix=f".{safe_target.name}.",
            suffix=".tmp",
            delete=False,
        )
        tmp_path = Path(tmp_handle.name)
        tmp_handle.write(encoded_bytes)
        if _fault_injector is not None:
            _fault_injector(tmp_path)
        tmp_handle.flush()
        os.fsync(tmp_handle.fileno())
        tmp_handle.close()
        tmp_handle = None
        os.replace(tmp_path, safe_target)
        tmp_path = None
    except BaseException:
        if tmp_handle is not None:
            try:
                tmp_handle.close()
            except OSError:
                pass
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    return safe_target


# ---------------------------------------------------------------------------
# Input / Generator Provenance Builders
# ---------------------------------------------------------------------------


def _build_file_input_record(rel_path: str, project_root: Path) -> dict[str, Any]:
    abs_path = (project_root / rel_path).resolve()
    if abs_path.is_file():
        return {
            "relative_path": _to_posix_relpath(abs_path, project_root),
            "sha256": _sha256_file(abs_path),
            "size_bytes": abs_path.stat().st_size,
        }
    return {
        "relative_path": Path(rel_path).as_posix(),
        "sha256": None,
        "size_bytes": None,
    }


def _collect_phase4_inputs(
    paper_payload: dict[str, Any],
    project_root: Path,
) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for doc in paper_payload.get("documents", []):
        src_file = doc.get("source_file")
        if isinstance(src_file, str) and src_file and src_file not in seen:
            rec = _build_file_input_record(src_file, project_root)
            if rec["sha256"] is None and doc.get("source_sha256"):
                rec["sha256"] = doc["source_sha256"]
            seen[src_file] = rec
    return [seen[k] for k in sorted(seen)]


def _collect_phase5_inputs(
    paper_payload: dict[str, Any],
    project_root: Path,
    upstream_inputs: list[dict[str, Any]] | None = None,
    manifest_csv_path: Path | None = None,
) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for item in upstream_inputs or []:
        rel = item.get("relative_path")
        if isinstance(rel, str) and rel:
            seen[rel] = dict(item)

    for res in paper_payload.get("results", []):
        prov = res.get("claim_provenance") or {}
        src = prov.get("source_file")
        if isinstance(src, str) and src and src not in seen:
            rec = _build_file_input_record(src, project_root)
            if rec["sha256"] is None and prov.get("source_sha256"):
                rec["sha256"] = prov["source_sha256"]
            seen[src] = rec
        for ev in res.get("matched_evidence", []):
            ev_src = ev.get("source_file")
            if isinstance(ev_src, str) and ev_src and ev_src not in seen:
                rec = _build_file_input_record(ev_src, project_root)
                if rec["sha256"] is None and ev.get("source_sha256"):
                    rec["sha256"] = ev["source_sha256"]
                seen[ev_src] = rec

    manifest_candidate = manifest_csv_path or (
        project_root / DEFAULT_PAPERS_REL_DIR / "sources.csv"
    )
    if manifest_candidate.is_file():
        rel_m = _to_posix_relpath(manifest_candidate, project_root)
        if rel_m not in seen:
            seen[rel_m] = _build_file_input_record(rel_m, project_root)

    return [seen[k] for k in sorted(seen)]


def _build_generator_record(
    *,
    module_name: str,
    module_rel_path: str,
    backend_name: str,
    project_root: Path,
    profiles_path: Path | None = None,
) -> dict[str, Any]:
    code_root = DEFAULT_PROJECT_ROOT.resolve()
    mod_file = (project_root / module_rel_path).resolve()
    if not mod_file.is_file():
        mod_file = (code_root / module_rel_path).resolve()

    store_rel = "src/artifact_store.py"
    store_file = (project_root / store_rel).resolve()
    if not store_file.is_file():
        store_file = Path(__file__).resolve()

    record: dict[str, Any] = {
        "backend": backend_name,
        "module": module_name,
        "module_path": module_rel_path,
        "module_sha256": _sha256_file(mod_file) if mod_file.is_file() else None,
        "store_module_path": store_rel,
        "store_module_sha256": (
            _sha256_file(store_file) if store_file.is_file() else None
        ),
    }
    if profiles_path is not None:
        resolved_prof = profiles_path.resolve()
        record["profiles_path"] = _to_posix_relpath(resolved_prof, code_root)
        record["profiles_sha256"] = (
            _sha256_file(resolved_prof) if resolved_prof.is_file() else None
        )
    return record


def _serialize_claim_config(config: ClaimExtractionConfig | dict[str, Any] | None) -> dict[str, Any]:
    cfg = config if config is not None else ClaimExtractionConfig()
    if isinstance(cfg, dict):
        raw = dict(cfg)
    else:
        raw = {
            "include_documentation_files": cfg.include_documentation_files,
            "include_tabular_summary_claims": cfg.include_tabular_summary_claims,
            "max_summary_table_rows": cfg.max_summary_table_rows,
            "min_confidence": cfg.min_confidence,
            "reader_max_rows_per_table": cfg.reader_max_rows_per_table,
        }
    raw.pop("project_root", None)
    return _canonicalize_value(raw)


def _serialize_verification_config(
    config: VerificationConfig | dict[str, Any] | None,
) -> dict[str, Any]:
    cfg = config if config is not None else VerificationConfig()
    if isinstance(cfg, dict):
        raw = dict(cfg)
    else:
        raw = {
            "default_alpha": cfg.default_alpha,
            "enable_dataset_profiles": cfg.enable_dataset_profiles,
            "max_cached_small_table_rows": cfg.max_cached_small_table_rows,
            "max_stream_scan_rows": cfg.max_stream_scan_rows,
            "min_referenced_concordance_rows": cfg.min_referenced_concordance_rows,
            "min_unreferenced_concordance_rows": cfg.min_unreferenced_concordance_rows,
        }
    for volatile_path_key in ("project_root", "manifest_csv_path", "profiles_json_path"):
        raw.pop(volatile_path_key, None)
    return _canonicalize_value(raw)


# ---------------------------------------------------------------------------
# Payload Enrichment & Domain Validation (Validated Dictionaries)
# ---------------------------------------------------------------------------


def _enrich_and_validate_phase4_payload(
    raw_paper_payload: dict[str, Any],
) -> dict[str, Any]:
    """Injects deterministic ``claim_uid`` if absent and validates Phase 4 invariants."""
    payload = copy.deepcopy(_canonicalize_value(raw_paper_payload))
    payload.pop("generated_at", None)

    paper_id = payload.get("paper_id")
    if not isinstance(paper_id, str) or not paper_id:
        raise ArtifactValidationError("Phase 4 payload missing valid 'paper_id'.")
    if not isinstance(payload.get("summary"), dict):
        raise ArtifactValidationError("Phase 4 payload missing 'summary' dictionary.")
    documents = payload.get("documents")
    if not isinstance(documents, list):
        raise ArtifactValidationError("Phase 4 payload missing 'documents' list.")

    total_claims = 0
    for doc_idx, doc in enumerate(documents):
        if not isinstance(doc, dict):
            raise ArtifactValidationError(f"Document at index {doc_idx} must be a dict.")
        claims = doc.get("claims")
        if not isinstance(claims, list):
            raise ArtifactValidationError(
                f"Document '{doc.get('source_file')}' missing 'claims' list."
            )
        for c_idx, claim in enumerate(claims):
            if not isinstance(claim, dict):
                raise ArtifactValidationError(
                    f"Claim at documents[{doc_idx}].claims[{c_idx}] must be a dict."
                )
            total_claims += 1
            cat = claim.get("category")
            if cat not in VALID_CLAIM_CATEGORIES:
                raise ArtifactValidationError(f"Invalid Phase 4 claim category: {cat!r}")
            ev_status = claim.get("evidence_reference_status")
            if ev_status not in VALID_EVIDENCE_REFERENCE_STATUSES:
                raise ArtifactValidationError(
                    f"Invalid Phase 4 evidence_reference_status: {ev_status!r}"
                )
            ver_status = str(claim.get("verification_status") or "")
            if (
                ver_status.strip().lower() in FORBIDDEN_PHASE4_VERDICTS
                or ver_status != VERIFICATION_STATUS_NOT_VERIFIED
            ):
                raise ArtifactValidationError(
                    f"Phase 4 claim '{claim.get('claim_id')}' has forbidden "
                    f"verification_status {ver_status!r}; expected 'not_verified'."
                )
            conf = claim.get("confidence")
            if not isinstance(conf, (int, float)) or not (0.0 <= float(conf) <= 1.0):
                raise ArtifactValidationError(
                    f"Invalid Phase 4 claim confidence: {conf!r}"
                )
            prov = claim.get("provenance")
            verbatim = claim.get("verbatim_text")
            if not isinstance(prov, dict) or not isinstance(verbatim, str) or not verbatim:
                raise ArtifactValidationError(
                    f"Phase 4 claim '{claim.get('claim_id')}' missing provenance or verbatim_text."
                )
            expected_uid = compute_claim_uid(prov, verbatim)
            existing_uid = claim.get("claim_uid")
            if existing_uid is None:
                claim["claim_uid"] = expected_uid
            elif existing_uid != expected_uid:
                raise ArtifactValidationError(
                    f"Phase 4 claim '{claim.get('claim_id')}' has mismatched claim_uid "
                    f"(got {existing_uid!r}, expected {expected_uid!r})."
                )

    declared_count = payload["summary"].get("claim_count")
    if declared_count != total_claims:
        raise ArtifactValidationError(
            f"Phase 4 summary.claim_count ({declared_count}) != actual claims ({total_claims})."
        )

    _assert_no_forbidden_keys(payload, {"generated_at"})
    return payload


def _reconstruct_evidence_provenance_list(
    raw_list: Any,
    *,
    context: str,
) -> list[EvidenceProvenance]:
    if not isinstance(raw_list, list):
        raise ArtifactValidationError(f"{context}.matched_evidence must be a list.")
    out: list[EvidenceProvenance] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise ArtifactValidationError(
                f"{context}.matched_evidence[{idx}] must be a dict."
            )
        rr = item.get("row_range")
        row_range = (
            (int(rr[0]), int(rr[1]))
            if isinstance(rr, list) and len(rr) == 2 and all(x is not None for x in rr)
            else None
        )
        try:
            out.append(
                EvidenceProvenance(
                    paper_id=item.get("paper_id"),
                    source_file=str(item["source_file"]),
                    source_sha256=item.get("source_sha256"),
                    document_role=str(item["document_role"]),
                    source_type=str(item["source_type"]),
                    evidence_origin=item.get("evidence_origin"),
                    origin_classification_basis=str(
                        item["origin_classification_basis"]
                    ),
                    page_number=item.get("page_number"),
                    section=item.get("section"),
                    table_or_figure_id=item.get("table_or_figure_id"),
                    worksheet_or_object=item.get("worksheet_or_object"),
                    row_numbers=[int(x) for x in item.get("row_numbers", [])],
                    row_range=row_range,
                    columns_used=[str(c) for c in item.get("columns_used", [])],
                    excerpt_or_row_snapshot=str(
                        item.get("excerpt_or_row_snapshot", "")
                    ),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ArtifactValidationError(
                f"Invalid EvidenceProvenance at {context}.matched_evidence[{idx}]: {exc}"
            ) from exc
    return out


def _validate_confidence_dict(raw_conf: Any, *, context: str) -> ConfidenceAssessment:
    if not isinstance(raw_conf, dict):
        raise ArtifactValidationError(f"{context}.confidence must be a dict.")
    # Reject numeric score leakage in categorical confidence object
    if "score" in raw_conf or "numeric_score" in raw_conf:
        raise ArtifactValidationError(
            f"{context}.confidence contains forbidden uncalibrated numeric score."
        )
    try:
        return ConfidenceAssessment(
            level=str(raw_conf["level"]),
            highest_evidence_origin=raw_conf.get("highest_evidence_origin"),
            evidence_strength=str(raw_conf["evidence_strength"]),
            execution_status=str(raw_conf["execution_status"]),
            rationale_factors=[str(x) for x in raw_conf.get("rationale_factors", [])],
            limiting_factors=[str(x) for x in raw_conf.get("limiting_factors", [])],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ArtifactValidationError(
            f"Invalid ConfidenceAssessment at {context}: {exc}"
        ) from exc


def _enrich_and_validate_phase5_payload(
    raw_paper_payload: dict[str, Any],
    *,
    upstream_claim_uids: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Injects ``claim_uid`` and enforces all Phase 5 scope/origin/rollup invariants."""
    payload = copy.deepcopy(_canonicalize_value(raw_paper_payload))
    payload.pop("generated_at", None)

    paper_id = payload.get("paper_id")
    if not isinstance(paper_id, str) or not paper_id:
        raise ArtifactValidationError("Phase 5 payload missing valid 'paper_id'.")
    if not isinstance(payload.get("summary"), dict):
        raise ArtifactValidationError("Phase 5 payload missing 'summary' dictionary.")
    results = payload.get("results")
    if not isinstance(results, list):
        raise ArtifactValidationError("Phase 5 payload missing 'results' list.")

    for r_idx, res in enumerate(results):
        ctx = f"results[{r_idx}]"
        if not isinstance(res, dict):
            raise ArtifactValidationError(f"{ctx} must be a dict.")
        claim_id = str(res.get("claim_id") or "")
        prov = res.get("claim_provenance")
        verbatim = res.get("verbatim_claim_text")
        if not claim_id or not isinstance(prov, dict) or not isinstance(verbatim, str):
            raise ArtifactValidationError(
                f"{ctx} missing claim_id, claim_provenance, or verbatim_claim_text."
            )

        expected_uid = compute_claim_uid(prov, verbatim)
        existing_uid = res.get("claim_uid")
        if existing_uid is None:
            res["claim_uid"] = expected_uid
        elif existing_uid != expected_uid:
            raise ArtifactValidationError(
                f"{ctx} ({claim_id}) has mismatched claim_uid "
                f"(got {existing_uid!r}, expected {expected_uid!r})."
            )

        if upstream_claim_uids is not None:
            if claim_id not in upstream_claim_uids:
                raise ArtifactValidationError(
                    f"Phase 5 claim '{claim_id}' does not exist in upstream Phase 4 artifact."
                )
            if upstream_claim_uids[claim_id] != res["claim_uid"]:
                raise ArtifactValidationError(
                    f"Phase 5 claim '{claim_id}' claim_uid disagrees with upstream Phase 4 artifact."
                )

        atomic_list = res.get("atomic_results")
        if not isinstance(atomic_list, list) or not atomic_list:
            raise ArtifactValidationError(
                f"{ctx} ({claim_id}) must contain at least one atomic_result."
            )

        expected_indep_ids: list[str] = []
        expected_internal_ids: list[str] = []
        expected_contra_ids: list[str] = []
        expected_unassessed_ids: list[str] = []

        for u_idx, u_res in enumerate(atomic_list):
            u_ctx = f"{ctx}.atomic_results[{u_idx}]"
            if not isinstance(u_res, dict) or not isinstance(u_res.get("unit"), dict):
                raise ArtifactValidationError(f"{u_ctx} missing unit dict.")
            unit_id = str(u_res["unit"].get("unit_id") or "")
            u_verdict = str(u_res.get("verdict") or "")
            u_scope = str(u_res.get("verification_scope") or "")
            u_indep = str(u_res.get("independence") or "")
            u_strength = str(u_res.get("evidence_strength") or "")
            if u_strength not in VALID_EVIDENCE_STRENGTHS:
                raise ArtifactValidationError(
                    f"Invalid evidence_strength {u_strength!r} at {u_ctx}."
                )
            u_conf = _validate_confidence_dict(u_res.get("confidence"), context=u_ctx)
            u_ev = _reconstruct_evidence_provenance_list(
                u_res.get("matched_evidence", []), context=u_ctx
            )
            try:
                _validate_scope_and_independence(
                    u_verdict, u_scope, u_indep, u_ev, u_conf.level
                )
            except ValueError as exc:
                raise ArtifactValidationError(
                    f"Scientific invariant violation at {u_ctx} ({unit_id}): {exc}"
                ) from exc

            for chk in u_res.get("checks", []):
                if (
                    not isinstance(chk, dict)
                    or chk.get("discrepancy_category") not in VALID_DISCREPANCY_CATEGORIES
                    or chk.get("independence") not in VALID_INDEPENDENCE_MODES
                ):
                    raise ArtifactValidationError(
                        f"Invalid VerificationCheckRecord inside {u_ctx}."
                    )

            if u_verdict == VERDICT_VERIFIED:
                if u_indep == INDEPENDENCE_INDEPENDENT_SOURCE:
                    expected_indep_ids.append(unit_id)
                elif u_indep == INDEPENDENCE_INTERNAL_CONSISTENCY:
                    expected_internal_ids.append(unit_id)
            elif u_verdict == VERDICT_CONTRADICTED:
                expected_contra_ids.append(unit_id)
            elif u_verdict == VERDICT_CANNOT_BE_ASSESSED:
                expected_unassessed_ids.append(unit_id)

        # Validate parent scientific scope & conservative rollup invariants
        p_verdict = str(res.get("verdict") or "")
        p_scope = str(res.get("verification_scope") or "")
        p_indep = str(res.get("independence") or "")
        p_strength = str(res.get("evidence_strength") or "")
        if p_strength not in VALID_EVIDENCE_STRENGTHS:
            raise ArtifactValidationError(
                f"Invalid parent evidence_strength {p_strength!r} at {ctx}."
            )
        p_conf = _validate_confidence_dict(res.get("confidence"), context=ctx)
        p_ev = _reconstruct_evidence_provenance_list(
            res.get("matched_evidence", []), context=ctx
        )
        try:
            _validate_scope_and_independence(
                p_verdict, p_scope, p_indep, p_ev, p_conf.level
            )
        except ValueError as exc:
            raise ArtifactValidationError(
                f"Parent scientific invariant violation at {ctx} ({claim_id}): {exc}"
            ) from exc

        # Conservative parent rollup check: unchecked or contradicted units can never hide inside Verified parent
        if expected_contra_ids and p_verdict != VERDICT_CONTRADICTED:
            raise ArtifactValidationError(
                f"Parent '{claim_id}' has contradicted subclaims {expected_contra_ids} "
                f"but non-Contradicted parent verdict {p_verdict!r}."
            )
        if not expected_contra_ids and expected_unassessed_ids and p_verdict != VERDICT_CANNOT_BE_ASSESSED:
            raise ArtifactValidationError(
                f"Parent '{claim_id}' has unassessed subclaims {expected_unassessed_ids} "
                f"but parent verdict is {p_verdict!r} (must be 'Cannot be assessed')."
            )
        if (
            not expected_contra_ids
            and not expected_unassessed_ids
            and p_verdict != VERDICT_VERIFIED
        ):
            raise ArtifactValidationError(
                f"Parent '{claim_id}' has all Verified subclaims but verdict {p_verdict!r}."
            )

        if res.get("independently_verified_subclaim_ids") != expected_indep_ids:
            raise ArtifactValidationError(
                f"Parent '{claim_id}' independently_verified_subclaim_ids mismatch."
            )
        if res.get("internal_consistency_subclaim_ids") != expected_internal_ids:
            raise ArtifactValidationError(
                f"Parent '{claim_id}' internal_consistency_subclaim_ids mismatch."
            )

    declared_total = payload["summary"].get("total_claims")
    if declared_total != len(results):
        raise ArtifactValidationError(
            f"Phase 5 summary.total_claims ({declared_total}) != actual results ({len(results)})."
        )

    _assert_no_forbidden_keys(payload, {"generated_at"})
    return payload


# ---------------------------------------------------------------------------
# Save & Load Public API
# ---------------------------------------------------------------------------


def default_phase4_artifact_path(
    paper_id: str,
    *,
    project_root: Path | None = None,
) -> Path:
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    slug = _validate_paper_id_slug(paper_id)
    return root / OUTPUTS_DIR_NAME / PHASE4_SUBDIR_NAME / f"{slug}.claims.json"


def default_phase5_artifact_path(
    paper_id: str,
    *,
    project_root: Path | None = None,
) -> Path:
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    slug = _validate_paper_id_slug(paper_id)
    return root / OUTPUTS_DIR_NAME / PHASE5_SUBDIR_NAME / f"{slug}.verification.json"


def default_run_manifest_path(*, project_root: Path | None = None) -> Path:
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    return root / OUTPUTS_DIR_NAME / RUN_MANIFEST_FILENAME


def save_phase4_paper_claims(
    paper_claims: PaperClaimsResult | dict[str, Any],
    *,
    output_path: Path | str | None = None,
    project_root: Path | None = None,
    claim_config: ClaimExtractionConfig | dict[str, Any] | None = None,
    extractor_backend: str = "heuristic_v1",
    _fault_injector: Callable[[Path], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Validates and atomically writes a deterministic Phase 4 paper claims artifact."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    raw_dict = (
        paper_claims.to_dict()
        if hasattr(paper_claims, "to_dict") and callable(paper_claims.to_dict)
        else dict(paper_claims)
    )
    payload = _enrich_and_validate_phase4_payload(raw_dict)
    paper_id = _validate_paper_id_slug(payload["paper_id"])

    target = (
        Path(output_path)
        if output_path is not None
        else default_phase4_artifact_path(paper_id, project_root=root)
    )
    inputs = _collect_phase4_inputs(payload, root)
    generator = _build_generator_record(
        module_name="src.claim_extractor",
        module_rel_path="src/claim_extractor.py",
        backend_name=extractor_backend,
        project_root=root,
    )
    envelope: dict[str, Any] = {
        "artifact_type": ARTIFACT_TYPE_PHASE4_CLAIMS,
        "schema_version": PHASE4_ARTIFACT_SCHEMA_VERSION,
        "paper_id": paper_id,
        "generator": generator,
        "config": _serialize_claim_config(claim_config),
        "inputs": inputs,
        "upstream": None,
        "payload": payload,
    }
    _assert_no_forbidden_keys(envelope, {"generated_at"})
    envelope["content_hash"] = compute_envelope_content_hash(envelope)

    written_path = atomic_write_json(
        target,
        envelope,
        project_root=root,
        _fault_injector=_fault_injector,
    )
    return written_path, envelope


def _extract_claim_uid_map_from_phase4_envelope(
    phase4_envelope: dict[str, Any],
) -> dict[str, str]:
    uid_map: dict[str, str] = {}
    for doc in phase4_envelope.get("payload", {}).get("documents", []):
        for claim in doc.get("claims", []):
            cid = claim.get("claim_id")
            cuid = claim.get("claim_uid")
            if isinstance(cid, str) and isinstance(cuid, str):
                uid_map[cid] = cuid
    return uid_map


def save_phase5_paper_verification(
    paper_verification: PaperVerificationReport | dict[str, Any],
    *,
    upstream_phase4_path: Path | str | None = None,
    upstream_phase4_envelope: dict[str, Any] | None = None,
    output_path: Path | str | None = None,
    project_root: Path | None = None,
    verification_config: VerificationConfig | dict[str, Any] | None = None,
    verifier_backend: str = "deterministic_v1",
    _fault_injector: Callable[[Path], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Validates and atomically writes a deterministic Phase 5 verification artifact."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    raw_dict = (
        paper_verification.to_dict()
        if hasattr(paper_verification, "to_dict")
        and callable(paper_verification.to_dict)
        else dict(paper_verification)
    )

    upstream_record: dict[str, Any] | None = None
    upstream_uid_map: dict[str, str] | None = None
    upstream_inputs: list[dict[str, Any]] | None = None

    if upstream_phase4_path is not None and upstream_phase4_envelope is None:
        upstream_phase4_envelope = load_artifact(
            upstream_phase4_path,
            expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
            project_root=root,
        )

    if upstream_phase4_envelope is not None:
        if (
            upstream_phase4_envelope.get("artifact_type")
            != ARTIFACT_TYPE_PHASE4_CLAIMS
        ):
            raise ArtifactValidationError(
                "Phase 5 upstream artifact must have artifact_type='phase4_paper_claims'."
            )
        if upstream_phase4_envelope.get("paper_id") != raw_dict.get("paper_id"):
            raise ArtifactValidationError(
                f"Upstream Phase 4 paper_id ({upstream_phase4_envelope.get('paper_id')!r}) "
                f"!= Phase 5 paper_id ({raw_dict.get('paper_id')!r})."
            )
        rel_up_path = (
            _to_posix_relpath(Path(upstream_phase4_path), root)
            if upstream_phase4_path is not None
            else _to_posix_relpath(
                default_phase4_artifact_path(
                    str(raw_dict["paper_id"]), project_root=root
                ),
                root,
            )
        )
        upstream_record = {
            "artifact_path": rel_up_path,
            "artifact_type": ARTIFACT_TYPE_PHASE4_CLAIMS,
            "content_hash": upstream_phase4_envelope["content_hash"],
            "paper_id": upstream_phase4_envelope["paper_id"],
            "schema_version": upstream_phase4_envelope["schema_version"],
        }
        upstream_uid_map = _extract_claim_uid_map_from_phase4_envelope(
            upstream_phase4_envelope
        )
        upstream_inputs = upstream_phase4_envelope.get("inputs")

    payload = _enrich_and_validate_phase5_payload(
        raw_dict,
        upstream_claim_uids=upstream_uid_map,
    )
    paper_id = _validate_paper_id_slug(payload["paper_id"])

    target = (
        Path(output_path)
        if output_path is not None
        else default_phase5_artifact_path(paper_id, project_root=root)
    )

    active_v_cfg = (
        verification_config
        if isinstance(verification_config, VerificationConfig)
        else VerificationConfig()
    )
    profiles_path: Path | None = None
    enable_profiles = (
        verification_config.get("enable_dataset_profiles", True)
        if isinstance(verification_config, dict)
        else active_v_cfg.enable_dataset_profiles
    )
    if enable_profiles:
        profiles_path = active_v_cfg.profiles_json_path or (
            DEFAULT_PROJECT_ROOT / DEFAULT_PROFILES_REL_PATH
        )

    inputs = _collect_phase5_inputs(
        payload,
        root,
        upstream_inputs=upstream_inputs,
        manifest_csv_path=active_v_cfg.manifest_csv_path,
    )
    generator = _build_generator_record(
        module_name="src.evidence_verifier",
        module_rel_path="src/evidence_verifier.py",
        backend_name=verifier_backend,
        project_root=root,
        profiles_path=profiles_path,
    )

    envelope: dict[str, Any] = {
        "artifact_type": ARTIFACT_TYPE_PHASE5_VERIFICATION,
        "schema_version": PHASE5_ARTIFACT_SCHEMA_VERSION,
        "paper_id": paper_id,
        "generator": generator,
        "config": _serialize_verification_config(verification_config),
        "inputs": inputs,
        "upstream": upstream_record,
        "payload": payload,
    }
    _assert_no_forbidden_keys(envelope, {"generated_at"})
    envelope["content_hash"] = compute_envelope_content_hash(envelope)

    written_path = atomic_write_json(
        target,
        envelope,
        project_root=root,
        _fault_injector=_fault_injector,
    )
    return written_path, envelope


def _collect_environment_metadata() -> dict[str, Any]:
    pkg_versions: dict[str, str | None] = {}
    for pkg in _TRACKED_PACKAGES:
        try:
            pkg_versions[pkg] = importlib_metadata.version(pkg)
        except importlib_metadata.PackageNotFoundError:
            pkg_versions[pkg] = None
    return {
        "packages": pkg_versions,
        "python_version": sys.version.split()[0],
    }


def save_run_manifest(
    *,
    phase4_artifacts: dict[str, tuple[Path, dict[str, Any]]],
    phase5_artifacts: dict[str, tuple[Path, dict[str, Any]]],
    output_path: Path | str | None = None,
    project_root: Path | None = None,
    generated_at: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Writes ``outputs/run_manifest.json`` (the ONLY file containing ``generated_at``)."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    target = (
        Path(output_path)
        if output_path is not None
        else default_run_manifest_path(project_root=root)
    )

    p4_index = []
    for paper_id in sorted(phase4_artifacts):
        p_path, env = phase4_artifacts[paper_id]
        p4_index.append(
            {
                "artifact_path": _to_posix_relpath(p_path, root),
                "artifact_type": env["artifact_type"],
                "claim_count": env["payload"]["summary"]["claim_count"],
                "content_hash": env["content_hash"],
                "dataset_reference_count": env["payload"]["summary"][
                    "dataset_reference_count"
                ],
                "paper_id": paper_id,
                "schema_version": env["schema_version"],
            }
        )

    p5_index = []
    for paper_id in sorted(phase5_artifacts):
        p_path, env = phase5_artifacts[paper_id]
        p5_index.append(
            {
                "artifact_path": _to_posix_relpath(p_path, root),
                "artifact_type": env["artifact_type"],
                "by_verdict": env["payload"]["summary"]["by_verdict"],
                "content_hash": env["content_hash"],
                "independently_verified_atomic_units": env["payload"]["summary"][
                    "independently_verified_atomic_units"
                ],
                "internal_consistency_atomic_units": env["payload"]["summary"][
                    "internal_consistency_atomic_units"
                ],
                "paper_id": paper_id,
                "schema_version": env["schema_version"],
                "total_claims": env["payload"]["summary"]["total_claims"],
                "upstream_content_hash": (
                    env["upstream"]["content_hash"] if env.get("upstream") else None
                ),
            }
        )

    manifest_envelope: dict[str, Any] = {
        "artifact_type": ARTIFACT_TYPE_RUN_MANIFEST,
        "schema_version": RUN_MANIFEST_SCHEMA_VERSION,
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "environment": _collect_environment_metadata(),
        "artifacts": {
            "phase4_claims": p4_index,
            "phase5_verification": p5_index,
        },
    }
    manifest_envelope["content_hash"] = compute_envelope_content_hash(
        manifest_envelope
    )

    written_path = atomic_write_json(target, manifest_envelope, project_root=root)
    return written_path, manifest_envelope


def persist_collection_artifacts(
    claims_report: CollectionClaimsReport,
    verification_report: CollectionVerificationReport,
    *,
    project_root: Path | None = None,
    claim_config: ClaimExtractionConfig | None = None,
    verification_config: VerificationConfig | None = None,
    generated_at: str | None = None,
) -> PersistedCollectionSummary:
    """Persists all Phase 4 & Phase 5 paper artifacts plus ``outputs/run_manifest.json``."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()

    p4_written: dict[str, tuple[Path, dict[str, Any]]] = {}
    for paper_claims in claims_report.papers:
        p_path, env = save_phase4_paper_claims(
            paper_claims,
            project_root=root,
            claim_config=claim_config,
            extractor_backend=claims_report.extractor_backend,
        )
        p4_written[paper_claims.paper_id] = (p_path, env)

    p5_written: dict[str, tuple[Path, dict[str, Any]]] = {}
    for paper_ver in verification_report.papers:
        up_pair = p4_written.get(paper_ver.paper_id)
        up_path = up_pair[0] if up_pair is not None else None
        up_env = up_pair[1] if up_pair is not None else None
        v_path, v_env = save_phase5_paper_verification(
            paper_ver,
            upstream_phase4_path=up_path,
            upstream_phase4_envelope=up_env,
            project_root=root,
            verification_config=verification_config,
            verifier_backend=verification_report.verifier_backend,
        )
        p5_written[paper_ver.paper_id] = (v_path, v_env)

    manifest_path, manifest_env = save_run_manifest(
        phase4_artifacts=p4_written,
        phase5_artifacts=p5_written,
        project_root=root,
        generated_at=generated_at,
    )

    return PersistedCollectionSummary(
        phase4_paths={pid: pair[0] for pid, pair in p4_written.items()},
        phase5_paths={pid: pair[0] for pid, pair in p5_written.items()},
        manifest_path=manifest_path,
        manifest=manifest_env,
    )


def load_artifact(
    artifact_path: Path | str,
    *,
    expected_artifact_type: str | None = None,
    project_root: Path | None = None,
    verify_upstream: bool = False,
) -> dict[str, Any]:
    """Loads, hash-verifies, and domain-validates a persisted JSON artifact dictionary."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    raw_path = Path(artifact_path)
    resolved = raw_path if raw_path.is_absolute() else (root / raw_path)

    if not resolved.is_file():
        raise FileNotFoundError(f"Artifact file not found: '{resolved}'")

    raw_text = resolved.read_text(encoding="utf-8")
    envelope = parse_strict_json(raw_text)

    art_type = envelope.get("artifact_type")
    if not isinstance(art_type, str) or art_type not in SUPPORTED_SCHEMA_VERSIONS:
        raise ArtifactSchemaVersionError(
            f"Unsupported or missing artifact_type: {art_type!r}"
        )
    if expected_artifact_type is not None and art_type != expected_artifact_type:
        raise ArtifactValidationError(
            f"Expected artifact_type={expected_artifact_type!r}, got {art_type!r}."
        )

    schema_ver = envelope.get("schema_version")
    expected_ver = SUPPORTED_SCHEMA_VERSIONS[art_type]
    if schema_ver != expected_ver:
        raise ArtifactSchemaVersionError(
            f"Incompatible schema_version {schema_ver!r} for {art_type!r}; "
            f"expected {expected_ver!r}."
        )

    if art_type in DETERMINISTIC_ARTIFACT_TYPES:
        _assert_no_forbidden_keys(envelope, {"generated_at"})
        required_keys = {
            "artifact_type",
            "schema_version",
            "paper_id",
            "generator",
            "config",
            "inputs",
            "upstream",
            "content_hash",
            "payload",
        }
        missing = required_keys - set(envelope.keys())
        if missing:
            raise ArtifactValidationError(
                f"Artifact envelope missing required keys: {sorted(missing)}"
            )

    stored_hash = envelope.get("content_hash")
    if not isinstance(stored_hash, str) or len(stored_hash) != 64:
        raise ArtifactTamperError("Artifact missing valid 64-hex content_hash.")

    recomputed_hash = compute_envelope_content_hash(envelope)
    if not hmac.compare_digest(stored_hash, recomputed_hash):
        raise ArtifactTamperError(
            f"Artifact content_hash mismatch in '{resolved.name}': "
            f"stored={stored_hash}, recomputed={recomputed_hash}."
        )

    if art_type == ARTIFACT_TYPE_PHASE4_CLAIMS:
        _enrich_and_validate_phase4_payload(envelope["payload"])
    elif art_type == ARTIFACT_TYPE_PHASE5_VERIFICATION:
        upstream_uids: dict[str, str] | None = None
        if verify_upstream and isinstance(envelope.get("upstream"), dict):
            up_rel = envelope["upstream"].get("artifact_path")
            if isinstance(up_rel, str):
                up_env = load_artifact(
                    root / up_rel,
                    expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
                    project_root=root,
                )
                if up_env["content_hash"] != envelope["upstream"].get("content_hash"):
                    raise ArtifactValidationError(
                        "Phase 5 upstream content_hash does not match loaded Phase 4 artifact."
                    )
                upstream_uids = _extract_claim_uid_map_from_phase4_envelope(up_env)
        _enrich_and_validate_phase5_payload(
            envelope["payload"],
            upstream_claim_uids=upstream_uids,
        )
    elif art_type == ARTIFACT_TYPE_RUN_MANIFEST:
        if not isinstance(envelope.get("generated_at"), str) or not envelope["generated_at"]:
            raise ArtifactValidationError(
                "run_manifest.json must include a non-empty 'generated_at' timestamp."
            )
        if not isinstance(envelope.get("artifacts"), dict):
            raise ArtifactValidationError(
                "run_manifest.json missing 'artifacts' index dictionary."
            )

    return envelope


# ---------------------------------------------------------------------------
# Staleness Detection
# ---------------------------------------------------------------------------


def check_artifact_staleness(
    artifact_or_path: Path | str | dict[str, Any],
    *,
    project_root: Path | None = None,
) -> StalenessReport:
    """Checks whether an artifact's source files, generator modules, profiles,
    or upstream dependencies have changed on disk since generation.
    """
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    code_root = DEFAULT_PROJECT_ROOT.resolve()

    if isinstance(artifact_or_path, dict):
        envelope = artifact_or_path
        art_path_str = str(envelope.get("paper_id") or "<in_memory>")
    else:
        raw_p = Path(artifact_or_path)
        resolved_p = raw_p if raw_p.is_absolute() else (root / raw_p)
        art_path_str = _to_posix_relpath(resolved_p, root)
        envelope = load_artifact(resolved_p, project_root=root)

    art_type = str(envelope.get("artifact_type") or "")
    paper_id = envelope.get("paper_id")
    reasons: list[str] = []

    # 1. Source file inputs
    for inp in envelope.get("inputs", []):
        rel_p = inp.get("relative_path")
        expected_sha = inp.get("sha256")
        if not isinstance(rel_p, str) or not rel_p:
            continue
        disk_path = (root / rel_p).resolve()
        if not disk_path.is_file():
            reasons.append(f"missing_input:{rel_p}")
            continue
        if expected_sha is not None:
            current_sha = _sha256_file(disk_path)
            if current_sha != expected_sha:
                reasons.append(f"modified_input:{rel_p}")

    # 2. Generator module, store module, and profile JSON hashes
    gen = envelope.get("generator") or {}
    for path_key, sha_key, label in (
        ("module_path", "module_sha256", "generator"),
        ("store_module_path", "store_module_sha256", "store"),
        ("profiles_path", "profiles_sha256", "profile"),
    ):
        rel_mod = gen.get(path_key)
        expected_mod_sha = gen.get(sha_key)
        if not isinstance(rel_mod, str) or expected_mod_sha is None:
            continue
        candidate = (root / rel_mod).resolve()
        if not candidate.is_file():
            candidate = (code_root / rel_mod).resolve()
        if not candidate.is_file():
            reasons.append(f"missing_{label}:{rel_mod}")
        elif _sha256_file(candidate) != expected_mod_sha:
            reasons.append(f"modified_{label}:{rel_mod}")

    # 3. Upstream artifact dependency (Phase 5 -> Phase 4)
    upstream = envelope.get("upstream")
    if isinstance(upstream, dict):
        up_rel = upstream.get("artifact_path")
        expected_up_hash = upstream.get("content_hash")
        if isinstance(up_rel, str) and up_rel:
            up_disk = (root / up_rel).resolve()
            if not up_disk.is_file():
                reasons.append(f"missing_upstream:{up_rel}")
            else:
                try:
                    up_env = load_artifact(
                        up_disk,
                        expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
                        project_root=root,
                    )
                    if up_env["content_hash"] != expected_up_hash:
                        reasons.append(f"modified_upstream:{up_rel}")
                    else:
                        up_staleness = check_artifact_staleness(
                            up_disk, project_root=root
                        )
                        if up_staleness.is_stale:
                            reasons.append(f"upstream_stale:{up_rel}")
                except ArtifactStoreError as exc:
                    reasons.append(f"invalid_upstream:{up_rel}:{type(exc).__name__}")

    return StalenessReport(
        artifact_path=art_path_str,
        artifact_type=art_type,
        paper_id=paper_id if isinstance(paper_id, str) else None,
        is_stale=bool(reasons),
        reasons=reasons,
    )
