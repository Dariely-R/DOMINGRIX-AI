"""Phase 5 Evidence Verification Engine for DOMINGRIX AI (Reliability-Hardened).

Matches extracted scientific claims against structured datasets, companion tables,
figure captions, and published corrections using memory-bounded on-demand retrieval,
atomic claim decomposition, full quantitative assertion-coverage enforcement,
non-circular semantic column matching, conservative statistical disambiguation,
and explainable categorical confidence.

Core scientific invariants:
- Final verdicts are strictly ``"Verified"``, ``"Contradicted"``, or ``"Cannot be assessed"``.
- Unchecked quantitative assertions can never hide inside a ``"Verified"`` unit or
  parent claim; verified sub-assertions are preserved as ``"Verified"`` atomic
  subclaims while the parent rolls up conservatively.
- Internal arithmetic consistency (``independence="internal_consistency"``,
  ``verification_scope="internal_arithmetic_consistency"``) is strictly separated
  from independent cross-artifact verification (``independence="independent_source"``).
- Three structured evidence-origin tiers are enforced:
  ``"original_underlying_data"`` (never auto-inferred without explicit manifest or
  profile declaration), ``"author_processed_data"``, and
  ``"published_table_or_figure_extract"``, while ``"manuscript_narrative"`` is
  tracked separately and can never verify an empirical claim.
- Executed calculations that disagree without proving falsity are classified as
  ``discrepancy_category="inconsistent_unexplained"`` (resolving to
  ``"Cannot be assessed"`` with an explicit non-falsification notice).
- Optional dataset profiles in ``config/starter_dataset_profiles.json`` are
  strictly gated by BOTH ``paper_id`` AND ``source_sha256``; unknown papers
  receive zero influence.
- Offline and deterministic: no paper-supplied code, no subprocesses, and no
  external AI APIs or API keys are executed.
"""

from __future__ import annotations

from collections import Counter
import csv
from dataclasses import dataclass, field
import itertools
import json
import math
from pathlib import Path
import re
from typing import Any, Protocol, runtime_checkable

from src.claim_extractor import (
    CATEGORY_HYPOTHESIS,
    CATEGORY_INTERPRETATION,
    ClaimExtractionConfig,
    ClaimProvenance,
    CollectionClaimsReport,
    PaperClaimsResult,
    SECTION_CORRECTION,
    SECTION_TABULAR_DATA,
    ScientificClaim,
    SearchableDatasetReference,
    extract_claims_for_collection,
)
from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
)
from src.document_reader import (
    ReaderConfig,
    STATUS_OK,
    TableRowRecord,
    TableSheetContent,
    iter_csv_rows,
    iter_xlsx_sheet_rows,
    read_document,
)

EVIDENCE_VERIFICATION_SCHEMA_VERSION = "1.1.0"
DEFAULT_PROFILES_REL_PATH = Path("config") / "starter_dataset_profiles.json"

# Mandatory Final Verdicts
VERDICT_VERIFIED = "Verified"
VERDICT_CONTRADICTED = "Contradicted"
VERDICT_CANNOT_BE_ASSESSED = "Cannot be assessed"

VALID_FINAL_VERDICTS: tuple[str, ...] = (
    VERDICT_VERIFIED,
    VERDICT_CONTRADICTED,
    VERDICT_CANNOT_BE_ASSESSED,
)

# Source types
SOURCE_TYPE_STRUCTURED_EVIDENCE = "structured_evidence"
SOURCE_TYPE_CORRECTION_NOTICE = "correction_notice"
SOURCE_TYPE_MANUSCRIPT_NARRATIVE = "manuscript_narrative"

VALID_SOURCE_TYPES: tuple[str, ...] = (
    SOURCE_TYPE_STRUCTURED_EVIDENCE,
    SOURCE_TYPE_CORRECTION_NOTICE,
    SOURCE_TYPE_MANUSCRIPT_NARRATIVE,
)

# Three mandatory structured evidence-origin tiers
ORIGIN_ORIGINAL_UNDERLYING_DATA = "original_underlying_data"
ORIGIN_AUTHOR_PROCESSED_DATA = "author_processed_data"
ORIGIN_PUBLISHED_TABLE_OR_FIGURE = "published_table_or_figure_extract"

STRUCTURED_EVIDENCE_ORIGINS: tuple[str, ...] = (
    ORIGIN_ORIGINAL_UNDERLYING_DATA,
    ORIGIN_AUTHOR_PROCESSED_DATA,
    ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
)

_ORIGIN_RANK: dict[str, int] = {
    ORIGIN_ORIGINAL_UNDERLYING_DATA: 3,
    ORIGIN_AUTHOR_PROCESSED_DATA: 2,
    ORIGIN_PUBLISHED_TABLE_OR_FIGURE: 1,
}

# Independence classification (separating self-table math from cross-artifact verification)
INDEPENDENCE_INDEPENDENT_SOURCE = "independent_source"
INDEPENDENCE_INTERNAL_CONSISTENCY = "internal_consistency"
INDEPENDENCE_NONE = "none"

VALID_INDEPENDENCE_MODES: tuple[str, ...] = (
    INDEPENDENCE_INDEPENDENT_SOURCE,
    INDEPENDENCE_INTERNAL_CONSISTENCY,
    INDEPENDENCE_NONE,
)

# Verification scopes
SCOPE_INDEPENDENT_RAW_DATA = "independent_raw_data_verification"
SCOPE_AUTHOR_PROCESSED_DATA = "author_processed_data_verification"
SCOPE_PUBLISHED_REPORT_CONSISTENCY = "published_report_consistency_verification"
SCOPE_INTERNAL_ARITHMETIC = "internal_arithmetic_consistency"
SCOPE_UNVERIFIED = "unverified"

VALID_VERIFICATION_SCOPES: tuple[str, ...] = (
    SCOPE_INDEPENDENT_RAW_DATA,
    SCOPE_AUTHOR_PROCESSED_DATA,
    SCOPE_PUBLISHED_REPORT_CONSISTENCY,
    SCOPE_INTERNAL_ARITHMETIC,
    SCOPE_UNVERIFIED,
)

# Evidence match strength
EVIDENCE_DIRECT = "direct_evidence"
EVIDENCE_INDIRECT = "indirect_evidence"
EVIDENCE_NONE = "no_evidence_found"

VALID_EVIDENCE_STRENGTHS: tuple[str, ...] = (
    EVIDENCE_DIRECT,
    EVIDENCE_INDIRECT,
    EVIDENCE_NONE,
)

# Explainable categorical confidence levels (no arbitrary numerical score)
CONFIDENCE_HIGH = "high"
CONFIDENCE_MODERATE = "moderate"
CONFIDENCE_LOW = "low"

VALID_CONFIDENCE_LEVELS: tuple[str, ...] = (
    CONFIDENCE_HIGH,
    CONFIDENCE_MODERATE,
    CONFIDENCE_LOW,
)

# Execution statuses
EXEC_EXECUTED_ON_DATA = "executed_on_data"
EXEC_TABLE_CROSS_CHECKED = "table_cross_checked"
EXEC_INTERNAL_ARITHMETIC = "internal_arithmetic_executed"
EXEC_PARTIALLY_EXECUTED = "partially_executed"
EXEC_NOT_EXECUTED = "not_executed"

# Discrepancy root-cause taxonomy
DISCREPANCY_NONE = "none"
DISCREPANCY_INCONSISTENT_UNEXPLAINED = "inconsistent_unexplained"
DISCREPANCY_EXTRACTION_ERROR = "extraction_or_parsing_error"
DISCREPANCY_METHODOLOGICAL_LIMITATION = "methodological_or_data_limitation"
DISCREPANCY_PUBLISHED_REPORTING = "published_reporting_inconsistency"
DISCREPANCY_SOURCE_DATA = "source_data_inconsistency"

VALID_DISCREPANCY_CATEGORIES: tuple[str, ...] = (
    DISCREPANCY_NONE,
    DISCREPANCY_INCONSISTENT_UNEXPLAINED,
    DISCREPANCY_EXTRACTION_ERROR,
    DISCREPANCY_METHODOLOGICAL_LIMITATION,
    DISCREPANCY_PUBLISHED_REPORTING,
    DISCREPANCY_SOURCE_DATA,
)

NON_FALSIFICATION_NOTICE = (
    "Executed calculation produced an unexplained numerical mismatch "
    "(inconsistent_unexplained); this result does not establish whether the "
    "scientific claim is true or false."
)

# Assessment gap reasons
GAP_MISSING_UNDERLYING_DATA = "missing_underlying_data"
GAP_PROSE_REPETITION_ONLY = "prose_repetition_only"
GAP_RELATED_TABLE_LACKS_VARIABLES = "related_table_lacks_required_variables"
GAP_ANALYSIS_NOT_REPRODUCIBLE = "analysis_not_reproducible_from_summary_data"
GAP_NON_EMPIRICAL_CLAIM = "non_empirical_interpretation_or_hypothesis"
GAP_EXTERNAL_LITERATURE = "external_literature_reference"
GAP_STATISTICAL_OR_DENOMINATOR_AMBIGUITY = "statistical_or_denominator_ambiguity"
GAP_COLUMN_AMBIGUITY = "ambiguous_candidate_columns"
GAP_AMBIGUOUS_OR_OCR_CORRUPTED = "ambiguous_or_ocr_corrupted_claim"
GAP_PARTIAL_COMPOUND_VERIFICATION = "compound_claim_partially_unverifiable"
GAP_UNCHECKED_QUANTITATIVE_ASSERTION = "unchecked_quantitative_assertion_present"
GAP_INCONSISTENT_UNEXPLAINED = "inconsistent_unexplained_calculation"
GAP_AFFECTED_BY_CORRECTION = "affected_by_published_correction"

GEMINI_VERIFICATION_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "candidate_alignments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "dataset_reference_id": {"type": "string"},
                    "filter_column": {"type": "string"},
                    "filter_value": {"type": "string"},
                    "target_metric_columns": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "rationale": {"type": "string"},
                },
                "required": [
                    "dataset_reference_id",
                    "target_metric_columns",
                    "rationale",
                ],
            },
        }
    },
    "required": ["candidate_alignments"],
}


@dataclass(frozen=True)
class VerificationConfig:
    """Configuration for Phase 5 evidence verification."""

    default_alpha: float = 0.05
    min_unreferenced_concordance_rows: int = 10
    min_referenced_concordance_rows: int = 3
    max_cached_small_table_rows: int = 200
    max_stream_scan_rows: int = 500_000
    project_root: Path | None = None
    manifest_csv_path: Path | None = None
    profiles_json_path: Path | None = None
    enable_dataset_profiles: bool = True


@dataclass
class EvidenceProvenance:
    """Exact coordinates and origin classification of a matched evidence item."""

    paper_id: str | None
    source_file: str
    source_sha256: str | None
    document_role: str
    source_type: str
    evidence_origin: str | None
    origin_classification_basis: str
    page_number: int | None = None
    section: str | None = None
    table_or_figure_id: str | None = None
    worksheet_or_object: str | None = None
    row_numbers: list[int] = field(default_factory=list)
    row_range: tuple[int, int] | None = None
    columns_used: list[str] = field(default_factory=list)
    excerpt_or_row_snapshot: str = ""

    def __post_init__(self) -> None:
        if self.source_type not in VALID_SOURCE_TYPES:
            raise ValueError(f"Invalid source_type: {self.source_type}")
        if self.source_type == SOURCE_TYPE_MANUSCRIPT_NARRATIVE:
            if self.evidence_origin is not None:
                raise ValueError(
                    "manuscript_narrative sources cannot carry a structured evidence_origin."
                )
        else:
            if self.evidence_origin not in STRUCTURED_EVIDENCE_ORIGINS:
                raise ValueError(
                    f"Structured/correction source must use one of {STRUCTURED_EVIDENCE_ORIGINS}; "
                    f"got {self.evidence_origin!r}"
                )

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "document_role": self.document_role,
            "source_type": self.source_type,
            "evidence_origin": self.evidence_origin,
            "origin_classification_basis": self.origin_classification_basis,
            "page_number": self.page_number,
            "section": self.section,
            "table_or_figure_id": self.table_or_figure_id,
            "worksheet_or_object": self.worksheet_or_object,
            "row_numbers": list(self.row_numbers),
            "row_range": list(self.row_range) if self.row_range is not None else None,
            "columns_used": list(self.columns_used),
            "excerpt_or_row_snapshot": self.excerpt_or_row_snapshot,
        }


@dataclass
class VerificationCheckRecord:
    """Transparent audit record of a single quantitative or qualitative check."""

    check_id: str
    modality: str  # "quantitative" | "qualitative"
    check_type: str
    procedure_executed: bool
    claimed_expression: str
    observed_or_computed_value: Any
    formula_or_rule: str
    passed: bool | None
    discrepancy_category: str = DISCREPANCY_NONE
    independence: str = INDEPENDENCE_INDEPENDENT_SOURCE
    covered_tokens: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    statistical_context: dict[str, Any] = field(default_factory=dict)
    explanation: str = ""

    def __post_init__(self) -> None:
        if self.modality not in ("quantitative", "qualitative"):
            raise ValueError(f"Invalid check modality: {self.modality}")
        if self.discrepancy_category not in VALID_DISCREPANCY_CATEGORIES:
            raise ValueError(
                f"Invalid discrepancy_category: {self.discrepancy_category}"
            )
        if self.independence not in VALID_INDEPENDENCE_MODES:
            raise ValueError(f"Invalid independence mode: {self.independence}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "modality": self.modality,
            "check_type": self.check_type,
            "procedure_executed": self.procedure_executed,
            "claimed_expression": self.claimed_expression,
            "observed_or_computed_value": self.observed_or_computed_value,
            "formula_or_rule": self.formula_or_rule,
            "passed": self.passed,
            "discrepancy_category": self.discrepancy_category,
            "independence": self.independence,
            "covered_tokens": list(self.covered_tokens),
            "assumptions": list(self.assumptions),
            "statistical_context": dict(self.statistical_context),
            "explanation": self.explanation,
        }


@dataclass
class ConfidenceAssessment:
    """Explainable attribute-based confidence level (no arbitrary numeric score)."""

    level: str
    highest_evidence_origin: str | None
    evidence_strength: str
    execution_status: str
    rationale_factors: list[str] = field(default_factory=list)
    limiting_factors: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.level not in VALID_CONFIDENCE_LEVELS:
            raise ValueError(f"Invalid confidence level: {self.level}")
        if self.evidence_strength not in VALID_EVIDENCE_STRENGTHS:
            raise ValueError(f"Invalid evidence_strength: {self.evidence_strength}")
        if (
            self.highest_evidence_origin is not None
            and self.highest_evidence_origin not in STRUCTURED_EVIDENCE_ORIGINS
        ):
            raise ValueError(
                f"Invalid highest_evidence_origin: {self.highest_evidence_origin}"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "level": self.level,
            "highest_evidence_origin": self.highest_evidence_origin,
            "evidence_strength": self.evidence_strength,
            "execution_status": self.execution_status,
            "rationale_factors": list(self.rationale_factors),
            "limiting_factors": list(self.limiting_factors),
        }


def derive_allowed_verification_scope(
    verdict: str,
    matched_evidence: list[EvidenceProvenance],
    independence: str = INDEPENDENCE_INDEPENDENT_SOURCE,
) -> str:
    """Derives the maximum scientifically defensible verification scope."""
    if verdict != VERDICT_VERIFIED:
        return SCOPE_UNVERIFIED

    if independence == INDEPENDENCE_INTERNAL_CONSISTENCY:
        return SCOPE_INTERNAL_ARITHMETIC

    if independence != INDEPENDENCE_INDEPENDENT_SOURCE:
        raise ValueError(
            "A 'Verified' verdict requires independence in "
            "{'independent_source', 'internal_consistency'}."
        )

    structured_origins = [
        ev.evidence_origin
        for ev in matched_evidence
        if ev.source_type
        in (SOURCE_TYPE_STRUCTURED_EVIDENCE, SOURCE_TYPE_CORRECTION_NOTICE)
        and ev.evidence_origin is not None
    ]
    if not structured_origins:
        raise ValueError(
            "A claim cannot be marked 'Verified' using manuscript_narrative alone "
            "or without structured/correction evidence."
        )

    best_origin = max(structured_origins, key=lambda o: _ORIGIN_RANK[o])
    if best_origin == ORIGIN_ORIGINAL_UNDERLYING_DATA:
        return SCOPE_INDEPENDENT_RAW_DATA
    if best_origin == ORIGIN_AUTHOR_PROCESSED_DATA:
        return SCOPE_AUTHOR_PROCESSED_DATA
    return SCOPE_PUBLISHED_REPORT_CONSISTENCY


def _validate_scope_and_independence(
    verdict: str,
    verification_scope: str,
    independence: str,
    matched_evidence: list[EvidenceProvenance],
    confidence_level: str,
) -> None:
    """Enforces scope, origin, and internal-consistency separation invariants."""
    if verdict not in VALID_FINAL_VERDICTS:
        raise ValueError(f"Invalid verdict: {verdict}")
    if verification_scope not in VALID_VERIFICATION_SCOPES:
        raise ValueError(f"Invalid verification_scope: {verification_scope}")
    if independence not in VALID_INDEPENDENCE_MODES:
        raise ValueError(f"Invalid independence: {independence}")

    if verdict != VERDICT_VERIFIED:
        if verification_scope != SCOPE_UNVERIFIED:
            raise ValueError(
                f"Non-verified verdict '{verdict}' must have verification_scope='unverified', "
                f"not '{verification_scope}'."
            )
        return

    if independence == INDEPENDENCE_INTERNAL_CONSISTENCY:
        if verification_scope != SCOPE_INTERNAL_ARITHMETIC:
            raise ValueError(
                "Internal consistency checks must never be labeled as independent "
                f"scientific verification; got scope '{verification_scope}'."
            )
        if confidence_level == CONFIDENCE_HIGH:
            raise ValueError(
                "Internal arithmetic consistency checks cannot receive 'high' confidence."
            )
        return

    allowed_scope = derive_allowed_verification_scope(
        verdict, matched_evidence, independence=independence
    )
    scope_rank = {
        SCOPE_UNVERIFIED: 0,
        SCOPE_INTERNAL_ARITHMETIC: 1,
        SCOPE_PUBLISHED_REPORT_CONSISTENCY: 2,
        SCOPE_AUTHOR_PROCESSED_DATA: 3,
        SCOPE_INDEPENDENT_RAW_DATA: 4,
    }
    if verification_scope in (SCOPE_UNVERIFIED, SCOPE_INTERNAL_ARITHMETIC):
        raise ValueError(
            "Independent Verified result must carry an external verification_scope."
        )
    if scope_rank[verification_scope] > scope_rank[allowed_scope]:
        raise ValueError(
            f"Overstated verification_scope '{verification_scope}' is not supported by "
            f"matched evidence (maximum allowed scope: '{allowed_scope}')."
        )
    if (
        verification_scope == SCOPE_PUBLISHED_REPORT_CONSISTENCY
        and confidence_level == CONFIDENCE_HIGH
    ):
        raise ValueError(
            "Claims verified solely against published_table_or_figure_extract "
            "cannot receive 'high' confidence."
        )


@dataclass
class AtomicClaimUnit:
    """Single independently testable sub-assertion decomposed from a parent claim."""

    unit_id: str
    parent_claim_id: str
    verbatim_clause: str
    parent_relative_char_span: tuple[int, int]
    assertion_modality: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit_id": self.unit_id,
            "parent_claim_id": self.parent_claim_id,
            "verbatim_clause": self.verbatim_clause,
            "parent_relative_char_span": list(self.parent_relative_char_span),
            "assertion_modality": self.assertion_modality,
        }


