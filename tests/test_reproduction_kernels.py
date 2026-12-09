"""Unit tests for Phase 6 reproduction kernels and recipes (synthetic rows only)."""

from __future__ import annotations

import pytest

from src.reproducibility_types import ReproducibilityDimension as Dim
from src.reproducibility_types import ReproducibilityStatus as Status
from src.reproduction_kernels import (
    KIND_COMPUTED,
    KIND_COUNT,
    KIND_REPORTED_CELL,
    DerivedValue,
    MalformedInputError,
    check_z_two_sided_p,
    compare_text_literal,
    feasible_count_range,
    kernel_allele_frequency_table,
    kernel_ci_table,
    kernel_group_allele_frequency,
    kernel_stratum_counts,
    locate_literals,
    parse_count,
    parse_reported_number,
    rounding_policy,
)
from src.reproduction_recipes import (
    DEFAULT_RECIPES,
    SOURCE_KIND_CSV,
    RecipeValidationError,
    ReproductionRecipe,
    TextComparison,
    validate_recipe_set,
)

STRATA_PARAMS = {
    "score_min_column": "smin",
    "score_max_column": "smax",
    "at_risk_column": "n",
    "event_column": "e",
}
CI_PARAMS = {
    "entity_column": "model",
    "intervals": [
        {"label": "without", "estimate": "c0", "lower": "l0", "upper": "u0"},
        {"label": "with", "estimate": "c1", "lower": "l1", "upper": "u1"},
    ],
    "domain": [0.0, 1.0],
    "p_value_column": "p",
    "difference": {"label": "with_minus_without", "minuend": "c1", "subtrahend": "c0"},
    "model_refit_gap": "Individual-level data unavailable.",
    "p_value_gap": "Paired predictions unavailable.",
}
GROUP_PARAMS = {
    "group_column": "group",
    "people_column": "people",
    "frequency_column": "freq",
    "plus_minus_column": "pm",
    "ploidy": 2,
    "plus_minus_gap": "Semantics undocumented.",
}
TABLE1_PARAMS = {
    "allele_column": "allele",
    "ploidy": 2,
    "populations": [
        {"label": "fam", "frequency_column": "f_fam", "denominator_column": "n_fam"},
        {"label": "ctl", "frequency_column": "f_ctl", "denominator_column": "n_ctl"},
        {"label": "ref", "frequency_column": "f_ref", "denominator_column": "n_ref"},
    ],
}


def _strata(*rows):
    return [(i + 2, dict(zip(("smin", "smax", "n", "e"), r))) for i, r in enumerate(rows)]


def _ci(*rows):
    cols = ("model", "c0", "l0", "u0", "c1", "l1", "u1", "p")
    return [(i + 2, dict(zip(cols, r))) for i, r in enumerate(rows)]


def _group(*rows):
    return [(i + 2, dict(zip(("group", "people", "freq", "pm"), r))) for i, r in enumerate(rows)]


def _table1(*rows):
    cols = ("allele", "f_fam", "n_fam", "f_ctl", "n_ctl", "f_ref", "n_ref")
    return [(i + 2, dict(zip(cols, r))) for i, r in enumerate(rows)]


MEIGS_STRATA = _strata(("7", "15", "605", "41"), ("16", "20", "1562", "169"), ("21", "27", "267", "45"))
MEIGS_TABLE3 = _ci(
    ("Sex", "0.534", "0.502", "0.565", "0.581", "0.546", "0.617", "0.01"),
    ("Sex and self-reported family history", "0.595", "0.560", "0.630", "0.615", "0.579", "0.652", "0.11"),
    ("Clinical risk factors", "0.900", "0.880", "0.919", "0.901", "0.881", "0.920", "0.49"),
)
STRITT_GROUPS = _group(
    ("Affected people, one from each family", "30", "0.50", "0.06"),
    ("Age-matched unrelated study controls", "91", "0.16", "0.03"),
)
STRITT_TABLE1 = _table1(
    ("E2", "0.04", "166", "0.10", "182", "0.08", "2000"),
    ("E3", "0.44", "166", "0.73", "182", "0.78", "2000"),
    ("E4", "0.52", "166", "0.16", "182", "0.14", "2000"),
)


