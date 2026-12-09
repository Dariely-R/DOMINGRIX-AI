"""Phase 6 reproduction kernels for DOMINGRIX AI.

Pure, deterministic recomputations over published summary tables and over
numbers quoted verbatim in Phase 4 claim text.

Guarantees:
- Kernels never read files, never call external services and never execute
  paper-supplied code. They receive already-loaded rows and return checks.
- Every check states the reproducibility dimension it informs, the tolerance it
  used (via ``tolerance_policy.compare_numeric``) and the assumptions it relied on.
- Checking the internal consistency of published values is NOT the same as
  re-fitting the original statistical models. Kernels make that explicit with
  ``NOT_ASSESSABLE`` checks instead of silently implying a full reproduction.
- Quantities whose meaning is undocumented (e.g. a bare "plus/minus" value) are
  validated only as reported magnitudes; no statistical interpretation is assumed.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import pairwise
import math
import re
from typing import Any, Callable, Mapping, Sequence

from src.reproducibility_types import ReproducibilityDimension, ReproducibilityStatus
from src.tolerance_policy import ToleranceMode, TolerancePolicy, compare_numeric

Dim = ReproducibilityDimension
Status = ReproducibilityStatus

FLOAT_GUARD = 1e-12
"""Absolute guard added to rounding tolerances so that binary floating-point
representation error (~1e-16 relative) can never flip a boundary decision. It is
many orders of magnitude below any published precision handled here."""

Row = tuple[int, Mapping[str, Any]]
"""A table row as ``(1-based source row number, {column: raw cell value})``."""

KIND_REPORTED_CELL = "reported_cell"
KIND_COUNT = "count"
KIND_COMPUTED = "computed"
VALID_DERIVED_KINDS = (KIND_REPORTED_CELL, KIND_COUNT, KIND_COMPUTED)

# Assessment scope of a check, ordered from weakest to strongest scientific reach.
CATEGORY_PROVENANCE = "provenance"  # hash / availability of sources: NOT scientific reproduction
CATEGORY_TRANSCRIPTION = "transcription"  # table extract vs article text
CATEGORY_INTERNAL_CONSISTENCY = "internal_consistency"  # published values agree with each other
CATEGORY_RECOMPUTATION_FROM_COUNTS = "recomputation_from_counts"  # quantities rebuilt from counts
CATEGORY_ORIGINAL_ANALYSIS = "original_analysis_reproduction"  # re-running the original analysis
SCIENTIFIC_SCOPE_RANK: dict[str, int] = {
    CATEGORY_TRANSCRIPTION: 1,
    CATEGORY_INTERNAL_CONSISTENCY: 2,
    CATEGORY_RECOMPUTATION_FROM_COUNTS: 3,
    CATEGORY_ORIGINAL_ANALYSIS: 4,
}
VALID_CATEGORIES = frozenset({CATEGORY_PROVENANCE, *SCIENTIFIC_SCOPE_RANK})

ATOMIC_CHECK_STATUSES = frozenset(
    {
        Status.REPRODUCED,
        Status.NOT_REPRODUCED,
        Status.NOT_ASSESSABLE,
        Status.INVALID_INPUT,
        Status.STALE_INPUT,
    }
)


class MalformedInputError(ValueError):
    """A table cell, kernel parameter or text literal cannot be parsed as required."""


# ---------------------------------------------------------------------------
# Reported numbers & tolerances
# ---------------------------------------------------------------------------

_DECIMAL_LITERAL_RE = re.compile(r"^([+-]?)(\d*)(?:\.(\d+))?$")


@dataclass(frozen=True, slots=True)
class ReportedNumber:
    """A published numeric literal together with its displayed precision."""

    literal: str
    value: float
    decimals: int

    @property
    def half_unit(self) -> float:
        """Maximum rounding error implied by the number of displayed decimals."""
        return 0.5 * 10.0 ** (-self.decimals)

    def to_dict(self) -> dict[str, Any]:
        return {"literal": self.literal, "value": self.value, "decimals": self.decimals}


def parse_reported_number(raw: Any, *, context: str) -> ReportedNumber:
    """Parses a plain decimal literal (``"0.50"``, ``".534"``, ``"2434"``).

    Booleans, floats (which have lost their displayed precision), blanks,
    thousands separators, units and scientific notation are rejected.
    """
    if raw is None or isinstance(raw, bool):
        raise MalformedInputError(f"{context}: expected a numeric literal, got {raw!r}.")
    if isinstance(raw, int):
        text = str(raw)
    elif isinstance(raw, str):
        text = raw.strip().replace("−", "-")
    else:
        raise MalformedInputError(
            f"{context}: expected a numeric literal string, got {type(raw).__name__}."
        )
    match = _DECIMAL_LITERAL_RE.match(text)
    if not text or match is None or not (match.group(2) or match.group(3)):
        raise MalformedInputError(f"{context}: {raw!r} is not a plain decimal literal.")
    value = float(text)
    if not math.isfinite(value):
        raise MalformedInputError(f"{context}: {raw!r} is not finite.")
    return ReportedNumber(literal=text, value=value, decimals=len(match.group(3) or ""))


def parse_count(raw: Any, *, context: str) -> int:
    """Parses an integer count literal. Sign is preserved so callers can flag negatives."""
    number = parse_reported_number(raw, context=context)
    if number.decimals != 0:
        raise MalformedInputError(f"{context}: count {raw!r} must be an integer literal.")
    return int(number.literal)


def exact_policy(name: str = "exact") -> TolerancePolicy:
    return TolerancePolicy(name=name, mode=ToleranceMode.EXACT)


def rounding_policy(half_units: Sequence[float], *, name: str) -> TolerancePolicy:
    """Worst-case absolute error of a quantity built from rounded published inputs.

    The tolerance is the sum of the half-units of every rounded term involved
    (each displayed value may differ from its unrounded value by at most half a
    unit in its last displayed digit), plus ``FLOAT_GUARD``. It is derived from
    the published precision, never chosen arbitrarily.
    """
    if not half_units or any(h < 0 or not math.isfinite(h) for h in half_units):
        raise ValueError("half_units must be a non-empty sequence of finite non-negative values")
    return TolerancePolicy(
        name=name,
        mode=ToleranceMode.ABSOLUTE_RELATIVE,
        absolute_tolerance=math.fsum(half_units) + FLOAT_GUARD,
        relative_tolerance=0.0,
    )


def _tolerance_record(
    policy: TolerancePolicy, rationale: str, *, absolute_error: float, allowed_error: float
) -> dict[str, Any]:
    return {
        "policy_name": policy.name,
        "mode": policy.mode.value,
        "absolute_tolerance": policy.absolute_tolerance,
        "relative_tolerance": policy.relative_tolerance,
        "rationale": rationale,
        "absolute_error": absolute_error,
        "allowed_error": allowed_error,
    }


# ---------------------------------------------------------------------------
# Check & derived-value records
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KernelCheck:
    """One atomic, explainable reproducibility check."""

    check_id: str
    dimension: Dim
    status: Status
    description: str
    explanation: str
    rows: tuple[int, ...] = ()
    reported: Any = None
    reproduced: Any = None
    tolerance: Mapping[str, Any] | None = None
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    claim_uids: tuple[str, ...] = ()
    category: str = CATEGORY_INTERNAL_CONSISTENCY

    def __post_init__(self) -> None:
        if self.category not in VALID_CATEGORIES:
            raise ValueError(f"Invalid check category: {self.category!r}")
        if not self.check_id.strip():
            raise ValueError("check_id must not be empty")
        if not self.explanation.strip():
            raise ValueError("explanation must not be empty")
        if self.status not in ATOMIC_CHECK_STATUSES:
            raise ValueError(f"Atomic checks cannot carry status {self.status!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "dimension": self.dimension.value,
            "status": self.status.value,
            "description": self.description,
            "explanation": self.explanation,
            "rows": list(self.rows),
            "reported": self.reported,
            "reproduced": self.reproduced,
            "tolerance": dict(self.tolerance) if self.tolerance is not None else None,
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
            "claim_uids": list(self.claim_uids),
            "category": self.category,
        }


@dataclass(frozen=True, slots=True)
class DerivedValue:
    """A value read or recomputed from a source table, addressable by key.

    ``kind``:
    - ``reported_cell``: a published number transcribed in the source table;
    - ``count``: an exact integer recomputed from counts;
    - ``computed``: a real-valued recomputation, with ``uncertainty`` holding the
      worst-case error propagated from rounded published inputs.
    """

    key: str
    value: float
    kind: str
    rows: tuple[int, ...]
    description: str
    uncertainty: float = 0.0

    def __post_init__(self) -> None:
        if self.kind not in VALID_DERIVED_KINDS:
            raise ValueError(f"Invalid derived kind: {self.kind!r}")
        if not math.isfinite(self.value) or self.uncertainty < 0:
            raise ValueError(f"Derived value {self.key!r} must be finite with non-negative uncertainty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "kind": self.kind,
            "rows": list(self.rows),
            "description": self.description,
            "uncertainty": self.uncertainty,
        }


@dataclass(frozen=True, slots=True)
class KernelOutput:
    checks: tuple[KernelCheck, ...]
    derived: Mapping[str, DerivedValue] = field(default_factory=dict)


def _bool_check(
    check_id: str,
    dimension: Dim,
    ok: bool,
    *,
    description: str,
    detail: str,
    rows: Sequence[int],
    reported: Any = None,
    reproduced: Any = None,
    assumptions: Sequence[str] = (),
    limitations: Sequence[str] = (),
) -> KernelCheck:
    verdict = "holds" if ok else "VIOLATED"
    return KernelCheck(
        check_id=check_id,
        dimension=dimension,
        status=Status.REPRODUCED if ok else Status.NOT_REPRODUCED,
        description=description,
        explanation=f"{description}: {verdict}. {detail}",
        rows=tuple(rows),
        reported=reported,
        reproduced=reproduced,
        assumptions=tuple(assumptions),
        limitations=tuple(limitations),
    )


def not_assessable(
    check_id: str,
    dimension: Dim,
    *,
    description: str,
    explanation: str,
    rows: Sequence[int] = (),
    limitations: Sequence[str] = (),
    category: str = CATEGORY_INTERNAL_CONSISTENCY,
) -> KernelCheck:
    return KernelCheck(
        check_id=check_id,
        dimension=dimension,
        status=Status.NOT_ASSESSABLE,
        description=description,
        explanation=explanation,
        rows=tuple(rows),
        limitations=tuple(limitations),
        category=category,
    )


def compare_reported(
    check_id: str,
    dimension: Dim,
    *,
    reported: ReportedNumber,
    reproduced: float,
    policy: TolerancePolicy,
    rationale: str,
    description: str,
    rows: Sequence[int],
    assumptions: Sequence[str] = (),
) -> KernelCheck:
    """Compares a published literal against an independently reproduced value."""
    comparison = compare_numeric(reported.value, reproduced, policy)
    relation = "<=" if comparison.passed else ">"
    return KernelCheck(
        check_id=check_id,
        dimension=dimension,
        status=Status.REPRODUCED if comparison.passed else Status.NOT_REPRODUCED,
        description=description,
        explanation=(
            f"{description}: reported {reported.literal}, reproduced {reproduced:.10g}; "
            f"|error| = {comparison.absolute_error:.3g} {relation} allowed "
            f"{comparison.allowed_error:.3g} ({rationale})."
        ),
        rows=tuple(rows),
        reported=reported.literal,
        reproduced=reproduced,
        tolerance=_tolerance_record(
            policy,
            rationale,
            absolute_error=comparison.absolute_error,
            allowed_error=comparison.allowed_error,
        ),
        assumptions=tuple(assumptions),
    )


# ---------------------------------------------------------------------------
# Row / parameter helpers
# ---------------------------------------------------------------------------


def _param(params: Mapping[str, Any], key: str) -> Any:
    if key not in params:
        raise MalformedInputError(f"Kernel parameter {key!r} is missing.")
    return params[key]


def _require_rows(rows: Sequence[Row]) -> None:
    if not rows:
        raise MalformedInputError("Source table has no data rows.")
    numbers = [r[0] for r in rows]
    if any(not isinstance(n, int) or isinstance(n, bool) or n < 1 for n in numbers):
        raise MalformedInputError("Row numbers must be positive integers.")
    if len(set(numbers)) != len(numbers):
        raise MalformedInputError("Duplicate source row numbers.")


def _cell(row: Row, column: str) -> Any:
    row_number, values = row
    if column not in values:
        raise MalformedInputError(f"Row {row_number}: missing column {column!r}.")
    return values[column]


def _label(row: Row, column: str) -> str:
    raw = _cell(row, column)
    label = str(raw).strip() if raw is not None else ""
    if not label:
        raise MalformedInputError(f"Row {row[0]}: empty label in column {column!r}.")
    return label


def feasible_count_range(frequency: ReportedNumber, denominator: int) -> tuple[int, int] | None:
    """Integer numerators k in [0, N] whose ratio k/N rounds to the reported frequency.

    Returns the inclusive range ``(k_min, k_max)`` or ``None`` when no integer
    numerator is compatible with the reported value at its displayed precision.
    """
    if denominator <= 0:
        return None
    h = frequency.half_unit + FLOAT_GUARD
    lo = max(0, math.ceil((frequency.value - h) * denominator - 1e-9))
    hi = min(denominator, math.floor((frequency.value + h) * denominator + 1e-9))
    lo = next((k for k in range(lo, hi + 1) if abs(k / denominator - frequency.value) <= h), None)
    if lo is None:
        return None
    while abs(hi / denominator - frequency.value) > h:
        hi -= 1
    return lo, hi


# ---------------------------------------------------------------------------
# Kernel: stratified participants-at-risk / incident-event counts
# ---------------------------------------------------------------------------


def kernel_stratum_counts(rows: Sequence[Row], params: Mapping[str, Any]) -> KernelOutput:
    """Validates and recomputes a partition of participants into score strata.

    Params: ``score_min_column``, ``score_max_column``, ``at_risk_column``,
    ``event_column``.
    """
    _require_rows(rows)
    c_min = _param(params, "score_min_column")
    c_max = _param(params, "score_max_column")
    c_n = _param(params, "at_risk_column")
    c_e = _param(params, "event_column")

    parsed: list[tuple[int, int, int, int, int]] = []
    for row in rows:
        rn = row[0]
        parsed.append(
            (
                rn,
                parse_count(_cell(row, c_min), context=f"row {rn} {c_min}"),
                parse_count(_cell(row, c_max), context=f"row {rn} {c_max}"),
                parse_count(_cell(row, c_n), context=f"row {rn} {c_n}"),
                parse_count(_cell(row, c_e), context=f"row {rn} {c_e}"),
            )
        )

    checks: list[KernelCheck] = []
    derived: dict[str, DerivedValue] = {}
    all_rows = tuple(p[0] for p in parsed)

    for rn, s_min, s_max, n, e in parsed:
        checks.append(
            _bool_check(
                f"counts_valid:row{rn}",
                Dim.DATA,
                n > 0 and e >= 0,
                description="Participants at risk must be positive and event counts non-negative",
                detail=f"{c_n}={n}, {c_e}={e}.",
                rows=(rn,),
                reported={"at_risk": n, "events": e},
            )
        )
        checks.append(
            _bool_check(
                f"events_within_at_risk:row{rn}",
                Dim.DATA,
                0 <= e <= n,
                description="Incident events must satisfy 0 <= events <= participants at risk",
                detail=f"0 <= {e} <= {n}.",
                rows=(rn,),
                reported={"at_risk": n, "events": e},
            )
        )
        checks.append(
            _bool_check(
                f"score_bounds_ordered:row{rn}",
                Dim.DATA,
                s_min <= s_max,
                description="Stratum score minimum must not exceed its maximum",
                detail=f"[{s_min}, {s_max}].",
                rows=(rn,),
            )
        )
        derived[f"at_risk:row{rn}"] = DerivedValue(
            f"at_risk:row{rn}", float(n), KIND_REPORTED_CELL, (rn,), f"Reported {c_n}"
        )
        derived[f"events:row{rn}"] = DerivedValue(
            f"events:row{rn}", float(e), KIND_REPORTED_CELL, (rn,), f"Reported {c_e}"
        )

    ordered = sorted(parsed, key=lambda p: (p[1], p[2]))
    problems = []
    for a, b in pairwise(ordered):
        if b[1] <= a[2]:
            problems.append(f"overlap between [{a[1]},{a[2]}] and [{b[1]},{b[2]}]")
        elif b[1] != a[2] + 1:
            problems.append(f"gap between [{a[1]},{a[2]}] and [{b[1]},{b[2]}]")
    checks.append(
        _bool_check(
            "score_intervals_consecutive",
            Dim.DATA,
            not problems,
            description="Integer score strata must be consecutive and non-overlapping",
            detail="; ".join(problems) if problems else
            "Strata " + ", ".join(f"[{p[1]},{p[2]}]" for p in ordered) + " tile the score range.",
            rows=all_rows,
            assumptions=("Scores are integer-valued, so adjacent strata must satisfy next_min = prev_max + 1.",),
        )
    )

    total_n = sum(p[3] for p in parsed)
    total_e = sum(p[4] for p in parsed)
    derived["total_at_risk"] = DerivedValue(
        "total_at_risk", float(total_n), KIND_COUNT, all_rows, "Sum of participants at risk over strata"
    )
    derived["total_events"] = DerivedValue(
        "total_events", float(total_e), KIND_COUNT, all_rows, "Sum of incident events over strata"
    )
    if total_n > 0:
        for rn, _s_min, _s_max, n, e in parsed:
            derived[f"share_pct:row{rn}"] = DerivedValue(
                f"share_pct:row{rn}",
                100.0 * n / total_n,
                KIND_COMPUTED,
                all_rows,
                "Percentage of all participants at risk falling in this stratum",
            )
            if n > 0:
                derived[f"incidence_proportion:row{rn}"] = DerivedValue(
                    f"incidence_proportion:row{rn}",
                    e / n,
                    KIND_COMPUTED,
                    (rn,),
                    "Crude proportion of participants at risk with an incident event",
                )
        derived["overall_incidence_proportion"] = DerivedValue(
            "overall_incidence_proportion",
            total_e / total_n,
            KIND_COMPUTED,
            all_rows,
            "Crude overall proportion of participants with an incident event",
        )
    return KernelOutput(checks=tuple(checks), derived=derived)


# ---------------------------------------------------------------------------
# Kernel: point estimates with confidence intervals and p-values
# ---------------------------------------------------------------------------


def kernel_ci_table(rows: Sequence[Row], params: Mapping[str, Any]) -> KernelOutput:
    """Checks published estimates, 95% CIs and p-values for internal consistency.

    Params: ``entity_column``; ``intervals`` = list of
    ``{label, estimate, lower, upper}``; ``domain`` = ``[lo, hi]``;
    ``p_value_column``; optional ``difference`` = ``{label, minuend, subtrahend}``;
    ``model_refit_gap`` and ``p_value_gap`` explanations.
    """
    _require_rows(rows)
    entity_col = _param(params, "entity_column")
    intervals = _param(params, "intervals")
    domain = _param(params, "domain")
    p_col = _param(params, "p_value_column")
    difference = params.get("difference")
    refit_gap = _param(params, "model_refit_gap")
    p_gap = _param(params, "p_value_gap")
    if not isinstance(intervals, (list, tuple)) or not intervals:
        raise MalformedInputError("Kernel parameter 'intervals' must be a non-empty list.")
    if not (isinstance(domain, (list, tuple)) and len(domain) == 2 and domain[0] < domain[1]):
        raise MalformedInputError("Kernel parameter 'domain' must be [lower, upper].")
    d_lo, d_hi = float(domain[0]), float(domain[1])

    checks: list[KernelCheck] = []
    derived: dict[str, DerivedValue] = {}
    seen: set[str] = set()

    for row in rows:
        rn = row[0]
        entity = _label(row, entity_col)
        if entity in seen:
            raise MalformedInputError(f"Duplicate entity {entity!r} in column {entity_col!r}.")
        seen.add(entity)
        numbers: dict[str, ReportedNumber] = {}

        def num(column: str) -> ReportedNumber:
            if column not in numbers:
                numbers[column] = parse_reported_number(
                    _cell(row, column), context=f"row {rn} {column}"
                )
            return numbers[column]

        for spec in intervals:
            label = _param(spec, "label")
            est, lo, hi = num(_param(spec, "estimate")), num(_param(spec, "lower")), num(_param(spec, "upper"))
            tag = f"{entity}:{label}"
            shown = f"estimate {est.literal}, 95% CI [{lo.literal}, {hi.literal}]"
            checks.append(
                _bool_check(
                    f"ci_bounds_ordered:{tag}",
                    Dim.STATISTICAL,
                    lo.value <= hi.value,
                    description=f"95% CI lower bound must not exceed upper bound ({tag})",
                    detail=shown + ".",
                    rows=(rn,),
                    reported={"lower": lo.literal, "upper": hi.literal},
                )
            )
            checks.append(
                _bool_check(
                    f"estimate_within_ci:{tag}",
                    Dim.STATISTICAL,
                    lo.value <= est.value <= hi.value,
                    description=f"Point estimate must lie inside its 95% CI ({tag})",
                    detail=shown + ".",
                    rows=(rn,),
                    reported={"estimate": est.literal, "lower": lo.literal, "upper": hi.literal},
                )
            )
            checks.append(
                _bool_check(
                    f"ci_within_domain:{tag}",
                    Dim.STATISTICAL,
                    d_lo <= lo.value and hi.value <= d_hi,
                    description=f"95% CI must lie inside the statistic's domain [{d_lo:g}, {d_hi:g}] ({tag})",
                    detail=shown + ".",
                    rows=(rn,),
                )
            )

        p = num(p_col)
        checks.append(
            _bool_check(
                f"p_value_in_unit_interval:{entity}",
                Dim.STATISTICAL,
                0.0 <= p.value <= 1.0,
                description=f"Reported p-value must lie in [0, 1] ({entity})",
                detail=f"{p_col}={p.literal}.",
                rows=(rn,),
                reported=p.literal,
            )
        )
        for column, value in numbers.items():
            key = f"reported:{entity}:{column}"
            derived[key] = DerivedValue(key, value.value, KIND_REPORTED_CELL, (rn,), f"Reported {column}")

        if difference:
            minuend = num(_param(difference, "minuend"))
            subtrahend = num(_param(difference, "subtrahend"))
            key = f"difference:{entity}:{_param(difference, 'label')}"
            derived[key] = DerivedValue(
                key,
                minuend.value - subtrahend.value,
                KIND_COMPUTED,
                (rn,),
                f"Arithmetic difference {difference['minuend']} - {difference['subtrahend']} "
                "of the published (rounded) values",
                uncertainty=minuend.half_unit + subtrahend.half_unit,
            )

        checks.append(
            not_assessable(
                f"model_refit:{entity}",
                Dim.STATISTICAL,
                description=f"Re-estimation of the published statistics ({entity})",
                explanation=refit_gap,
                rows=(rn,),
                category=CATEGORY_ORIGINAL_ANALYSIS,
            )
        )
        checks.append(
            not_assessable(
                f"p_value_recomputation:{entity}",
                Dim.STATISTICAL,
                description=f"Recomputation of the published p-value ({entity})",
                explanation=p_gap,
                rows=(rn,),
                category=CATEGORY_ORIGINAL_ANALYSIS,
            )
        )
    return KernelOutput(checks=tuple(checks), derived=derived)


# ---------------------------------------------------------------------------
# Kernel: per-group reported allele frequency with an undocumented +/- value
# ---------------------------------------------------------------------------


def kernel_group_allele_frequency(rows: Sequence[Row], params: Mapping[str, Any]) -> KernelOutput:
    """Validates per-group sample sizes, allele frequencies and reported +/- values.

    Params: ``group_column``, ``people_column``, ``frequency_column``,
    ``plus_minus_column``, ``ploidy`` (default 2), ``plus_minus_gap``.
    """
    _require_rows(rows)
    g_col = _param(params, "group_column")
    n_col = _param(params, "people_column")
    f_col = _param(params, "frequency_column")
    pm_col = _param(params, "plus_minus_column")
    pm_gap = _param(params, "plus_minus_gap")
    ploidy = params.get("ploidy", 2)
    if not isinstance(ploidy, int) or isinstance(ploidy, bool) or ploidy < 1:
        raise MalformedInputError("Kernel parameter 'ploidy' must be a positive integer.")

    checks: list[KernelCheck] = []
    derived: dict[str, DerivedValue] = {}
    seen: set[str] = set()
    for row in rows:
        rn = row[0]
        group = _label(row, g_col)
        if group in seen:
            raise MalformedInputError(f"Duplicate group {group!r}.")
        seen.add(group)
        n = parse_count(_cell(row, n_col), context=f"row {rn} {n_col}")
        f = parse_reported_number(_cell(row, f_col), context=f"row {rn} {f_col}")
        pm = parse_reported_number(_cell(row, pm_col), context=f"row {rn} {pm_col}")

        checks.append(
            _bool_check(
                f"group_size_positive:row{rn}",
                Dim.DATA,
                n > 0,
                description=f"Group size must be a positive integer ({group})",
                detail=f"{n_col}={n}.",
                rows=(rn,),
                reported=n,
            )
        )
        checks.append(
            _bool_check(
                f"frequency_in_unit_interval:row{rn}",
                Dim.DATA,
                0.0 <= f.value <= 1.0,
                description=f"Allele frequency must lie in [0, 1] ({group})",
                detail=f"{f_col}={f.literal}.",
                rows=(rn,),
                reported=f.literal,
            )
        )
        checks.append(
            _bool_check(
                f"plus_minus_non_negative:row{rn}",
                Dim.DATA,
                pm.value >= 0.0,
                description=f"Reported +/- magnitude must be non-negative ({group})",
                detail=f"{pm_col}={pm.literal}; validated only as a reported magnitude.",
                rows=(rn,),
                reported=pm.literal,
            )
        )
        if n > 0:
            chromosomes = ploidy * n
            feasible = feasible_count_range(f, chromosomes)
            checks.append(
                _bool_check(
                    f"allele_count_feasible:row{rn}",
                    Dim.COMPUTATIONAL,
                    feasible is not None,
                    description=f"An integer allele count must reproduce the reported frequency ({group})",
                    detail=(
                        f"Allele counts k in [{feasible[0]}, {feasible[1]}] of {chromosomes} chromosomes "
                        f"give k/{chromosomes} within +/-{f.half_unit:g} of {f.literal}."
                        if feasible is not None
                        else f"No integer k in [0, {chromosomes}] gives k/{chromosomes} within "
                        f"+/-{f.half_unit:g} of {f.literal}."
                    ),
                    rows=(rn,),
                    reported=f.literal,
                    reproduced={"chromosomes": chromosomes, "feasible_allele_counts": list(feasible) if feasible else None},
                    assumptions=(
                        f"The frequency is the proportion of the {ploidy}*n chromosomes of n individuals carrying the allele.",
                        "The reported frequency is rounded half-up to its displayed decimals.",
                    ),
                )
            )
        checks.append(
            not_assessable(
                f"plus_minus_semantics:row{rn}",
                Dim.STATISTICAL,
                description=f"Statistical interpretation of the reported +/- value ({group})",
                explanation=pm_gap,
                rows=(rn,),
            )
        )
        for key, value, desc in (
            (f"people:row{rn}", float(n), f"Reported {n_col}"),
            (f"frequency:row{rn}", f.value, f"Reported {f_col}"),
            (f"plus_minus:row{rn}", pm.value, f"Reported {pm_col}"),
        ):
            derived[key] = DerivedValue(key, value, KIND_REPORTED_CELL, (rn,), desc)
    return KernelOutput(checks=tuple(checks), derived=derived)


# ---------------------------------------------------------------------------
# Kernel: allele-frequency table across populations
# ---------------------------------------------------------------------------


def kernel_allele_frequency_table(rows: Sequence[Row], params: Mapping[str, Any]) -> KernelOutput:
    """Recomputes frequency sums and denominator consistency per population.

    Params: ``allele_column``; ``populations`` = list of
    ``{label, frequency_column, denominator_column}``; ``ploidy`` (default 2).
    """
    _require_rows(rows)
    a_col = _param(params, "allele_column")
    populations = _param(params, "populations")
    ploidy = params.get("ploidy", 2)
    if not isinstance(populations, (list, tuple)) or not populations:
        raise MalformedInputError("Kernel parameter 'populations' must be a non-empty list.")
    if not isinstance(ploidy, int) or isinstance(ploidy, bool) or ploidy < 1:
        raise MalformedInputError("Kernel parameter 'ploidy' must be a positive integer.")

    alleles: list[tuple[int, str]] = []
    for row in rows:
        allele = _label(row, a_col)
        if allele in {a for _, a in alleles}:
            raise MalformedInputError(f"Duplicate allele {allele!r}.")
        alleles.append((row[0], allele))
    all_rows = tuple(rn for rn, _ in alleles)

    checks: list[KernelCheck] = []
    derived: dict[str, DerivedValue] = {}
    exhaustive_assumption = (
        "The listed alleles (" + ", ".join(a for _, a in alleles) + ") are exhaustive for each population."
    )

    for pop in populations:
        label = _param(pop, "label")
        f_col = _param(pop, "frequency_column")
        n_col = _param(pop, "denominator_column")
        freqs: list[tuple[int, str, ReportedNumber]] = []
        dens: list[int] = []
        for row, (rn, allele) in zip(rows, alleles, strict=True):
            freqs.append((rn, allele, parse_reported_number(_cell(row, f_col), context=f"row {rn} {f_col}")))
            dens.append(parse_count(_cell(row, n_col), context=f"row {rn} {n_col}"))

        consistent = len(set(dens)) == 1 and dens[0] > 0
        checks.append(
            _bool_check(
                f"denominator_consistent:{label}",
                Dim.DATA,
                consistent,
                description=f"All alleles of a population must share one positive chromosome denominator ({label})",
                detail=f"{n_col} values: {dens}.",
                rows=all_rows,
                reported=dens,
            )
        )
        for rn, allele, f in freqs:
            checks.append(
                _bool_check(
                    f"frequency_in_unit_interval:{label}:{allele}",
                    Dim.DATA,
                    0.0 <= f.value <= 1.0,
                    description=f"Allele frequency must lie in [0, 1] ({label}, {allele})",
                    detail=f"{f_col}={f.literal}.",
                    rows=(rn,),
                    reported=f.literal,
                )
            )
            key = f"frequency:{label}:{allele}"
            derived[key] = DerivedValue(key, f.value, KIND_REPORTED_CELL, (rn,), f"Reported {f_col} for {allele}")

        half_units = [f.half_unit for _, _, f in freqs]
        total = math.fsum(f.value for _, _, f in freqs)
        policy = rounding_policy(half_units, name=f"sum_of_half_units(terms={len(freqs)})")
        rationale = (
            f"each of the {len(freqs)} frequencies may carry up to half a unit of its last "
            f"displayed digit of rounding error; worst case = {math.fsum(half_units):g}"
        )
        checks.append(
            compare_reported(
                f"frequency_sum:{label}",
                Dim.COMPUTATIONAL,
                reported=ReportedNumber(literal="1", value=1.0, decimals=0),
                reproduced=total,
                policy=policy,
                rationale=rationale,
                description=f"Allele frequencies of a population must sum to 1 ({label})",
                rows=all_rows,
                assumptions=(exhaustive_assumption,),
            )
        )
        derived[f"frequency_sum:{label}"] = DerivedValue(
            f"frequency_sum:{label}", total, KIND_COMPUTED, all_rows,
            f"Sum of reported allele frequencies ({label})", uncertainty=math.fsum(half_units),
        )

        if consistent:
            n_total = dens[0]
            derived[f"denominator:{label}"] = DerivedValue(
                f"denominator:{label}", float(n_total), KIND_REPORTED_CELL, all_rows, f"Reported {n_col}"
            )
            divisible = n_total % ploidy == 0
            checks.append(
                _bool_check(
                    f"denominator_divisible_by_ploidy:{label}",
                    Dim.DATA,
                    divisible,
                    description=f"Chromosome denominator must be a multiple of the ploidy ({label})",
                    detail=f"{n_total} chromosomes, ploidy {ploidy}.",
                    rows=all_rows,
                    assumptions=(f"Each individual contributes {ploidy} chromosomes.",),
                )
            )
            if divisible:
                derived[f"individuals_from_chromosomes:{label}"] = DerivedValue(
                    f"individuals_from_chromosomes:{label}", float(n_total // ploidy), KIND_COUNT, all_rows,
                    f"Individuals implied by {n_total} chromosomes at ploidy {ploidy}",
                )
            ranges = {allele: feasible_count_range(f, n_total) for _, allele, f in freqs}
            feasible = all(r is not None for r in ranges.values()) and (
                sum(r[0] for r in ranges.values()) <= n_total <= sum(r[1] for r in ranges.values())
            )
            checks.append(
                _bool_check(
                    f"integer_count_feasibility:{label}",
                    Dim.COMPUTATIONAL,
                    feasible,
                    description=(
                        f"Integer allele counts summing to the denominator must reproduce every "
                        f"reported frequency ({label})"
                    ),
                    detail=(
                        "Compatible count ranges: "
                        + ", ".join(f"{a}: {list(r) if r else 'none'}" for a, r in ranges.items())
                        + f"; required total {n_total}."
                    ),
                    rows=all_rows,
                    reproduced={a: (list(r) if r else None) for a, r in ranges.items()},
                    assumptions=(exhaustive_assumption, "Frequencies are rounded half-up to their displayed decimals."),
                )
            )
    return KernelOutput(checks=tuple(checks), derived=derived)


# ---------------------------------------------------------------------------
# Text-level statistic: Z statistic vs two-sided p-value
# ---------------------------------------------------------------------------


def two_sided_normal_p(z: float) -> float:
    return math.erfc(abs(z) / math.sqrt(2.0))


def check_z_two_sided_p(
    check_id: str, *, z: ReportedNumber, p: ReportedNumber, rows: Sequence[int] = ()
) -> KernelCheck:
    """Checks that a reported Z and p are mutually consistent under rounding.

    The p-value interval implied by the rounded Z is compared with the interval
    of unrounded p-values that display as the reported p. The check passes only
    if the two intervals overlap; how narrow the overlap is, is reported.
    """
    if not 0.0 < p.value <= 1.0:
        raise MalformedInputError(f"{check_id}: p-value {p.literal} outside (0, 1].")
    z_abs = abs(z.value)
    z_lo, z_hi = max(0.0, z_abs - z.half_unit), z_abs + z.half_unit
    implied = (two_sided_normal_p(z_hi), two_sided_normal_p(z_lo))
    shown = (p.value - p.half_unit, p.value + p.half_unit)
    overlap = (max(implied[0], shown[0]), min(implied[1], shown[1]))
    ok = overlap[0] <= overlap[1] + FLOAT_GUARD
    point = two_sided_normal_p(z_abs)
    detail = (
        f"Z = {z.literal} implies two-sided p = {point:.5f} (range {implied[0]:.5f}-{implied[1]:.5f} "
        f"for Z in [{z_lo:.4f}, {z_hi:.4f}]); reported P = {p.literal} covers [{shown[0]:.5f}, {shown[1]:.5f}]. "
    )
    if ok:
        detail += (
            f"Consistent only for p in [{overlap[0]:.5f}, {overlap[1]:.5f}]"
            + (" (the point value itself would display differently, so consistency relies on rounding)."
               if not shown[0] <= point <= shown[1] else ".")
        )
    else:
        detail += "No unrounded Z compatible with the display yields the reported P."
    return KernelCheck(
        check_id=check_id,
        dimension=Dim.STATISTICAL,
        status=Status.REPRODUCED if ok else Status.NOT_REPRODUCED,
        description="Reported Z statistic and two-sided p-value must be mutually consistent",
        explanation=detail,
        rows=tuple(rows),
        reported={"z": z.literal, "p": p.literal},
        reproduced={
            "p_point": point,
            "p_range_from_z": list(implied),
            "p_range_from_reported_p": list(shown),
            "overlap": list(overlap) if ok else None,
            "overlap_width": max(0.0, overlap[1] - overlap[0]) if ok else 0.0,
            "point_value_displays_as_reported": shown[0] <= point <= shown[1],
            "convention_dependent": True,
        },
        tolerance={
            "policy_name": "interval_overlap_under_rounding",
            "mode": "interval",
            "absolute_tolerance": p.half_unit,
            "relative_tolerance": 0.0,
            "rationale": "Z and P are each uncertain by half a unit of their last displayed digit.",
            "absolute_error": None,
            "allowed_error": None,
        },
        assumptions=(
            "Two-sided test against a standard normal reference distribution.",
            "Z and P are rounded half-up to their displayed decimals.",
        ),
        limitations=(
            "Only the Z-to-p conversion is checked; the Z statistic itself is not recomputed "
            "because the test and its inputs are not documented in the available text.",
            "Agreement is an internal-consistency check between two published numbers and "
            "depends on the undocumented sidedness and rounding conventions.",
        ),
    )


# ---------------------------------------------------------------------------
# Text literals quoted in Phase 4 claims
# ---------------------------------------------------------------------------


def locate_literals(text: str, anchor: str, literals: Sequence[str]) -> tuple[int, tuple[ReportedNumber, ...]]:
    """Finds ``anchor`` exactly once in ``text`` and the ``literals`` in order inside it.

    Matching is exact (no whitespace normalisation) so provenance stays exact.
    A literal must stand alone as a number (``"0.5"`` does not match ``"0.50"``).
    Returns the anchor's character offset in ``text`` and the parsed literals.
    """
    if not isinstance(text, str) or not anchor:
        raise MalformedInputError("Claim text and anchor must be non-empty strings.")
    occurrences = text.count(anchor)
    if occurrences != 1:
        raise MalformedInputError(f"Anchor {anchor!r} occurs {occurrences} times in claim text (expected 1).")
    pos = 0
    found: list[ReportedNumber] = []
    for literal in literals:
        pattern = re.compile(rf"(?<![\d.]){re.escape(literal)}(?!\d|\.\d)")
        match = pattern.search(anchor, pos)
        if match is None:
            raise MalformedInputError(f"Literal {literal!r} not found (in order) inside anchor {anchor!r}.")
        found.append(parse_reported_number(literal, context=f"literal {literal!r}"))
        pos = match.end()
    return text.index(anchor), tuple(found)


def compare_text_literal(
    check_id: str,
    *,
    reported: ReportedNumber,
    derived: DerivedValue,
    claim_uid: str,
    description: str,
    assumptions: Sequence[str] = (),
) -> KernelCheck:
    """Compares a number quoted in article text with a value from the source table.

    - ``reported_cell``: both are published numbers, so the extract must match the
      article text exactly (DATA dimension: transcription fidelity).
    - ``count``: exact integer recomputation (COMPUTATIONAL).
    - ``computed``: tolerance = half a unit of the quoted literal plus the derived
      value's propagated rounding uncertainty (COMPUTATIONAL).
    """
    if derived.kind == KIND_REPORTED_CELL:
        category = CATEGORY_TRANSCRIPTION
        dimension = Dim.DATA
        policy = exact_policy("exact_transcription")
        rationale = "both values are published numbers; the table extract must match the article text"
    elif derived.kind == KIND_COUNT:
        category = CATEGORY_RECOMPUTATION_FROM_COUNTS
        dimension = Dim.COMPUTATIONAL
        policy = exact_policy("exact_count")
        rationale = "integer counts are recomputed exactly"
    else:
        category = CATEGORY_RECOMPUTATION_FROM_COUNTS
        dimension = Dim.COMPUTATIONAL
        policy = rounding_policy(
            [reported.half_unit, derived.uncertainty],
            name=f"half_unit_rounding(decimals={reported.decimals})+propagated",
        )
        rationale = (
            f"half a unit of the last displayed digit ({reported.half_unit:g}) plus propagated "
            f"input rounding uncertainty ({derived.uncertainty:g})"
        )
    check = compare_reported(
        check_id,
        dimension,
        reported=reported,
        reproduced=derived.value,
        policy=policy,
        rationale=rationale,
        description=description,
        rows=derived.rows,
        assumptions=assumptions,
    )
    return replace(check, claim_uids=(claim_uid,), category=category)


TableKernel = Callable[[Sequence[Row], Mapping[str, Any]], KernelOutput]

TABLE_KERNELS: dict[str, TableKernel] = {
    "stratum_counts": kernel_stratum_counts,
    "ci_table": kernel_ci_table,
    "group_allele_frequency": kernel_group_allele_frequency,
    "allele_frequency_table": kernel_allele_frequency_table,
}

TEXT_KERNELS: frozenset[str] = frozenset({"z_two_sided_p"})