@dataclass
class AtomicVerificationResult:
    """Verification outcome for one atomic unit, preserved inside the parent result."""

    unit: AtomicClaimUnit
    verdict: str
    verification_scope: str
    evidence_strength: str
    confidence: ConfidenceAssessment
    reasoning: str
    independence: str = INDEPENDENCE_NONE
    assessment_gap_reason: str | None = None
    matched_evidence: list[EvidenceProvenance] = field(default_factory=list)
    checks: list[VerificationCheckRecord] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.verdict == VERDICT_VERIFIED and self.independence == INDEPENDENCE_NONE:
            self.independence = INDEPENDENCE_INDEPENDENT_SOURCE
        _validate_scope_and_independence(
            self.verdict,
            self.verification_scope,
            self.independence,
            self.matched_evidence,
            self.confidence.level,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "unit": self.unit.to_dict(),
            "verdict": self.verdict,
            "verification_scope": self.verification_scope,
            "independence": self.independence,
            "evidence_strength": self.evidence_strength,
            "assessment_gap_reason": self.assessment_gap_reason,
            "confidence": self.confidence.to_dict(),
            "reasoning": self.reasoning,
            "matched_evidence": [ev.to_dict() for ev in self.matched_evidence],
            "checks": [chk.to_dict() for chk in self.checks],
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
        }


@dataclass
class ClaimVerificationResult:
    """Full verification report for a parent ``ScientificClaim``."""

    claim_id: str
    claim_category: str
    verbatim_claim_text: str
    claim_provenance: ClaimProvenance
    is_decomposed: bool
    atomic_results: list[AtomicVerificationResult]
    verdict: str
    verification_scope: str
    evidence_strength: str
    confidence: ConfidenceAssessment
    reasoning_summary: str
    independence: str = INDEPENDENCE_NONE
    assessment_gap_reason: str | None = None
    matched_evidence: list[EvidenceProvenance] = field(default_factory=list)
    checks: list[VerificationCheckRecord] = field(default_factory=list)
    discrepancy_categories: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    limitations_and_assumptions: list[str] = field(default_factory=list)
    unavailable_data: list[str] = field(default_factory=list)
    uncertainty_flags: list[str] = field(default_factory=list)
    verifier_backend: str = "deterministic_v1"

    def __post_init__(self) -> None:
        if not self.atomic_results:
            raise ValueError(
                "ClaimVerificationResult must contain at least 1 atomic result."
            )
        if self.verdict == VERDICT_VERIFIED and self.independence == INDEPENDENCE_NONE:
            self.independence = INDEPENDENCE_INDEPENDENT_SOURCE
        _validate_scope_and_independence(
            self.verdict,
            self.verification_scope,
            self.independence,
            self.matched_evidence,
            self.confidence.level,
        )

    @property
    def atomic_verdict_counts(self) -> dict[str, int]:
        counts = Counter(u.verdict for u in self.atomic_results)
        return {v: counts.get(v, 0) for v in VALID_FINAL_VERDICTS}

    @property
    def verified_subclaim_ids(self) -> list[str]:
        return [
            u.unit.unit_id
            for u in self.atomic_results
            if u.verdict == VERDICT_VERIFIED
        ]

    @property
    def independently_verified_subclaim_ids(self) -> list[str]:
        return [
            u.unit.unit_id
            for u in self.atomic_results
            if u.verdict == VERDICT_VERIFIED
            and u.independence == INDEPENDENCE_INDEPENDENT_SOURCE
        ]

    @property
    def internal_consistency_subclaim_ids(self) -> list[str]:
        return [
            u.unit.unit_id
            for u in self.atomic_results
            if u.verdict == VERDICT_VERIFIED
            and u.independence == INDEPENDENCE_INTERNAL_CONSISTENCY
        ]

    @property
    def contradicted_subclaim_ids(self) -> list[str]:
        return [
            u.unit.unit_id
            for u in self.atomic_results
            if u.verdict == VERDICT_CONTRADICTED
        ]

    @property
    def unassessed_subclaim_ids(self) -> list[str]:
        return [
            u.unit.unit_id
            for u in self.atomic_results
            if u.verdict == VERDICT_CANNOT_BE_ASSESSED
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "claim_category": self.claim_category,
            "verbatim_claim_text": self.verbatim_claim_text,
            "claim_provenance": self.claim_provenance.to_dict(),
            "is_decomposed": self.is_decomposed,
            "verdict": self.verdict,
            "verification_scope": self.verification_scope,
            "independence": self.independence,
            "evidence_strength": self.evidence_strength,
            "assessment_gap_reason": self.assessment_gap_reason,
            "confidence": self.confidence.to_dict(),
            "atomic_verdict_counts": self.atomic_verdict_counts,
            "verified_subclaim_ids": self.verified_subclaim_ids,
            "independently_verified_subclaim_ids": self.independently_verified_subclaim_ids,
            "internal_consistency_subclaim_ids": self.internal_consistency_subclaim_ids,
            "contradicted_subclaim_ids": self.contradicted_subclaim_ids,
            "unassessed_subclaim_ids": self.unassessed_subclaim_ids,
            "atomic_results": [u.to_dict() for u in self.atomic_results],
            "matched_evidence": [ev.to_dict() for ev in self.matched_evidence],
            "checks": [chk.to_dict() for chk in self.checks],
            "discrepancy_categories": list(self.discrepancy_categories),
            "assumptions": list(self.assumptions),
            "reasoning_summary": self.reasoning_summary,
            "limitations_and_assumptions": list(self.limitations_and_assumptions),
            "unavailable_data": list(self.unavailable_data),
            "uncertainty_flags": list(self.uncertainty_flags),
            "verifier_backend": self.verifier_backend,
        }