def _by_id(output):
    return {c.check_id: c for c in output.checks}


# 1. Meigs strata reproduction --------------------------------------------------

def test_meigs_strata_are_reproduced():
    out = kernel_stratum_counts(MEIGS_STRATA, STRATA_PARAMS)
    executed = [c for c in out.checks if c.status is not Status.NOT_ASSESSABLE]
    assert executed and all(c.status is Status.REPRODUCED for c in executed)
    assert out.derived["total_at_risk"].value == 2434
    assert out.derived["total_events"].value == 255
    assert out.derived["share_pct:row2"].value == pytest.approx(24.856, abs=1e-3)
    assert out.derived["share_pct:row3"].value == pytest.approx(64.174, abs=1e-3)
    assert out.derived["share_pct:row4"].value == pytest.approx(10.970, abs=1e-3)
    assert out.derived["total_at_risk"].kind == KIND_COUNT


# 2. Invalid counts --------------------------------------------------------------

def test_invalid_counts_and_strata_are_detected():
    out = _by_id(kernel_stratum_counts(
        _strata(("7", "15", "10", "11"), ("15", "20", "-1", "0"), ("25", "27", "5", "1")), STRATA_PARAMS
    ))
    assert out["events_within_at_risk:row2"].status is Status.NOT_REPRODUCED  # 11 events > 10 at risk
    assert out["counts_valid:row3"].status is Status.NOT_REPRODUCED  # negative participants
    consecutive = out["score_intervals_consecutive"]
    assert consecutive.status is Status.NOT_REPRODUCED
    assert "overlap" in consecutive.explanation and "gap" in consecutive.explanation


# 3. Meigs CI reproduction -------------------------------------------------------

def test_meigs_confidence_intervals_are_consistent_but_models_not_refit():
    out = kernel_ci_table(MEIGS_TABLE3, CI_PARAMS)
    checks = _by_id(out)
    executed = [c for c in out.checks if c.status is not Status.NOT_ASSESSABLE]
    assert len(executed) == 3 * (2 * 3 + 1)
    assert all(c.status is Status.REPRODUCED and c.dimension is Dim.STATISTICAL for c in executed)
    assert checks["model_refit:Sex"].status is Status.NOT_ASSESSABLE
    assert checks["p_value_recomputation:Sex"].status is Status.NOT_ASSESSABLE
    diff = out.derived["difference:Sex:with_minus_without"]
    assert diff.value == pytest.approx(0.047)
    assert diff.uncertainty == pytest.approx(0.001)
    assert out.derived["difference:Clinical risk factors:with_minus_without"].value == pytest.approx(0.001)


# 4. Inconsistent intervals ------------------------------------------------------

def test_inconsistent_intervals_and_p_values_are_detected():
    out = _by_id(kernel_ci_table(
        _ci(("A", "0.700", "0.502", "0.565", "0.581", "0.620", "0.546", "1.20"),
            ("B", "0.950", "0.900", "1.050", "0.581", "0.546", "0.617", "0.05")),
        CI_PARAMS,
    ))
    assert out["estimate_within_ci:A:without"].status is Status.NOT_REPRODUCED
    assert out["ci_bounds_ordered:A:with"].status is Status.NOT_REPRODUCED
    assert out["p_value_in_unit_interval:A"].status is Status.NOT_REPRODUCED
    assert out["ci_within_domain:B:without"].status is Status.NOT_REPRODUCED
    assert out["estimate_within_ci:B:with"].status is Status.REPRODUCED


# 5. Strittmatter frequencies and +/- --------------------------------------------

def test_strittmatter_group_frequencies_and_plus_minus_are_validated():
    out = kernel_group_allele_frequency(STRITT_GROUPS, GROUP_PARAMS)
    checks = _by_id(out)
    executed = [c for c in out.checks if c.status is not Status.NOT_ASSESSABLE]
    assert all(c.status is Status.REPRODUCED for c in executed)
    assert checks["allele_count_feasible:row2"].reproduced["feasible_allele_counts"] == [30, 30]
    assert checks["allele_count_feasible:row3"].reproduced["feasible_allele_counts"] == [29, 30]
    semantics = checks["plus_minus_semantics:row2"]
    assert semantics.status is Status.NOT_ASSESSABLE and semantics.dimension is Dim.STATISTICAL
    assert out.derived["plus_minus:row3"].value == 0.03
    assert out.derived["people:row2"].kind == KIND_REPORTED_CELL


