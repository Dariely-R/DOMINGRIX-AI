"""Phase 4 Scientific Claim Extraction module for DOMINGRIX AI.

Extracts explicit scientific claims from research papers, supplements,
corrections, captions, and compact summary tables while preserving exact
character- and row-level provenance.

Key guarantees:
- Offline and deterministic by default (``HeuristicClaimBackend``); no external
  AI API calls or API keys are used.
- Pluggable ``ClaimExtractionBackend`` protocol + JSON schema contract ready for
  a future Gemini API adapter without changing downstream modules.
- Strict verbatim grounding: prose claims must match exact character slices of
  the source text; ungrounded or altered candidates are rejected.
- Strict separation of claim extraction from Phase 5 truth/evidence verification:
  claims carry ``evidence_reference_status`` and ``verification_status="not_verified"``,
  and never emit ``true``, ``false``, ``verified``, or ``contradicted`` verdicts.
- Large tabular datasets are indexed as ``SearchableDatasetReference`` records
  rather than flooding output with raw data rows.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Protocol, runtime_checkable

from src.document_inventory import (
    DEFAULT_PROJECT_ROOT,
    build_document_inventory,
)
from src.document_reader import (
    CONTENT_PDF,
    CONTENT_TABULAR,
    CONTENT_TEXT,
    DocumentReadResult,
    ReaderConfig,
    STATUS_OK,
    TableSheetContent,
    read_document,
)

CLAIM_EXTRACTION_SCHEMA_VERSION = "1.0.0"

# Conceptual claim categories
CATEGORY_PRIMARY_FINDING = "primary_finding"
CATEGORY_SECONDARY_FINDING = "secondary_finding"
CATEGORY_METHODOLOGICAL = "methodological_claim"
CATEGORY_INTERPRETATION = "interpretation"
CATEGORY_HYPOTHESIS = "hypothesis"
CATEGORY_LIMITATION = "limitation"

VALID_CLAIM_CATEGORIES: tuple[str, ...] = (
    CATEGORY_PRIMARY_FINDING,
    CATEGORY_SECONDARY_FINDING,
    CATEGORY_METHODOLOGICAL,
    CATEGORY_INTERPRETATION,
    CATEGORY_HYPOTHESIS,
    CATEGORY_LIMITATION,
)

# Evidence reference vs. verification status (Phase 4 strictly prohibits verdicts)
EVIDENCE_REF_IDENTIFIED = "has_supporting_references"
EVIDENCE_REF_NONE_YET = "no_evidence_references_identified"

VALID_EVIDENCE_REFERENCE_STATUSES: tuple[str, ...] = (
    EVIDENCE_REF_IDENTIFIED,
    EVIDENCE_REF_NONE_YET,
)

VERIFICATION_STATUS_NOT_VERIFIED = "not_verified"
FORBIDDEN_PHASE4_VERDICTS: frozenset[str] = frozenset(
    {"true", "false", "verified", "contradicted"}
)

# Canonical document sections
SECTION_ABSTRACT = "abstract"
SECTION_INTRODUCTION = "introduction"
SECTION_METHODS = "methods"
SECTION_RESULTS = "results"
SECTION_DISCUSSION = "discussion"
SECTION_CONCLUSIONS = "conclusions"
SECTION_LIMITATIONS = "limitations"
SECTION_FIGURE_CAPTION = "figure_caption"
SECTION_TABLE_CAPTION = "table_caption"
SECTION_TABULAR_DATA = "tabular_data"
SECTION_CORRECTION = "correction_notice"
SECTION_SUPPLEMENT = "supplement_text"
SECTION_UNSECTIONED = "unsectioned_body"
SECTION_REFERENCES = "references"
SECTION_ACKNOWLEDGEMENTS = "acknowledgements"

SKIPPED_PROSE_SECTIONS: frozenset[str] = frozenset(
    {SECTION_REFERENCES, SECTION_ACKNOWLEDGEMENTS}
)

# JSON Schema contract for future Gemini Structured Outputs integration
GEMINI_CLAIM_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "verbatim_text": {"type": "string"},
                    "category": {
                        "type": "string",
                        "enum": list(VALID_CLAIM_CATEGORIES),
                    },
                    "confidence": {"type": "number"},
                    "is_ambiguous": {"type": "boolean"},
                    "uncertainty_reasons": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                },
                "required": [
                    "verbatim_text",
                    "category",
                    "confidence",
                    "is_ambiguous",
                    "uncertainty_reasons",
                ],
            },
        }
    },
    "required": ["claims"],
}


@dataclass(frozen=True)
class ClaimExtractionConfig:
    """Configuration for claim extraction and dataset indexing."""

    max_claims_per_document: int | None = 250
    max_summary_table_rows: int = 20
    reader_max_rows_per_table: int = 100
    min_confidence: float = 0.40
    include_tabular_summary_claims: bool = True
    include_documentation_files: bool = False
    project_root: Path | None = None


@dataclass
class SupportingReference:
    """Syntactic pointer to a figure, table, dataset, or citation (unverified)."""

    ref_type: str  # "table", "figure", "supplementary_table", "supplementary_figure", "dataset_table", "external_citation"
    identifier: str
    target_hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref_type": self.ref_type,
            "identifier": self.identifier,
            "target_hint": self.target_hint,
        }


@dataclass
class ClaimProvenance:
    """Exact coordinates linking a claim to its original research source."""

    paper_id: str | None
    source_file: str
    source_sha256: str | None
    document_role: str
    section: str
    raw_section_heading: str | None = None
    page_number: int | None = None
    table_or_figure_id: str | None = None
    worksheet_name: str | None = None
    row_number: int | None = None
    row_range: tuple[int, int] | None = None
    char_start: int | None = None
    char_end: int | None = None
    dataset_reference_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "document_role": self.document_role,
            "section": self.section,
            "raw_section_heading": self.raw_section_heading,
            "page_number": self.page_number,
            "table_or_figure_id": self.table_or_figure_id,
            "worksheet_name": self.worksheet_name,
            "row_number": self.row_number,
            "row_range": list(self.row_range) if self.row_range is not None else None,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "dataset_reference_id": self.dataset_reference_id,
        }


@dataclass
class ScientificClaim:
    """Structured scientific claim with verbatim source text and uncertainty metadata."""

    claim_id: str
    category: str
    verbatim_text: str
    display_excerpt: str
    provenance: ClaimProvenance
    evidence_reference_status: str
    verification_status: str = VERIFICATION_STATUS_NOT_VERIFIED
    supporting_references: list[SupportingReference] = field(default_factory=list)
    stated_metrics: list[str] = field(default_factory=list)
    confidence: float = 0.5
    is_ambiguous: bool = False
    uncertainty_reasons: list[str] = field(default_factory=list)
    extractor_backend: str = "heuristic_v1"

    def __post_init__(self) -> None:
        if self.category not in VALID_CLAIM_CATEGORIES:
            raise ValueError(f"Invalid claim category: {self.category}")
        if self.evidence_reference_status not in VALID_EVIDENCE_REFERENCE_STATUSES:
            raise ValueError(
                f"Invalid evidence_reference_status: {self.evidence_reference_status}"
            )
        lowered_verdict = self.verification_status.strip().lower()
        if (
            lowered_verdict in FORBIDDEN_PHASE4_VERDICTS
            or self.verification_status != VERIFICATION_STATUS_NOT_VERIFIED
        ):
            raise ValueError(
                "Phase 4 claims must keep verification_status='not_verified'; "
                f"received '{self.verification_status}'."
            )
        if not (0.0 <= self.confidence <= 1.0):
            raise ValueError(f"Confidence must be in [0.0, 1.0]; got {self.confidence}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "category": self.category,
            "verbatim_text": self.verbatim_text,
            "display_excerpt": self.display_excerpt,
            "provenance": self.provenance.to_dict(),
            "evidence_reference_status": self.evidence_reference_status,
            "verification_status": self.verification_status,
            "supporting_references": [
                ref.to_dict() for ref in self.supporting_references
            ],
            "stated_metrics": list(self.stated_metrics),
            "confidence": round(self.confidence, 4),
            "is_ambiguous": self.is_ambiguous,
            "uncertainty_reasons": list(self.uncertainty_reasons),
            "extractor_backend": self.extractor_backend,
        }


@dataclass
class SearchableDatasetReference:
    """Index record enabling Phase 5 on-demand row retrieval from tabular datasets."""

    reference_id: str
    paper_id: str | None
    source_file: str
    source_sha256: str | None
    detected_format: str
    worksheet_or_object: str | None
    inferred_artifact_id: str | None
    header_row_number: int | None
    row_range: tuple[int, int | None] | None
    extracted_row_count: int
    total_row_count: int | None
    is_large_dataset: bool
    columns: list[str]
    preamble_lines: list[str] = field(default_factory=list)
    retrieval_descriptor: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "reference_id": self.reference_id,
            "paper_id": self.paper_id,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "detected_format": self.detected_format,
            "worksheet_or_object": self.worksheet_or_object,
            "inferred_artifact_id": self.inferred_artifact_id,
            "header_row_number": self.header_row_number,
            "row_range": list(self.row_range) if self.row_range is not None else None,
            "extracted_row_count": self.extracted_row_count,
            "total_row_count": self.total_row_count,
            "is_large_dataset": self.is_large_dataset,
            "columns": list(self.columns),
            "preamble_lines": list(self.preamble_lines),
            "retrieval_descriptor": dict(self.retrieval_descriptor),
        }


@dataclass
class DocumentSegment:
    """Normalized prose, caption, or tabular segment fed into an extraction backend."""

    paper_id: str | None
    source_file: str
    source_sha256: str | None
    document_role: str
    segment_kind: str  # "prose", "caption", "tabular_row", "tabular_preamble"
    text: str
    section: str
    raw_section_heading: str | None = None
    page_number: int | None = None
    base_char_offset: int = 0
    table_or_figure_id: str | None = None
    worksheet_name: str | None = None
    row_number: int | None = None
    row_range: tuple[int, int] | None = None
    dataset_reference_id: str | None = None
    has_explicit_section: bool = True


@dataclass
class CandidateClaim:
    """Raw candidate emitted by a ``ClaimExtractionBackend`` prior to grounding validation."""

    segment: DocumentSegment
    verbatim_text: str
    category: str
    confidence: float
    is_ambiguous: bool = False
    uncertainty_reasons: list[str] = field(default_factory=list)
    relative_char_start: int | None = None
    relative_char_end: int | None = None
    verification_status: str = VERIFICATION_STATUS_NOT_VERIFIED


@dataclass
class RejectedCandidateRecord:
    """Audit record when a backend proposes an ungrounded or invalid claim."""

    source_file: str
    page_number: int | None
    proposed_text: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "page_number": self.page_number,
            "proposed_text": self.proposed_text,
            "reason": self.reason,
        }


@dataclass
class UnreliableSpanRecord:
    """Records garbled, truncated, or layout-corrupted spans skipped from reliable extraction."""

    source_file: str
    page_number: int | None
    section: str
    excerpt: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_file": self.source_file,
            "page_number": self.page_number,
            "section": self.section,
            "excerpt": self.excerpt,
            "reason": self.reason,
        }


@dataclass
class DocumentClaimsResult:
    """Extraction output for a single document."""

    paper_id: str | None
    source_file: str
    source_sha256: str | None
    document_role: str
    reader_status: str
    claims: list[ScientificClaim] = field(default_factory=list)
    dataset_references: list[SearchableDatasetReference] = field(default_factory=list)
    detected_sections: list[str] = field(default_factory=list)
    rejected_candidates: list[RejectedCandidateRecord] = field(default_factory=list)
    unreliable_spans: list[UnreliableSpanRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        by_cat = Counter(c.category for c in self.claims)
        by_ev = Counter(c.evidence_reference_status for c in self.claims)
        return {
            "claim_count": len(self.claims),
            "dataset_reference_count": len(self.dataset_references),
            "ambiguous_claim_count": sum(1 for c in self.claims if c.is_ambiguous),
            "rejected_candidate_count": len(self.rejected_candidates),
            "unreliable_span_count": len(self.unreliable_spans),
            "by_category": dict(sorted(by_cat.items())),
            "by_evidence_reference_status": dict(sorted(by_ev.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "document_role": self.document_role,
            "reader_status": self.reader_status,
            "detected_sections": list(self.detected_sections),
            "summary": self.summary(),
            "claims": [c.to_dict() for c in self.claims],
            "dataset_references": [d.to_dict() for d in self.dataset_references],
            "rejected_candidates": [r.to_dict() for r in self.rejected_candidates],
            "unreliable_spans": [u.to_dict() for u in self.unreliable_spans],
            "warnings": list(self.warnings),
        }


@dataclass
class PaperClaimsResult:
    """Aggregated claims and searchable dataset references for one paper folder."""

    paper_id: str
    documents: list[DocumentClaimsResult] = field(default_factory=list)

    @property
    def claims(self) -> list[ScientificClaim]:
        return [c for doc in self.documents for c in doc.claims]

    @property
    def dataset_references(self) -> list[SearchableDatasetReference]:
        return [d for doc in self.documents for d in doc.dataset_references]

    def summary(self) -> dict[str, Any]:
        all_claims = self.claims
        by_cat = Counter(c.category for c in all_claims)
        by_ev = Counter(c.evidence_reference_status for c in all_claims)
        by_sec = Counter(c.provenance.section for c in all_claims)
        return {
            "document_count": len(self.documents),
            "claim_count": len(all_claims),
            "dataset_reference_count": len(self.dataset_references),
            "ambiguous_claim_count": sum(1 for c in all_claims if c.is_ambiguous),
            "unreliable_span_count": sum(
                len(doc.unreliable_spans) for doc in self.documents
            ),
            "by_category": dict(sorted(by_cat.items())),
            "by_evidence_reference_status": dict(sorted(by_ev.items())),
            "by_section": dict(sorted(by_sec.items())),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "paper_id": self.paper_id,
            "summary": self.summary(),
            "documents": [doc.to_dict() for doc in self.documents],
        }


@dataclass
class CollectionClaimsReport:
    """Collection-wide scientific claim extraction report."""

    papers: list[PaperClaimsResult] = field(default_factory=list)
    extractor_backend: str = "heuristic_v1"
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def summary(self) -> dict[str, Any]:
        all_claims = [c for p in self.papers for c in p.claims]
        all_datasets = [d for p in self.papers for d in p.dataset_references]
        by_cat = Counter(c.category for c in all_claims)
        by_ev = Counter(c.evidence_reference_status for c in all_claims)
        by_paper = {p.paper_id: p.summary() for p in self.papers}
        return {
            "total_papers": len(self.papers),
            "total_claims": len(all_claims),
            "total_dataset_references": len(all_datasets),
            "total_ambiguous_claims": sum(1 for c in all_claims if c.is_ambiguous),
            "total_unreliable_spans": sum(
                len(doc.unreliable_spans)
                for p in self.papers
                for doc in p.documents
            ),
            "by_category": dict(sorted(by_cat.items())),
            "by_evidence_reference_status": dict(sorted(by_ev.items())),
            "by_paper": by_paper,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": CLAIM_EXTRACTION_SCHEMA_VERSION,
            "generated_at": self.generated_at,
            "extractor_backend": self.extractor_backend,
            "summary": self.summary(),
            "papers": [p.to_dict() for p in self.papers],
        }


@runtime_checkable
class ClaimExtractionBackend(Protocol):
    """Pluggable extraction backend contract (offline heuristic now; Gemini later)."""

    backend_name: str

    def extract_candidates(
        self,
        segments: list[DocumentSegment],
        config: ClaimExtractionConfig,
        unreliable_out: list[UnreliableSpanRecord] | None = None,
    ) -> list[CandidateClaim]:
        """Extracts candidate claims from normalized document segments."""


# ---------------------------------------------------------------------------
# Section, Caption, Reference, and Signal Regexes (Domain-Agnostic)
# ---------------------------------------------------------------------------

_SECTION_HEADING_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:abstract|summary)\s*$",
            re.IGNORECASE,
        ),
        SECTION_ABSTRACT,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:introduction|background|overview|motivation)\s*$",
            re.IGNORECASE,
        ),
        SECTION_INTRODUCTION,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:materials?\s+and\s+methods?|patients?\s+and\s+methods?|"
            r"subjects?\s+and\s+methods?|online\s+methods?|methods?|methodology|"
            r"experimental\s+(?:setup|design|procedures?)|study\s+(?:design|population)|"
            r"statistical\s+analysis|system\s+architecture|problem\s+formulation)\s*$",
            re.IGNORECASE,
        ),
        SECTION_METHODS,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:results?|findings?|experiments?|"
            r"experimental\s+results?|evaluation|empirical\s+(?:results?|evaluation)|"
            r"ablation\s+stud(?:y|ies)|benchmarks?)\s*$",
            re.IGNORECASE,
        ),
        SECTION_RESULTS,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:results?\s+and\s+discussion)\s*$",
            re.IGNORECASE,
        ),
        SECTION_RESULTS,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:discussion|general\s+discussion|implications?)\s*$",
            re.IGNORECASE,
        ),
        SECTION_DISCUSSION,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:conclusions?|concluding\s+remarks?|"
            r"summary\s+and\s+conclusions?)\s*$",
            re.IGNORECASE,
        ),
        SECTION_CONCLUSIONS,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:limitations?|study\s+limitations?|"
            r"threats?\s+to\s+validity)\s*$",
            re.IGNORECASE,
        ),
        SECTION_LIMITATIONS,
    ),
    (
        re.compile(
            r"^(?:author\s+correction|correction|erratum|errata|corrigendum)\b[:.]?\s*$",
            re.IGNORECASE,
        ),
        SECTION_CORRECTION,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:references?(?:\s+and\s+notes?)?|"
            r"bibliography|literature\s+cited|works\s+cited)\s*$",
            re.IGNORECASE,
        ),
        SECTION_REFERENCES,
    ),
    (
        re.compile(
            r"^(?:\d+(?:\.\d+)*\.?\s+)?(?:acknowledg(?:e)?ments?|competing\s+interests?|"
            r"conflicts?\s+of\s+interest|author\s+contributions?|funding)\s*$",
            re.IGNORECASE,
        ),
        SECTION_ACKNOWLEDGEMENTS,
    ),
)

_INLINE_STRUCTURED_ABSTRACT_RE = re.compile(
    r"^(ABSTRACT|Abstract|Background|Methods|Results|Conclusions|Interpretation|Findings)\s*[:.]?\s+(?=[A-Z])"
)

_INLINE_UPPER_SECTION_RE = re.compile(
    r"^(MATERIALS\s+AND\s+METHODS|RESULTS|DISCUSSION)\s*[.:]?\s+(?=[A-Z])"
)

_CAPTION_START_RE = re.compile(
    r"^(?P<id>(?:Extended\s+Data\s+|Supplementary\s+)?(?:Fig(?:ure)?|Table)\.?\s*"
    r"(?:S?\d+[A-Za-z]?))\s*(?:[.|:\u2013\u2014-]|\s+[A-Z])",
    re.IGNORECASE,
)

_ARTIFACT_REF_RE = re.compile(
    r"\b(?P<kind>Extended\s+Data\s+Fig(?:ure)?s?|Supplementary\s+Fig(?:ure)?s?|"
    r"Supplementary\s+Tables?|Fig(?:ure)?s?|Tables?)\.?\s*"
    r"(?P<num>S?\d+[A-Za-z]?(?:\s*(?:to|and|[\u2013\u2014,-])\s*S?\d+[A-Za-z]?)?)\b",
    re.IGNORECASE,
)

_EXTERNAL_CITATION_RE = re.compile(
    r"(?:\[\d+(?:\s*[,\u2013-]\s*\d+)*\]|\b[A-Z][a-z]+\s+et\s+al\.?,?\s*\(?(?:19|20)\d{2}\)?)"
)

_METRIC_EXPRESSION_RE = re.compile(
    r"(?:"
    r"(?<![A-Za-z])(?:[Pp]|FDR|q)\s*(?:[<=>\u2264\u2265]|value\s+of)\s*\d+(?:\.\d+)?(?:\s*[\u00d7xE-]\s*10[\u2212-]?\d+)?"
    r"|\b95%\s*(?:CI|confidence\s+interval)[,:\s]+[\d.\u2212-]+(?:\s*(?:to|[\u2013\u2014-])\s*[\d.\u2212-]+)?"
    r"|\b(?:AUC|C-statistic|ROC|R2|R\^2|F1|OR|HR|RR|odds\s+ratio|hazard\s+ratio|sensitivity|specificity|accuracy|precision|recall)\s*(?:of|=|was|were|:)?\s*\d+(?:\.\d+)?%?"
    r"|\b\d+(?:\.\d+)?\s*(?:\u00b1|\+/-)\s*\d+(?:\.\d+)?"
    r"|(?<![A-Za-z])[ZzTt]\s*=\s*-?\d+(?:\.\d+)?"
    r"|\b\d+(?:\.\d+)?\s*%"
    r"|\b[Nn]\s*=\s*\d[\d,]*"
    r"|\b\d+(?:\.\d+)?-fold\b"
    r")",
    re.IGNORECASE,
)

_SUMMARY_STAT_COLUMN_RE = re.compile(
    r"(?:p_?val|c_?stat|ci\d*|lower|upper|freq|allele|incidence|survival|median|"
    r"mean|altered|count|ratio|odds|hazard|auc|acc|f1|se\b|fdr|q_?val|percent|pct)",
    re.IGNORECASE,
)

_ABBREVIATIONS: frozenset[str] = frozenset(
    {
        "fig",
        "figs",
        "eq",
        "eqs",
        "ref",
        "refs",
        "al",
        "vs",
        "ie",
        "eg",
        "cf",
        "dr",
        "prof",
        "mr",
        "mrs",
        "ms",
        "no",
        "nos",
        "vol",
        "vols",
        "pp",
        "approx",
        "ca",
        "suppl",
        "ext",
        "inc",
        "ltd",
        "dept",
        "univ",
        "st",
        "jr",
        "sr",
    }
)

# Category lexical signal patterns (field-agnostic scientific discourse)
_LIMITATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:limitation(?:s)?|caveat(?:s)?|shortcoming(?:s)?|drawback(?:s)?|"
        r"constrained\s+by|cannot\s+exclude|could\s+not\s+be\s+(?:verified|assessed|determined)|"
        r"should\s+be\s+interpreted\s+with\s+caution|not\s+generalizable|"
        r"controlled\s+access|unavailable|insufficient\s+power|underpowered)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:did\s+not\s+(?:significantly\s+)?(?:improve|increase|differ|reach|alter|change)|"
        r"no\s+statistically\s+significant\s+(?:difference|association|improvement|effect)|"
        r"was\s+not\s+statistically\s+significant|failed\s+to\s+(?:reach|show|improve))\b",
        re.IGNORECASE,
    ),
)

_CORRECTION_ASSERTION_RE = re.compile(
    r"\b(?:should\s+(?:read|have\s+been|be\s+deleted|have\s+included)|"
    r"are\s+incorrect|was\s+incorrect|instead\s+of|erratum|corrigendum|"
    r"have\s+been\s+corrected|error(?:s)?\s+in)\b",
    re.IGNORECASE,
)

_HYPOTHESIS_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:hypothesi[sz](?:e|ed|es|ing)|our\s+hypothesis|postulat(?:e|ed|es)|"
        r"speculat(?:e|ed|es)|conjectur(?:e|ed)|remains?\s+to\s+be\s+(?:tested|determined|elucidated|established)|"
        r"one\s+possibility\s+is|warrants?\s+further\s+(?:study|investigation)|"
        r"future\s+work\s+(?:will|should|may)|might\s+explain|could\s+potentially)\b",
        re.IGNORECASE,
    ),
)

_INTERPRETATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:suggest(?:s|ed|ing)?\s+that|indicat(?:es|ed|ing)\s+that|impli(?:es|ed)\s+that|"
        r"consistent\s+with\s+(?:the|a|an|our|prior)|supports?\s+(?:the\s+(?:view|notion|idea|model)|a\s+role)|"
        r"likely\s+reflect(?:s|ed)?|may\s+(?:reflect|contribute|explain|account\s+for|represent|play\s+a\s+role)|"
        r"might\s+(?:reflect|contribute|represent)|appear(?:s|ed)?\s+to\s+be|"
        r"underscor(?:es|ed|ing)|highlight(?:s|ed|ing)\s+the\s+(?:importance|role|potential)|"
        r"provid(?:es|ed|ing)\s+(?:insight|a\s+framework|support\s+for)|"
        r"we\s+(?:therefore\s+)?conclude\s+that)\b",
        re.IGNORECASE,
    ),
)

_HEDGING_MODAL_RE = re.compile(
    r"\b(?:may|might|could|possibly|potentially|plausibly|presumed|presumably|perhaps|likely)\b",
    re.IGNORECASE,
)

_METHOD_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:we\s+(?:developed|designed|constructed|implemented|trained|profiled|sequenced|"
        r"genotyped|collected|assembled|measured|calculated|computed|used|applied|performed|"
        r"conducted|assessed|evaluated|introduce|propose)|"
        r"was\s+(?:calculated|computed|estimated|measured|assessed|evaluated|trained|implemented)\s+(?:using|by|with|from)|"
        r"were\s+(?:genotyped|sequenced|analyzed|analysed|classified|stratified|recruited|enrolled))\b",
        re.IGNORECASE,
    ),
)

_EMPIRICAL_FINDING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:demonstrat(?:ed|es)|show(?:ed|n|s)\s+that|reveal(?:ed|s)\s+that|"
        r"identif(?:ied|ies)|detect(?:ed|s)|observ(?:ed|es)|found\s+(?:that|in)|"
        r"was\s+associated\s+with|were\s+associated\s+with|correlat(?:ed|es)\s+with|"
        r"increas(?:ed|es)\s+(?:from|by|to|in)|decreas(?:ed|es)\s+(?:from|by|to|in)|"
        r"reduc(?:ed|es)\s+(?:by|from|to)|outperform(?:ed|s)|achiev(?:ed|es)|"
        r"discriminat(?:ed|es)|predicted|median\s+(?:survival|sensitivity|specificity|age|follow-up)\s+was|"
        r"ranged\s+from|accounted\s+for|harbored|mutated\s+in|altered\s+in|"
        r"frequency\s+of\s+.+?\s+was|incidence\s+.+?\s+was)\b",
        re.IGNORECASE,
    ),
)

_BOILERPLATE_RE = re.compile(
    r"(?:copyright\s*\u00a9|all\s+rights\s+reserved|downloaded\s+from|"
    r"permissions?\s*@|supplementary\s+information\s+is\s+available|"
    r"correspondence\s+(?:and\s+requests|should\s+be\s+addressed)|"
    r"received\s+for\s+review|communicated\s+by|published\s+online|"
    r"^\s*doi\s*:|https?://doi\.org/)",
    re.IGNORECASE,
)

_AFFILIATION_NOISE_RE = re.compile(
    r"(?:department\s+of|university\s+of|school\s+of\s+medicine|institute\s+of|"
    r"hospital|medical\s+center|baltimore,\s+md|boston,\s+ma|durham,\s+nc|"
    r"cambridge,\s+ma|\b[A-Z]{2}\s+\d{5}\b)",
    re.IGNORECASE,
)

_CONCATENATED_PDF_ARTIFACT_RE = re.compile(r"\b[A-Za-z]{18,}\b")
_OCR_EMPIRICAL_SUBSTRING_RE = re.compile(
    r"(?:demonstrated|significant|assocition|association|frequency|increased|decreased|localized)",
    re.IGNORECASE,
)


def _collapse_display_whitespace(text: str) -> str:
    """Produces a single-line human-readable preview while leaving verbatim_text untouched."""
    return " ".join(text.split())


def _infer_artifact_id_from_label(label: str) -> str | None:
    """Infers canonical table/figure identifier from a filename, sheet name, or caption."""
    match = _ARTIFACT_REF_RE.search(label.replace("_", " "))
    if match:
        kind_raw = " ".join(match.group("kind").split())
        num_raw = " ".join(match.group("num").split())
        return f"{kind_raw} {num_raw}"
    if re.fullmatch(r"S\d+[A-Za-z]?", label.strip(), flags=re.IGNORECASE):
        return f"Supplementary Table {label.strip().upper()}"
    return None


def _extract_supporting_references(
    text: str,
    context_artifact_id: str | None = None,
    dataset_ref: SearchableDatasetReference | None = None,
) -> list[SupportingReference]:
    """Identifies syntactic pointers to figures, tables, datasets, and citations."""
    refs: list[SupportingReference] = []
    seen: set[tuple[str, str]] = set()

    if dataset_ref is not None:
        ident = (
            dataset_ref.inferred_artifact_id
            or dataset_ref.worksheet_or_object
            or Path(dataset_ref.source_file).name
        )
        key = ("dataset_table", ident)
        seen.add(key)
        refs.append(
            SupportingReference(
                ref_type="dataset_table",
                identifier=ident,
                target_hint=f"{dataset_ref.reference_id} ({dataset_ref.source_file})",
            )
        )

    if context_artifact_id:
        lower_ctx = context_artifact_id.lower()
        r_type = (
            "supplementary_table"
            if ("supplementary table" in lower_ctx or "table s" in lower_ctx)
            else "supplementary_figure"
            if ("supplementary fig" in lower_ctx or "extended data fig" in lower_ctx)
            else "table"
            if "table" in lower_ctx
            else "figure"
        )
        key = (r_type, context_artifact_id)
        if key not in seen:
            seen.add(key)
            refs.append(SupportingReference(ref_type=r_type, identifier=context_artifact_id))

    for match in _ARTIFACT_REF_RE.finditer(text):
        kind = " ".join(match.group("kind").split())
        num = " ".join(match.group("num").split())
        ident = f"{kind} {num}"
        kind_lower = kind.lower()
        if "table" in kind_lower:
            r_type = (
                "supplementary_table"
                if ("supplementary" in kind_lower or num.upper().startswith("S"))
                else "table"
            )
        else:
            r_type = (
                "supplementary_figure"
                if (
                    "supplementary" in kind_lower
                    or "extended" in kind_lower
                    or num.upper().startswith("S")
                )
                else "figure"
            )
        key = (r_type, ident)
        if key not in seen:
            seen.add(key)
            refs.append(SupportingReference(ref_type=r_type, identifier=ident))

    for cit_match in _EXTERNAL_CITATION_RE.finditer(text):
        cit_txt = " ".join(cit_match.group(0).split())
        key = ("external_citation", cit_txt)
        if key not in seen:
            seen.add(key)
            refs.append(SupportingReference(ref_type="external_citation", identifier=cit_txt))

    return refs


def _extract_stated_metrics(text: str) -> list[str]:
    seen: list[str] = []
    for match in _METRIC_EXPRESSION_RE.finditer(text):
        val = " ".join(match.group(0).split())
        if val not in seen:
            seen.append(val)
    return seen


def _detect_heading_line(stripped_line: str) -> str | None:
    """Checks if a standalone short line is a structural section heading."""
    cleaned = stripped_line.strip("#* \t:.")
    if not cleaned or len(cleaned) > 65:
        return None
    for pattern, canonical_sec in _SECTION_HEADING_PATTERNS:
        if pattern.match(cleaned):
            return canonical_sec
    return None


def _split_sentences_with_offsets(text: str) -> list[tuple[int, int, str]]:
    """Splits text into ``(char_start, char_end, verbatim_slice)`` sentence spans."""
    spans: list[tuple[int, int, str]] = []
    n = len(text)
    start = 0

    # Advance past leading whitespace
    while start < n and text[start].isspace():
        start += 1

    idx = start
    while idx < n:
        ch = text[idx]
        is_boundary = False

        if ch in ".?!":
            next_idx = idx + 1
            # Skip closing quotes/brackets immediately after punctuation
            while next_idx < n and text[next_idx] in "\"')]}":
                next_idx += 1

            if next_idx >= n:
                is_boundary = True
            elif text[next_idx].isspace():
                # Check decimal numbers (e.g. 0.05)
                if (
                    ch == "."
                    and idx > 0
                    and text[idx - 1].isdigit()
                    and next_idx < n
                    and text[next_idx].isdigit()
                ):
                    is_boundary = False
                else:
                    # Inspect preceding word for abbreviations or single initials
                    word_start = idx - 1
                    while word_start >= start and text[word_start].isalpha():
                        word_start -= 1
                    prev_word = text[word_start + 1 : idx]
                    prev_lower = prev_word.lower()

                    probe = next_idx
                    while probe < n and text[probe].isspace():
                        probe += 1

                    next_char = text[probe] if probe < n else ""
                    if ch == "." and (
                        prev_lower in _ABBREVIATIONS
                        or (len(prev_word) == 1 and prev_word.isupper())
                    ):
                        is_boundary = False
                    elif next_char == "" or next_char.isupper() or next_char.isdigit():
                        is_boundary = True

        elif ch == "\n":
            # Paragraph break (blank line) forces a boundary
            next_nl = idx + 1
            while next_nl < n and text[next_nl] in " \t\r":
                next_nl += 1
            if next_nl < n and text[next_nl] == "\n":
                is_boundary = True

        if is_boundary:
            end = idx + 1 if ch in ".?!" else idx
            while end < n and text[end] in "\"')]}":
                end += 1
            # Trim trailing whitespace from span while keeping exact offsets
            trimmed_end = end
            while trimmed_end > start and text[trimmed_end - 1].isspace():
                trimmed_end -= 1
            if trimmed_end > start:
                spans.append((start, trimmed_end, text[start:trimmed_end]))
            start = end
            while start < n and text[start].isspace():
                start += 1
            idx = start
            continue

        idx += 1

    if start < n:
        trimmed_end = n
        while trimmed_end > start and text[trimmed_end - 1].isspace():
            trimmed_end -= 1
        if trimmed_end > start:
            spans.append((start, trimmed_end, text[start:trimmed_end]))

    return spans


def segment_text_with_offsets(
    full_text: str,
    *,
    paper_id: str | None,
    source_file: str,
    source_sha256: str | None,
    document_role: str,
    page_number: int | None,
    initial_section: str = SECTION_UNSECTIONED,
    initial_heading: str | None = None,
    has_seen_explicit_heading: bool = False,
) -> tuple[list[DocumentSegment], str, str | None, bool, list[str]]:
    """Segments a page or text document into prose/caption blocks with exact byte/char offsets."""
    if document_role == "correction":
        current_section = SECTION_CORRECTION
        current_heading = initial_heading or "CORRECTION"
        explicit_seen = True
    elif document_role == "supplement" and initial_section == SECTION_UNSECTIONED:
        current_section = SECTION_SUPPLEMENT
        current_heading = initial_heading
        explicit_seen = has_seen_explicit_heading
    else:
        current_section = initial_section
        current_heading = initial_heading
        explicit_seen = has_seen_explicit_heading

    segments: list[DocumentSegment] = []
    detected_sections: list[str] = []

    # Iterate line-by-line preserving exact character offsets into full_text
    lines_with_offsets: list[tuple[int, int, str]] = []
    pos = 0
    for raw_line in full_text.splitlines(keepends=True):
        lines_with_offsets.append((pos, pos + len(raw_line), raw_line))
        pos += len(raw_line)

    buf_start: int | None = None
    buf_end: int | None = None
    buf_kind = "prose"
    buf_section = current_section
    buf_heading = current_heading
    buf_artifact: str | None = None
    buf_explicit = explicit_seen

    def _flush_buffer() -> None:
        nonlocal buf_start, buf_end, buf_artifact
        if buf_start is None or buf_end is None or buf_end <= buf_start:
            buf_start = None
            buf_end = None
            buf_artifact = None
            return

        # Trim outer whitespace while updating exact offsets
        s_idx = buf_start
        e_idx = buf_end
        while s_idx < e_idx and full_text[s_idx].isspace():
            s_idx += 1
        while e_idx > s_idx and full_text[e_idx - 1].isspace():
            e_idx -= 1

        if e_idx > s_idx and buf_section not in SKIPPED_PROSE_SECTIONS:
            segments.append(
                DocumentSegment(
                    paper_id=paper_id,
                    source_file=source_file,
                    source_sha256=source_sha256,
                    document_role=document_role,
                    segment_kind=buf_kind,
                    text=full_text[s_idx:e_idx],
                    section=buf_section,
                    raw_section_heading=buf_heading,
                    page_number=page_number,
                    base_char_offset=s_idx,
                    table_or_figure_id=buf_artifact,
                    has_explicit_section=buf_explicit,
                )
            )
        buf_start = None
        buf_end = None
        buf_artifact = None

    for l_start, l_end, raw_line in lines_with_offsets:
        stripped = raw_line.strip()
        if not stripped:
            if buf_kind == "caption":
                _flush_buffer()
            elif buf_start is not None:
                buf_end = l_end
            continue

        # 1. Check standalone section heading
        detected_sec = _detect_heading_line(stripped)
        if detected_sec is not None:
            _flush_buffer()
            current_section = detected_sec
            current_heading = stripped
            explicit_seen = True
            if detected_sec not in detected_sections:
                detected_sections.append(detected_sec)
            continue

        # 2. Check structured abstract inline subheading (e.g., "Results: Among 2,377...")
        inline_abs = _INLINE_STRUCTURED_ABSTRACT_RE.match(stripped)
        if inline_abs and current_section in (SECTION_UNSECTIONED, SECTION_ABSTRACT):
            _flush_buffer()
            label = inline_abs.group(1).lower()
            current_section = (
                SECTION_CONCLUSIONS
                if label in ("conclusions", "interpretation")
                else SECTION_RESULTS
                if label in ("results", "findings")
                else SECTION_METHODS
                if label == "methods"
                else SECTION_ABSTRACT
            )
            current_heading = f"Abstract:{inline_abs.group(1)}"
            explicit_seen = True
            if current_section not in detected_sections:
                detected_sections.append(current_section)

        inline_upper = _INLINE_UPPER_SECTION_RE.match(stripped)
        if inline_upper:
            _flush_buffer()
            u_label = inline_upper.group(1).upper()
            current_section = (
                SECTION_METHODS
                if "METHOD" in u_label
                else SECTION_RESULTS
                if "RESULT" in u_label
                else SECTION_DISCUSSION
            )
            current_heading = inline_upper.group(1)
            explicit_seen = True
            if current_section not in detected_sections:
                detected_sections.append(current_section)

        # 3. Check Figure / Table caption start
        cap_match = _CAPTION_START_RE.match(stripped)
        if cap_match and current_section not in SKIPPED_PROSE_SECTIONS:
            _flush_buffer()
            artifact_raw = " ".join(cap_match.group("id").split())
            is_table = "table" in artifact_raw.lower()
            cap_section = (
                SECTION_TABLE_CAPTION if is_table else SECTION_FIGURE_CAPTION
            )
            if cap_section not in detected_sections:
                detected_sections.append(cap_section)
            buf_start = l_start
            buf_end = l_end
            buf_kind = "caption"
            buf_section = cap_section
            buf_heading = artifact_raw
            buf_artifact = _infer_artifact_id_from_label(artifact_raw) or artifact_raw
            buf_explicit = True
            continue

        # Accumulate into active buffer
        if buf_start is None:
            buf_start = l_start
            buf_end = l_end
            buf_kind = "prose"
            buf_section = current_section
            buf_heading = current_heading
            buf_artifact = None
            buf_explicit = explicit_seen
        else:
            buf_end = l_end

    _flush_buffer()
    if current_section not in detected_sections and segments:
        detected_sections.append(current_section)

    return segments, current_section, current_heading, explicit_seen, detected_sections


def _build_dataset_reference_and_table_segments(
    table: TableSheetContent,
    read_result: DocumentReadResult,
    ref_index: int,
    config: ClaimExtractionConfig,
) -> tuple[SearchableDatasetReference, list[DocumentSegment]]:
    """Indexes a tabular sheet/object and optionally builds summary-table claim segments."""
    src = read_result.source
    paper_prefix = src.paper_id or Path(src.file_name).stem
    ref_id = f"{paper_prefix}::DS-{ref_index:04d}"

    artifact_id = (
        _infer_artifact_id_from_label(table.sheet_name or "")
        or _infer_artifact_id_from_label(src.file_name)
        or (
            _infer_artifact_id_from_label(table.preamble[0]["text"])
            if table.preamble
            else None
        )
    )

    first_row_num = table.rows[0].row_number if table.rows else None
    last_row_num: int | None = None
    if first_row_num is not None:
        if not table.truncated and table.rows:
            last_row_num = table.rows[-1].row_number
        elif table.total_row_count is not None:
            last_row_num = first_row_num + table.total_row_count - 1

    row_range = (
        (first_row_num, last_row_num) if first_row_num is not None else None
    )
    effective_count = (
        table.total_row_count
        if table.total_row_count is not None
        else table.extracted_row_count
    )
    is_large = table.truncated or (effective_count > config.max_summary_table_rows)

    if src.detected_format in ("CSV", "TSV"):
        retrieval_method = "iter_csv_rows"
    elif src.detected_format == "XLSX":
        retrieval_method = "iter_xlsx_sheet_rows"
    else:
        retrieval_method = "read_document"

    dataset_ref = SearchableDatasetReference(
        reference_id=ref_id,
        paper_id=src.paper_id,
        source_file=src.relative_path,
        source_sha256=src.sha256,
        detected_format=src.detected_format,
        worksheet_or_object=table.sheet_name,
        inferred_artifact_id=artifact_id,
        header_row_number=table.header_row_number,
        row_range=row_range,
        extracted_row_count=table.extracted_row_count,
        total_row_count=table.total_row_count,
        is_large_dataset=is_large,
        columns=list(table.columns),
        preamble_lines=[p["text"] for p in table.preamble],
        retrieval_descriptor={
            "module": "src.document_reader",
            "method": retrieval_method,
            "file_path": src.relative_path,
            "sheet_name": table.sheet_name,
        },
    )

    table_segments: list[DocumentSegment] = []
    if not config.include_tabular_summary_claims or is_large:
        return dataset_ref, table_segments

    has_stat_columns = any(
        _SUMMARY_STAT_COLUMN_RE.search(col) for col in table.columns
    )
    if not has_stat_columns or not table.rows:
        return dataset_ref, table_segments

    for row_rec in table.rows:
        pairs = [
            f"{col}={val}"
            for col, val in row_rec.values.items()
            if val is not None and str(val).strip() != ""
        ]
        if len(pairs) < 2:
            continue
        row_text = "; ".join(pairs)
        table_segments.append(
            DocumentSegment(
                paper_id=src.paper_id,
                source_file=src.relative_path,
                source_sha256=src.sha256,
                document_role=src.document_role,
                segment_kind="tabular_row",
                text=row_text,
                section=SECTION_TABULAR_DATA,
                raw_section_heading=table.sheet_name or src.file_name,
                page_number=None,
                base_char_offset=0,
                table_or_figure_id=artifact_id,
                worksheet_name=table.sheet_name,
                row_number=row_rec.row_number,
                row_range=(row_rec.row_number, row_rec.row_number),
                dataset_reference_id=ref_id,
                has_explicit_section=True,
            )
        )

    return dataset_ref, table_segments


class HeuristicClaimBackend:
    """Deterministic, offline scientific claim extraction backend."""

    backend_name: str = "heuristic_v1"

    def extract_candidates(
        self,
        segments: list[DocumentSegment],
        config: ClaimExtractionConfig,
        unreliable_out: list[UnreliableSpanRecord] | None = None,
    ) -> list[CandidateClaim]:
        candidates: list[CandidateClaim] = []

        for segment in segments:
            if segment.segment_kind == "tabular_row":
                cand = self._extract_from_tabular_row(segment)
                if cand is not None and cand.confidence >= config.min_confidence:
                    candidates.append(cand)
                continue

            spans = _split_sentences_with_offsets(segment.text)
            for rel_start, rel_end, sentence in spans:
                cand = self._evaluate_prose_sentence(
                    segment=segment,
                    sentence=sentence,
                    rel_start=rel_start,
                    rel_end=rel_end,
                    unreliable_out=unreliable_out,
                )
                if cand is not None and cand.confidence >= config.min_confidence:
                    candidates.append(cand)

        return candidates

    def _extract_from_tabular_row(
        self, segment: DocumentSegment
    ) -> CandidateClaim | None:
        reasons = ["tabular_row_without_prose_context"]
        return CandidateClaim(
            segment=segment,
            verbatim_text=segment.text,
            category=CATEGORY_SECONDARY_FINDING,
            confidence=0.72,
            is_ambiguous=True,
            uncertainty_reasons=reasons,
            relative_char_start=0,
            relative_char_end=len(segment.text),
        )

    def _evaluate_prose_sentence(
        self,
        segment: DocumentSegment,
        sentence: str,
        rel_start: int,
        rel_end: int,
        unreliable_out: list[UnreliableSpanRecord] | None,
    ) -> CandidateClaim | None:
        collapsed = _collapse_display_whitespace(sentence)
        if len(collapsed) < 35 or len(collapsed) > 1_200:
            return None

        if _BOILERPLATE_RE.search(collapsed):
            return None

        # Reject author/affiliation header blocks
        if len(_AFFILIATION_NOISE_RE.findall(collapsed)) >= 2:
            return None

        words = re.findall(r"[A-Za-z]+", collapsed)
        if len(words) < 6:
            return None

        # Reject OCR symbol noise (e.g., halftone image ASCII artifacts)
        non_space_chars = [c for c in collapsed if not c.isspace()]
        symbol_chars = [
            c for c in non_space_chars if not c.isalnum() and c not in ".,;:()[]%-/±'\"="
        ]
        if non_space_chars and (len(symbol_chars) / len(non_space_chars)) > 0.18:
            if unreliable_out is not None:
                unreliable_out.append(
                    UnreliableSpanRecord(
                        source_file=segment.source_file,
                        page_number=segment.page_number,
                        section=segment.section,
                        excerpt=collapsed[:240],
                        reason="ocr_symbol_or_figure_image_noise",
                    )
                )
            return None

        # Detect garbled PDF table dumps or extreme OCR concatenation
        long_concat_tokens = _CONCATENATED_PDF_ARTIFACT_RE.findall(collapsed)
        digit_tokens = re.findall(r"\b\d+(?:\.\d+)?\b", collapsed)
        if len(digit_tokens) > 18 and len(words) < len(digit_tokens):
            if unreliable_out is not None:
                unreliable_out.append(
                    UnreliableSpanRecord(
                        source_file=segment.source_file,
                        page_number=segment.page_number,
                        section=segment.section,
                        excerpt=collapsed[:240],
                        reason="flattened_pdf_numeric_table_without_row_structure",
                    )
                )
            return None

        metrics = _extract_stated_metrics(collapsed)
        has_metrics = len(metrics) > 0
        has_ocr_empirical_anchor = bool(
            _OCR_EMPIRICAL_SUBSTRING_RE.search(collapsed)
        )

        if len(long_concat_tokens) >= 4 and not (
            has_metrics or (segment.section == SECTION_ABSTRACT and has_ocr_empirical_anchor)
        ):
            if unreliable_out is not None:
                unreliable_out.append(
                    UnreliableSpanRecord(
                        source_file=segment.source_file,
                        page_number=segment.page_number,
                        section=segment.section,
                        excerpt=collapsed[:240],
                        reason="severe_pdf_token_concatenation",
                    )
                )
            return None

        # Score conceptual categories
        has_limitation = any(p.search(collapsed) for p in _LIMITATION_PATTERNS)
        has_correction = (
            segment.section == SECTION_CORRECTION
            and bool(_CORRECTION_ASSERTION_RE.search(collapsed))
        )
        has_hypothesis = any(p.search(collapsed) for p in _HYPOTHESIS_PATTERNS)
        has_interpretation = any(
            p.search(collapsed) for p in _INTERPRETATION_PATTERNS
        )
        has_hedging = bool(_HEDGING_MODAL_RE.search(collapsed))
        has_method = any(p.search(collapsed) for p in _METHOD_PATTERNS)
        has_empirical = any(
            p.search(collapsed) for p in _EMPIRICAL_FINDING_PATTERNS
        ) or (bool(long_concat_tokens) and has_ocr_empirical_anchor and has_metrics)

        # Correction notices: only extract explicit errata assertions
        if segment.section == SECTION_CORRECTION:
            if not has_correction:
                return None
            return CandidateClaim(
                segment=segment,
                verbatim_text=sentence,
                category=CATEGORY_LIMITATION,
                confidence=0.88,
                is_ambiguous=False,
                uncertainty_reasons=[],
                relative_char_start=rel_start,
                relative_char_end=rel_end,
            )

        scores: dict[str, float] = {
            CATEGORY_LIMITATION: 0.0,
            CATEGORY_HYPOTHESIS: 0.0,
            CATEGORY_INTERPRETATION: 0.0,
            CATEGORY_METHODOLOGICAL: 0.0,
            CATEGORY_PRIMARY_FINDING: 0.0,
            CATEGORY_SECONDARY_FINDING: 0.0,
        }

        if has_limitation or segment.section == SECTION_LIMITATIONS:
            scores[CATEGORY_LIMITATION] += 0.82 if has_limitation else 0.55
            if has_metrics:
                scores[CATEGORY_LIMITATION] += 0.08

        if has_hypothesis:
            scores[CATEGORY_HYPOTHESIS] += 0.80
            if has_hedging:
                scores[CATEGORY_HYPOTHESIS] += 0.06

        if has_interpretation:
            scores[CATEGORY_INTERPRETATION] += 0.76
            if segment.section in (SECTION_DISCUSSION, SECTION_CONCLUSIONS):
                scores[CATEGORY_INTERPRETATION] += 0.08

        if has_method or segment.section == SECTION_METHODS:
            if has_method:
                scores[CATEGORY_METHODOLOGICAL] += 0.68
            elif has_metrics:
                scores[CATEGORY_METHODOLOGICAL] += 0.52
            if segment.section == SECTION_METHODS:
                scores[CATEGORY_METHODOLOGICAL] += 0.14

        # Hard precedence guard (Requirement 5):
        # An author's interpretation or hypothesis must NOT become an empirical finding.
        governed_by_speculation_or_interpretation = (
            has_hypothesis
            or has_interpretation
            or (has_hedging and not has_metrics)
        )

        if (
            not governed_by_speculation_or_interpretation
            and not has_limitation
            and segment.section != SECTION_METHODS
        ):
            if has_empirical or (
                has_metrics and segment.segment_kind == "caption"
            ):
                base_emp = 0.68 if has_empirical else 0.56
                if has_metrics:
                    base_emp += 0.16
                if segment.section in (SECTION_ABSTRACT, SECTION_CONCLUSIONS):
                    scores[CATEGORY_PRIMARY_FINDING] += base_emp + 0.06
                elif (
                    segment.section in (SECTION_RESULTS, SECTION_UNSECTIONED)
                    and has_empirical
                    and has_metrics
                ):
                    scores[CATEGORY_PRIMARY_FINDING] += base_emp
                else:
                    scores[CATEGORY_SECONDARY_FINDING] += base_emp

        ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
        best_category, best_score = ranked[0]
        second_category, second_score = ranked[1]

        if best_score < 0.45:
            return None

        uncertainty_reasons: list[str] = []
        confidence = min(0.95, best_score)

        if second_score >= 0.45 and (best_score - second_score) < 0.15:
            uncertainty_reasons.append(
                f"competing_category_signals:{best_category}_vs_{second_category}"
            )
            confidence -= 0.10

        if has_empirical and (has_interpretation or has_hypothesis):
            uncertainty_reasons.append(
                "mixed_empirical_and_interpretive_clause"
            )
            confidence -= 0.06

        if has_hedging and best_category in (
            CATEGORY_PRIMARY_FINDING,
            CATEGORY_SECONDARY_FINDING,
        ):
            uncertainty_reasons.append("hedged_or_modal_qualifier")
            confidence -= 0.08

        if not segment.has_explicit_section and segment.section == SECTION_UNSECTIONED:
            uncertainty_reasons.append("missing_explicit_section_heading")
            confidence -= 0.05

        if long_concat_tokens:
            uncertainty_reasons.append("pdf_token_concatenation_artifact")
            confidence -= 0.08

        confidence = max(0.35, min(0.95, confidence))
        is_ambiguous = len(uncertainty_reasons) > 0

        return CandidateClaim(
            segment=segment,
            verbatim_text=sentence,
            category=best_category,
            confidence=confidence,
            is_ambiguous=is_ambiguous,
            uncertainty_reasons=uncertainty_reasons,
            relative_char_start=rel_start,
            relative_char_end=rel_end,
        )


def validate_and_ground_candidate(
    candidate: CandidateClaim,
    claim_id: str,
    backend_name: str,
    source_lookup: dict[tuple[str, int | None], str],
    dataset_lookup: dict[str, SearchableDatasetReference],
) -> tuple[ScientificClaim | None, RejectedCandidateRecord | None]:
    """Enforces verbatim source grounding and Phase 4 non-judgment invariants."""
    seg = candidate.segment
    proposed = candidate.verbatim_text

    if not proposed or not proposed.strip():
        return None, RejectedCandidateRecord(
            source_file=seg.source_file,
            page_number=seg.page_number,
            proposed_text=proposed,
            reason="empty_candidate_text",
        )

    lowered_verdict = candidate.verification_status.strip().lower()
    if (
        lowered_verdict in FORBIDDEN_PHASE4_VERDICTS
        or candidate.verification_status != VERIFICATION_STATUS_NOT_VERIFIED
    ):
        return None, RejectedCandidateRecord(
            source_file=seg.source_file,
            page_number=seg.page_number,
            proposed_text=proposed,
            reason=f"forbidden_phase4_verification_judgment:{candidate.verification_status}",
        )

    if candidate.category not in VALID_CLAIM_CATEGORIES:
        return None, RejectedCandidateRecord(
            source_file=seg.source_file,
            page_number=seg.page_number,
            proposed_text=proposed,
            reason=f"invalid_claim_category:{candidate.category}",
        )

    char_start: int | None = None
    char_end: int | None = None

    if seg.segment_kind in ("prose", "caption"):
        full_source_text = source_lookup.get((seg.source_file, seg.page_number))
        if full_source_text is None:
            return None, RejectedCandidateRecord(
                source_file=seg.source_file,
                page_number=seg.page_number,
                proposed_text=proposed,
                reason="missing_source_page_for_grounding",
            )

        if (
            candidate.relative_char_start is not None
            and candidate.relative_char_end is not None
        ):
            abs_start = seg.base_char_offset + candidate.relative_char_start
            abs_end = seg.base_char_offset + candidate.relative_char_end
            if full_source_text[abs_start:abs_end] == proposed:
                char_start = abs_start
                char_end = abs_end

        if char_start is None:
            # Fallback exact substring lookup within the segment window
            rel_idx = seg.text.find(proposed)
            if rel_idx != -1:
                abs_start = seg.base_char_offset + rel_idx
                abs_end = abs_start + len(proposed)
                if full_source_text[abs_start:abs_end] == proposed:
                    char_start = abs_start
                    char_end = abs_end

        if char_start is None or char_end is None:
            return None, RejectedCandidateRecord(
                source_file=seg.source_file,
                page_number=seg.page_number,
                proposed_text=proposed,
                reason="ungrounded_or_altered_source_text",
            )
    else:
        # Tabular row claim must match the exact serialized row segment
        if proposed != seg.text:
            return None, RejectedCandidateRecord(
                source_file=seg.source_file,
                page_number=seg.page_number,
                proposed_text=proposed,
                reason="altered_tabular_row_text",
            )

    ds_ref = (
        dataset_lookup.get(seg.dataset_reference_id)
        if seg.dataset_reference_id
        else None
    )
    supporting_refs = _extract_supporting_references(
        text=proposed,
        context_artifact_id=seg.table_or_figure_id,
        dataset_ref=ds_ref,
    )
    ev_status = (
        EVIDENCE_REF_IDENTIFIED
        if supporting_refs
        else EVIDENCE_REF_NONE_YET
    )
    stated_metrics = _extract_stated_metrics(proposed)

    provenance = ClaimProvenance(
        paper_id=seg.paper_id,
        source_file=seg.source_file,
        source_sha256=seg.source_sha256,
        document_role=seg.document_role,
        section=seg.section,
        raw_section_heading=seg.raw_section_heading,
        page_number=seg.page_number,
        table_or_figure_id=seg.table_or_figure_id,
        worksheet_name=seg.worksheet_name,
        row_number=seg.row_number,
        row_range=seg.row_range,
        char_start=char_start,
        char_end=char_end,
        dataset_reference_id=seg.dataset_reference_id,
    )

    claim = ScientificClaim(
        claim_id=claim_id,
        category=candidate.category,
        verbatim_text=proposed,
        display_excerpt=_collapse_display_whitespace(proposed),
        provenance=provenance,
        evidence_reference_status=ev_status,
        verification_status=VERIFICATION_STATUS_NOT_VERIFIED,
        supporting_references=supporting_refs,
        stated_metrics=stated_metrics,
        confidence=candidate.confidence,
        is_ambiguous=candidate.is_ambiguous,
        uncertainty_reasons=list(candidate.uncertainty_reasons),
        extractor_backend=backend_name,
    )
    return claim, None


def extract_claims_from_read_result(
    read_result: DocumentReadResult,
    *,
    config: ClaimExtractionConfig | None = None,
    backend: ClaimExtractionBackend | None = None,
    starting_claim_index: int = 1,
    starting_dataset_index: int = 1,
) -> DocumentClaimsResult:
    """Extracts grounded claims and dataset references from a ``DocumentReadResult``."""
    active_config = config or ClaimExtractionConfig()
    active_backend = backend or HeuristicClaimBackend()
    src = read_result.source

    doc_result = DocumentClaimsResult(
        paper_id=src.paper_id,
        source_file=src.relative_path,
        source_sha256=src.sha256,
        document_role=src.document_role,
        reader_status=read_result.status,
        warnings=list(read_result.warnings),
    )

    if not read_result.success or read_result.status != STATUS_OK:
        if read_result.error_message:
            doc_result.warnings.append(
                f"Skipped unreadable/failed document ({read_result.status}): "
                f"{read_result.error_message}"
            )
        return doc_result

    if (
        src.document_role == "documentation"
        and not active_config.include_documentation_files
    ):
        return doc_result

    segments: list[DocumentSegment] = []
    source_lookup: dict[tuple[str, int | None], str] = {}
    dataset_lookup: dict[str, SearchableDatasetReference] = {}
    detected_sections: list[str] = []

    if read_result.content_kind == CONTENT_PDF:
        running_section = SECTION_UNSECTIONED
        running_heading: str | None = None
        seen_explicit = False

        for page in read_result.pages:
            source_lookup[(src.relative_path, page.page_number)] = page.text
            (
                page_segs,
                running_section,
                running_heading,
                seen_explicit,
                page_secs,
            ) = segment_text_with_offsets(
                page.text,
                paper_id=src.paper_id,
                source_file=src.relative_path,
                source_sha256=src.sha256,
                document_role=src.document_role,
                page_number=page.page_number,
                initial_section=running_section,
                initial_heading=running_heading,
                has_seen_explicit_heading=seen_explicit,
            )
            segments.extend(page_segs)
            for sec in page_secs:
                if sec not in detected_sections:
                    detected_sections.append(sec)

    elif (
        read_result.content_kind == CONTENT_TEXT
        and read_result.text_content is not None
    ):
        raw_text = read_result.text_content.text
        source_lookup[(src.relative_path, None)] = raw_text
        text_segs, _, _, _, text_secs = segment_text_with_offsets(
            raw_text,
            paper_id=src.paper_id,
            source_file=src.relative_path,
            source_sha256=src.sha256,
            document_role=src.document_role,
            page_number=None,
        )
        segments.extend(text_segs)
        for sec in text_secs:
            if sec not in detected_sections:
                detected_sections.append(sec)

    elif read_result.content_kind == CONTENT_TABULAR:
        ds_idx = starting_dataset_index
        for table in read_result.tables:
            ds_ref, tab_segs = _build_dataset_reference_and_table_segments(
                table=table,
                read_result=read_result,
                ref_index=ds_idx,
                config=active_config,
            )
            ds_idx += 1
            doc_result.dataset_references.append(ds_ref)
            dataset_lookup[ds_ref.reference_id] = ds_ref
            segments.extend(tab_segs)
        if segments and SECTION_TABULAR_DATA not in detected_sections:
            detected_sections.append(SECTION_TABULAR_DATA)

    doc_result.detected_sections = detected_sections

    raw_candidates = active_backend.extract_candidates(
        segments=segments,
        config=active_config,
        unreliable_out=doc_result.unreliable_spans,
    )

    paper_prefix = src.paper_id or Path(src.file_name).stem
    claim_counter = starting_claim_index
    seen_spans: set[tuple[int | None, int | None, int | None, int | None, str]] = set()

    for cand in raw_candidates:
        if (
            active_config.max_claims_per_document is not None
            and len(doc_result.claims) >= active_config.max_claims_per_document
        ):
            doc_result.warnings.append(
                f"Reached max_claims_per_document={active_config.max_claims_per_document}."
            )
            break

        tentative_id = f"{paper_prefix}::CLM-{claim_counter:04d}"
        grounded_claim, rejected = validate_and_ground_candidate(
            candidate=cand,
            claim_id=tentative_id,
            backend_name=active_backend.backend_name,
            source_lookup=source_lookup,
            dataset_lookup=dataset_lookup,
        )

        if rejected is not None:
            doc_result.rejected_candidates.append(rejected)
            continue

        if grounded_claim is not None:
            prov = grounded_claim.provenance
            dedup_key = (
                prov.page_number,
                prov.char_start,
                prov.char_end,
                prov.row_number,
                grounded_claim.verbatim_text,
            )
            if dedup_key in seen_spans:
                continue
            seen_spans.add(dedup_key)
            doc_result.claims.append(grounded_claim)
            claim_counter += 1

    return doc_result


def extract_claims_from_file(
    file_path: Path | str,
    *,
    paper_id: str | None = None,
    config: ClaimExtractionConfig | None = None,
    backend: ClaimExtractionBackend | None = None,
) -> DocumentClaimsResult:
    """Reads a single document via ``document_reader`` and extracts grounded claims."""
    active_config = config or ClaimExtractionConfig()
    reader_cfg = ReaderConfig(
        max_rows_per_table=active_config.reader_max_rows_per_table,
        project_root=active_config.project_root,
    )
    read_res = read_document(
        file_path,
        config=reader_cfg,
        paper_id=paper_id,
        raise_on_error=False,
    )
    return extract_claims_from_read_result(
        read_res,
        config=active_config,
        backend=backend,
    )


def extract_claims_for_paper(
    paper_entry: dict[str, Any],
    *,
    config: ClaimExtractionConfig | None = None,
    backend: ClaimExtractionBackend | None = None,
) -> PaperClaimsResult:
    """Extracts claims and searchable dataset references across one paper entry."""
    active_config = config or ClaimExtractionConfig()
    active_backend = backend or HeuristicClaimBackend()
    project_root = (active_config.project_root or DEFAULT_PROJECT_ROOT).resolve()

    paper_id = paper_entry["paper_id"]
    paper_res = PaperClaimsResult(paper_id=paper_id)
    reader_cfg = ReaderConfig(
        max_rows_per_table=active_config.reader_max_rows_per_table,
        project_root=project_root,
    )

    next_claim_idx = 1
    next_ds_idx = 1

    for file_record in paper_entry.get("files", []):
        rel_path = file_record["relative_path"]
        read_res = read_document(
            project_root / rel_path,
            config=reader_cfg,
            paper_id=paper_id,
            raise_on_error=False,
        )
        doc_claims = extract_claims_from_read_result(
            read_res,
            config=active_config,
            backend=active_backend,
            starting_claim_index=next_claim_idx,
            starting_dataset_index=next_ds_idx,
        )
        next_claim_idx += len(doc_claims.claims)
        next_ds_idx += len(doc_claims.dataset_references)
        paper_res.documents.append(doc_claims)

    return paper_res


def extract_claims_for_collection(
    inventory: dict[str, Any] | None = None,
    *,
    config: ClaimExtractionConfig | None = None,
    backend: ClaimExtractionBackend | None = None,
) -> CollectionClaimsReport:
    """Runs claim extraction across all papers in the inventory."""
    active_config = config or ClaimExtractionConfig()
    active_backend = backend or HeuristicClaimBackend()
    project_root = (active_config.project_root or DEFAULT_PROJECT_ROOT).resolve()
    active_inventory = inventory or build_document_inventory(
        project_root=project_root
    )

    report = CollectionClaimsReport(
        extractor_backend=active_backend.backend_name
    )
    for paper_entry in active_inventory.get("papers", []):
        report.papers.append(
            extract_claims_for_paper(
                paper_entry,
                config=active_config,
                backend=active_backend,
            )
        )
    return report


def save_claims_report(
    report: CollectionClaimsReport,
    output_path: Path | str,
) -> Path:
    """Serializes a ``CollectionClaimsReport`` to UTF-8 JSON."""
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        json.dump(report.to_dict(), handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")
    return target
