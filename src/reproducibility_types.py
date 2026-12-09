from dataclasses import dataclass, field
from enum import Enum


class ReproducibilityStatus(str, Enum):
    REPRODUCED = "REPRODUCED"
    NOT_REPRODUCED = "NOT_REPRODUCED"
    PARTIALLY_REPRODUCED = "PARTIALLY_REPRODUCED"
    NOT_ASSESSABLE = "NOT_ASSESSABLE"
    INVALID_INPUT = "INVALID_INPUT"
    STALE_INPUT = "STALE_INPUT"


class ReproducibilityDimension(str, Enum):
    COMPUTATIONAL = "computational"
    STATISTICAL = "statistical"
    DATA = "data"
    METHODOLOGICAL = "methodological"


@dataclass(frozen=True, slots=True)
class DimensionResult:
    dimension: ReproducibilityDimension
    status: ReproducibilityStatus
    explanation: str
    checks_performed: int = 0
    checks_passed: int = 0

    def __post_init__(self) -> None:
        if not self.explanation.strip():
            raise ValueError("explanation must not be empty")
        if self.checks_performed < 0 or self.checks_passed < 0:
            raise ValueError("check counts cannot be negative")
        if self.checks_passed > self.checks_performed:
            raise ValueError("checks_passed cannot exceed checks_performed")


@dataclass(frozen=True, slots=True)
class ReproducibilityResult:
    paper_id: str
    claim_uid: str
    status: ReproducibilityStatus
    dimensions: tuple[DimensionResult, ...] = field(default_factory=tuple)
    recipe_id: str | None = None
    source_sha256: str | None = None
    reasons: tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.paper_id.strip():
            raise ValueError("paper_id must not be empty")
        if not self.claim_uid.strip():
            raise ValueError("claim_uid must not be empty")
        if self.source_sha256 is not None:
            digest = self.source_sha256
            if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest.lower()):
                raise ValueError("source_sha256 must be a 64-character hexadecimal digest")