# 6. Incorrect reported values ---------------------------------------------------

def test_incorrect_reported_values_are_detected():
    out = _by_id(kernel_group_allele_frequency(
        _group(("bad freq", "30", "1.20", "0.06"), ("bad pm", "91", "0.16", "-0.03"), ("infeasible", "3", "0.25", "0.01")),
        GROUP_PARAMS,
    ))
    assert out["frequency_in_unit_interval:row2"].status is Status.NOT_REPRODUCED
    assert out["plus_minus_non_negative:row3"].status is Status.NOT_REPRODUCED
    assert out["allele_count_feasible:row4"].status is Status.NOT_REPRODUCED  # k/6 never rounds to 0.25

    derived = DerivedValue("frequency:row2", 0.50, KIND_REPORTED_CELL, (2,), "csv")
    _, (quoted,) = locate_literals("frequency was 0.55 ± 0.06", "was 0.55", ("0.55",))
    check = compare_text_literal("t", reported=quoted, derived=derived, claim_uid="a" * 64, description="d")
    assert check.status is Status.NOT_REPRODUCED and check.dimension is Dim.DATA


# 7. Allele-frequency sums -------------------------------------------------------

def test_allele_frequency_sums_use_documented_rounding_tolerance():
    out = kernel_allele_frequency_table(STRITT_TABLE1, TABLE1_PARAMS)
    checks = _by_id(out)
    for pop, expected in (("fam", 1.00), ("ctl", 0.99), ("ref", 1.00)):
        check = checks[f"frequency_sum:{pop}"]
        assert check.status is Status.REPRODUCED
        assert check.reproduced == pytest.approx(expected)
        assert check.tolerance["allowed_error"] == pytest.approx(0.015)
        assert "half a unit" in check.tolerance["rationale"]
        assert checks[f"integer_count_feasibility:{pop}"].status is Status.REPRODUCED
    assert out.derived["individuals_from_chromosomes:fam"].value == 83

    bad = _by_id(kernel_allele_frequency_table(
        _table1(("E2", "0.04", "166", "0.10", "182", "0.08", "2000"),
                ("E3", "0.40", "166", "0.73", "182", "0.78", "2000"),
                ("E4", "0.52", "166", "0.16", "182", "0.14", "2000")),
        TABLE1_PARAMS,
    ))
    assert bad["frequency_sum:fam"].status is Status.NOT_REPRODUCED  # 0.96, outside +/-0.015


# 8. Chromosome denominators -----------------------------------------------------

def test_inconsistent_chromosome_denominators_are_detected():
    out = _by_id(kernel_allele_frequency_table(
        _table1(("E2", "0.04", "166", "0.10", "183", "0.08", "2000"),
                ("E3", "0.44", "167", "0.73", "183", "0.78", "2000"),
                ("E4", "0.52", "166", "0.16", "183", "0.14", "2000")),
        TABLE1_PARAMS,
    ))
    assert out["denominator_consistent:fam"].status is Status.NOT_REPRODUCED
    assert "integer_count_feasibility:fam" not in out  # not run on an inconsistent denominator
    assert out["denominator_consistent:ctl"].status is Status.REPRODUCED
    assert out["denominator_divisible_by_ploidy:ctl"].status is Status.NOT_REPRODUCED  # 183 is odd


# 9. Exact and relative tolerances ------------------------------------------------

