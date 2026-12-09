"""Phase 6 classification of atomic checks into per-dimension and per-claim statuses.

Rules (conservative by construction):
- A dimension with any INVALID_INPUT / STALE_INPUT check takes that status.
- A dimension with any executed check outside tolerance is NOT_REPRODUCED.
- A dimension is REPRODUCED only if it has executed checks, all within tolerance,
  and no aspect of it was left NOT_ASSESSABLE; otherwise PARTIALLY_REPRODUCED.
- A dimension without executed checks is NOT_ASSESSABLE (never NOT_REPRODUCED).
- A claim is REPRODUCED only if all four dimensions are REPRODUCED. Passing a
  subset of checks never implies global scientific reproducibility.
- Provenance checks (source hashes) that pass verify where the data came from, not
  scientific reproducibility, so they never raise a dimension's status. Provenance
  failures (mismatch, stale, invalid) still block.
- A claim whose only executed scientific checks are transcription checks (table
  extract vs article text) is NOT_ASSESSABLE: transcription fidelity says nothing
  about whether the scientific claim reproduces.
"""

from __future__ import annotations

from typing import Iterable, Sequence

from src.reproduction_kernels import (
    CATEGORY_ORIGINAL_ANALYSIS,
    CATEGORY_PROVENANCE,
    CATEGORY_TRANSCRIPTION,
    SCIENTIFIC_SCOPE_RANK,
    KernelCheck,
)
from src.reproducibility_types import (
    DimensionResult,
    ReproducibilityDimension,
    ReproducibilityStatus,
)

Status = ReproducibilityStatus
ALL_DIMENSIONS: tuple[ReproducibilityDimension, ...] = tuple(ReproducibilityDimension)


def classify_dimension(
    dimension: ReproducibilityDimension,
    checks: Iterable[KernelCheck],
    *,
    unassessed_explanation: str,
) -> DimensionResult:
    relevant = sorted(
        (
            c for c in checks
            if c.dimension is dimension
            and not (c.category == CATEGORY_PROVENANCE and c.status is Status.REPRODUCED)
        ),
        key=lambda c: c.check_id,
    )
    for blocking in (Status.INVALID_INPUT, Status.STALE_INPUT):
        blocked = [c for c in relevant if c.status is blocking]
        if blocked:
            return DimensionResult(
                dimension=dimension,
                status=blocking,
                explanation=" ".join(c.explanation for c in blocked),
            )

    executed = [c for c in relevant if c.status in (Status.REPRODUCED, Status.NOT_REPRODUCED)]
    unassessed = [c for c in relevant if c.status is Status.NOT_ASSESSABLE]
    failed = [c for c in executed if c.status is Status.NOT_REPRODUCED]
    passed = len(executed) - len(failed)

    if not executed:
        explanation = " ".join(dict.fromkeys(c.explanation for c in unassessed)) or unassessed_explanation
        return DimensionResult(dimension=dimension, status=Status.NOT_ASSESSABLE, explanation=explanation)

    parts = [f"{passed}/{len(executed)} executed check(s) within tolerance."]
    if failed:
        status = Status.NOT_REPRODUCED
        parts.append("Outside tolerance: " + ", ".join(c.check_id for c in failed) + ".")
    elif unassessed:
        status = Status.PARTIALLY_REPRODUCED
    else:
        status = Status.REPRODUCED
    if unassessed:
        parts.append(
            f"{len(unassessed)} aspect(s) not assessable: " + ", ".join(c.check_id for c in unassessed) + "."
        )
    return DimensionResult(
        dimension=dimension,
        status=status,
        explanation=" ".join(parts),
        checks_performed=len(executed),
        checks_passed=passed,
    )


