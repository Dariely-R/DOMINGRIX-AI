"""Phase 6 persistence: content-addressed, atomic, never-overwriting JSON artifacts.

Reuses the Phase 4/5 primitives of ``artifact_store`` (canonical JSON, envelope
content hash, strict JSON parsing, output-path containment, file hashing,
upstream ``load_artifact`` / ``check_artifact_staleness``) instead of
re-implementing them.

- Artifacts live only in ``outputs/phase6_reproducibility/``.
- File names embed the envelope's content hash, so a different result always gets
  a new file; previous results are never overwritten.
- Writes go to a same-directory temporary file (flushed + fsynced) and are
  published with ``os.link``, which fails atomically if the target already exists.
- Re-saving byte-identical content is an idempotent no-op.
"""

from __future__ import annotations

import copy
import hmac
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Mapping

from src.artifact_store import (
    ArtifactStoreError,
    StalenessReport,
    _assert_safe_output_path,
    _sha256_file,
    check_artifact_staleness,
    compute_envelope_content_hash,
    load_artifact,
    parse_strict_json,
    serialize_canonical_json,
)
from src.document_inventory import DEFAULT_PROJECT_ROOT

PHASE6_SCHEMA_VERSION = "1.1.0"
# 1.0.0: initial artifacts. 1.1.0: check categories, per-claim assessment_scope,
# provenance separated from scientific checks. Older versions stay loadable.
SUPPORTED_PHASE6_SCHEMA_VERSIONS = frozenset({"1.0.0", PHASE6_SCHEMA_VERSION})
PHASE6_OUTPUT_SUBDIR = "phase6_reproducibility"
ARTIFACT_TYPE_PHASE6_PAPER = "phase6_paper_reproducibility"
ARTIFACT_TYPE_PHASE6_RUN_INDEX = "phase6_run_index"
PHASE6_ARTIFACT_TYPES = frozenset({ARTIFACT_TYPE_PHASE6_PAPER, ARTIFACT_TYPE_PHASE6_RUN_INDEX})

_STEM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_FILENAME_HASH_CHARS = 16


class ReproducibilityStoreError(Exception):
    pass


class OverwriteRefusedError(ReproducibilityStoreError):
    """A different artifact already occupies the target path."""


class Phase6TamperError(ReproducibilityStoreError):
    pass


def phase6_output_dir(project_root: Path | None = None) -> Path:
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    return root / "outputs" / PHASE6_OUTPUT_SUBDIR


