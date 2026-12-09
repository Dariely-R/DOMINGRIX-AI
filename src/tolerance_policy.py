from dataclasses import dataclass
from enum import Enum
import math


class ToleranceMode(str, Enum):
    EXACT = "exact"
    ABSOLUTE_RELATIVE = "absolute_relative"


@dataclass(frozen=True, slots=True)
class TolerancePolicy:
    name: str
    mode: ToleranceMode = ToleranceMode.EXACT
    absolute_tolerance: float = 0.0
    relative_tolerance: float = 0.0

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("policy name must not be empty")
        if self.absolute_tolerance < 0 or self.relative_tolerance < 0:
            raise ValueError("tolerances cannot be negative")
        if not math.isfinite(self.absolute_tolerance):
            raise ValueError("absolute_tolerance must be finite")
        if not math.isfinite(self.relative_tolerance):
            raise ValueError("relative_tolerance must be finite")
        if self.mode is ToleranceMode.EXACT and (
            self.absolute_tolerance != 0 or self.relative_tolerance != 0
        ):
            raise ValueError("EXACT mode requires zero tolerances")


@dataclass(frozen=True, slots=True)
class NumericComparison:
    passed: bool
    expected: float
    observed: float
    absolute_error: float
    allowed_error: float
    policy_name: str


def compare_numeric(
    expected: int | float,
    observed: int | float,
    policy: TolerancePolicy,
) -> NumericComparison:
    if isinstance(expected, bool) or isinstance(observed, bool):
        raise TypeError("boolean values are not valid numeric observations")

    try:
        expected_value = float(expected)
        observed_value = float(observed)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError("expected and observed must be finite numbers") from exc

    if not math.isfinite(expected_value) or not math.isfinite(observed_value):
        raise ValueError("expected and observed must be finite numbers")

    error = abs(expected_value - observed_value)

    if policy.mode is ToleranceMode.EXACT:
        allowed = 0.0
    else:
        scale = max(abs(expected_value), abs(observed_value))
        allowed = max(
            policy.absolute_tolerance,
            policy.relative_tolerance * scale,
        )

    return NumericComparison(
        passed=error <= allowed,
        expected=expected_value,
        observed=observed_value,
        absolute_error=error,
        allowed_error=allowed,
        policy_name=policy.name,
    )