def classify_overall(dimensions: Sequence[DimensionResult]) -> Status:
    present = [d.dimension for d in dimensions]
    if sorted(present, key=lambda d: d.value) != sorted(ALL_DIMENSIONS, key=lambda d: d.value):
        raise ValueError("Overall classification requires exactly one result per dimension.")
    statuses = {d.status for d in dimensions}
    for blocking in (Status.INVALID_INPUT, Status.STALE_INPUT, Status.NOT_REPRODUCED):
        if blocking in statuses:
            return blocking
    if statuses == {Status.NOT_ASSESSABLE}:
        return Status.NOT_ASSESSABLE
    if statuses == {Status.REPRODUCED}:
        return Status.REPRODUCED
    return Status.PARTIALLY_REPRODUCED


_EXECUTED = (Status.REPRODUCED, Status.NOT_REPRODUCED)


def assessment_scope(checks: Sequence[KernelCheck]) -> dict:
    """Describes what was actually checked for a claim, separating provenance from science."""
    scientific = [c for c in checks if c.category != CATEGORY_PROVENANCE]
    executed = sorted(
        {c.category for c in scientific if c.status in _EXECUTED}, key=SCIENTIFIC_SCOPE_RANK.__getitem__
    )
    unassessed = sorted(
        {c.category for c in scientific if c.status is Status.NOT_ASSESSABLE} - set(executed),
        key=SCIENTIFIC_SCOPE_RANK.__getitem__,
    )
    provenance = [c for c in checks if c.category == CATEGORY_PROVENANCE]
    return {
        "executed_scopes": executed,
        "highest_executed_scope": executed[-1] if executed else None,
        "not_assessable_scopes": unassessed,
        "original_analysis_reproduced": any(
            c.category == CATEGORY_ORIGINAL_ANALYSIS and c.status is Status.REPRODUCED for c in scientific
        ),
        "provenance_checks": {
            "verified": sum(c.status is Status.REPRODUCED for c in provenance),
            "failed": sum(c.status is Status.NOT_REPRODUCED for c in provenance),
            "not_assessable": sum(c.status is Status.NOT_ASSESSABLE for c in provenance),
            "blocked": sum(c.status in (Status.STALE_INPUT, Status.INVALID_INPUT) for c in provenance),
            "note": "Hash checks verify data provenance, not scientific reproducibility.",
        },
    }


def is_transcription_only(scope: dict) -> bool:
    return scope["executed_scopes"] == [CATEGORY_TRANSCRIPTION]


def scope_notice(status: Status, scope: dict) -> str:
    original = (
        "" if scope["original_analysis_reproduced"]
        else " The original analysis was not re-executed."
    )
    executed = ", ".join(scope["executed_scopes"]) or "none"
    if status is Status.REPRODUCED:
        return "All four dimensions were reproduced within tolerance." + original
    if status is Status.PARTIALLY_REPRODUCED:
        return (
            f"PARTIALLY_REPRODUCED does NOT mean the scientific claim was reproduced. Only these scopes "
            f"were checked: {executed}." + original
        )
    if status is Status.NOT_REPRODUCED:
        return (
            f"At least one executed check ({executed}) fell outside tolerance. This alone does not "
            "establish that the scientific claim is false." + original
        )
    if status is Status.NOT_ASSESSABLE and is_transcription_only(scope):
        return (
            "Only transcription fidelity (table extract vs article text) was verified. This says nothing "
            "about whether the scientific claim reproduces." + original
        )
    if status is Status.NOT_ASSESSABLE:
        return "No independent scientific check could be executed for this claim." + original
    return "Inputs are invalid or stale; the claim was not assessed."


def classify_claim(
    checks: Sequence[KernelCheck], *, unassessed_explanation: str
) -> tuple[Status, tuple[DimensionResult, ...]]:
    dims = tuple(
        classify_dimension(d, checks, unassessed_explanation=unassessed_explanation) for d in ALL_DIMENSIONS
    )
    overall = classify_overall(dims)
    if overall in (Status.PARTIALLY_REPRODUCED, Status.REPRODUCED) and is_transcription_only(
        assessment_scope(checks)
    ):
        overall = Status.NOT_ASSESSABLE
    return overall, dims