def test_tolerances_exact_rounding_and_propagated():
    assert parse_reported_number("0.50", context="t").half_unit == pytest.approx(0.005)
    assert parse_reported_number(".534", context="t").decimals == 3
    policy = rounding_policy([0.005, 0.005, 0.005], name="sum")
    assert policy.absolute_tolerance == pytest.approx(0.015)

    share = DerivedValue("s", 24.8562, KIND_COMPUTED, (2,), "share")
    ok = compare_text_literal("ok", reported=parse_reported_number("24.9", context="t"), derived=share,
                              claim_uid="a" * 64, description="d")
    assert ok.status is Status.REPRODUCED and ok.dimension is Dim.COMPUTATIONAL
    off = DerivedValue("s", 24.84, KIND_COMPUTED, (2,), "share")
    assert compare_text_literal("off", reported=parse_reported_number("24.9", context="t"), derived=off,
                                claim_uid="a" * 64, description="d").status is Status.NOT_REPRODUCED
    widened = DerivedValue("s", 24.84, KIND_COMPUTED, (2,), "share", uncertainty=0.02)
    assert compare_text_literal("w", reported=parse_reported_number("24.9", context="t"), derived=widened,
                                claim_uid="a" * 64, description="d").status is Status.REPRODUCED

    count = DerivedValue("n", 2434.0, KIND_COUNT, (2,), "total")
    assert compare_text_literal("c", reported=parse_reported_number("2435", context="t"), derived=count,
                                claim_uid="a" * 64, description="d").status is Status.NOT_REPRODUCED

    z, p = parse_reported_number("2.44", context="z"), parse_reported_number("0.014", context="p")
    consistent = check_z_two_sided_p("z", z=z, p=p)
    assert consistent.status is Status.REPRODUCED and "rounding" in consistent.explanation
    assert check_z_two_sided_p("z", z=z, p=parse_reported_number("0.03", context="p")).status is Status.NOT_REPRODUCED
    assert feasible_count_range(parse_reported_number("0.25", context="f"), 6) is None


# 15. Malformed inputs -----------------------------------------------------------

@pytest.mark.parametrize("raw", ["", "abc", "1,000", "1e3", "NaN", None, True, 0.5, "--"])
def test_malformed_numeric_literals_are_rejected(raw):
    with pytest.raises(MalformedInputError):
        parse_reported_number(raw, context="t")


def test_malformed_tables_are_rejected():
    with pytest.raises(MalformedInputError):
        kernel_stratum_counts([], STRATA_PARAMS)
    with pytest.raises(MalformedInputError):
        kernel_stratum_counts([(2, {"smin": "7", "smax": "15", "n": "605"})], STRATA_PARAMS)
    with pytest.raises(MalformedInputError):
        kernel_stratum_counts(_strata(("7", "15", "60.5", "4")), STRATA_PARAMS)
    with pytest.raises(MalformedInputError):
        kernel_stratum_counts([(2, MEIGS_STRATA[0][1]), (2, MEIGS_STRATA[1][1])], STRATA_PARAMS)
    with pytest.raises(MalformedInputError):
        kernel_ci_table(MEIGS_TABLE3 + [(5, dict(MEIGS_TABLE3[0][1]))], CI_PARAMS)  # duplicate entity
    with pytest.raises(MalformedInputError):
        kernel_ci_table(MEIGS_TABLE3, {k: v for k, v in CI_PARAMS.items() if k != "domain"})
    with pytest.raises(MalformedInputError):
        parse_count("3.0", context="t")


def test_text_anchors_must_be_exact_and_unique():
    with pytest.raises(MalformedInputError):
        locate_literals("value 0.50 and 0.50", "0.50", ("0.50",))  # anchor twice
    with pytest.raises(MalformedInputError):
        locate_literals("frequency 0.50", "frequency 0.50", ("0.5",))  # 0.5 must not match 0.50
    offset, (n,) = locate_literals("among the 2434 participants", "2434 participants", ("2434",))
    assert offset == 10 and n.value == 2434


def test_recipe_validation_rejects_unsafe_definitions():
    base = DEFAULT_RECIPES[0]
    kwargs = {f: getattr(base, f) for f in base.__dataclass_fields__}
    for override in (
        {"source_sha256": "XYZ"},
        {"kernel": "unknown_kernel"},
        {"source_file": "outputs/x.csv"},
        {"source_file": "Data/../secrets.csv"},
        {"methodological_gap": " "},
    ):
        with pytest.raises(RecipeValidationError):
            ReproductionRecipe(**{**kwargs, **override})
    with pytest.raises(RecipeValidationError):
        TextComparison(claim_uid="a" * 64, anchor="x", literals=("1", "2"), derived_keys=("k",), description="d")
    with pytest.raises(RecipeValidationError):
        validate_recipe_set((base, base))
    assert all(r.source_kind in (SOURCE_KIND_CSV, "phase4_claim_text") for r in DEFAULT_RECIPES)
