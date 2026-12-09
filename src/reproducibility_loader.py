"""Phase 6 loader: safe, integrity-checked access to Phase 4 and Phase 5 artifacts.

Hash, schema and tamper validation is delegated entirely to
``artifact_store.load_artifact`` and ``artifact_store.check_artifact_staleness``;
this module adds only the Phase 6 requirements on top:
- Phase 5 must point at the exact Phase 4 artifact on disk (upstream content hash);
- Phase 4 claims and Phase 5 results are joined by ``claim_uid``, with duplicate,
  missing, orphaned and mismatched identifiers reported rather than ignored.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from src.artifact_store import (
    ARTIFACT_TYPE_PHASE4_CLAIMS,
    ARTIFACT_TYPE_PHASE5_VERIFICATION,
    ArtifactStoreError,
    check_artifact_staleness,
    default_phase4_artifact_path,
    default_phase5_artifact_path,
    load_artifact,
)
from src.document_inventory import DEFAULT_PROJECT_ROOT


class ReproducibilityInputError(Exception):
    """Base class for inputs Phase 6 refuses to assess."""


class StaleInputError(ReproducibilityInputError):
    """An upstream artifact no longer matches its sources, code or upstream artifact."""


class InvalidInputError(ReproducibilityInputError):
    """An upstream artifact is missing, malformed, tampered or inconsistent."""


@dataclass(frozen=True, slots=True)
class JoinedClaim:
    claim_uid: str
    claim_id: str
    phase4_claim: Mapping[str, Any]
    phase5_result: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class JoinReport:
    joined: tuple[JoinedClaim, ...]
    duplicate_phase4_uids: tuple[str, ...]
    duplicate_phase5_uids: tuple[str, ...]
    missing_uids: tuple[str, ...]
    missing_in_phase5: tuple[str, ...]
    orphan_in_phase5: tuple[str, ...]
    claim_id_mismatches: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not (
            self.duplicate_phase4_uids
            or self.duplicate_phase5_uids
            or self.missing_uids
            or self.missing_in_phase5
            or self.orphan_in_phase5
            or self.claim_id_mismatches
        )

    def problems(self) -> list[str]:
        out = []
        for label, values in (
            ("duplicate_phase4_claim_uid", self.duplicate_phase4_uids),
            ("duplicate_phase5_claim_uid", self.duplicate_phase5_uids),
            ("missing_claim_uid", self.missing_uids),
            ("missing_in_phase5", self.missing_in_phase5),
            ("orphan_in_phase5", self.orphan_in_phase5),
            ("claim_id_mismatch", self.claim_id_mismatches),
        ):
            out.extend(f"{label}:{v}" for v in values)
        return out


def iter_phase4_claims(phase4_envelope: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    payload = phase4_envelope.get("payload") or {}
    return [c for doc in payload.get("documents", []) for c in doc.get("claims", [])]


def join_claims(
    phase4_claims: Sequence[Mapping[str, Any]],
    phase5_results: Sequence[Mapping[str, Any]],
) -> JoinReport:
    """Joins Phase 4 claims to Phase 5 results on ``claim_uid``."""

    def index(records: Sequence[Mapping[str, Any]], label: str):
        by_uid: dict[str, Mapping[str, Any]] = {}
        dups: set[str] = set()
        missing: list[str] = []
        for pos, rec in enumerate(records):
            uid = rec.get("claim_uid")
            if not isinstance(uid, str) or not uid.strip():
                missing.append(f"{label}[{pos}]:{rec.get('claim_id')}")
                continue
            if uid in by_uid:
                dups.add(uid)
            by_uid[uid] = rec
        return by_uid, dups, missing

    p4, dup4, miss4 = index(phase4_claims, "phase4")
    p5, dup5, miss5 = index(phase5_results, "phase5")
    mismatches = sorted(
        uid for uid in set(p4) & set(p5) if p4[uid].get("claim_id") != p5[uid].get("claim_id")
    )
    joined = tuple(
        JoinedClaim(uid, str(p4[uid].get("claim_id")), p4[uid], p5[uid])
        for uid in sorted(set(p4) & set(p5), key=lambda u: (str(p4[u].get("claim_id")), u))
        if uid not in mismatches
    )
    return JoinReport(
        joined=joined,
        duplicate_phase4_uids=tuple(sorted(dup4)),
        duplicate_phase5_uids=tuple(sorted(dup5)),
        missing_uids=tuple(miss4 + miss5),
        missing_in_phase5=tuple(sorted(set(p4) - set(p5))),
        orphan_in_phase5=tuple(sorted(set(p5) - set(p4))),
        claim_id_mismatches=tuple(mismatches),
    )


@dataclass(frozen=True, slots=True)
class LoadedPaper:
    paper_id: str
    phase4_path: str
    phase5_path: str
    phase4_content_hash: str
    phase5_content_hash: str
    claims: tuple[JoinedClaim, ...]


def _rel(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


def load_paper(paper_id: str, *, project_root: Path | None = None) -> LoadedPaper:
    """Loads and cross-validates the Phase 4 / Phase 5 artifacts of one paper.

    Raises ``StaleInputError`` or ``InvalidInputError``; never returns partial data.
    """
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    try:
        p4_path = default_phase4_artifact_path(paper_id, project_root=root)
        p5_path = default_phase5_artifact_path(paper_id, project_root=root)
        env4 = load_artifact(p4_path, expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS, project_root=root)
        env5 = load_artifact(p5_path, expected_artifact_type=ARTIFACT_TYPE_PHASE5_VERIFICATION, project_root=root)
    except (ArtifactStoreError, FileNotFoundError, ValueError) as exc:
        raise InvalidInputError(f"{paper_id}: cannot load upstream artifacts: {type(exc).__name__}: {exc}") from exc

    stale_reasons: list[str] = []
    for path in (p4_path, p5_path):
        report = check_artifact_staleness(path, project_root=root)
        if report.is_stale:
            stale_reasons.extend(f"{report.artifact_path}:{r}" for r in report.reasons)
    if stale_reasons:
        raise StaleInputError(f"{paper_id}: stale upstream artifacts: " + "; ".join(sorted(stale_reasons)))

    upstream = env5.get("upstream") or {}
    if upstream.get("content_hash") != env4.get("content_hash"):
        raise InvalidInputError(
            f"{paper_id}: Phase 5 upstream content_hash does not match the Phase 4 artifact on disk."
        )
    if env4.get("paper_id") != paper_id or env5.get("paper_id") != paper_id:
        raise InvalidInputError(f"{paper_id}: artifact paper_id mismatch.")

    report = join_claims(iter_phase4_claims(env4), (env5.get("payload") or {}).get("results", []))
    if not report.ok:
        raise InvalidInputError(f"{paper_id}: claim join failed: " + "; ".join(report.problems()))

    return LoadedPaper(
        paper_id=paper_id,
        phase4_path=_rel(p4_path, root),
        phase5_path=_rel(p5_path, root),
        phase4_content_hash=env4["content_hash"],
        phase5_content_hash=env5["content_hash"],
        claims=report.joined,
    )


def discover_paper_ids(*, project_root: Path | None = None) -> tuple[str, ...]:
    """Paper ids with a persisted Phase 4 artifact, sorted."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    folder = default_phase4_artifact_path("x", project_root=root).parent
    suffix = ".claims.json"
    if not folder.is_dir():
        return ()
    return tuple(sorted(p.name[: -len(suffix)] for p in folder.glob(f"*{suffix}") if p.is_file()))