@dataclass
class PaperVerificationReport:
    """Aggregated verification results for a single research paper."""

    paper_id: str
    results: list[ClaimVerificationResult] = field(default_factory=list)
    dataset_origins: dict[str, str] = field(default_factory=dict)

    def summary(self) -> dict[str, Any]:
        by_verdict = Counter(r.verdict for r in self.results)
        by_scope = Counter(r.verification_scope for r in self.results)
        by_ind = Counter(r.independence for r in self.results)
        by_strength = Counter(r.evidence_strength for r in self.results)
        by_conf = Counter(r.confidence.level for r in self.results)
        by_gap = Counter(
            r.assessment_gap_reason
            for r in self.results
            if r.assessment_gap_reason is not None
        )
        atomic_total = sum(len(r.atomic_results) for r in self.results)
        atomic_verified = sum(len(r.verified_subclaim_ids) for r in self.results)
        atomic_ind_verified = sum(
            len(r.independently_verified_subclaim_ids) for r in self.results
        )
        atomic_int_verified = sum(
            len(r.internal_consistency_subclaim_ids) for r in self.results
        )
        return {
            "total_claims": len(self.results),
            "total_atomic_units": atomic_total,
            "verified_atomic_units": atomic_verified,
            "independently_verified_atomic_units": atomic_ind_verified,
            "internal_consistency_atomic_units": atomic_int_verified,
            "decomposed_claims_count": sum(
                1 for r in self.results if r.is_decomposed
            ),
            "by_verdict": {v: by_verdict.get(v, 0) for v in VALID_FINAL_VERDICTS},
            "by_verification_scope": dict(sorted(by_scope.items())),
            "by_independence": dict(sorted(by_ind.items())),
            "by_evidence_strength": dict(sorted(by_strength.items())),
            "by_confidence_level": dict(sorted(by_conf.items())),
            "by_assessment_gap_reason": dict(sorted(by_gap.items())),
            "dataset_origins": dict(sorted(self.dataset_origins.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "summary": self.summary(),
            "results": [r.to_dict() for r in self.results],
        }


@dataclass
class CollectionVerificationReport:
    """Collection-wide Phase 5 verification report (deterministic payload)."""

    papers: list[PaperVerificationReport] = field(default_factory=list)
    verifier_backend: str = "deterministic_v1"

    def summary(self) -> dict[str, Any]:
        all_res = [r for p in self.papers for r in p.results]
        by_verdict = Counter(r.verdict for r in all_res)
        by_scope = Counter(r.verification_scope for r in all_res)
        by_ind = Counter(r.independence for r in all_res)
        by_strength = Counter(r.evidence_strength for r in all_res)
        by_conf = Counter(r.confidence.level for r in all_res)
        by_gap = Counter(
            r.assessment_gap_reason
            for r in all_res
            if r.assessment_gap_reason is not None
        )
        return {
            "total_papers": len(self.papers),
            "total_claims": len(all_res),
            "total_atomic_units": sum(len(r.atomic_results) for r in all_res),
            "total_verified_atomic_units": sum(
                len(r.verified_subclaim_ids) for r in all_res
            ),
            "total_independently_verified_atomic_units": sum(
                len(r.independently_verified_subclaim_ids) for r in all_res
            ),
            "total_internal_consistency_atomic_units": sum(
                len(r.internal_consistency_subclaim_ids) for r in all_res
            ),
            "by_verdict": {v: by_verdict.get(v, 0) for v in VALID_FINAL_VERDICTS},
            "by_verification_scope": dict(sorted(by_scope.items())),
            "by_independence": dict(sorted(by_ind.items())),
            "by_evidence_strength": dict(sorted(by_strength.items())),
            "by_confidence_level": dict(sorted(by_conf.items())),
            "by_assessment_gap_reason": dict(sorted(by_gap.items())),
            "by_paper": {p.paper_id: p.summary() for p in self.papers},
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": EVIDENCE_VERIFICATION_SCHEMA_VERSION,
            "verifier_backend": self.verifier_backend,
            "summary": self.summary(),
            "papers": [p.to_dict() for p in self.papers],
        }


@runtime_checkable
class EvidenceVerificationBackend(Protocol):
    """Pluggable backend protocol."""

    backend_name: str

    def verify_paper_claims(
        self,
        paper_claims: PaperClaimsResult,
        config: VerificationConfig,
    ) -> PaperVerificationReport:
        """Verifies all extracted claims for a single paper."""


# ---------------------------------------------------------------------------
# Strict SHA-256 + Paper-ID Gated Dataset Profile Registry
# ---------------------------------------------------------------------------

class DatasetProfileRegistry:
    """Loads optional dataset semantic profiles strictly gated by (paper_id, source_sha256)."""

    def __init__(self, profiles: list[dict[str, Any]] | None = None) -> None:
        self._index: dict[tuple[str, str, str | None], dict[str, Any]] = {}
        for entry in profiles or []:
            paper_id = entry.get("paper_id")
            sha256 = entry.get("source_sha256")
            worksheet = entry.get("worksheet_or_object")
            if (
                isinstance(paper_id, str)
                and paper_id.strip()
                and isinstance(sha256, str)
                and len(sha256.strip()) == 64
            ):
                key = (paper_id.strip(), sha256.strip().lower(), worksheet)
                self._index[key] = dict(entry)

    @classmethod
    def from_json_path(cls, path: Path) -> "DatasetProfileRegistry":
        if not path.is_file():
            return cls([])
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls([])
        entries = payload.get("profiles", [])
        return cls(entries if isinstance(entries, list) else [])

    def lookup(
        self, ds_ref: SearchableDatasetReference
    ) -> dict[str, Any] | None:
        """Returns a profile ONLY when paper_id, source_sha256, and worksheet match 100%."""
        if not ds_ref.paper_id or not ds_ref.source_sha256:
            return None
        key = (
            ds_ref.paper_id.strip(),
            ds_ref.source_sha256.strip().lower(),
            ds_ref.worksheet_or_object,
        )
        return self._index.get(key)


# ---------------------------------------------------------------------------
# Conservative Evidence-Origin Classification (Never Auto-Assigns Raw Data)
# ---------------------------------------------------------------------------

_MANIFEST_ORIGIN_MAP: dict[str, str] = {
    "extract from publication": ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    "published table": ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    "published figure": ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    "correction pdf": ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    "supplement pdf": ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    "author workbook": ORIGIN_AUTHOR_PROCESSED_DATA,
    "author supplementary table": ORIGIN_AUTHOR_PROCESSED_DATA,
    "processed study data": ORIGIN_AUTHOR_PROCESSED_DATA,
    "raw study data": ORIGIN_ORIGINAL_UNDERLYING_DATA,
    "raw data": ORIGIN_ORIGINAL_UNDERLYING_DATA,
    "original underlying data": ORIGIN_ORIGINAL_UNDERLYING_DATA,
    "participant-level data": ORIGIN_ORIGINAL_UNDERLYING_DATA,
}

_OBSERVATION_ID_COL_RE = re.compile(
    r"^(?:patient[_\s-]*id|sample[_\s-]*id|subject[_\s-]*id|participant[_\s-]*id|"
    r"trial[_\s-]*id|cell[_\s-]*id|barcode|specimen[_\s-]*id|observation[_\s-]*id)\b",
    re.IGNORECASE,
)


def load_manifest_origins(
    project_root: Path,
    manifest_csv_path: Path | None = None,
) -> dict[str, tuple[str, str]]:
    """Loads explicit ``relative_path -> (evidence_origin, basis)`` from a manifest CSV."""
    candidates: list[Path] = []
    if manifest_csv_path is not None:
        candidates.append(
            manifest_csv_path
            if manifest_csv_path.is_absolute()
            else (project_root / manifest_csv_path)
        )
    else:
        candidates.append(project_root / "sources.csv")
        candidates.append(project_root / DEFAULT_PAPERS_REL_DIR / "sources.csv")

    manifest = next((p for p in candidates if p.is_file()), None)
    if manifest is None:
        return {}

    manifest_dir = manifest.parent.resolve()
    mapping: dict[str, tuple[str, str]] = {}
    try:
        with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                rel_entry = (row.get("file") or "").strip().replace("\\", "/")
                mat_type = (row.get("material_type") or "").strip()
                mat_lower = mat_type.lower()
                if not rel_entry or mat_lower not in _MANIFEST_ORIGIN_MAP:
                    continue
                target_abs = (manifest_dir / rel_entry).resolve()
                try:
                    rel_to_root = target_abs.relative_to(project_root.resolve()).as_posix()
                except ValueError:
                    rel_to_root = rel_entry
                origin_val = _MANIFEST_ORIGIN_MAP[mat_lower]
                mapping[rel_to_root] = (
                    origin_val,
                    f"manifest_material_type:{mat_type}",
                )
    except OSError:
        return {}

    return mapping


def classify_dataset_origin(
    ds_ref: SearchableDatasetReference,
    manifest_origins: dict[str, tuple[str, str]],
    gated_profile: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Classifies structured evidence origin conservatively.

    ``original_underlying_data`` is NEVER inferred heuristically from filenames
    or column names; it requires an explicit manifest or SHA-256-gated profile.
    """
    if ds_ref.source_file in manifest_origins:
        return manifest_origins[ds_ref.source_file]

    if gated_profile is not None:
        prof_origin = gated_profile.get("evidence_origin")
        if prof_origin in STRUCTURED_EVIDENCE_ORIGINS:
            return prof_origin, f"gated_profile:{gated_profile.get('profile_id')}"

    fname_lower = Path(ds_ref.source_file).name.lower()
    if (
        any(tok in fname_lower for tok in ("table_", "figure_", "extract", "reported_"))
        and ds_ref.detected_format == "CSV"
        and not ds_ref.is_large_dataset
    ):
        has_obs_id = any(_OBSERVATION_ID_COL_RE.search(c) for c in ds_ref.columns)
        if not has_obs_id:
            return (
                ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
                "undeclared_compact_summary_table_default_published_extract",
            )

    return (
        ORIGIN_AUTHOR_PROCESSED_DATA,
        "origin_undeclared_default_author_processed",
    )


def _is_footnote_row(row: TableRowRecord, columns: list[str]) -> bool:
    non_empty = [
        (col, val)
        for col, val in row.values.items()
        if val is not None and str(val).strip() != ""
    ]
    if len(non_empty) == 1 and len(columns) >= 3:
        text_val = str(non_empty[0][1]).strip()
        if text_val.startswith(("*", "†", "‡", "Note:", "Notes:")):
            return True
    return False


# Strict categorical binary indicator vocabularies (numeric "1"/"0" excluded!)
_BINARY_POSITIVE_LABELS: frozenset[str] = frozenset(
    {"present", "yes", "positive", "concordant", "detected", "true", "pass", "succeeded"}
)
_BINARY_NEGATIVE_LABELS: frozenset[str] = frozenset(
    {
        "not detected",
        "absent",
        "no",
        "negative",
        "discordant",
        "undetected",
        "false",
        "fail",
        "failed",
        "none",
        "na",
        "n/a",
    }
)


@dataclass
class BinaryColumnStats:
    """Streaming summary of genuine categorical binary columns in a sheet."""

    total_rows: int
    valid_binary_columns: dict[str, int]  # col_name -> positive_count


class PaperEvidenceWorkspace:
    """Per-paper lazy cache & on-demand streamer."""

    def __init__(
        self,
        paper_claims: PaperClaimsResult,
        config: VerificationConfig,
        project_root: Path,
        manifest_origins: dict[str, tuple[str, str]],
        profile_registry: DatasetProfileRegistry,
    ) -> None:
        self.paper_id = paper_claims.paper_id
        self.paper_claims = paper_claims
        self.config = config
        self.project_root = project_root
        self.profile_registry = profile_registry
        self.dataset_refs: list[SearchableDatasetReference] = list(
            paper_claims.dataset_references
        )
        self.dataset_by_id: dict[str, SearchableDatasetReference] = {
            d.reference_id: d for d in self.dataset_refs
        }
        self.profiles_by_id: dict[str, dict[str, Any] | None] = {
            d.reference_id: profile_registry.lookup(d) for d in self.dataset_refs
        }
        self.dataset_origins: dict[str, tuple[str, str]] = {
            d.reference_id: classify_dataset_origin(
                d, manifest_origins, self.profiles_by_id[d.reference_id]
            )
            for d in self.dataset_refs
        }
        self._small_table_cache: dict[str, list[TableRowRecord]] = {}
        self._rda_doc_cache: dict[str, dict[str, TableSheetContent]] = {}
        self._binary_stats_cache: dict[str, BinaryColumnStats] = {}
        self._distinct_col_cache: dict[tuple[str, str], int] = {}
        self._sheet_head_cache: dict[str, list[TableRowRecord]] = {}

        self.correction_claims: list[ScientificClaim] = [
            c
            for c in paper_claims.claims
            if c.provenance.document_role == "correction"
            or c.provenance.section == SECTION_CORRECTION
        ]
        self.prose_claims: list[ScientificClaim] = [
            c
            for c in paper_claims.claims
            if c.provenance.section != SECTION_TABULAR_DATA
            and c.provenance.document_role != "correction"
        ]

    def iter_dataset_rows(
        self, ds_ref: SearchableDatasetReference
    ) -> list[TableRowRecord] | Any:
        if ds_ref.reference_id in self._small_table_cache:
            return self._small_table_cache[ds_ref.reference_id]

        abs_path = self.project_root / ds_ref.source_file
        fmt = ds_ref.detected_format

        if fmt in ("CSV", "TSV") and not ds_ref.is_large_dataset:
            rows = [
                r
                for r in iter_csv_rows(abs_path)
                if not _is_footnote_row(r, ds_ref.columns)
            ]
            if len(rows) <= self.config.max_cached_small_table_rows:
                self._small_table_cache[ds_ref.reference_id] = rows
            return rows

        if fmt in ("CSV", "TSV"):
            return (
                r
                for r in iter_csv_rows(abs_path)
                if not _is_footnote_row(r, ds_ref.columns)
            )

        if fmt == "XLSX" and ds_ref.worksheet_or_object is not None:
            if not ds_ref.is_large_dataset:
                rows = [
                    r
                    for r in iter_xlsx_sheet_rows(
                        abs_path, ds_ref.worksheet_or_object
                    )
                    if not _is_footnote_row(r, ds_ref.columns)
                ]
                if len(rows) <= self.config.max_cached_small_table_rows:
                    self._small_table_cache[ds_ref.reference_id] = rows
                return rows
            return (
                r
                for r in iter_xlsx_sheet_rows(abs_path, ds_ref.worksheet_or_object)
                if not _is_footnote_row(r, ds_ref.columns)
            )

        if fmt == "RDA":
            if ds_ref.source_file not in self._rda_doc_cache:
                read_res = read_document(
                    abs_path,
                    config=ReaderConfig(
                        max_rows_per_table=5_000,
                        project_root=self.project_root,
                    ),
                    paper_id=self.paper_id,
                )
                self._rda_doc_cache[ds_ref.source_file] = {
                    t.sheet_name or "": t for t in read_res.tables
                }
            sheet_obj = self._rda_doc_cache[ds_ref.source_file].get(
                ds_ref.worksheet_or_object or ""
            )
            return list(sheet_obj.rows) if sheet_obj is not None else []

        read_res = read_document(
            abs_path,
            config=ReaderConfig(
                max_rows_per_table=self.config.max_stream_scan_rows,
                project_root=self.project_root,
            ),
            paper_id=self.paper_id,
        )
        if read_res.status != STATUS_OK:
            return []
        for table in read_res.tables:
            if (
                ds_ref.worksheet_or_object is None
                or table.sheet_name == ds_ref.worksheet_or_object
            ):
                rows = [
                    r
                    for r in table.rows
                    if not _is_footnote_row(r, ds_ref.columns)
                ]
                if len(rows) <= self.config.max_cached_small_table_rows:
                    self._small_table_cache[ds_ref.reference_id] = rows
                return rows
        return []

    def get_head_rows(
        self, ds_ref: SearchableDatasetReference, limit: int = 25
    ) -> list[TableRowRecord]:
        if ds_ref.reference_id not in self._sheet_head_cache:
            self._sheet_head_cache[ds_ref.reference_id] = list(
                itertools.islice(self.iter_dataset_rows(ds_ref), limit)
            )
        return self._sheet_head_cache[ds_ref.reference_id]

    def get_binary_column_stats(
        self, ds_ref: SearchableDatasetReference
    ) -> BinaryColumnStats:
        """Streams a dataset once, accepting ONLY pure categorical binary columns (rejecting numeric 1/0)."""
        if ds_ref.reference_id in self._binary_stats_cache:
            return self._binary_stats_cache[ds_ref.reference_id]

        profile = self.profiles_by_id.get(ds_ref.reference_id) or {}
        prof_bin_cols = (
            profile.get("roles", {}).get("binary_indicator_columns", {})
            if isinstance(profile.get("roles"), dict)
            else {}
        )

        total_rows = 0
        pos_counts: dict[str, int] = {col: 0 for col in ds_ref.columns}
        non_empty_counts: dict[str, int] = {col: 0 for col in ds_ref.columns}
        disqualified: set[str] = set()

        for row in self.iter_dataset_rows(ds_ref):
            total_rows += 1
            for col in ds_ref.columns:
                if col in disqualified:
                    continue
                raw_val = row.values.get(col)
                if raw_val is None:
                    continue
                # Reject numeric types (int/float) unless actual Python bool
                if isinstance(raw_val, (int, float)) and not isinstance(
                    raw_val, bool
                ):
                    disqualified.add(col)
                    continue
                val_s = str(raw_val).strip().lower()
                if not val_s:
                    continue
                non_empty_counts[col] += 1

                if col in prof_bin_cols:
                    pos_set = {
                        s.lower()
                        for s in prof_bin_cols[col].get("positive_values", [])
                    }
                    neg_set = {
                        s.lower()
                        for s in prof_bin_cols[col].get("negative_values", [])
                    }
                    if val_s in pos_set:
                        pos_counts[col] += 1
                    elif val_s not in neg_set:
                        disqualified.add(col)
                else:
                    if val_s in _BINARY_POSITIVE_LABELS:
                        pos_counts[col] += 1
                    elif val_s not in _BINARY_NEGATIVE_LABELS:
                        disqualified.add(col)

        valid_cols = {
            col: cnt
            for col, cnt in pos_counts.items()
            if col not in disqualified and non_empty_counts[col] > 0 and cnt > 0
        }
        stats = BinaryColumnStats(
            total_rows=total_rows, valid_binary_columns=valid_cols
        )
        self._binary_stats_cache[ds_ref.reference_id] = stats
        return stats

    def get_distinct_non_empty_count(
        self, ds_ref: SearchableDatasetReference, column_name: str
    ) -> int:
        key = (ds_ref.reference_id, column_name)
        if key in self._distinct_col_cache:
            return self._distinct_col_cache[key]
        seen = {
            str(r.values.get(column_name)).strip()
            for r in self.iter_dataset_rows(ds_ref)
            if r.values.get(column_name) is not None
            and str(r.values.get(column_name)).strip() != ""
        }
        count = len(seen)
        self._distinct_col_cache[key] = count
        return count

    def build_evidence_provenance(
        self,
        ds_ref: SearchableDatasetReference,
        row_numbers: list[int],
        columns_used: list[str],
        snapshot: str,
        row_range: tuple[int, int] | None = None,
    ) -> EvidenceProvenance:
        origin, basis = self.dataset_origins[ds_ref.reference_id]
        return EvidenceProvenance(
            paper_id=self.paper_id,
            source_file=ds_ref.source_file,
            source_sha256=ds_ref.source_sha256,
            document_role="data",
            source_type=SOURCE_TYPE_STRUCTURED_EVIDENCE,
            evidence_origin=origin,
            origin_classification_basis=basis,
            page_number=None,
            section=SECTION_TABULAR_DATA,
            table_or_figure_id=ds_ref.inferred_artifact_id,
            worksheet_or_object=ds_ref.worksheet_or_object,
            row_numbers=row_numbers,
            row_range=row_range,
            columns_used=columns_used,
            excerpt_or_row_snapshot=snapshot[:500],
        )


# ---------------------------------------------------------------------------
# Quantitative Parsing, Assertion Coverage, and Atomic Decomposition
# ---------------------------------------------------------------------------

_NUMBER_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9_])([+-]?\d[\d,]*(?:\.\d+)?(?:\s*(?:e|E|\u00d7\s*10)\s*[\u2212+-]?\d+)?)\s*(%)?"
)
_FRACTION_STR_RE = re.compile(r"^\s*(\d+)\s*/\s*(\d+)\s*$")
_CONCORDANCE_PROSE_RE = re.compile(
    r"\b(?P<k>\d[\d,]*)\s*\(\s*(?P<pct>\d+(?:\.\d+)?)\s*%\s*\)\s+of\s+(?:these\s+|the\s+)?(?P<n>\d[\d,]*)\s+"
    r"(?P<noun>[A-Za-z][A-Za-z_-]*)",
    re.IGNORECASE,
)
_SUBJECT_COUNT_PROSE_RE = re.compile(
    r"\b(?P<n>\d[\d,]*)\s+(?:individuals|subjects|donors|participants|patients)\b|\bn\s*=\s*(?P<n_eq>\d[\d,]*)\b",
    re.IGNORECASE,
)
_DIRECTION_INCREASE_RE = re.compile(
    r"\b(?:improved\s+significantly|increased|higher\s+than|greater\s+than|longer\s+overall\s+survival|longer\s+survival|outperformed|exceeded)\b",
    re.IGNORECASE,
)
_DIRECTION_DECREASE_RE = re.compile(
    r"\b(?:decreased|lower\s+than|reduced|shorter\s+survival|fewer\s+than|declined)\b",
    re.IGNORECASE,
)
_DIRECTION_NULL_RE = re.compile(
    r"\b(?:did\s+not\s+(?:significantly\s+)?improve|no\s+(?:statistically\s+)?significant\s+(?:difference|improvement|change)|was\s+not\s+statistically\s+significant|unchanged)\b",
    re.IGNORECASE,
)
_SUPERLATIVE_MAX_RE = re.compile(
    r"\b(?:most\s+frequently\s+(?:altered|mutated)|highest\s+(?:sensitivity|accuracy|frequency|incidence|rate))\b",
    re.IGNORECASE,
)

# Running journal header prefix regex (syntactic only — never bans numeric values globally!)
_JOURNAL_HEADER_PREFIX_RE = re.compile(
    r"^.*?\b\d+\s*;\s*\d+\s+www\.[A-Za-z0-9.-]+\s+[A-Za-z]+\s+\d{1,2},\s*(?:19|20)\d{2}\s+\d+\s+",
    re.IGNORECASE,
)

# Multi-panel caption boundary (e.g., "a, Phenotypic clustering... b, Progressive changes...")
_PANEL_SPLIT_RE = re.compile(r"(?<=[.)])\s+(?=[b-h],\s+[A-Z])")

# Trailing statistical test parenthetical (e.g., "(Z = 2.44, P = 0.014)")
_TRAILING_STAT_TEST_RE = re.compile(
    r"(?P<sep>\s*[\(;]\s*)(?P<stat>(?:[ZzTtFf\u03c7]|chi-square|log-rank)\s*=\s*[^.;)]+(?:,\s*[Pp]\s*[<=>]\s*[^.;)]+)?\)?\.?)\s*$"
)

_COORDINATE_SPLIT_RE = re.compile(
    r"(?:;\s+|,\s+(?:and|whereas|while|but)\s+(?=(?:the\s+|in\s+|for\s+|among\s+|a\s+|an\s+|we\s+|relative\s+|median\s+|mean\s+|sensitivity\s+|specificity\s+|accuracy\s+|discrimination\s+|c\s+statistic|latency\s+|energy\s+|p\s*[<=>])))",
    re.IGNORECASE,
)


def _extract_evidential_numeric_tokens(clause: str) -> list[str]:
    """Extracts quantitative tokens in ``clause`` that represent empirical claims.

    Syntactically excludes ONLY:
    - Running bibliographic header lines (e.g., ``vol;issue www... Month Day, Year Page``)
    - Confidence-level labels (e.g., ``95%`` immediately preceding ``CI`` / ``confidence interval``)
    - Artifact identifiers (``Table 2``, ``Figure 1B``, ``Fig. 2``, ``Table S7``, ``Eq. 3``)
    - Mathematical base notation (``log2(...)``, ``log10(...)``)

    Never excludes real domain quantities like ``20``, ``21``, ``359``, ``2008``, or ``95% accuracy``!
    """
    cleaned_clause = _JOURNAL_HEADER_PREFIX_RE.sub("", clause)

    # Mask non-evidential syntactic spans with spaces of identical length
    masked = cleaned_clause
    non_evidential_patterns = (
        r"\b(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?s?|Tables?|Panels?|Eq(?:uation)?s?|Sections?)\.?\s*S?\d+[A-Za-z]?",
        r"\b95%\s*(?:CI|confidence\s+intervals?)\b",
        r"\blog(?:2|10)\s*\(",
        r"\[\d+(?:\s*[,\u2013-]\s*\d+)*\]",
    )
    for pat in non_evidential_patterns:
        masked = re.sub(
            pat,
            lambda m: " " * len(m.group(0)),
            masked,
            flags=re.IGNORECASE,
        )

    tokens: list[str] = []
    for match in _NUMBER_TOKEN_RE.finditer(masked):
        num_s = match.group(1).strip()
        pct_s = match.group(2) or ""
        # Check if immediately followed by "-year" / "-month" duration modifier vs pure count
        end_pos = match.end()
        tail = cleaned_clause[end_pos : end_pos + 10].lower()
        if tail.startswith(("-year", " year")):
            tokens.append(f"{num_s}-year")
        else:
            tokens.append(f"{num_s}{pct_s}")
    return tokens


def _token_matches_covered(ev_token: str, covered_tokens: list[str]) -> bool:
    norm_ev = ev_token.replace(",", "").strip().lower()
    ev_float = _to_float(norm_ev) if not norm_ev.endswith("-year") else None
    for cov in covered_tokens:
        norm_cov = str(cov).replace(",", "").strip().lower()
        if norm_ev == norm_cov:
            return True
        if not norm_ev.endswith("-year") and not norm_cov.endswith("-year"):
            # Match percentage state strictly (% vs non-%)
            if norm_ev.endswith("%") == norm_cov.endswith("%"):
                cov_float = _to_float(norm_cov)
                if (
                    ev_float is not None
                    and cov_float is not None
                    and abs(ev_float - cov_float) <= 1e-9
                ):
                    return True
    return False


def _decimal_places_and_half_ulp(raw_num_str: str) -> tuple[int, float]:
    cleaned = raw_num_str.strip().replace(",", "").rstrip("%")
    if "e" in cleaned.lower() or "\u00d710" in cleaned or "\u00d7 10" in cleaned:
        mantissa_match = re.match(r"^[+-]?(\d+(?:\.(\d+))?)", cleaned)
        exp_val = _to_float(cleaned)
        if mantissa_match and exp_val is not None and exp_val != 0.0:
            dec = len(mantissa_match.group(2) or "")
            order = math.floor(math.log10(abs(exp_val)))
            return dec, 0.5 * (10.0 ** (order - dec)) + abs(exp_val) * 1e-9
        return 6, 1e-9
    if "." in cleaned:
        decimals = len(cleaned.split(".", 1)[1])
        return decimals, 0.5 * (10.0 ** (-decimals)) + 1e-9
    return 0, 0.5 + 1e-9


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        if math.isnan(float(val)) or math.isinf(float(val)):
            return None
        return float(val)
    s = str(val).strip().replace(",", "").replace("−", "-")
    if not s or s in ("--", "NA", "N/A", "null", "None"):
        return None
    if s.startswith(("<", ">", "≤", "≥")):
        s = s[1:].strip()
    if s.endswith("%"):
        s = s[:-1].strip()
    s = re.sub(r"\s*\u00d7\s*10\s*([+-]?\d+)", r"e\1", s)
    try:
        out = float(s)
        return None if (math.isnan(out) or math.isinf(out)) else out
    except ValueError:
        return None


def _normalize_artifact_token(label: str | None) -> str:
    if not label:
        return ""
    s = label.lower().replace("_", " ").replace(".", " ")
    s = re.sub(r"\bfig(?:ure)?s?\b", "figure", s)
    s = re.sub(
        r"\bsupplementary\s+table\s+0*(\d+[a-z]?)\b",
        r"supplementary table \1",
        s,
    )
    s = re.sub(r"\btable\s+s0*(\d+[a-z]?)\b", r"table s\1", s)
    s = re.sub(r"\b(table|figure)\s+0*(\d+[a-z]?)\b", r"\1 \2", s)
    return " ".join(s.split())


def _artifacts_match(ref_a: str | None, ref_b: str | None) -> bool:
    na = _normalize_artifact_token(ref_a)
    nb = _normalize_artifact_token(ref_b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    na_alt = na.replace("supplementary table ", "table s")
    nb_alt = nb.replace("supplementary table ", "table s")
    if na_alt == nb_alt:
        return True
    if na_alt.startswith(nb_alt) or nb_alt.startswith(na_alt):
        tail = (
            na_alt[len(nb_alt) :]
            if len(na_alt) > len(nb_alt)
            else nb_alt[len(na_alt) :]
        )
        if len(tail) == 1 and tail.isalpha():
            return True
    return False


def decompose_claim_into_atomic_units(
    claim: ScientificClaim,
) -> list[AtomicClaimUnit]:
    """Splits compound prose, multi-panel captions, and trailing stat tests into atomic units."""
    text = claim.verbatim_text
    if claim.provenance.section in (SECTION_TABULAR_DATA, SECTION_CORRECTION):
        return [_make_atomic_unit(claim.claim_id, 1, text, 0, len(text))]

    if claim.category in (CATEGORY_HYPOTHESIS, CATEGORY_INTERPRETATION):
        return [
            AtomicClaimUnit(
                unit_id=f"{claim.claim_id}::U01",
                parent_claim_id=claim.claim_id,
                verbatim_clause=text,
                parent_relative_char_span=(0, len(text)),
                assertion_modality="non_empirical",
            )
        ]

    # Step 1: Split multi-panel captions (e.g., "a, ... b, ...")
    panel_spans: list[tuple[int, int]] = []
    cursor = 0
    for pm in _PANEL_SPLIT_RE.finditer(text):
        panel_spans.append((cursor, pm.start()))
        cursor = pm.end()
    panel_spans.append((cursor, len(text)))

    # Step 2: Within each span, split top-level coordinate clauses and trailing stat tests
    raw_spans: list[tuple[int, int]] = []
    for p_start, p_end in panel_spans:
        sub = text[p_start:p_end]

        # Check trailing statistical test parenthetical e.g. "(Z = 2.44, P = 0.014)"
        stat_m = _TRAILING_STAT_TEST_RE.search(sub)
        stat_tail_span: tuple[int, int] | None = None
        active_end = len(sub)
        if stat_m and stat_m.start() >= 25:
            active_end = stat_m.start()
            stat_tail_span = (
                p_start + stat_m.start("stat"),
                p_start + stat_m.end("stat"),
            )

        active_sub = sub[:active_end]
        local_cursor = 0
        for cm in _COORDINATE_SPLIT_RE.finditer(active_sub):
            m_start, m_end = cm.span()
            depth = sum(1 for c in active_sub[:m_start] if c in "([") - sum(
                1 for c in active_sub[:m_start] if c in ")]"
            )
            if depth == 0 and (m_start - local_cursor) >= 20 and (len(active_sub) - m_end) >= 18:
                raw_spans.append((p_start + local_cursor, p_start + m_start))
                local_cursor = m_end

        if local_cursor < len(active_sub):
            raw_spans.append((p_start + local_cursor, p_start + len(active_sub)))

        if stat_tail_span is not None:
            raw_spans.append(stat_tail_span)

    units: list[AtomicClaimUnit] = []
    for s_idx, e_idx in raw_spans:
        while s_idx < e_idx and text[s_idx].isspace():
            s_idx += 1
        while e_idx > s_idx and text[e_idx - 1].isspace():
            e_idx -= 1
        if e_idx > s_idx:
            units.append(
                _make_atomic_unit(
                    claim.claim_id, len(units) + 1, text[s_idx:e_idx], s_idx, e_idx
                )
            )

    return units if units else [_make_atomic_unit(claim.claim_id, 1, text, 0, len(text))]


def _make_atomic_unit(
    claim_id: str,
    unit_num: int,
    clause: str,
    start: int,
    end: int,
) -> AtomicClaimUnit:
    has_num = bool(_extract_evidential_numeric_tokens(clause))
    has_qual = bool(
        _DIRECTION_INCREASE_RE.search(clause)
        or _DIRECTION_DECREASE_RE.search(clause)
        or _DIRECTION_NULL_RE.search(clause)
        or _SUPERLATIVE_MAX_RE.search(clause)
    )
    modality = (
        "mixed"
        if (has_num and has_qual)
        else "quantitative"
        if has_num
        else "qualitative"
        if has_qual
        else "non_empirical"
    )
    return AtomicClaimUnit(
        unit_id=f"{claim_id}::U{unit_num:02d}",
        parent_claim_id=claim_id,
        verbatim_clause=clause,
        parent_relative_char_span=(start, end),
        assertion_modality=modality,
    )


def _build_confidence(
    *,
    verdict: str,
    independence: str,
    evidence_list: list[EvidenceProvenance],
    evidence_strength: str,
    execution_status: str,
    has_ocr_or_ambiguity: bool = False,
    extra_rationale: list[str] | None = None,
    extra_limits: list[str] | None = None,
) -> ConfidenceAssessment:
    structured_origins = [
        ev.evidence_origin
        for ev in evidence_list
        if ev.source_type
        in (SOURCE_TYPE_STRUCTURED_EVIDENCE, SOURCE_TYPE_CORRECTION_NOTICE)
        and ev.evidence_origin is not None
    ]
    highest_origin = (
        max(structured_origins, key=lambda o: _ORIGIN_RANK[o])
        if structured_origins
        else None
    )

    rationale = list(extra_rationale or [])
    limits = list(extra_limits or [])

    if has_ocr_or_ambiguity:
        limits.append(
            "Residual text/OCR or column/denominator ambiguity limits confidence to low."
        )
        return ConfidenceAssessment(
            level=CONFIDENCE_LOW,
            highest_evidence_origin=highest_origin,
            evidence_strength=evidence_strength,
            execution_status=execution_status,
            rationale_factors=rationale,
            limiting_factors=limits,
        )

    if verdict == VERDICT_VERIFIED and independence == INDEPENDENCE_INTERNAL_CONSISTENCY:
        rationale.append("Internal mathematical relation within table verified.")
        limits.append(
            "Capped at moderate: internal table consistency only, not independent-source verification."
        )
        return ConfidenceAssessment(
            level=CONFIDENCE_MODERATE,
            highest_evidence_origin=highest_origin,
            evidence_strength=evidence_strength,
            execution_status=execution_status,
            rationale_factors=rationale,
            limiting_factors=limits,
        )

    if verdict in (VERDICT_VERIFIED, VERDICT_CONTRADICTED):
        if (
            highest_origin
            in (ORIGIN_ORIGINAL_UNDERLYING_DATA, ORIGIN_AUTHOR_PROCESSED_DATA)
            and execution_status == EXEC_EXECUTED_ON_DATA
        ):
            rationale.append(
                f"Direct computation executed against {highest_origin}."
            )
            level = CONFIDENCE_HIGH
        elif any(
            ev.source_type == SOURCE_TYPE_CORRECTION_NOTICE for ev in evidence_list
        ):
            rationale.append(
                "Explicit published journal/author correction notice matched."
            )
            level = (
                CONFIDENCE_MODERATE
                if verdict == VERDICT_VERIFIED
                else CONFIDENCE_HIGH
            )
        else:
            rationale.append(
                "Cross-checked against published_table_or_figure_extract."
            )
            limits.append(
                "Capped at moderate: checked against published table/figure extract rather than primary raw data."
            )
            level = CONFIDENCE_MODERATE
    else:
        if (
            evidence_strength == EVIDENCE_NONE
            and execution_status == EXEC_NOT_EXECUTED
            and any("prose" in r.lower() for r in rationale)
        ):
            level = CONFIDENCE_LOW
        else:
            level = CONFIDENCE_MODERATE

    return ConfidenceAssessment(
        level=level,
        highest_evidence_origin=highest_origin,
        evidence_strength=evidence_strength,
        execution_status=execution_status,
        rationale_factors=rationale,
        limiting_factors=limits,
    )


# ---------------------------------------------------------------------------
# Deterministic Verification Engine (Zero Hardcoded Starter-Paper Cues)
# ---------------------------------------------------------------------------

class DeterministicVerificationBackend:
    """Offline, domain-general scientific evidence verification engine."""

    backend_name: str = "deterministic_v1"

    def verify_paper_claims(
        self,
        paper_claims: PaperClaimsResult,
        config: VerificationConfig,
    ) -> PaperVerificationReport:
        project_root = (config.project_root or DEFAULT_PROJECT_ROOT).resolve()
        manifest_origins = load_manifest_origins(
            project_root, config.manifest_csv_path
        )
        if config.enable_dataset_profiles:
            prof_path = config.profiles_json_path or (
                DEFAULT_PROJECT_ROOT / DEFAULT_PROFILES_REL_PATH
            )
            profile_registry = DatasetProfileRegistry.from_json_path(prof_path)
        else:
            profile_registry = DatasetProfileRegistry([])

        workspace = PaperEvidenceWorkspace(
            paper_claims=paper_claims,
            config=config,
            project_root=project_root,
            manifest_origins=manifest_origins,
            profile_registry=profile_registry,
        )

        report = PaperVerificationReport(
            paper_id=paper_claims.paper_id,
            dataset_origins={
                ds.source_file
                + (
                    f"::{ds.worksheet_or_object}"
                    if ds.worksheet_or_object
                    else ""
                ): workspace.dataset_origins[ds.reference_id][0]
                for ds in workspace.dataset_refs
            },
        )

        for claim in paper_claims.claims:
            report.results.append(
                self.verify_single_claim(claim, workspace, config)
            )

        return report

    def verify_single_claim(
        self,
        claim: ScientificClaim,
        workspace: PaperEvidenceWorkspace,
        config: VerificationConfig,
    ) -> ClaimVerificationResult:
        if claim.provenance.section == SECTION_TABULAR_DATA:
            atomic_list, unavailable = self._verify_tabular_row_claim(
                claim, workspace, config
            )
            return self._rollup_parent_result(claim, atomic_list, unavailable)

        if (
            claim.provenance.document_role == "correction"
            or claim.provenance.section == SECTION_CORRECTION
        ):
            unit = decompose_claim_into_atomic_units(claim)[0]
            atomic_res = self._verify_correction_claim(claim, unit)
            return self._rollup_parent_result(claim, [atomic_res], [])

        if claim.category in (CATEGORY_HYPOTHESIS, CATEGORY_INTERPRETATION):
            unit = decompose_claim_into_atomic_units(claim)[0]
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[],
                evidence_strength=EVIDENCE_NONE,
                execution_status=EXEC_NOT_EXECUTED,
                extra_rationale=[
                    f"Claim is classified as '{claim.category}', representing conceptual reasoning rather than an empirical measurement."
                ],
            )
            atomic_res = AtomicVerificationResult(
                unit=unit,
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                verification_scope=SCOPE_UNVERIFIED,
                independence=INDEPENDENCE_NONE,
                evidence_strength=EVIDENCE_NONE,
                assessment_gap_reason=GAP_NON_EMPIRICAL_CLAIM,
                confidence=conf,
                reasoning=(
                    f"Conceptual {claim.category} statement cannot be proven or refuted "
                    "by tabular data lookup alone."
                ),
            )
            return self._rollup_parent_result(claim, [atomic_res], [])

        units = decompose_claim_into_atomic_units(claim)
        atomic_results: list[AtomicVerificationResult] = []
        unavailable_all: list[str] = []

        for unit in units:
            unit_outcomes, unavail = self._verify_prose_atomic_unit(
                claim, unit, workspace, config
            )
            atomic_results.extend(unit_outcomes)
            for item in unavail:
                if item not in unavailable_all:
                    unavailable_all.append(item)

        # Re-number split atomic unit IDs sequentially if assertion-coverage split occurred
        for idx, a_res in enumerate(atomic_results, start=1):
            a_res.unit.unit_id = f"{claim.claim_id}::U{idx:02d}"

        return self._rollup_parent_result(claim, atomic_results, unavailable_all)

    # ------------------------------------------------------------------
    # Tabular Summary Row Verification (Separating Internal vs Independent)
    # ------------------------------------------------------------------
    def _verify_tabular_row_claim(
        self,
        claim: ScientificClaim,
        workspace: PaperEvidenceWorkspace,
        config: VerificationConfig,
    ) -> tuple[list[AtomicVerificationResult], list[str]]:
        base_unit = decompose_claim_into_atomic_units(claim)[0]
        ds_id = claim.provenance.dataset_reference_id
        ds_ref = workspace.dataset_by_id.get(ds_id or "")
        if ds_ref is None:
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[],
                evidence_strength=EVIDENCE_NONE,
                execution_status=EXEC_NOT_EXECUTED,
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=base_unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_NONE,
                        assessment_gap_reason=GAP_MISSING_UNDERLYING_DATA,
                        confidence=conf,
                        reasoning="Dataset reference for tabular row could not be resolved.",
                    )
                ],
                [],
            )

        rows = list(workspace.iter_dataset_rows(ds_ref))
        target_row = next(
            (r for r in rows if r.row_number == claim.provenance.row_number),
            None,
        )
        if target_row is None:
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[],
                evidence_strength=EVIDENCE_NONE,
                execution_status=EXEC_NOT_EXECUTED,
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=base_unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_NONE,
                        assessment_gap_reason=GAP_MISSING_UNDERLYING_DATA,
                        confidence=conf,
                        reasoning="Target row number not found in dataset.",
                    )
                ],
                [],
            )

        profile = workspace.profiles_by_id.get(ds_ref.reference_id) or {}
        roles = profile.get("roles", {}) if isinstance(profile.get("roles"), dict) else {}
        vals = target_row.values

        independent_checks: list[VerificationCheckRecord] = []
        independent_evidence: list[EvidenceProvenance] = []
        internal_checks: list[VerificationCheckRecord] = []
        assumptions: list[str] = list(profile.get("assumption_notes", []))
        limitations: list[str] = []
        unavailable: list[str] = []
        independently_verified_cols: set[str] = set()
        internally_checked_cols: set[str] = set()

        # 1. Generic or profile-declared Fraction (k/N) -> Percentage (%) internal checks
        frac_pairs: list[tuple[str, str]] = []
        if "fraction_percentage_pairs" in roles:
            frac_pairs = [
                (pair[0], pair[1])
                for pair in roles["fraction_percentage_pairs"]
                if len(pair) == 2
            ]
        else:
            for col_name, cell_val in vals.items():
                if cell_val is not None and _FRACTION_STR_RE.match(str(cell_val)):
                    stem = re.sub(r"_(?:tumor_)?count$", "", col_name)
                    pct_col = next(
                        (
                            c
                            for c in ds_ref.columns
                            if c != col_name
                            and c.startswith(stem)
                            and ("pct" in c.lower() or "percent" in c.lower())
                        ),
                        None,
                    )
                    if pct_col:
                        frac_pairs.append((col_name, pct_col))

        for frac_col, pct_col in frac_pairs:
            fm = _FRACTION_STR_RE.match(str(vals.get(frac_col) or ""))
            stated_pct = _to_float(vals.get(pct_col))
            if fm and stated_pct is not None:
                k_int, n_int = int(fm.group(1)), int(fm.group(2))
                if n_int > 0:
                    computed_pct = (k_int / n_int) * 100.0
                    _, tol = _decimal_places_and_half_ulp(str(vals.get(pct_col)))
                    passed = abs(computed_pct - stated_pct) <= tol
                    internally_checked_cols.update({frac_col, pct_col})
                    internal_checks.append(
                        VerificationCheckRecord(
                            check_id=f"{claim.claim_id}::INT-{len(internal_checks)+1:02d}",
                            modality="quantitative",
                            check_type="fraction_to_percentage",
                            procedure_executed=True,
                            claimed_expression=f"{frac_col}={k_int}/{n_int} -> {pct_col}={stated_pct}%",
                            observed_or_computed_value=round(computed_pct, 4),
                            formula_or_rule=f"abs(({k_int}/{n_int})*100 - {stated_pct}) <= {round(tol, 4)}",
                            passed=passed,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if passed
                                else DISCREPANCY_PUBLISHED_REPORTING
                            ),
                            independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                            statistical_context={
                                "numerator": k_int,
                                "denominator": n_int,
                                "rounding_tolerance": round(tol, 6),
                            },
                            explanation=f"Internal ratio check: {k_int}/{n_int} = {computed_pct:.2f}% vs {stated_pct}%.",
                        )
                    )

        # 2. Declarative Cross-Dataset Count Verification (strictly profile-driven, zero hardcoded paper literals)
        entity_col = roles.get("entity_column")
        entity_val = str(vals.get(entity_col) or "").strip() if entity_col else ""
        for link in roles.get("cross_dataset_count_links", []):
            target_sha = str(link.get("target_sha256") or "").lower()
            target_ws = link.get("target_worksheet_or_object")
            companion_ref = next(
                (
                    d
                    for d in workspace.dataset_refs
                    if (d.source_sha256 or "").lower() == target_sha
                    and d.worksheet_or_object == target_ws
                ),
                None,
            )
            if companion_ref is None or not entity_val:
                continue

            comp_rows = list(workspace.iter_dataset_rows(companion_ref))
            t_ent_col = link["target_entity_column"]
            delim = link.get("target_entity_delimiter")
            t_type_col = link["target_type_column"]
            t_sample_col = link["target_sample_column"]
            req_denom = int(link["required_denominator"])

            matching_events = []
            for r in comp_rows:
                raw_ent = str(r.values.get(t_ent_col) or "")
                base_ent = raw_ent.split(delim, 1)[0] if delim else raw_ent
                if base_ent == entity_val:
                    matching_events.append(r)

            matched_cols_here: list[str] = []
            for src_col, evt_code in link.get("column_event_map", {}).items():
                fm = _FRACTION_STR_RE.match(str(vals.get(src_col) or ""))
                if not fm:
                    continue
                claimed_k, denom = int(fm.group(1)), int(fm.group(2))
                if denom == req_denom:
                    observed_k = len(
                        {
                            str(r.values.get(t_sample_col))
                            for r in matching_events
                            if str(r.values.get(t_type_col)) == evt_code
                        }
                    )
                    passed = observed_k == claimed_k
                    matched_cols_here.append(src_col)
                    if passed:
                        independently_verified_cols.add(src_col)
                    independent_checks.append(
                        VerificationCheckRecord(
                            check_id=f"{claim.claim_id}::IND-{len(independent_checks)+1:02d}",
                            modality="quantitative",
                            check_type="cross_dataset_event_count",
                            procedure_executed=True,
                            claimed_expression=f"{entity_val} {src_col}={claimed_k}/{denom}",
                            observed_or_computed_value=observed_k,
                            formula_or_rule=(
                                f"count_distinct({t_sample_col} where {t_ent_col}=='{entity_val}' "
                                f"and {t_type_col}=='{evt_code}') == {claimed_k}"
                            ),
                            passed=passed,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if passed
                                else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                            ),
                            independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                            statistical_context={
                                "denominator": denom,
                                "group_definition": link.get("subgroup_label", ""),
                            },
                            explanation=(
                                f"Cross-checked {entity_val} ({evt_code}) against companion dataset "
                                f"'{companion_ref.worksheet_or_object or Path(companion_ref.source_file).name}': "
                                f"observed {observed_k}, reported {claimed_k}."
                            ),
                        )
                    )
                else:
                    note = link.get("unmatched_denominator_note")
                    if note and note not in limitations:
                        limitations.append(note)

            if matched_cols_here:
                independent_evidence.append(
                    workspace.build_evidence_provenance(
                        companion_ref,
                        row_numbers=[r.row_number for r in matching_events[:20]],
                        columns_used=[t_ent_col, t_type_col, t_sample_col],
                        snapshot=f"Matched {len(matching_events)} event rows for {entity_val}",
                    )
                )

        # 3. Generic Confidence-Interval Bracket Consistency
        ci_pairs = roles.get("ci_pairs")
        if not ci_pairs:
            ci_pairs = []
            for col in ds_ref.columns:
                if "lower" in col.lower():
                    suffix = re.sub(r"^.*?lower", "", col, flags=re.IGNORECASE)
                    upper_c = next(
                        (
                            c
                            for c in ds_ref.columns
                            if "upper" in c.lower() and c.lower().endswith(suffix.lower())
                        ),
                        None,
                    )
                    est_c = next(
                        (
                            c
                            for c in ds_ref.columns
                            if c not in (col, upper_c)
                            and "lower" not in c.lower()
                            and "upper" not in c.lower()
                            and "p_val" not in c.lower()
                            and (not suffix or c.lower().endswith(suffix.lower()))
                            and _to_float(vals.get(c)) is not None
                        ),
                        None,
                    )
                    if upper_c and est_c:
                        ci_pairs.append(
                            {"estimate": est_c, "lower": col, "upper": upper_c}
                        )

        for pair in ci_pairs:
            est_c, low_c, high_c = pair["estimate"], pair["lower"], pair["upper"]
            est_v, low_v, high_v = (
                _to_float(vals.get(est_c)),
                _to_float(vals.get(low_c)),
                _to_float(vals.get(high_c)),
            )
            if est_v is not None and low_v is not None and high_v is not None:
                bounds = pair.get("domain_bounds")
                in_domain = (
                    (bounds[0] <= est_v <= bounds[1])
                    if isinstance(bounds, list) and len(bounds) == 2
                    else True
                )
                passed = (low_v <= est_v <= high_v) and in_domain
                internally_checked_cols.update({low_c, high_c})
                internal_checks.append(
                    VerificationCheckRecord(
                        check_id=f"{claim.claim_id}::INT-{len(internal_checks)+1:02d}",
                        modality="quantitative",
                        check_type="confidence_interval_consistency",
                        procedure_executed=True,
                        claimed_expression=f"{est_c}={est_v} [{low_v}, {high_v}]",
                        observed_or_computed_value=[low_v, est_v, high_v],
                        formula_or_rule="ci_lower <= point_estimate <= ci_upper",
                        passed=passed,
                        discrepancy_category=(
                            DISCREPANCY_NONE
                            if passed
                            else DISCREPANCY_PUBLISHED_REPORTING
                        ),
                        independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                        explanation=f"Internal CI check: [{low_v}, {high_v}] brackets {est_c}={est_v}.",
                    )
                )

        # 4. Multiple-Testing Bonferroni Check (with mandatory explicit family-size assumption!)
        raw_p_col = roles.get("raw_p_column") or next(
            (c for c in ds_ref.columns if c.lower() in ("p-val", "p_val", "pval", "p_value")),
            None,
        )
        bonf_col = roles.get("adjusted_p_column") or next(
            (c for c in ds_ref.columns if "bonferroni" in c.lower()),
            None,
        )
        if raw_p_col and bonf_col and raw_p_col in vals and bonf_col in vals:
            raw_p = _to_float(vals.get(raw_p_col))
            bonf_p = _to_float(vals.get(bonf_col))
            m_tests = len(rows)
            if raw_p is not None and bonf_p is not None and m_tests >= 2:
                expected_bonf = min(1.0, raw_p * m_tests)
                rel_tol = max(abs(expected_bonf) * 1e-5, 1e-12)
                passed = abs(expected_bonf - bonf_p) <= rel_tol
                bonf_assumption = (
                    assumptions[0]
                    if assumptions
                    else (
                        f"Bonferroni family-size assumption: m={m_tests} inferred from table row count; "
                        "table metadata does not independently declare the hypothesis family size."
                    )
                )
                if bonf_assumption not in assumptions:
                    assumptions.append(bonf_assumption)
                internally_checked_cols.add(bonf_col)
                internal_checks.append(
                    VerificationCheckRecord(
                        check_id=f"{claim.claim_id}::INT-{len(internal_checks)+1:02d}",
                        modality="quantitative",
                        check_type="multiple_comparison_bonferroni_check",
                        procedure_executed=True,
                        claimed_expression=f"{raw_p_col}={raw_p} -> {bonf_col}={bonf_p} (assumed m={m_tests})",
                        observed_or_computed_value=expected_bonf,
                        formula_or_rule=f"min(1.0, p_val * {m_tests}) == bonferroni_pval",
                        passed=passed,
                        discrepancy_category=(
                            DISCREPANCY_NONE
                            if passed
                            else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                        ),
                        independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                        assumptions=[bonf_assumption],
                        statistical_context={
                            "assumed_num_hypotheses_m": m_tests,
                            "adjustment": "Bonferroni",
                        },
                        explanation=(
                            f"Internal Bonferroni relation holds for m={m_tests} rows "
                            f"({expected_bonf:.6g} vs {bonf_p:.6g})."
                        ),
                    )
                )

        # 5. Compositional / Simplex Sum Check across rows
        # Only treat *_frequency columns as a probability simplex across rows when explicitly
        # declared in roles["frequency_columns"] OR when the primary row-key column represents
        # mutually exclusive categories of one distribution (e.g., allele/genotype/category),
        # never when rows represent separate cohorts/groups (e.g., cases vs controls).
        key_col_lower = ds_ref.columns[0].lower() if ds_ref.columns else ""
        is_compositional_row_axis = any(
            tok in key_col_lower
            for tok in ("allele", "genotype", "category", "class", "outcome", "type")
        ) and not any(
            tok in key_col_lower
            for tok in ("group", "cohort", "population", "arm", "study", "patient")
        )
        freq_cols = roles.get("frequency_columns") or (
            [
                c
                for c in ds_ref.columns
                if c.lower().endswith("_frequency") and len(rows) >= 2
            ]
            if is_compositional_row_axis
            else []
        )
        if freq_cols and len(rows) >= 2:
            for f_col in freq_cols:
                col_vals = [_to_float(r.values.get(f_col)) for r in rows]
                if all(v is not None for v in col_vals):
                    raw_strs = [str(r.values.get(f_col)) for r in rows]
                    ulps = [_decimal_places_and_half_ulp(s)[1] for s in raw_strs]
                    tol = sum(ulps) + 1e-6
                    total_freq = sum(v for v in col_vals if v is not None)
                    passed = abs(total_freq - 1.0) <= tol
                    internally_checked_cols.add(f_col)
                    internal_checks.append(
                        VerificationCheckRecord(
                            check_id=f"{claim.claim_id}::INT-{len(internal_checks)+1:02d}",
                            modality="quantitative",
                            check_type="probability_simplex_sum",
                            procedure_executed=True,
                            claimed_expression=f"sum({f_col}) across {len(rows)} categories == 1.0",
                            observed_or_computed_value=round(total_freq, 4),
                            formula_or_rule=f"abs(sum({f_col}) - 1.0) <= {round(tol, 4)}",
                            passed=passed,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if passed
                                else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                            ),
                            independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                            statistical_context={"rounding_tolerance": round(tol, 4)},
                            explanation=(
                                f"Internal simplex sum across {len(rows)} categories in '{f_col}' = {total_freq:.2f} "
                                f"(tolerance ±{tol:.3f})."
                            ),
                        )
                    )

        # 6. Event Count <= At-Risk Count Bound Check
        at_risk_col = roles.get("at_risk_column") or next(
            (c for c in ds_ref.columns if "at_risk" in c.lower()), None
        )
        event_col = roles.get("event_count_column") or next(
            (c for c in ds_ref.columns if "incident" in c.lower() or "events" in c.lower()),
            None,
        )
        if at_risk_col and event_col:
            n_risk = _to_float(vals.get(at_risk_col))
            k_evt = _to_float(vals.get(event_col))
            if n_risk is not None and k_evt is not None and n_risk > 0:
                passed = 0.0 <= k_evt <= n_risk
                internally_checked_cols.update({at_risk_col, event_col})
                internal_checks.append(
                    VerificationCheckRecord(
                        check_id=f"{claim.claim_id}::INT-{len(internal_checks)+1:02d}",
                        modality="quantitative",
                        check_type="count_bound_consistency",
                        procedure_executed=True,
                        claimed_expression=f"0 <= {event_col} ({int(k_evt)}) <= {at_risk_col} ({int(n_risk)})",
                        observed_or_computed_value=[int(k_evt), int(n_risk)],
                        formula_or_rule="0 <= event_count <= at_risk_count",
                        passed=passed,
                        discrepancy_category=(
                            DISCREPANCY_NONE
                            if passed
                            else DISCREPANCY_PUBLISHED_REPORTING
                        ),
                        independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                        explanation=f"Internal count bound check: 0 <= {int(k_evt)} <= {int(n_risk)}.",
                    )
                )

        self_ev = workspace.build_evidence_provenance(
            ds_ref,
            row_numbers=[target_row.row_number],
            columns_used=list(ds_ref.columns[:8]),
            snapshot=claim.verbatim_text,
        )

        # Identify unchecked primary quantitative columns in this row!
        # Self-row arithmetic (e.g., CI bounds or Bonferroni multiplication) NEVER verifies the underlying point estimates/z-scores/p-values!
        identifier_cols = {
            ds_ref.columns[0],
            entity_col or "",
            roles.get("score_min_column") or "",
            roles.get("score_max_column") or "",
        }
        unchecked_primary_cols: list[str] = []
        for col in ds_ref.columns:
            if col in identifier_cols or vals.get(col) is None:
                continue
            if col in independently_verified_cols:
                continue
            # A percentage column whose numerator/denominator was independently verified is also independently verified!
            matching_frac = next(
                (fc for fc, pc in frac_pairs if pc == col and fc in independently_verified_cols),
                None,
            )
            if matching_frac is not None:
                continue
            if _to_float(vals.get(col)) is not None or _FRACTION_STR_RE.match(
                str(vals.get(col))
            ):
                unchecked_primary_cols.append(col)

        out_units: list[AtomicVerificationResult] = []

        # Emit preserved subclaim 1: Independently verified cross-dataset checks (if any)
        if independent_checks:
            ind_failed = [c for c in independent_checks if c.passed is False]
            if any(
                c.discrepancy_category == DISCREPANCY_INCONSISTENT_UNEXPLAINED
                for c in ind_failed
            ):
                ind_verdict = VERDICT_CANNOT_BE_ASSESSED
                ind_scope = SCOPE_UNVERIFIED
                ind_gap: str | None = GAP_INCONSISTENT_UNEXPLAINED
                ind_reason = f"{NON_FALSIFICATION_NOTICE} " + " ".join(
                    c.explanation for c in independent_checks
                )
            elif ind_failed:
                ind_verdict = VERDICT_CONTRADICTED
                ind_scope = SCOPE_UNVERIFIED
                ind_gap = None
                ind_reason = " ".join(c.explanation for c in independent_checks)
            else:
                ind_verdict = VERDICT_VERIFIED
                ind_scope = derive_allowed_verification_scope(
                    VERDICT_VERIFIED,
                    independent_evidence,
                    independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                )
                ind_gap = None
                ind_reason = " ".join(c.explanation for c in independent_checks)

            ind_clause = "; ".join(
                f"{c}={vals.get(c)}"
                for c in ds_ref.columns
                if c in independently_verified_cols or c == entity_col
            )
            ind_unit = AtomicClaimUnit(
                unit_id=f"{claim.claim_id}::U{len(out_units)+1:02d}",
                parent_claim_id=claim.claim_id,
                verbatim_clause=ind_clause or claim.verbatim_text,
                parent_relative_char_span=(0, len(claim.verbatim_text)),
                assertion_modality="quantitative",
            )
            ind_conf = _build_confidence(
                verdict=ind_verdict,
                independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                evidence_list=independent_evidence,
                evidence_strength=EVIDENCE_DIRECT,
                execution_status=EXEC_EXECUTED_ON_DATA,
            )
            out_units.append(
                AtomicVerificationResult(
                    unit=ind_unit,
                    verdict=ind_verdict,
                    verification_scope=ind_scope,
                    independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                    evidence_strength=EVIDENCE_DIRECT,
                    assessment_gap_reason=ind_gap,
                    matched_evidence=independent_evidence,
                    checks=independent_checks,
                    confidence=ind_conf,
                    reasoning=ind_reason,
                    assumptions=assumptions,
                    limitations=limitations,
                )
            )

        # Emit preserved subclaim 2: Internal arithmetic consistency checks (if any)
        if internal_checks:
            hard_int_fail = [
                c
                for c in internal_checks
                if c.passed is False
                and c.discrepancy_category == DISCREPANCY_PUBLISHED_REPORTING
            ]
            unexp_int_fail = [
                c
                for c in internal_checks
                if c.passed is False
                and c.discrepancy_category == DISCREPANCY_INCONSISTENT_UNEXPLAINED
            ]
            if hard_int_fail:
                int_verdict = VERDICT_CONTRADICTED
                int_scope = SCOPE_UNVERIFIED
                int_gap = None
            elif unexp_int_fail:
                int_verdict = VERDICT_CANNOT_BE_ASSESSED
                int_scope = SCOPE_UNVERIFIED
                int_gap = GAP_INCONSISTENT_UNEXPLAINED
            else:
                int_verdict = VERDICT_VERIFIED
                int_scope = SCOPE_INTERNAL_ARITHMETIC
                int_gap = None

            int_clause = "; ".join(
                f"{c}={vals.get(c)}"
                for c in ds_ref.columns
                if c in internally_checked_cols or c == ds_ref.columns[0]
            )
            int_unit = AtomicClaimUnit(
                unit_id=f"{claim.claim_id}::U{len(out_units)+1:02d}",
                parent_claim_id=claim.claim_id,
                verbatim_clause=int_clause or claim.verbatim_text,
                parent_relative_char_span=(0, len(claim.verbatim_text)),
                assertion_modality="quantitative",
            )
            int_conf = _build_confidence(
                verdict=int_verdict,
                independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                evidence_list=[self_ev],
                evidence_strength=EVIDENCE_DIRECT,
                execution_status=EXEC_INTERNAL_ARITHMETIC,
            )
            int_reason = (
                (f"{NON_FALSIFICATION_NOTICE} " if unexp_int_fail else "")
                + " ".join(c.explanation for c in internal_checks)
            )
            out_units.append(
                AtomicVerificationResult(
                    unit=int_unit,
                    verdict=int_verdict,
                    verification_scope=int_scope,
                    independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                    evidence_strength=EVIDENCE_DIRECT,
                    assessment_gap_reason=int_gap,
                    matched_evidence=[self_ev],
                    checks=internal_checks,
                    confidence=int_conf,
                    reasoning=int_reason,
                    assumptions=assumptions,
                    limitations=limitations
                    + [
                        "Internal table arithmetic check only; does not independently verify primary measurements from raw study data."
                    ],
                )
            )

        # Emit subclaim 3: Unchecked primary empirical/model columns in the row (ensuring self-row checks never make the parent claim look independently Verified!)
        if unchecked_primary_cols or not out_units:
            un_clause = "; ".join(
                f"{c}={vals.get(c)}" for c in unchecked_primary_cols
            ) or claim.verbatim_text
            un_unit = AtomicClaimUnit(
                unit_id=f"{claim.claim_id}::U{len(out_units)+1:02d}",
                parent_claim_id=claim.claim_id,
                verbatim_clause=un_clause,
                parent_relative_char_span=(0, len(claim.verbatim_text)),
                assertion_modality="quantitative",
            )
            unavailable.append(
                f"Primary observations or model covariates required to independently recompute ({', '.join(unchecked_primary_cols[:5])}) are not present."
            )
            un_conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[self_ev],
                evidence_strength=EVIDENCE_INDIRECT,
                execution_status=EXEC_NOT_EXECUTED,
                extra_rationale=[
                    "Self-referencing a table row's reported point estimates without independent raw observations does not constitute independent scientific verification."
                ],
            )
            out_units.append(
                AtomicVerificationResult(
                    unit=un_unit,
                    verdict=VERDICT_CANNOT_BE_ASSESSED,
                    verification_scope=SCOPE_UNVERIFIED,
                    independence=INDEPENDENCE_NONE,
                    evidence_strength=EVIDENCE_INDIRECT,
                    assessment_gap_reason=GAP_ANALYSIS_NOT_REPRODUCIBLE,
                    matched_evidence=[self_ev],
                    confidence=un_conf,
                    reasoning=(
                        f"Reported table values ({', '.join(unchecked_primary_cols[:5])}) cannot be independently "
                        "re-derived without raw observation-level study inputs."
                    ),
                    assumptions=assumptions,
                    limitations=limitations,
                )
            )

        return out_units, unavailable

    # ------------------------------------------------------------------
    # Generic Conservative Correction / Erratum Handling
    # ------------------------------------------------------------------
    def _verify_correction_claim(
        self,
        claim: ScientificClaim,
        unit: AtomicClaimUnit,
    ) -> AtomicVerificationResult:
        ev = EvidenceProvenance(
            paper_id=claim.provenance.paper_id,
            source_file=claim.provenance.source_file,
            source_sha256=claim.provenance.source_sha256,
            document_role="correction",
            source_type=SOURCE_TYPE_CORRECTION_NOTICE,
            evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            origin_classification_basis="official_published_correction_pdf",
            page_number=claim.provenance.page_number,
            section=SECTION_CORRECTION,
            table_or_figure_id=claim.provenance.table_or_figure_id,
            excerpt_or_row_snapshot=claim.display_excerpt[:350],
        )
        conf = _build_confidence(
            verdict=VERDICT_CANNOT_BE_ASSESSED,
            independence=INDEPENDENCE_NONE,
            evidence_list=[ev],
            evidence_strength=EVIDENCE_INDIRECT,
            execution_status=EXEC_NOT_EXECUTED,
            extra_rationale=[
                "Authoritative erratum recorded; original pre-correction artifact is not separately stored for independent comparison."
            ],
        )
        return AtomicVerificationResult(
            unit=unit,
            verdict=VERDICT_CANNOT_BE_ASSESSED,
            verification_scope=SCOPE_UNVERIFIED,
            independence=INDEPENDENCE_NONE,
            evidence_strength=EVIDENCE_INDIRECT,
            assessment_gap_reason=GAP_MISSING_UNDERLYING_DATA,
            matched_evidence=[ev],
            confidence=conf,
            reasoning=(
                "Recorded authoritative correction notice; pre-correction source version "
                "is not separately available for independent diff verification."
            ),
        )

    def _check_against_corrections(
        self,
        claim: ScientificClaim,
        unit: AtomicClaimUnit,
        clause: str,
        workspace: PaperEvidenceWorkspace,
    ) -> AtomicVerificationResult | None:
        """Generic erratum check: contradicts ONLY when the superseded erroneous value is asserted."""
        if not workspace.correction_claims:
            return None

        clause_lower = clause.lower()
        for corr in workspace.correction_claims:
            corr_text = corr.display_excerpt
            corr_lower = corr_text.lower()

            # 1. Extract explicit "should read/have been <NEW> instead of <OLD>" pairs
            repl_m = re.search(
                r"should\s+(?:read|have\s+been)\s+[‘'\"`]?([^\s‘'\"`,.;]+)[’'\"`]?\s+instead\s+of\s+[‘'\"`]?([^\s‘'\"`,.;]+)[’'\"`]?",
                corr_text,
                flags=re.IGNORECASE,
            )
            # 2. Extract entity identifiers mentioned in the correction (e.g., rs\d+, quoted identifiers, Figure X Panel Y)
            entities = re.findall(r"\brs\d+\b", corr_text, flags=re.IGNORECASE)
            panel_m = re.search(
                r"\b(Figure\s+\d+[A-Za-z]?,\s*Panel\s+[A-Za-z]|Figure\s+\d+[A-Za-z])\b",
                corr_text,
                flags=re.IGNORECASE,
            )

            if repl_m:
                new_val, old_val = repl_m.group(1), repl_m.group(2)
                if old_val.lower() in clause_lower:
                    return self._build_correction_outcome(
                        unit=unit,
                        corr=corr,
                        verdict=VERDICT_CONTRADICTED,
                        detail=(
                            f"Claim states superseded value '{old_val}', which a published "
                            f"correction explicitly replaced with '{new_val}'."
                        ),
                    )

            for ent in entities:
                if re.search(rf"\b{re.escape(ent)}\b", clause, flags=re.IGNORECASE):
                    # Check if correction gives "should read <NEW>" and clause states a DIFFERENT value for that entity
                    should_m = re.search(
                        r"should\s+read\s+([^\s,.;]+)", corr_text, flags=re.IGNORECASE
                    )
                    corr_new_str = should_m.group(1) if should_m else None
                    clause_nums = _extract_evidential_numeric_tokens(clause)
                    if (
                        corr_new_str
                        and clause_nums
                        and not any(
                            _token_matches_covered(tok, [corr_new_str])
                            for tok in clause_nums
                        )
                    ):
                        return self._build_correction_outcome(
                            unit=unit,
                            corr=corr,
                            verdict=VERDICT_CONTRADICTED,
                            detail=(
                                f"Claim states value(s) {clause_nums} for corrected entity '{ent}', "
                                f"conflict with published correction ('should read {corr_new_str}')."
                            ),
                        )
                    # Merely mentioning the corrected entity without quoting an erroneous value -> Cannot be assessed!
                    return self._build_correction_outcome(
                        unit=unit,
                        corr=corr,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        detail=(
                            f"Claim mentions '{ent}', which is subject to a published correction notice, "
                            "without quoting an erroneous value."
                        ),
                    )

            if panel_m and "are incorrect" in corr_lower:
                panel_label = panel_m.group(1)
                norm_panel = panel_label.lower().replace(",", "")
                if norm_panel in clause_lower.replace(",", ""):
                    return self._build_correction_outcome(
                        unit=unit,
                        corr=corr,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        detail=(
                            f"Claim references '{panel_label}', which is affected by a published correction notice."
                        ),
                    )

        return None

    def _build_correction_outcome(
        self,
        *,
        unit: AtomicClaimUnit,
        corr: ScientificClaim,
        verdict: str,
        detail: str,
    ) -> AtomicVerificationResult:
        ev = EvidenceProvenance(
            paper_id=corr.provenance.paper_id,
            source_file=corr.provenance.source_file,
            source_sha256=corr.provenance.source_sha256,
            document_role="correction",
            source_type=SOURCE_TYPE_CORRECTION_NOTICE,
            evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            origin_classification_basis="official_published_correction_pdf",
            page_number=corr.provenance.page_number,
            section=SECTION_CORRECTION,
            table_or_figure_id=corr.provenance.table_or_figure_id,
            excerpt_or_row_snapshot=corr.display_excerpt[:350],
        )
        checks: list[VerificationCheckRecord] = []
        gap: str | None = GAP_AFFECTED_BY_CORRECTION
        if verdict == VERDICT_CONTRADICTED:
            gap = None
            checks.append(
                VerificationCheckRecord(
                    check_id=f"{unit.unit_id}::CHK-01",
                    modality="qualitative",
                    check_type="correction_notice_check",
                    procedure_executed=True,
                    claimed_expression=unit.verbatim_clause[:180],
                    observed_or_computed_value=corr.display_excerpt[:200],
                    formula_or_rule="stated_value != superseded_erratum_value",
                    passed=False,
                    discrepancy_category=DISCREPANCY_PUBLISHED_REPORTING,
                    explanation=detail,
                )
            )
        conf = _build_confidence(
            verdict=verdict,
            independence=INDEPENDENCE_INDEPENDENT_SOURCE
            if verdict == VERDICT_CONTRADICTED
            else INDEPENDENCE_NONE,
            evidence_list=[ev],
            evidence_strength=(
                EVIDENCE_DIRECT
                if verdict == VERDICT_CONTRADICTED
                else EVIDENCE_INDIRECT
            ),
            execution_status=(
                EXEC_TABLE_CROSS_CHECKED
                if verdict == VERDICT_CONTRADICTED
                else EXEC_NOT_EXECUTED
            ),
        )
        return AtomicVerificationResult(
            unit=unit,
            verdict=verdict,
            verification_scope=SCOPE_UNVERIFIED,
            independence=(
                INDEPENDENCE_INDEPENDENT_SOURCE
                if verdict == VERDICT_CONTRADICTED
                else INDEPENDENCE_NONE
            ),
            evidence_strength=(
                EVIDENCE_DIRECT
                if verdict == VERDICT_CONTRADICTED
                else EVIDENCE_INDIRECT
            ),
            assessment_gap_reason=gap,
            matched_evidence=[ev],
            checks=checks,
            confidence=conf,
            reasoning=detail,
        )

    # ------------------------------------------------------------------
    # Conservative Candidate Dataset Ranking (No Lone-Dataset or +15 Fallbacks)
    # ------------------------------------------------------------------
    def _rank_candidate_datasets(
        self,
        claim: ScientificClaim,
        clause: str,
        full_claim_text: str,
        workspace: PaperEvidenceWorkspace,
    ) -> list[tuple[SearchableDatasetReference, bool]]:
        """Returns ``[(ds_ref, has_explicit_citation), ...]`` above strict relevance threshold."""
        scored: list[tuple[int, bool, SearchableDatasetReference]] = []
        combined_lower = f"{clause} {full_claim_text}".lower()
        cited_ids = [
            r.identifier
            for r in claim.supporting_references
            if r.ref_type != "external_citation"
        ]
        if claim.provenance.table_or_figure_id:
            cited_ids.append(claim.provenance.table_or_figure_id)

        for ds_ref in workspace.dataset_refs:
            score = 0
            explicit_cit = False
            profile = workspace.profiles_by_id.get(ds_ref.reference_id) or {}
            aliases = list(profile.get("artifact_aliases", []))

            for c_id in cited_ids:
                if (
                    _artifacts_match(c_id, ds_ref.inferred_artifact_id)
                    or _artifacts_match(c_id, ds_ref.worksheet_or_object)
                    or _artifacts_match(c_id, Path(ds_ref.source_file).stem)
                    or any(_artifacts_match(c_id, al) for al in aliases)
                ):
                    score += 50
                    explicit_cit = True

            # Profile topic keyword alignment (strictly gated by paper_id + sha256)
            for kw in profile.get("topic_keywords", []):
                if kw.lower() in combined_lower:
                    score += 10

            for kw in (
                profile.get("roles", {}).get("required_metric_keywords", [])
                if isinstance(profile.get("roles"), dict)
                else []
            ):
                if kw.lower() in combined_lower:
                    score += 14

            # Generic multi-token column alignment (requires >=2 distinct column tokens = 12 pts when uncited!)
            matched_col_tokens: set[str] = set()
            for col in ds_ref.columns:
                for tok in re.split(r"[^a-z0-9]+", col.lower()):
                    if len(tok) >= 4 and tok not in (
                        "unnamed",
                        "value",
                        "score",
                        "count",
                        "table",
                        "group",
                        "sample",
                        "model",
                        "type",
                    ):
                        if re.search(rf"\b{re.escape(tok)}\b", combined_lower):
                            matched_col_tokens.add(tok)
            score += 6 * len(matched_col_tokens)

            # Cell-entity overlap on compact non-large summary tables
            if not ds_ref.is_large_dataset and ds_ref.columns:
                rows = workspace.get_head_rows(ds_ref, limit=25)
                key_col = ds_ref.columns[0]
                for r in rows:
                    ent_s = str(r.values.get(key_col) or "").strip()
                    if len(ent_s) >= 4 and re.search(
                        rf"\b{re.escape(ent_s)}\b", clause, flags=re.IGNORECASE
                    ):
                        score += 8
                        break

            if score >= 12:
                scored.append((score, explicit_cit, ds_ref))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [(ds, exp) for _, exp, ds in scored]

    # ------------------------------------------------------------------
    # Prose & Caption Atomic Unit Evaluation + Assertion-Coverage Gate
    # ------------------------------------------------------------------
    def _verify_prose_atomic_unit(
        self,
        claim: ScientificClaim,
        unit: AtomicClaimUnit,
        workspace: PaperEvidenceWorkspace,
        config: VerificationConfig,
    ) -> tuple[list[AtomicVerificationResult], list[str]]:
        clause = _collapse_ws(unit.verbatim_clause)
        full_claim_text = _collapse_ws(claim.verbatim_text)
        has_ocr_flag = "pdf_token_concatenation_artifact" in claim.uncertainty_reasons

        # 0. Check published corrections first
        corr_outcome = self._check_against_corrections(
            claim, unit, clause, workspace
        )
        if corr_outcome is not None:
            return [corr_outcome], []

        # 1. Pure external literature citation or bibliography reference entry
        is_bibliographic_entry = bool(
            re.match(
                r"^(?:\d+[\.\)]\s*)?[A-Z][A-Za-z'\u2019\-]+,\s*(?:[A-Z]\.\s*)+(?:[A-Z]\.\s*,?\s*)*(?:&\s*[A-Z][A-Za-z'\u2019\-]+,\s*(?:[A-Z]\.\s*)+|\bet\s+al\.)",
                full_claim_text,
            )
        )
        ext_only = is_bibliographic_entry or (
            bool(claim.supporting_references)
            and all(
                r.ref_type == "external_citation"
                for r in claim.supporting_references
            )
            and not workspace.dataset_refs
        )
        if ext_only:
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[],
                evidence_strength=EVIDENCE_NONE,
                execution_status=EXEC_NOT_EXECUTED,
                extra_rationale=["Statement cites external prior literature only."],
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_NONE,
                        assessment_gap_reason=GAP_EXTERNAL_LITERATURE,
                        confidence=conf,
                        reasoning="Claim references external literature rather than internal study datasets.",
                    )
                ],
                ["External cited study data not included in repository."],
            )

        candidates = self._rank_candidate_datasets(
            claim, clause, full_claim_text, workspace
        )

        for ds_ref, has_explicit_citation in candidates:
            evaluated = self._evaluate_clause_against_dataset(
                unit=unit,
                clause=clause,
                ds_ref=ds_ref,
                has_explicit_citation=has_explicit_citation,
                workspace=workspace,
                config=config,
                has_ocr_flag=has_ocr_flag,
            )
            if evaluated is not None:
                return evaluated

        if candidates:
            top_ds, top_explicit = candidates[0]
            if top_explicit:
                ev_prov = workspace.build_evidence_provenance(
                    top_ds,
                    row_numbers=[],
                    columns_used=list(top_ds.columns[:6]),
                    snapshot=f"Columns available: {', '.join(top_ds.columns[:8])}",
                )
                conf = _build_confidence(
                    verdict=VERDICT_CANNOT_BE_ASSESSED,
                    independence=INDEPENDENCE_NONE,
                    evidence_list=[ev_prov],
                    evidence_strength=EVIDENCE_INDIRECT,
                    execution_status=EXEC_NOT_EXECUTED,
                    has_ocr_or_ambiguity=has_ocr_flag,
                    extra_rationale=[
                        f"Explicitly cited dataset '{top_ds.source_file}' does not contain the variables required to verify this clause."
                    ],
                )
                return (
                    [
                        AtomicVerificationResult(
                            unit=unit,
                            verdict=VERDICT_CANNOT_BE_ASSESSED,
                            verification_scope=SCOPE_UNVERIFIED,
                            evidence_strength=EVIDENCE_INDIRECT,
                            assessment_gap_reason=GAP_RELATED_TABLE_LACKS_VARIABLES,
                            matched_evidence=[ev_prov],
                            confidence=conf,
                            reasoning=(
                                f"Matched cited table '{top_ds.inferred_artifact_id or top_ds.worksheet_or_object or Path(top_ds.source_file).name}', "
                                f"but available columns ({', '.join(top_ds.columns[:6])}) do not verify the asserted quantity or statistical test."
                            ),
                            limitations=[
                                "Related table presence is never treated as proof without matching cell values."
                            ],
                        )
                    ],
                    [
                        "Required variables or raw observations absent from matched companion table."
                    ],
                )

        prose_echo = self._find_manuscript_prose_echo(claim, clause, workspace)
        if prose_echo is not None:
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[prose_echo],
                evidence_strength=EVIDENCE_NONE,
                execution_status=EXEC_NOT_EXECUTED,
                has_ocr_or_ambiguity=True,
                extra_rationale=[
                    "Statement is echoed in manuscript narrative, which does not constitute independent supporting evidence."
                ],
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_NONE,
                        assessment_gap_reason=GAP_PROSE_REPETITION_ONLY,
                        matched_evidence=[prose_echo],
                        confidence=conf,
                        reasoning=(
                            "Found narrative repetition inside manuscript text, without independent "
                            "tabular or primary data backing."
                        ),
                        limitations=[
                            "Intra-manuscript narrative repetition is excluded as verification proof."
                        ],
                    )
                ],
                ["Backing structured dataset not available in repository."],
            )

        cited_internal = [
            r.identifier
            for r in claim.supporting_references
            if r.ref_type != "external_citation"
        ]
        gap = (
            GAP_AMBIGUOUS_OR_OCR_CORRUPTED
            if has_ocr_flag and not _extract_evidential_numeric_tokens(clause)
            else GAP_MISSING_UNDERLYING_DATA
        )
        unavail_msg = (
            f"Referenced artifact(s) {', '.join(cited_internal)} or underlying raw records are not present in local data files."
            if cited_internal
            else "Underlying study records required to test this assertion are not available in local repository."
        )
        conf = _build_confidence(
            verdict=VERDICT_CANNOT_BE_ASSESSED,
            independence=INDEPENDENCE_NONE,
            evidence_list=[],
            evidence_strength=EVIDENCE_NONE,
            execution_status=EXEC_NOT_EXECUTED,
            has_ocr_or_ambiguity=has_ocr_flag,
            extra_rationale=[unavail_msg],
        )
        return (
            [
                AtomicVerificationResult(
                    unit=unit,
                    verdict=VERDICT_CANNOT_BE_ASSESSED,
                    verification_scope=SCOPE_UNVERIFIED,
                    evidence_strength=EVIDENCE_NONE,
                    assessment_gap_reason=gap,
                    confidence=conf,
                    reasoning=unavail_msg,
                )
            ],
            [unavail_msg],
        )

    def _evaluate_clause_against_dataset(
        self,
        *,
        unit: AtomicClaimUnit,
        clause: str,
        ds_ref: SearchableDatasetReference,
        has_explicit_citation: bool,
        workspace: PaperEvidenceWorkspace,
        config: VerificationConfig,
        has_ocr_flag: bool,
    ) -> tuple[list[AtomicVerificationResult], list[str]] | None:
        clause_lower = clause.lower()
        profile = workspace.profiles_by_id.get(ds_ref.reference_id) or {}
        roles = profile.get("roles", {}) if isinstance(profile.get("roles"), dict) else {}

        checks: list[VerificationCheckRecord] = []
        matched_row_nums: list[int] = []
        used_cols: list[str] = []
        assumptions: list[str] = list(profile.get("assumption_notes", []))
        limitations: list[str] = []
        unavailable: list[str] = []

        # --------------------------------------------------------------
        # Recipe 1: Non-Circular Semantic Binary Concordance ("k (pct%) of N nouns")
        # --------------------------------------------------------------
        conc_m = _CONCORDANCE_PROSE_RE.search(clause)
        if conc_m:
            claimed_k = int(conc_m.group("k").replace(",", ""))
            claimed_n = int(conc_m.group("n").replace(",", ""))
            claimed_pct_str = conc_m.group("pct")
            claimed_pct = float(claimed_pct_str)
            _, pct_tol = _decimal_places_and_half_ulp(claimed_pct_str)

            min_rows = (
                config.min_referenced_concordance_rows
                if has_explicit_citation
                else config.min_unreferenced_concordance_rows
            )
            bin_stats = workspace.get_binary_column_stats(ds_ref)

            if bin_stats.total_rows >= min_rows and bin_stats.total_rows == claimed_n:
                # Select binary column STRICTLY by semantic alignment with clause words (NEVER by fitting claimed_k!)
                prof_bins = roles.get("binary_indicator_columns", {})
                col_scores: list[tuple[int, str]] = []
                for col_name in bin_stats.valid_binary_columns:
                    sem_score = 0
                    if col_name in prof_bins:
                        for kw in prof_bins[col_name].get("semantic_keywords", []):
                            if kw.lower() in clause_lower:
                                sem_score += 5
                    for tok in re.split(r"[^a-z0-9]+", col_name.lower()):
                        if len(tok) >= 4 and tok not in ("status", "flag", "indicator"):
                            if re.search(rf"\b{re.escape(tok)}\b", clause_lower):
                                sem_score += 4
                    if sem_score > 0:
                        col_scores.append((sem_score, col_name))

                col_scores.sort(key=lambda item: item[0], reverse=True)
                # Uniqueness Gate: ambiguous candidate binary columns -> Cannot be assessed!
                if (
                    len(col_scores) >= 2
                    and col_scores[0][0] == col_scores[1][0]
                ):
                    ev_prov = workspace.build_evidence_provenance(
                        ds_ref,
                        row_numbers=[],
                        columns_used=[col_scores[0][1], col_scores[1][1]],
                        snapshot=f"Tied binary columns: {col_scores[0][1]}, {col_scores[1][1]}",
                    )
                    conf = _build_confidence(
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        independence=INDEPENDENCE_NONE,
                        evidence_list=[ev_prov],
                        evidence_strength=EVIDENCE_INDIRECT,
                        execution_status=EXEC_NOT_EXECUTED,
                        has_ocr_or_ambiguity=True,
                        extra_rationale=[
                            f"Multiple binary columns ({col_scores[0][1]}, {col_scores[1][1]}) match clause semantics equally."
                        ],
                    )
                    return (
                        [
                            AtomicVerificationResult(
                                unit=unit,
                                verdict=VERDICT_CANNOT_BE_ASSESSED,
                                verification_scope=SCOPE_UNVERIFIED,
                                evidence_strength=EVIDENCE_INDIRECT,
                                assessment_gap_reason=GAP_COLUMN_AMBIGUITY,
                                matched_evidence=[ev_prov],
                                confidence=conf,
                                reasoning=(
                                    f"Ambiguous candidate binary columns ({col_scores[0][1]} vs {col_scores[1][1]}); "
                                    "refusing to select column by fitting to claimed count."
                                ),
                            )
                        ],
                        [],
                    )

                if len(col_scores) >= 1:
                    chosen_col = col_scores[0][1]
                    observed_k = bin_stats.valid_binary_columns[chosen_col]
                    observed_n = bin_stats.total_rows
                    computed_pct = (observed_k / observed_n) * 100.0
                    k_ok = observed_k == claimed_k
                    pct_ok = abs(computed_pct - claimed_pct) <= pct_tol
                    passed = k_ok and pct_ok
                    checks.append(
                        VerificationCheckRecord(
                            check_id=f"{unit.unit_id}::CHK-01",
                            modality="quantitative",
                            check_type="row_count_and_concordance_percentage",
                            procedure_executed=True,
                            claimed_expression=f"{claimed_k} ({claimed_pct_str}%) of {claimed_n}",
                            observed_or_computed_value={
                                "total_rows": observed_n,
                                "positive_rows": observed_k,
                                "computed_pct": round(computed_pct, 2),
                                "selected_column": chosen_col,
                            },
                            formula_or_rule=(
                                f"count_rows == {claimed_n} and count_positive('{chosen_col}') == {claimed_k} "
                                f"and abs((k/n)*100 - {claimed_pct}) <= {round(pct_tol, 3)}"
                            ),
                            passed=passed,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if passed
                                else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                            ),
                            covered_tokens=[
                                conc_m.group("k"),
                                f"{claimed_pct_str}%",
                                conc_m.group("n"),
                            ],
                            statistical_context={
                                "denominator": observed_n,
                                "rounding_tolerance": round(pct_tol, 4),
                            },
                            explanation=(
                                f"Streamed '{ds_ref.worksheet_or_object or Path(ds_ref.source_file).name}': "
                                f"observed {observed_n} rows and {observed_k} positive entries in semantically "
                                f"selected column '{chosen_col}' ({computed_pct:.2f}% vs claimed {claimed_pct_str}%)."
                            ),
                        )
                    )
                    rr_start = ds_ref.row_range[0] if ds_ref.row_range else 1
                    matched_row_nums = [rr_start, rr_start + observed_n - 1]
                    used_cols = [ds_ref.columns[0], chosen_col]

        # --------------------------------------------------------------
        # Recipe 2: Distinct Subject / Participant Count on Subject Metadata Table
        # --------------------------------------------------------------
        is_subject_table = profile.get("semantic_kind") == "subject_metadata_table" or (
            not ds_ref.is_large_dataset and has_explicit_citation
        )
        subj_col = roles.get("subject_id_column") or (
            next(
                (
                    c
                    for c in ds_ref.columns
                    if _OBSERVATION_ID_COL_RE.search(c) or c.lower() == "subject"
                ),
                None,
            )
            if is_subject_table
            else None
        )
        subj_m = re.search(
            r"\b(?P<n>\d[\d,]*)\s+(?:individuals|subjects|donors|participants|patients)\b",
            clause,
            flags=re.IGNORECASE,
        )
        if not checks and is_subject_table and subj_col and subj_m:
            raw_n_tok = subj_m.group("n")
            claimed_subj_n = int(raw_n_tok.replace(",", ""))
            distinct_subjects = workspace.get_distinct_non_empty_count(
                ds_ref, subj_col
            )
            passed = distinct_subjects == claimed_subj_n
            checks.append(
                VerificationCheckRecord(
                    check_id=f"{unit.unit_id}::CHK-01",
                    modality="quantitative",
                    check_type="distinct_subject_count",
                    procedure_executed=True,
                    claimed_expression=f"{claimed_subj_n} individuals/subjects",
                    observed_or_computed_value=distinct_subjects,
                    formula_or_rule=f"count_distinct({subj_col}) == {claimed_subj_n}",
                    passed=passed,
                    discrepancy_category=(
                        DISCREPANCY_NONE
                        if passed
                        else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                    ),
                    covered_tokens=[raw_n_tok],
                    explanation=(
                        f"Counted {distinct_subjects} distinct '{subj_col}' values in "
                        f"'{ds_ref.worksheet_or_object or Path(ds_ref.source_file).name}'."
                    ),
                )
            )
            rr_start = ds_ref.row_range[0] if ds_ref.row_range else 2
            matched_row_nums = [
                rr_start,
                rr_start + max(0, distinct_subjects - 1),
            ]
            used_cols = [subj_col]

        # Compact table recipes (never materializing large datasets)
        rows: list[TableRowRecord] = []
        if not checks and not ds_ref.is_large_dataset:
            rows = list(workspace.iter_dataset_rows(ds_ref))

        # --------------------------------------------------------------
        # Recipe 3: Stratum Partition Total & Percentages / Stratum Counts
        # --------------------------------------------------------------
        at_risk_col = roles.get("at_risk_column") or next(
            (c for c in ds_ref.columns if "at_risk" in c.lower()), None
        )
        evt_col = roles.get("event_count_column") or next(
            (c for c in ds_ref.columns if "incident" in c.lower() or "cases" in c.lower()),
            None,
        )
        if not checks and rows and at_risk_col and at_risk_col in ds_ref.columns:
            strata_n = [
                int(_to_float(r.values.get(at_risk_col)) or 0) for r in rows
            ]
            strata_k = (
                [int(_to_float(r.values.get(evt_col)) or 0) for r in rows]
                if evt_col
                else []
            )
            total_n = sum(strata_n)
            pct_tokens = [
                (m.group(1), float(m.group(1)))
                for m in _NUMBER_TOKEN_RE.finditer(clause)
                if m.group(2) == "%"
            ]
            if total_n > 0 and str(total_n) in clause.replace(",", "") and len(pct_tokens) == len(strata_n):
                computed_pcts = [(n_i / total_n) * 100.0 for n_i in strata_n]
                all_ok = all(
                    abs(comp_p - stated_p) <= _decimal_places_and_half_ulp(raw_s)[1]
                    for (raw_s, stated_p), comp_p in zip(pct_tokens, computed_pcts)
                )
                cov = [str(total_n)] + [f"{raw_s}%" for raw_s, _ in pct_tokens]
                checks.append(
                    VerificationCheckRecord(
                        check_id=f"{unit.unit_id}::CHK-01",
                        modality="quantitative",
                        check_type="cohort_total_and_stratum_percentages",
                        procedure_executed=True,
                        claimed_expression=f"N={total_n}, strata={[p for _, p in pct_tokens]}%",
                        observed_or_computed_value={
                            "sum_participants": total_n,
                            "computed_percentages": [round(x, 2) for x in computed_pcts],
                        },
                        formula_or_rule="sum(at_risk) == N and each (n_i / N)*100 matches within half-ULP",
                        passed=all_ok,
                        discrepancy_category=(
                            DISCREPANCY_NONE
                            if all_ok
                            else DISCREPANCY_INCONSISTENT_UNEXPLAINED
                        ),
                        covered_tokens=cov,
                        explanation=(
                            f"Summed strata {strata_n} = {total_n}; computed percentages "
                            f"{[round(x, 1) for x in computed_pcts]}% vs {[p for _, p in pct_tokens]}%."
                        ),
                    )
                )
                matched_row_nums = [r.row_number for r in rows]
                used_cols = [at_risk_col]
            elif strata_k and all(
                str(n_i) in clause and str(k_i) in clause
                for n_i, k_i in zip(strata_n, strata_k)
            ):
                cov = [str(x) for x in strata_n] + [str(x) for x in strata_k]
                min_c = roles.get("score_min_column")
                max_c = roles.get("score_max_column")
                if min_c and max_c and len(rows) >= 3:
                    b_vals = [
                        int(_to_float(rows[0].values.get(max_c)) or -1),
                        int(_to_float(rows[1].values.get(min_c)) or -1),
                        int(_to_float(rows[1].values.get(max_c)) or -1),
                        int(_to_float(rows[2].values.get(min_c)) or -1),
                    ]
                    for bv in b_vals:
                        if str(bv) in clause:
                            cov.append(str(bv))
                checks.append(
                    VerificationCheckRecord(
                        check_id=f"{unit.unit_id}::CHK-01",
                        modality="quantitative",
                        check_type="exact_stratum_counts_match",
                        procedure_executed=True,
                        claimed_expression=f"Stratum event/at-risk pairs {list(zip(strata_k, strata_n))}",
                        observed_or_computed_value=list(zip(strata_k, strata_n)),
                        formula_or_rule="all (event_count, at_risk) pairs and cutoffs match table rows",
                        passed=True,
                        covered_tokens=cov,
                        explanation="Stratum case counts, denominators, and score cutoffs match table rows.",
                    )
                )
                matched_row_nums = [r.row_number for r in rows]
                used_cols = [c for c in (min_c, max_c, at_risk_col, evt_col) if c]

        # --------------------------------------------------------------
        # Recipe 4: Multi-Entity Superlative + Exact & Interval Range Summary
        # --------------------------------------------------------------
        ent_col_r4 = roles.get("entity_column") or (ds_ref.columns[0] if ds_ref.columns else None)
        pct_col_r4 = roles.get("overall_percentage_column") or next(
            (c for c in ds_ref.columns if "any_" in c.lower() and "pct" in c.lower()),
            None,
        )
        if not checks and rows and ent_col_r4 and pct_col_r4 and pct_col_r4 in ds_ref.columns:
            entity_pct_map = {
                str(r.values.get(ent_col_r4)).strip(): _to_float(
                    r.values.get(pct_col_r4)
                )
                for r in rows
                if r.values.get(ent_col_r4) is not None
            }
            mentioned = [
                e
                for e in entity_pct_map
                if len(e) >= 2 and re.search(rf"\b{re.escape(e)}\b", clause)
            ]
            if len(mentioned) >= 2:
                covered_r4: list[str] = []
                if _SUPERLATIVE_MAX_RE.search(clause):
                    first_ent = mentioned[0]
                    max_v = max(
                        v for v in entity_pct_map.values() if v is not None
                    )
                    first_v = entity_pct_map.get(first_ent)
                    is_top = first_v == max_v
                    checks.append(
                        VerificationCheckRecord(
                            check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                            modality="qualitative",
                            check_type="superlative_ranking_check",
                            procedure_executed=True,
                            claimed_expression=f"top-ranked {first_ent} ({first_v}%)",
                            observed_or_computed_value={
                                "top_gene": first_ent,
                                "observed_pct": first_v,
                                "table_max_pct": max_v,
                            },
                            formula_or_rule=f"{pct_col_r4}[{first_ent}] == max({pct_col_r4})",
                            passed=is_top,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if is_top
                                else DISCREPANCY_PUBLISHED_REPORTING
                            ),
                            explanation=f"Verified superlative: {first_ent} ({first_v}%) equals table maximum ({max_v}%).",
                        )
                    )

                # Verify EVERY parenthetical exact or range assertion "(altered in X%)" or "(altered in A to B%)"
                group_pattern = re.compile(
                    r"(?P<ents>(?:[A-Z0-9]{2,}(?:,\s*|\s+and\s+|\s*&\s*)?)+)\s*"
                    r"\([^)]*?(?:(?P<low>\d+(?:\.\d+)?)\s*(?:to|[\u2013-])\s*(?P<high>\d+(?:\.\d+)?)|(?P<exact>\d+(?:\.\d+)?))\s*%[^)]*\)"
                )
                for gm in group_pattern.finditer(clause):
                    ents_in_grp = [
                        e
                        for e in mentioned
                        if re.search(rf"\b{re.escape(e)}\b", gm.group("ents"))
                    ]
                    if not ents_in_grp:
                        continue
                    if gm.group("exact") is not None:
                        raw_ex = gm.group("exact")
                        ex_val = float(raw_ex)
                        _, tol = _decimal_places_and_half_ulp(raw_ex)
                        for e_name in ents_in_grp:
                            obs_v = entity_pct_map.get(e_name)
                            if obs_v is not None:
                                ok = abs(obs_v - ex_val) <= tol
                                covered_r4.append(f"{raw_ex}%")
                                checks.append(
                                    VerificationCheckRecord(
                                        check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                                        modality="quantitative",
                                        check_type="exact_value_match",
                                        procedure_executed=True,
                                        claimed_expression=f"{e_name} == {raw_ex}%",
                                        observed_or_computed_value=obs_v,
                                        formula_or_rule=f"abs({obs_v} - {ex_val}) <= {round(tol, 3)}",
                                        passed=ok,
                                        discrepancy_category=(
                                            DISCREPANCY_NONE
                                            if ok
                                            else DISCREPANCY_PUBLISHED_REPORTING
                                        ),
                                        covered_tokens=[f"{raw_ex}%"],
                                        explanation=f"Matched {e_name}={obs_v}% against {raw_ex}%.",
                                    )
                                )
                    else:
                        raw_lo, raw_hi = gm.group("low"), gm.group("high")
                        lo_val, hi_val = float(raw_lo), float(raw_hi)
                        obs_grp = {e: entity_pct_map.get(e) for e in ents_in_grp}
                        ok = all(
                            v is not None and (lo_val - 0.5) <= v <= (hi_val + 0.5)
                            for v in obs_grp.values()
                        )
                        covered_r4.extend([raw_lo, f"{raw_hi}%"])
                        checks.append(
                            VerificationCheckRecord(
                                check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                                modality="quantitative",
                                check_type="interval_range_membership",
                                procedure_executed=True,
                                claimed_expression=f"{ents_in_grp} in [{raw_lo}, {raw_hi}%]",
                                observed_or_computed_value=obs_grp,
                                formula_or_rule=f"all({raw_lo} <= v <= {raw_hi})",
                                passed=ok,
                                discrepancy_category=(
                                    DISCREPANCY_NONE
                                    if ok
                                    else DISCREPANCY_PUBLISHED_REPORTING
                                ),
                                covered_tokens=[raw_lo, f"{raw_hi}%"],
                                explanation=f"Verified {obs_grp} fall within [{raw_lo}%, {raw_hi}%].",
                            )
                        )
                if checks:
                    matched_row_nums = [r.row_number for r in rows]
                    used_cols = [ent_col_r4, pct_col_r4]

        # --------------------------------------------------------------
        # Recipe 5: Two-Group Sample Size, Frequency & Dispersion Summary
        # --------------------------------------------------------------
        n_col_r5 = roles.get("sample_size_column")
        freq_col_r5 = roles.get("frequency_column")
        disp_col_r5 = roles.get("dispersion_column")
        if (
            not checks
            and len(rows) == 2
            and n_col_r5
            and freq_col_r5
            and n_col_r5 in ds_ref.columns
            and freq_col_r5 in ds_ref.columns
        ):
            n_vals = [int(_to_float(r.values.get(n_col_r5)) or 0) for r in rows]
            f_vals = [_to_float(r.values.get(freq_col_r5)) for r in rows]
            d_vals = (
                [_to_float(r.values.get(disp_col_r5)) for r in rows]
                if disp_col_r5 and disp_col_r5 in ds_ref.columns
                else []
            )
            if all(str(n_i) in clause for n_i in n_vals) and all(
                v is not None and f"{v:.2f}" in clause for v in f_vals
            ):
                cov_r5 = [str(n_i) for n_i in n_vals] + [
                    f"{v:.2f}" for v in f_vals if v is not None
                ]
                for dv in d_vals:
                    if dv is not None and f"{dv:.2f}" in clause:
                        cov_r5.append(f"{dv:.2f}")
                checks.append(
                    VerificationCheckRecord(
                        check_id=f"{unit.unit_id}::CHK-01",
                        modality="quantitative",
                        check_type="two_group_frequency_and_sample_size_match",
                        procedure_executed=True,
                        claimed_expression=f"n1={n_vals[0]} ({f_vals[0]:.2f}) vs n2={n_vals[1]} ({f_vals[1]:.2f})",
                        observed_or_computed_value={
                            "cases": (n_vals[0], f_vals[0]),
                            "controls": (n_vals[1], f_vals[1]),
                        },
                        formula_or_rule="group sample sizes, frequencies, and dispersions match table rows",
                        passed=True,
                        covered_tokens=cov_r5,
                        explanation=(
                            f"Matched group counts ({n_vals[0]} vs {n_vals[1]}) and frequencies "
                            f"({f_vals[0]:.2f} vs {f_vals[1]:.2f}) against companion summary table."
                        ),
                    )
                )
                matched_row_nums = [r.row_number for r in rows]
                used_cols = [
                    c
                    for c in (
                        roles.get("group_column"),
                        n_col_r5,
                        freq_col_r5,
                        disp_col_r5,
                    )
                    if c
                ]

        # --------------------------------------------------------------
        # Recipe 6: Conservative Entity-Row + Metric-Concept Comparison
        # --------------------------------------------------------------
        if not checks and rows and len(rows) <= 30 and len(ds_ref.columns) >= 2:
            matched_row = self._match_unambiguous_entity_row(
                clause=clause,
                clause_lower=clause_lower,
                rows=rows,
                ds_ref=ds_ref,
                roles=roles,
            )
            if matched_row is not None:
                check_res = self._verify_matched_entity_row(
                    unit=unit,
                    clause=clause,
                    clause_lower=clause_lower,
                    matched_row=matched_row,
                    all_rows=rows,
                    ds_ref=ds_ref,
                    roles=roles,
                    config=config,
                )
                if check_res is not None:
                    checks.extend(check_res[0])
                    matched_row_nums = [matched_row.row_number]
                    used_cols = check_res[1]
                    limitations.extend(check_res[2])

        if not checks:
            return None

        ev_prov = workspace.build_evidence_provenance(
            ds_ref,
            row_numbers=matched_row_nums,
            columns_used=used_cols,
            snapshot=f"Matched {len(matched_row_nums)} row(s) in {ds_ref.source_file}",
        )
        origin_tier, _ = workspace.dataset_origins[ds_ref.reference_id]
        if origin_tier == ORIGIN_PUBLISHED_TABLE_OR_FIGURE:
            limitations.append(
                "Verified against a published table/figure extract rather than primary raw study observations."
            )

        # Evaluate failures (distinguishing direct cell contradiction vs inconsistent_unexplained vs OCR ambiguity)
        direct_contradictions = [
            c
            for c in checks
            if c.passed is False
            and c.discrepancy_category
            in (DISCREPANCY_SOURCE_DATA, DISCREPANCY_PUBLISHED_REPORTING)
        ]
        unexplained_mismatches = [
            c
            for c in checks
            if c.passed is False
            and c.discrepancy_category == DISCREPANCY_INCONSISTENT_UNEXPLAINED
        ]

        exec_stat = (
            EXEC_EXECUTED_ON_DATA
            if origin_tier
            in (ORIGIN_ORIGINAL_UNDERLYING_DATA, ORIGIN_AUTHOR_PROCESSED_DATA)
            else EXEC_TABLE_CROSS_CHECKED
        )

        if (direct_contradictions or unexplained_mismatches) and has_ocr_flag:
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[ev_prov],
                evidence_strength=EVIDENCE_DIRECT,
                execution_status=exec_stat,
                has_ocr_or_ambiguity=True,
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_DIRECT,
                        assessment_gap_reason=GAP_AMBIGUOUS_OR_OCR_CORRUPTED,
                        matched_evidence=[ev_prov],
                        checks=checks,
                        confidence=conf,
                        reasoning=(
                            "Apparent numerical mismatch coincided with PDF OCR token concatenation; "
                            "conservatively resolved to 'Cannot be assessed'."
                        ),
                        assumptions=assumptions,
                        limitations=limitations,
                    )
                ],
                unavailable,
            )

        if direct_contradictions:
            conf = _build_confidence(
                verdict=VERDICT_CONTRADICTED,
                independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                evidence_list=[ev_prov],
                evidence_strength=EVIDENCE_DIRECT,
                execution_status=exec_stat,
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_CONTRADICTED,
                        verification_scope=SCOPE_UNVERIFIED,
                        independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                        evidence_strength=EVIDENCE_DIRECT,
                        matched_evidence=[ev_prov],
                        checks=checks,
                        confidence=conf,
                        reasoning=" ".join(c.explanation for c in checks),
                        assumptions=assumptions,
                        limitations=limitations,
                    )
                ],
                unavailable,
            )

        if unexplained_mismatches:
            limitations.append(NON_FALSIFICATION_NOTICE)
            conf = _build_confidence(
                verdict=VERDICT_CANNOT_BE_ASSESSED,
                independence=INDEPENDENCE_NONE,
                evidence_list=[ev_prov],
                evidence_strength=EVIDENCE_DIRECT,
                execution_status=exec_stat,
                extra_rationale=[NON_FALSIFICATION_NOTICE],
            )
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_CANNOT_BE_ASSESSED,
                        verification_scope=SCOPE_UNVERIFIED,
                        evidence_strength=EVIDENCE_DIRECT,
                        assessment_gap_reason=GAP_INCONSISTENT_UNEXPLAINED,
                        matched_evidence=[ev_prov],
                        checks=checks,
                        confidence=conf,
                        reasoning=f"{NON_FALSIFICATION_NOTICE} "
                        + " ".join(c.explanation for c in checks),
                        assumptions=assumptions,
                        limitations=limitations,
                    )
                ],
                unavailable,
            )

        # ------------------------------------------------------------------
        # Mandatory Assertion-Coverage Gate:
        # Every evidential quantitative token in `clause` MUST be covered by
        # `covered_tokens` of the passing checks! If any unchecked numbers
        # remain in this clause, preserve the verified portion as Subclaim 1
        # and emit an explicit `Cannot be assessed` Subclaim 2 for the unchecked
        # assertion(s), so unchecked numbers NEVER hide inside a Verified claim!
        # ------------------------------------------------------------------
        all_covered = [
            tok for c in checks if c.passed for tok in c.covered_tokens
        ]
        evidential_tokens = _extract_evidential_numeric_tokens(clause)
        unchecked_tokens = [
            tok
            for tok in evidential_tokens
            if not _token_matches_covered(tok, all_covered)
        ]

        scope = derive_allowed_verification_scope(
            VERDICT_VERIFIED,
            [ev_prov],
            independence=INDEPENDENCE_INDEPENDENT_SOURCE,
        )
        ver_conf = _build_confidence(
            verdict=VERDICT_VERIFIED,
            independence=INDEPENDENCE_INDEPENDENT_SOURCE,
            evidence_list=[ev_prov],
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=exec_stat,
            has_ocr_or_ambiguity=has_ocr_flag,
        )

        if not unchecked_tokens:
            return (
                [
                    AtomicVerificationResult(
                        unit=unit,
                        verdict=VERDICT_VERIFIED,
                        verification_scope=scope,
                        independence=INDEPENDENCE_INDEPENDENT_SOURCE,
                        evidence_strength=EVIDENCE_DIRECT,
                        matched_evidence=[ev_prov],
                        checks=checks,
                        confidence=ver_conf,
                        reasoning=" ".join(c.explanation for c in checks),
                        assumptions=assumptions,
                        limitations=limitations,
                    )
                ],
                unavailable,
            )

        # Split into Verified subclaim (for checked expressions) + Unassessed subclaim (for unchecked tokens)
        verified_sub_unit = AtomicClaimUnit(
            unit_id=f"{unit.unit_id}a",
            parent_claim_id=unit.parent_claim_id,
            verbatim_clause=unit.verbatim_clause,
            parent_relative_char_span=unit.parent_relative_char_span,
            assertion_modality=unit.assertion_modality,
        )
        verified_res = AtomicVerificationResult(
            unit=verified_sub_unit,
            verdict=VERDICT_VERIFIED,
            verification_scope=scope,
            independence=INDEPENDENCE_INDEPENDENT_SOURCE,
            evidence_strength=EVIDENCE_DIRECT,
            matched_evidence=[ev_prov],
            checks=checks,
            confidence=ver_conf,
            reasoning=" ".join(c.explanation for c in checks),
            assumptions=assumptions,
            limitations=limitations,
        )

        unchecked_sub_unit = AtomicClaimUnit(
            unit_id=f"{unit.unit_id}b",
            parent_claim_id=unit.parent_claim_id,
            verbatim_clause=f"Unchecked quantitative assertion(s) in clause: {', '.join(unchecked_tokens)}",
            parent_relative_char_span=unit.parent_relative_char_span,
            assertion_modality="quantitative",
        )
        un_msg = (
            f"Quantitative assertion(s) {unchecked_tokens} in the same clause are not covered "
            f"by '{Path(ds_ref.source_file).name}' and cannot be verified without additional data."
        )
        unavailable.append(un_msg)
        un_conf = _build_confidence(
            verdict=VERDICT_CANNOT_BE_ASSESSED,
            independence=INDEPENDENCE_NONE,
            evidence_list=[ev_prov],
            evidence_strength=EVIDENCE_INDIRECT,
            execution_status=EXEC_NOT_EXECUTED,
            has_ocr_or_ambiguity=has_ocr_flag,
            extra_rationale=[un_msg],
        )
        unchecked_res = AtomicVerificationResult(
            unit=unchecked_sub_unit,
            verdict=VERDICT_CANNOT_BE_ASSESSED,
            verification_scope=SCOPE_UNVERIFIED,
            independence=INDEPENDENCE_NONE,
            evidence_strength=EVIDENCE_INDIRECT,
            assessment_gap_reason=GAP_UNCHECKED_QUANTITATIVE_ASSERTION,
            matched_evidence=[ev_prov],
            confidence=un_conf,
            reasoning=un_msg,
            assumptions=assumptions,
        )
        return [verified_res, unchecked_res], unavailable

    def _match_unambiguous_entity_row(
        self,
        *,
        clause: str,
        clause_lower: str,
        rows: list[TableRowRecord],
        ds_ref: SearchableDatasetReference,
        roles: dict[str, Any],
    ) -> TableRowRecord | None:
        req_kws = roles.get("required_metric_keywords", [])
        excl_kws = roles.get("excluded_metric_keywords", [])
        if req_kws:
            if not any(kw.lower() in clause_lower for kw in req_kws):
                return None
        else:
            metric_tokens = {
                tok
                for col in ds_ref.columns[1:]
                for tok in re.split(r"[^a-z0-9]+", col.lower())
                if len(tok) >= 4
                and tok
                not in (
                    "without",
                    "with",
                    "score",
                    "value",
                    "lower",
                    "upper",
                    "ci95",
                    "count",
                )
            }
            if metric_tokens and not any(
                re.search(rf"\b{re.escape(tok)}\b", clause_lower)
                for tok in metric_tokens
            ):
                return None

        if any(kw.lower() in clause_lower for kw in excl_kws):
            return None

        key_col = roles.get("entity_column") or ds_ref.columns[0]
        entity_aliases: dict[str, list[str]] = roles.get("entity_aliases", {})
        stopwords = {"in", "ex", "or", "no", "on", "at", "by", "to", "of", "as"}
        candidates: list[TableRowRecord] = []

        for r in rows:
            raw_label = str(r.values.get(key_col) or "").strip()
            row_label = raw_label.lower()
            if not row_label or row_label in stopwords:
                continue

            if raw_label in entity_aliases:
                if any(al.lower() in clause_lower for al in entity_aliases[raw_label]):
                    candidates.append(r)
                    continue

            if len(row_label) <= 4 and raw_label.isupper():
                if re.search(rf"\b{re.escape(raw_label)}\b", clause):
                    candidates.append(r)
            elif len(row_label) >= 4:
                if re.search(rf"\b{re.escape(row_label)}\b", clause_lower):
                    candidates.append(r)

        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) == 2 and len(rows) == 2:
            pos0 = clause_lower.find(
                str(candidates[0].values.get(key_col) or "").lower()
            )
            pos1 = clause_lower.find(
                str(candidates[1].values.get(key_col) or "").lower()
            )
            return candidates[0] if (0 <= pos0 <= pos1) else candidates[1]
        return None

    def _verify_matched_entity_row(
        self,
        *,
        unit: AtomicClaimUnit,
        clause: str,
        clause_lower: str,
        matched_row: TableRowRecord,
        all_rows: list[TableRowRecord],
        ds_ref: SearchableDatasetReference,
        roles: dict[str, Any],
        config: VerificationConfig,
    ) -> tuple[list[VerificationCheckRecord], list[str], list[str]] | None:
        if re.search(r"\bstratified\s+by\b|\bage\s*<\s*\d+|\bsubgroup\b", clause_lower):
            return None

        vals = matched_row.values
        key_col = roles.get("entity_column") or ds_ref.columns[0]
        numeric_cols: list[tuple[str, float]] = []
        for col in ds_ref.columns:
            if col == key_col:
                continue
            fv = _to_float(vals.get(col))
            if fv is not None:
                numeric_cols.append((col, fv))

        if not numeric_cols:
            return None

        checks: list[VerificationCheckRecord] = []
        used_cols = [key_col]
        limitations: list[str] = []

        evidential_tokens = _extract_evidential_numeric_tokens(clause)
        table_has_pct_col = any(
            "pct" in c.lower()
            or "percent" in c.lower()
            or "%" in c
            or "accuracy" in c.lower()
            or "rate" in c.lower()
            for c, _ in numeric_cols
        )
        if any(tok.endswith("%") for tok in evidential_tokens) and not table_has_pct_col:
            return None

        for tok in evidential_tokens:
            if tok.endswith("-year"):
                continue
            is_pct = tok.endswith("%")
            raw_s = tok[:-1] if is_pct else tok
            stated_v = _to_float(raw_s)
            if stated_v is None:
                continue
            _, tol = _decimal_places_and_half_ulp(raw_s)

            is_p_token = bool(
                re.search(rf"\b[Pp]\s*[<=>]\s*{re.escape(raw_s)}", clause)
            )
            if is_p_token:
                p_cols = [
                    (c, v, abs(v - stated_v))
                    for c, v in numeric_cols
                    if "p_val" in c.lower() or "pval" in c.lower() or c.lower() == "p"
                ]
                if not p_cols:
                    return None
                best_col, best_val, diff = min(p_cols, key=lambda x: x[2])
            else:
                non_p_cols = [
                    (c, v)
                    for c, v in numeric_cols
                    if "p_val" not in c.lower()
                    and "pval" not in c.lower()
                    and c.lower() != "p"
                ]
                if not non_p_cols:
                    return None
                cands: list[tuple[str, float, float]] = []
                for col_name, col_val in non_p_cols:
                    col_is_pct = (
                        "pct" in col_name.lower()
                        or "percent" in col_name.lower()
                        or "%" in col_name
                    )
                    scaled_val = (
                        col_val * 100.0
                        if (is_pct and not col_is_pct and 0.0 <= col_val <= 1.0)
                        else col_val
                    )
                    cands.append((col_name, scaled_val, abs(scaled_val - stated_v)))
                best_col, best_val, diff = min(cands, key=lambda x: x[2])

                if diff > tol and len(all_rows) == 2:
                    other_row = next(
                        (r for r in all_rows if r.row_number != matched_row.row_number),
                        None,
                    )
                    if other_row is not None:
                        other_val = _to_float(other_row.values.get(best_col))
                        if other_val is not None and abs(other_val - stated_v) <= tol:
                            best_val = other_val
                            diff = abs(other_val - stated_v)

            if best_col not in used_cols:
                used_cols.append(best_col)

            if diff <= tol:
                checks.append(
                    VerificationCheckRecord(
                        check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                        modality="quantitative",
                        check_type="exact_value_match",
                        procedure_executed=True,
                        claimed_expression=tok,
                        observed_or_computed_value=best_val,
                        formula_or_rule=f"abs({best_col} ({best_val}) - {stated_v}) <= {round(tol, 6)}",
                        passed=True,
                        covered_tokens=[tok],
                        explanation=f"Matched claimed value {tok} to column '{best_col}'={best_val}.",
                    )
                )
            else:
                checks.append(
                    VerificationCheckRecord(
                        check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                        modality="quantitative",
                        check_type="exact_value_match",
                        procedure_executed=True,
                        claimed_expression=tok,
                        observed_or_computed_value=best_val,
                        formula_or_rule=f"abs({best_col} ({best_val}) - {stated_v}) <= {round(tol, 6)}",
                        passed=False,
                        discrepancy_category=DISCREPANCY_SOURCE_DATA,
                        explanation=(
                            f"Claimed value {tok} conflicts with column '{best_col}'={best_val} "
                            f"(diff={diff:.4g} > tol={tol:.4g})."
                        ),
                    )
                )

        # Qualitative Directional & Null Checks
        without_col = roles.get("baseline_metric_column") or next(
            (
                c
                for c, _ in numeric_cols
                if "without" in c.lower() or "baseline" in c.lower()
            ),
            None,
        )
        with_col = roles.get("comparison_metric_column") or next(
            (
                c
                for c, _ in numeric_cols
                if (
                    "with_" in c.lower()
                    or "with " in c.lower()
                    or "treatment" in c.lower()
                    or "combined" in c.lower()
                )
                and "without" not in c.lower()
                and "lower" not in c.lower()
                and "upper" not in c.lower()
            ),
            None,
        )
        p_col = roles.get("p_value_column") or next(
            (c for c, _ in numeric_cols if "p_val" in c.lower() or "pval" in c.lower()),
            None,
        )

        if without_col and with_col:
            v_base = _to_float(vals.get(without_col))
            v_new = _to_float(vals.get(with_col))
            p_val = _to_float(vals.get(p_col)) if p_col else None
            if v_base is not None and v_new is not None:
                if _DIRECTION_NULL_RE.search(clause):
                    if p_val is not None:
                        null_ok = p_val >= config.default_alpha
                        for c_u in (without_col, with_col, p_col):
                            if c_u and c_u not in used_cols:
                                used_cols.append(c_u)
                        checks.append(
                            VerificationCheckRecord(
                                check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                                modality="qualitative",
                                check_type="null_effect_consistency",
                                procedure_executed=True,
                                claimed_expression="did not significantly improve / no significant difference",
                                observed_or_computed_value={
                                    without_col: v_base,
                                    with_col: v_new,
                                    "p_value": p_val,
                                },
                                formula_or_rule=f"p_value >= {config.default_alpha}",
                                passed=null_ok,
                                discrepancy_category=(
                                    DISCREPANCY_NONE
                                    if null_ok
                                    else DISCREPANCY_SOURCE_DATA
                                ),
                                statistical_context={
                                    "alpha_threshold": config.default_alpha
                                },
                                explanation=(
                                    f"Qualitative null check: {without_col}={v_base} vs {with_col}={v_new} "
                                    f"(p={p_val} vs alpha={config.default_alpha})."
                                ),
                            )
                        )
                elif _DIRECTION_INCREASE_RE.search(clause):
                    inc_ok = v_new > v_base and (
                        p_val < config.default_alpha
                        if ("significantly" in clause_lower and p_val is not None)
                        else True
                    )
                    for c_u in (without_col, with_col, p_col):
                        if c_u and c_u not in used_cols:
                            used_cols.append(c_u)
                    checks.append(
                        VerificationCheckRecord(
                            check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                            modality="qualitative",
                            check_type="directional_comparison",
                            procedure_executed=True,
                            claimed_expression="increased / improved",
                            observed_or_computed_value={
                                without_col: v_base,
                                with_col: v_new,
                                "p_value": p_val,
                            },
                            formula_or_rule=f"{with_col} > {without_col}",
                            passed=inc_ok,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if inc_ok
                                else DISCREPANCY_SOURCE_DATA
                            ),
                            statistical_context={
                                "alpha_threshold": config.default_alpha
                            },
                            explanation=f"Qualitative directional check: {with_col}={v_new} vs {without_col}={v_base} (p={p_val}).",
                        )
                    )
                elif _DIRECTION_DECREASE_RE.search(clause):
                    dec_ok = v_new < v_base
                    for c_u in (without_col, with_col):
                        if c_u not in used_cols:
                            used_cols.append(c_u)
                    checks.append(
                        VerificationCheckRecord(
                            check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                            modality="qualitative",
                            check_type="directional_comparison",
                            procedure_executed=True,
                            claimed_expression="decreased / lower",
                            observed_or_computed_value={
                                without_col: v_base,
                                with_col: v_new,
                            },
                            formula_or_rule=f"{with_col} < {without_col}",
                            passed=dec_ok,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if dec_ok
                                else DISCREPANCY_SOURCE_DATA
                            ),
                            explanation=f"Qualitative directional check: {with_col}={v_new} vs {without_col}={v_base}.",
                        )
                    )

        if (
            not without_col
            and len(all_rows) == 2
            and (
                _DIRECTION_INCREASE_RE.search(clause)
                or _DIRECTION_DECREASE_RE.search(clause)
            )
        ):
            other_row = next(
                (r for r in all_rows if r.row_number != matched_row.row_number),
                None,
            )
            metric_col = roles.get("outcome_column") or numeric_cols[-1][0]
            if other_row is not None:
                v_this = _to_float(matched_row.values.get(metric_col))
                v_other = _to_float(other_row.values.get(metric_col))
                if v_this is not None and v_other is not None:
                    wants_higher = bool(_DIRECTION_INCREASE_RE.search(clause))
                    dir_ok = (v_this > v_other) if wants_higher else (v_this < v_other)
                    if metric_col not in used_cols:
                        used_cols.append(metric_col)
                    checks.append(
                        VerificationCheckRecord(
                            check_id=f"{unit.unit_id}::CHK-{len(checks)+1:02d}",
                            modality="qualitative",
                            check_type="two_group_directional_comparison",
                            procedure_executed=True,
                            claimed_expression="higher/longer"
                            if wants_higher
                            else "lower/shorter",
                            observed_or_computed_value={
                                str(matched_row.values.get(key_col)): v_this,
                                str(other_row.values.get(key_col)): v_other,
                            },
                            formula_or_rule=f"{metric_col}[target] {'>' if wants_higher else '<'} {metric_col}[comparator]",
                            passed=dir_ok,
                            discrepancy_category=(
                                DISCREPANCY_NONE
                                if dir_ok
                                else DISCREPANCY_SOURCE_DATA
                            ),
                            explanation=f"Compared '{metric_col}' across groups: {v_this} vs {v_other}.",
                        )
                    )

        return (checks, used_cols, limitations) if checks else None

    def _find_manuscript_prose_echo(
        self,
        claim: ScientificClaim,
        clause: str,
        workspace: PaperEvidenceWorkspace,
    ) -> EvidenceProvenance | None:
        clause_words = {
            w for w in re.findall(r"[a-z0-9.]+", clause.lower()) if len(w) >= 4
        }
        if len(clause_words) < 4:
            return None

        for other in workspace.prose_claims:
            if other.claim_id == claim.claim_id:
                continue
            if (
                other.provenance.source_file == claim.provenance.source_file
                and other.provenance.page_number == claim.provenance.page_number
                and other.provenance.char_start == claim.provenance.char_start
            ):
                continue
            other_words = {
                w
                for w in re.findall(r"[a-z0-9.]+", other.display_excerpt.lower())
                if len(w) >= 4
            }
            if not other_words:
                continue
            overlap = len(clause_words & other_words) / max(1, len(clause_words))
            if overlap >= 0.60:
                return EvidenceProvenance(
                    paper_id=other.provenance.paper_id,
                    source_file=other.provenance.source_file,
                    source_sha256=other.provenance.source_sha256,
                    document_role=other.provenance.document_role,
                    source_type=SOURCE_TYPE_MANUSCRIPT_NARRATIVE,
                    evidence_origin=None,
                    origin_classification_basis="intra_manuscript_prose_narrative",
                    page_number=other.provenance.page_number,
                    section=other.provenance.section,
                    excerpt_or_row_snapshot=other.display_excerpt[:300],
                )
        return None

    # ------------------------------------------------------------------
    # Conservative Roll-Up Preserving All Verified Subclaims
    # ------------------------------------------------------------------
    def _rollup_parent_result(
        self,
        claim: ScientificClaim,
        atomic_results: list[AtomicVerificationResult],
        unavailable_data: list[str],
    ) -> ClaimVerificationResult:
        is_decomposed = len(atomic_results) > 1

        all_evidence: list[EvidenceProvenance] = []
        all_checks: list[VerificationCheckRecord] = []
        all_assumptions: list[str] = []
        all_limits: list[str] = []
        discrepancies: list[str] = []

        for a_res in atomic_results:
            for ev in a_res.matched_evidence:
                all_evidence.append(ev)
            for chk in a_res.checks:
                all_checks.append(chk)
                if (
                    chk.discrepancy_category != DISCREPANCY_NONE
                    and chk.discrepancy_category not in discrepancies
                ):
                    discrepancies.append(chk.discrepancy_category)
            for asm in a_res.assumptions:
                if asm not in all_assumptions:
                    all_assumptions.append(asm)
            for lim in a_res.limitations:
                if lim not in all_limits:
                    all_limits.append(lim)

        combined_limits = list(all_assumptions) + [
            x for x in all_limits if x not in all_assumptions
        ]

        verdicts = [u.verdict for u in atomic_results]
        if VERDICT_CONTRADICTED in verdicts:
            parent_verdict = VERDICT_CONTRADICTED
            parent_gap = None
        elif all(v == VERDICT_VERIFIED for v in verdicts):
            parent_verdict = VERDICT_VERIFIED
            parent_gap = None
        else:
            parent_verdict = VERDICT_CANNOT_BE_ASSESSED
            if VERDICT_VERIFIED in verdicts:
                parent_gap = GAP_PARTIAL_COMPOUND_VERIFICATION
            else:
                parent_gap = next(
                    (
                        u.assessment_gap_reason
                        for u in atomic_results
                        if u.assessment_gap_reason is not None
                    ),
                    GAP_MISSING_UNDERLYING_DATA,
                )

        # Parent independence: a parent Verified claim is independent_source ONLY if
        # EVERY atomic unit was verified via independent_source!
        if parent_verdict == VERDICT_VERIFIED:
            if all(
                u.independence == INDEPENDENCE_INDEPENDENT_SOURCE
                for u in atomic_results
            ):
                parent_independence = INDEPENDENCE_INDEPENDENT_SOURCE
            else:
                parent_independence = INDEPENDENCE_INTERNAL_CONSISTENCY
            parent_scope = derive_allowed_verification_scope(
                VERDICT_VERIFIED,
                all_evidence,
                independence=parent_independence,
            )
        elif parent_verdict == VERDICT_CONTRADICTED:
            parent_independence = INDEPENDENCE_INDEPENDENT_SOURCE
            parent_scope = SCOPE_UNVERIFIED
        else:
            parent_independence = INDEPENDENCE_NONE
            parent_scope = SCOPE_UNVERIFIED

        strengths = {u.evidence_strength for u in atomic_results}
        if EVIDENCE_DIRECT in strengths and parent_verdict in (
            VERDICT_VERIFIED,
            VERDICT_CONTRADICTED,
        ):
            parent_strength = EVIDENCE_DIRECT
        elif EVIDENCE_DIRECT in strengths or EVIDENCE_INDIRECT in strengths:
            parent_strength = EVIDENCE_INDIRECT
        else:
            parent_strength = EVIDENCE_NONE

        exec_statuses = {u.confidence.execution_status for u in atomic_results}
        if EXEC_EXECUTED_ON_DATA in exec_statuses and parent_verdict in (
            VERDICT_VERIFIED,
            VERDICT_CONTRADICTED,
        ):
            parent_exec = EXEC_EXECUTED_ON_DATA
        elif EXEC_TABLE_CROSS_CHECKED in exec_statuses and parent_verdict in (
            VERDICT_VERIFIED,
            VERDICT_CONTRADICTED,
        ):
            parent_exec = EXEC_TABLE_CROSS_CHECKED
        elif EXEC_INTERNAL_ARITHMETIC in exec_statuses and parent_verdict == VERDICT_VERIFIED:
            parent_exec = EXEC_INTERNAL_ARITHMETIC
        elif all_checks:
            parent_exec = EXEC_PARTIALLY_EXECUTED
        else:
            parent_exec = EXEC_NOT_EXECUTED

        if len(atomic_results) == 1:
            parent_conf = atomic_results[0].confidence
            summary_text = atomic_results[0].reasoning
        else:
            ind_ver = [
                u.unit.unit_id
                for u in atomic_results
                if u.verdict == VERDICT_VERIFIED
                and u.independence == INDEPENDENCE_INDEPENDENT_SOURCE
            ]
            int_ver = [
                u.unit.unit_id
                for u in atomic_results
                if u.verdict == VERDICT_VERIFIED
                and u.independence == INDEPENDENCE_INTERNAL_CONSISTENCY
            ]
            unit_summaries = [
                f"[{u.unit.unit_id.split('::')[-1]} -> {u.verdict} ({u.independence})] {u.reasoning}"
                for u in atomic_results
            ]
            summary_text = (
                f"Decomposed into {len(atomic_results)} atomic units "
                f"({len(ind_ver)} independent Verified, {len(int_ver)} internal-consistency Verified): "
                + " | ".join(unit_summaries)
            )
            parent_conf = _build_confidence(
                verdict=parent_verdict,
                independence=parent_independence,
                evidence_list=all_evidence,
                evidence_strength=parent_strength,
                execution_status=parent_exec,
                has_ocr_or_ambiguity="pdf_token_concatenation_artifact"
                in claim.uncertainty_reasons,
                extra_rationale=[
                    f"Compound claim evaluated across {len(atomic_results)} atomic units."
                ],
            )

        return ClaimVerificationResult(
            claim_id=claim.claim_id,
            claim_category=claim.category,
            verbatim_claim_text=claim.verbatim_text,
            claim_provenance=claim.provenance,
            is_decomposed=is_decomposed,
            atomic_results=atomic_results,
            verdict=parent_verdict,
            verification_scope=parent_scope,
            independence=parent_independence,
            evidence_strength=parent_strength,
            assessment_gap_reason=parent_gap,
            confidence=parent_conf,
            matched_evidence=all_evidence,
            checks=all_checks,
            discrepancy_categories=discrepancies,
            assumptions=all_assumptions,
            reasoning_summary=summary_text,
            limitations_and_assumptions=combined_limits,
            unavailable_data=unavailable_data,
            uncertainty_flags=list(claim.uncertainty_reasons),
            verifier_backend=self.backend_name,
        )


def _collapse_ws(text: str) -> str:
    return " ".join(text.split())


def verify_paper(
    paper_claims: PaperClaimsResult,
    *,
    config: VerificationConfig | None = None,
    backend: EvidenceVerificationBackend | None = None,
) -> PaperVerificationReport:
    """Verifies all extracted claims for a single paper."""
    active_config = config or VerificationConfig()
    active_backend = backend or DeterministicVerificationBackend()
    return active_backend.verify_paper_claims(paper_claims, active_config)


def verify_collection(
    claims_report: CollectionClaimsReport | None = None,
    *,
    config: VerificationConfig | None = None,
    claim_config: ClaimExtractionConfig | None = None,
    backend: EvidenceVerificationBackend | None = None,
) -> CollectionVerificationReport:
    """Runs Phase 5 evidence verification across an entire collection."""
    active_config = config or VerificationConfig()
    active_backend = backend or DeterministicVerificationBackend()

    if claims_report is None:
        active_claim_cfg = claim_config or ClaimExtractionConfig(
            project_root=active_config.project_root
        )
        claims_report = extract_claims_for_collection(config=active_claim_cfg)

    out_report = CollectionVerificationReport(
        verifier_backend=active_backend.backend_name
    )
    for paper_claims in claims_report.papers:
        out_report.papers.append(
            active_backend.verify_paper_claims(paper_claims, active_config)
        )
    return out_report


def save_verification_report(
    report: CollectionVerificationReport,
    output_path: Path | str,
) -> Path:
    """Serializes a ``CollectionVerificationReport`` to deterministic UTF-8 JSON (no timestamp)."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(
            report.to_dict(),
            handle,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        handle.write("\n")
    return target