def seal_envelope(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """Returns a copy with a fresh ``content_hash``. Timestamps are forbidden."""
    sealed = copy.deepcopy(dict(envelope))
    sealed.pop("content_hash", None)
    if "generated_at" in sealed:
        raise ReproducibilityStoreError("Deterministic Phase 6 artifacts must not contain 'generated_at'.")
    if sealed.get("artifact_type") not in PHASE6_ARTIFACT_TYPES:
        raise ReproducibilityStoreError(f"Unsupported Phase 6 artifact_type {sealed.get('artifact_type')!r}.")
    sealed["content_hash"] = compute_envelope_content_hash(sealed)
    return sealed


def artifact_filename(stem: str, content_hash: str) -> str:
    if not _STEM_RE.match(stem or ""):
        raise ReproducibilityStoreError(f"Unsafe artifact stem {stem!r}.")
    if not _HASH_RE.match(content_hash or ""):
        raise ReproducibilityStoreError("content_hash must be a 64-character lowercase hex digest.")
    return f"{stem}.{content_hash[:_FILENAME_HASH_CHARS]}.json"


def save_phase6_artifact(
    envelope: Mapping[str, Any], *, stem: str, project_root: Path | None = None
) -> tuple[Path, bool]:
    """Persists a sealed envelope. Returns ``(path, newly_written)``."""
    content_hash = envelope.get("content_hash")
    if not isinstance(content_hash, str) or content_hash != compute_envelope_content_hash(dict(envelope)):
        raise Phase6TamperError("Envelope content_hash is missing or does not match its content; seal it first.")
    if envelope.get("artifact_type") not in PHASE6_ARTIFACT_TYPES:
        raise ReproducibilityStoreError(f"Unsupported Phase 6 artifact_type {envelope.get('artifact_type')!r}.")

    out_dir = phase6_output_dir(project_root)
    target = _assert_safe_output_path(out_dir / artifact_filename(stem, content_hash), project_root=project_root)
    if target.parent != out_dir.resolve():
        raise ReproducibilityStoreError(f"Refusing to write outside {out_dir}: {target}.")
    data = serialize_canonical_json(dict(envelope)).encode("utf-8")

    def existing_matches() -> bool:
        if target.read_bytes() == data:
            return True
        raise OverwriteRefusedError(f"Refusing to overwrite different existing artifact: {target}.")

    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        existing_matches()
        return target, False

    fd, tmp_name = tempfile.mkstemp(prefix=f".{stem}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp_path, target)
        except FileExistsError:
            existing_matches()
            return target, False
    finally:
        tmp_path.unlink(missing_ok=True)
    return target, True


def load_phase6_artifact(
    path: Path | str, *, expected_artifact_type: str | None = None
) -> dict[str, Any]:
    """Loads a Phase 6 artifact and verifies type, schema, content hash and file name."""
    p = Path(path)
    try:
        envelope = parse_strict_json(p.read_text(encoding="utf-8"))
    except (ArtifactStoreError, OSError, UnicodeDecodeError) as exc:
        raise ReproducibilityStoreError(f"Cannot read Phase 6 artifact {p}: {exc}") from exc
    art_type = envelope.get("artifact_type")
    if art_type not in PHASE6_ARTIFACT_TYPES:
        raise ReproducibilityStoreError(f"Unsupported Phase 6 artifact_type {art_type!r}.")
    if expected_artifact_type is not None and art_type != expected_artifact_type:
        raise ReproducibilityStoreError(f"Expected {expected_artifact_type!r}, got {art_type!r}.")
    if envelope.get("schema_version") not in SUPPORTED_PHASE6_SCHEMA_VERSIONS:
        raise ReproducibilityStoreError(f"Unsupported schema_version {envelope.get('schema_version')!r}.")
    stored = envelope.get("content_hash")
    if not isinstance(stored, str) or not hmac.compare_digest(stored, compute_envelope_content_hash(envelope)):
        raise Phase6TamperError(f"Content hash mismatch: {p}.")
    if not p.name.endswith(f".{stored[:_FILENAME_HASH_CHARS]}.json"):
        raise Phase6TamperError(f"File name does not match content hash: {p.name}.")
    return envelope


def check_phase6_staleness(
    envelope: Mapping[str, Any], *, project_root: Path | None = None
) -> StalenessReport:
    """Detects changes to inputs, Phase 6 code or upstream Phase 4/5 artifacts."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    code_root = DEFAULT_PROJECT_ROOT.resolve()
    reasons: list[str] = []

    for inp in envelope.get("inputs", []):
        rel, expected = inp.get("relative_path"), inp.get("sha256")
        disk = root / str(rel)
        if not disk.is_file():
            reasons.append(f"missing_input:{rel}")
        elif expected is not None and _sha256_file(disk) != expected:
            reasons.append(f"modified_input:{rel}")

    for rel, expected in sorted(((envelope.get("generator") or {}).get("modules") or {}).items()):
        disk = code_root / rel
        if not disk.is_file():
            reasons.append(f"missing_generator:{rel}")
        elif _sha256_file(disk) != expected:
            reasons.append(f"modified_generator:{rel}")

    for label, record in sorted((envelope.get("upstream") or {}).items()):
        rel, expected = record.get("artifact_path"), record.get("content_hash")
        disk = root / str(rel)
        try:
            current = load_artifact(disk, project_root=root)
        except (ArtifactStoreError, FileNotFoundError) as exc:
            reasons.append(f"invalid_upstream:{label}:{type(exc).__name__}")
            continue
        if current.get("content_hash") != expected:
            reasons.append(f"modified_upstream:{label}")
        elif check_artifact_staleness(disk, project_root=root).is_stale:
            reasons.append(f"upstream_stale:{label}")

    return StalenessReport(
        artifact_path=str(envelope.get("paper_id") or envelope.get("artifact_type")),
        artifact_type=str(envelope.get("artifact_type")),
        paper_id=envelope.get("paper_id") if isinstance(envelope.get("paper_id"), str) else None,
        is_stale=bool(reasons),
        reasons=reasons,
    )
