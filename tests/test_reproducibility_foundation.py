import pytest

from src.reproducibility_types import (
    DimensionResult,
    ReproducibilityDimension,
    ReproducibilityResult,
    ReproducibilityStatus,
)
from src.tolerance_policy import (
    ToleranceMode,
    TolerancePolicy,
    compare_numeric,
)


def test_reproducibility_result_accepts_valid_claim():
    result = ReproducibilityResult(
        paper_id="paper_01",
        claim_uid="a" * 64,
        status=ReproducibilityStatus.NOT_ASSESSABLE,
    )
    assert result.status is ReproducibilityStatus.NOT_ASSESSABLE


def test_dimension_result_rejects_passed_count_above_total():
    with pytest.raises(ValueError):
        DimensionResult(
            dimension=ReproducibilityDimension.STATISTICAL,
            status=ReproducibilityStatus.REPRODUCED,
            explanation="Test",
            checks_performed=1,
            checks_passed=2,
        )


def test_result_rejects_invalid_source_hash():
    with pytest.raises(ValueError):
        ReproducibilityResult(
            paper_id="paper_01",
            claim_uid="claim_01",
            status=ReproducibilityStatus.NOT_ASSESSABLE,
            source_sha256="not-a-hash",
        )


def test_exact_policy_requires_exact_match():
    policy = TolerancePolicy(name="exact")
    assert compare_numeric(10, 10, policy).passed
    assert not compare_numeric(10, 10.000001, policy).passed


def test_absolute_relative_policy_accepts_within_tolerance():
    policy = TolerancePolicy(
        name="published_rounding",
        mode=ToleranceMode.ABSOLUTE_RELATIVE,
        absolute_tolerance=0.001,
        relative_tolerance=0.0,
    )
    result = compare_numeric(10.0, 10.0005, policy)
    assert result.passed
    assert result.allowed_error == pytest.approx(0.001)


def test_relative_tolerance_scales_with_value():
    policy = TolerancePolicy(
        name="relative_1_percent",
        mode=ToleranceMode.ABSOLUTE_RELATIVE,
        relative_tolerance=0.01,
    )
    assert compare_numeric(100, 100.5, policy).passed
    assert not compare_numeric(100, 102, policy).passed


def test_tolerance_policy_rejects_negative_tolerance():
    with pytest.raises(ValueError):
        TolerancePolicy(name="invalid", absolute_tolerance=-0.1)


def test_numeric_comparison_rejects_booleans():
    with pytest.raises(TypeError):
        compare_numeric(True, 1, TolerancePolicy(name="exact"))


def test_numeric_comparison_rejects_nan():
    with pytest.raises(ValueError):
        compare_numeric(float("nan"), 1, TolerancePolicy(name="exact"))


def test_result_rejects_empty_explanation():
    with pytest.raises(ValueError):
        DimensionResult(
            dimension=ReproducibilityDimension.DATA,
            status=ReproducibilityStatus.NOT_ASSESSABLE,
            explanation=" ",
        )
