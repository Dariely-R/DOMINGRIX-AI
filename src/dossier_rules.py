"""P3 rules for DOMINGRIX AI dossiers (DOSSIER_SPEC.md rev. 2).

Pure data and pure functions only: template catalogues, classification tables,
principal-claim selection, editorial-recommendation rules, ``support_basis``,
word counting and the forbidden-term checks. Nothing here reads files or writes.

Every sentence of a dossier is either a template from ``CATALOGUES`` (with its
``template_id``) or verbatim artifact text (with its ``source_field``). There is
no free-form generation and no language model.
"""

from __future__ import annotations

import re
import string
from typing import Any, Iterable, Mapping

RULES_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0.0"
ARTIFACT_TYPE_DOSSIER = "domingrix_paper_dossier"
ARTIFACT_TYPE_COLLECTION = "domingrix_collection_summary"
GENERATOR_ENGINE = "deterministic_dossier_v1"
DEFAULT_LANGUAGE = "en"
SUPPORTED_LANGUAGES = ("en", "es")
MAX_SUMMARY_WORDS = 150
MAX_PRINCIPAL_CLAIMS = 10
MAX_AUTHOR_QUESTIONS = 10


class DossierRuleError(Exception):
    """A rule of DOSSIER_SPEC.md cannot be satisfied; generation must fail."""


class CatalogueUnavailableError(DossierRuleError):
    """No human-approved template catalogue exists for the requested language (D1)."""


# ---------------------------------------------------------------------------
# Template catalogue (D1: 'en' default; 'es' only with a human-approved catalogue)
# ---------------------------------------------------------------------------

CATALOGUE_EN: dict[str, str] = {
    # Summary (≤150 words; describes the assessment, never the science)
    "SUM-01": "This dossier assesses {paper_label} ({n_documents} documents, {n_datasets} datasets). "
              "{n_claims} claims were extracted; {n_principal} are listed as principal claims.",
    "SUM-02": "Phase 5 verdicts: {n_verified} verified against their stated scope ({verified_scopes}), "
              "{n_contradicted} contradicted, {n_cannot} could not be assessed.",
    "SUM-03": "Phase 6 reproducibility: {n_partial} partially reproduced (scope-limited), "
              "{n_not_assessable} not assessable (no executable scientific check), "
              "{n_not_reproduced} not reproduced.",
    "SUM-04": "No claim had its original analysis fully reproduced.",
    "SUM-05": "Most frequent information gap: {gap_code} ({gap_claims} claims).",
    "SUM-06": "No information gaps were recorded.",
    "SUM-07": "Technical recommendation category: {category} (not a journal decision).",
    # Empty sections
    "EMPTY-01": "No principal claims were identified.",
    "EMPTY-02": "No reporting problems were documented in the checks performed. "
                "This does not assert that none exist.",
    "EMPTY-03": "No information gaps were recorded.",
    "EMPTY-04": "No scope or pipeline notes were recorded.",
    "EMPTY-05": "No unclassified Phase 6 explanations were recorded.",
    "EMPTY-06": "No author questions were generated.",
    # Fixed notices
    "PROV-01": "Provenance checks verify that files match their published hashes. They verify "
               "the origin of the data, not scientific reproducibility.",
    "NA-01": "This is not evidence against the claim.",
    "P6N-01": "Explanation recorded by the reproducibility assessment (unclassified).",
    "CODE-01": "No analysis code was provided in the paper materials.",
    "CODE-02": "Code was provided ({code_files}); it was not executed by this system.",
    "CODE-03": "mentioned; not retrieved or verified",
    "AQ-OVERFLOW-01": "{n} additional gaps have no question of their own because of the limit of 10; "
                      "they are listed in the information gaps section.",
    # Author questions (neutral tone)
    "Q-DATA-01": "Could the authors make available the underlying data supporting {claims} "
                 "(e.g., {unavailable_data})?",
    "Q-VARS-01": "The provided table {dataset} does not include the variables needed to check {claims}. "
                 "Could the authors provide them?",
    "Q-ANALYSIS-01": "Could the authors provide the analysis specification or code needed to reproduce "
                     "{claims} from the reported data?",
    "Q-COMPOUND-01": "Part of {claims} ({n_units} atomic statements) could not be traced to the provided "
                     "materials. Could the authors indicate its source?",
    "Q-DISC-01": "The value reported in {claim_citation} differs from {evidence_citation} "
                 "({reported} vs {observed}). Could the authors clarify this difference?",
    # Recommendation (technical categories; D2)
    "REC-01": "Request clarification from the authors about the documented discrepancies before any "
              "editorial decision.",
    "REC-02": "Request the indicated materials (data, variables or analysis specification) so that "
              "principal claims {principals} can be verified.",
    "REC-03": "A reliable recommendation cannot be determined with the available evidence.",
    "REC-NOTE": "Recommendation derived only from documented automated checks; it does not replace "
                "peer review.",
    "REC-NOTE-2": "Technical category of DOMINGRIX AI; it does not correspond to a journal "
                  "editorial decision.",
    # Collection summary
    "COLL-01": "Literal term coincidences; they do not imply agreement and their concordance has not "
               "been assessed (NOT_ASSESSED).",
    "COLL-02": "Contradictions between papers were not assessed; within the papers, {n} reporting "
               "problems were documented.",
    # Fixed limitations
    "LIM-01": "Deterministic heuristic claim extraction (heuristic_v1); claims may be missed.",
    "LIM-02": "No language models are used; the summary describes the assessment, not the "
              "scientific content.",
    "LIM-03": "Code is never executed.",
    "LIM-04": "Reproduction recipes exist only for some papers; all other claims are NOT_ASSESSABLE "
              "for reproducibility.",
    "LIM-05": "Provenance verifies files, not science.",
    "LIM-06": "Sections are assigned by a heuristic segmenter.",
    "LIM-07": "Papers are not compared semantically with each other.",
    "LIM-08": "Free-text explanations from Phase 6 are shown unclassified.",
}

# Display labels and headings used by the Markdown renderer (fixed strings, per language).
LABELS_EN: dict[str, str] = {
    "H-DOSSIER": "DOMINGRIX AI dossier",
    "H-COLLECTION": "DOMINGRIX AI collection summary",
    "H-SUMMARY": "1. Summary",
    "H-PRINCIPAL": "2. Principal claims",
    "H-ASSESSMENTS": "3. Evidence and verdict per principal claim",
    "H-DATA": "4. Data check",
    "H-CODE": "5. Code check",
    "H-GAPS": "6. Information gaps",
    "H-REPORTING": "7. Reporting problems",
    "H-SCOPE": "8. Scope and pipeline notes",
    "H-P6N": "8b. Unclassified Phase 6 explanations",
    "H-QUESTIONS": "9. Questions to the authors",
    "H-RECOMMENDATION": "10. Technical recommendation",
    "H-ALLCLAIMS": "11. All claims",
    "H-CITATIONS": "12. Citations",
    "H-LIMITATIONS": "13. Limitations",
    "H-VERIFICATION": "Verification (Phase 5)",
    "H-REPRODUCIBILITY": "Reproducibility (Phase 6)",
    "H-CLAIM-LIMITATIONS": "Limitations",
    "H-DATA-MATERIALS": "Data materials provided",
    "H-DATA-SCIENTIFIC": "Scientific checks on the data (Phase 6)",
    "H-PROVENANCE": "File provenance",
    "H-SCI-CHECKS": "Scientific checks",
    "H-PROV-CHECKS": "Provenance checks",
    "H-COLL-PAPERS": "Papers",
    "H-COLL-CONCORDANT": "Concordant findings",
    "H-COLL-CONTRADICTIONS": "Cross-paper contradictions",
    "H-COLL-SHARED": "Shared data",
    "H-COLL-NEEDED": "Additional evidence needed",
    "H-COLL-LIMITATIONS": "General limitations",
    "L-CONTENT-HASH": "content_hash",
    "L-RULES": "rules_version",
    "L-LANGUAGE": "language",
    "L-RUN-INDEX": "run_index",
    "L-VERDICT-CONFIDENCE": "Phase 5 verdict confidence",
    "L-VERIFIED-AGAINST": "verified against",
    "L-SECTION-UNDETERMINED": "section not determined",
    "L-FILE-LEVEL": "file-level location",
    "L-NOT-IDENTIFIED": "(not identified)",
    "L-SUPPORT-BASIS": "Support basis",
    "L-JUSTIFICATION": "Justification",
    "L-CATEGORY": "Category",
    "L-STATUS": "Status",
    "L-NOTICE": "Notice (verbatim)",
    "L-ASSESSMENT-SCOPE": "assessment_scope",
    "L-NONE": "none",
    "L-CODE-STATE": "State",
    "L-PACKAGE-MATERIALS": "Package materials (data or documentation; not analysis code)",
    "L-AVAILABILITY": "Code availability mentions",
    "L-OVERFLOW": "Overflow",
    "L-SHARED-TERMS": "Shared terms (exact literal tokens)",
    "L-IDENTICAL-FILES": "Identical files across papers (exact sha256)",
    "L-MATERIALS-BY-PAPER": "Data materials by paper",
    "L-CODE-LABEL-PREFIX": "Code",
}

# Labels for structured source codes (never derived from free text).
SOURCE_CODE_LABELS_EN: dict[str, str] = {
    "missing_underlying_data": "Underlying data not available in the provided materials",
    "related_table_lacks_required_variables": "Provided table lacks the variables required for the check",
    "analysis_not_reproducible_from_summary_data": "Analysis cannot be reproduced from the summary data provided",
    "compound_claim_partially_unverifiable": "Part of a compound claim could not be traced",
    "non_empirical_interpretation_or_hypothesis": "Interpretation or hypothesis: not empirically verifiable by its nature",
    "external_literature_reference": "Relies on external literature",
    "prose_repetition_only": "Only repeated elsewhere in the prose (no independent evidence)",
    "ambiguous_or_ocr_corrupted_claim": "Ambiguous or text-extraction-corrupted claim (pipeline limitation)",
    "pdf_token_concatenation_artifact": "PDF token concatenation artifact (pipeline limitation)",
    "missing_explicit_section_heading": "No explicit section heading (pipeline limitation)",
    "competing_category_signals": "Competing category signals (pipeline limitation)",
    "tabular_row_without_prose_context": "Table row without prose context (pipeline limitation)",
    "mixed_empirical_and_interpretive_clause": "Mixed empirical and interpretive clause (pipeline limitation)",
    "Contradicted": "Phase 5 verdict: Contradicted",
    "NOT_REPRODUCED": "Phase 6 status: NOT_REPRODUCED",
    "discrepancy_category": "Phase 5 discrepancy category",
}

# Human-approved catalogues by language. 'es' is intentionally absent until a person writes and
# reviews it (D1). Requesting 'es' therefore fails; languages are never mixed or machine-translated.
CATALOGUES: dict[str, dict[str, dict[str, str]]] = {
    "en": {"templates": CATALOGUE_EN, "labels": LABELS_EN, "source_codes": SOURCE_CODE_LABELS_EN},
}


def catalogue(language: str) -> Mapping[str, Mapping[str, str]]:
    if language not in SUPPORTED_LANGUAGES:
        raise DossierRuleError(f"Unsupported language {language!r}; expected one of {SUPPORTED_LANGUAGES}.")
    if language not in CATALOGUES:
        raise CatalogueUnavailableError(
            f"No human-approved template catalogue for language {language!r} (decision D1). "
            "Generation refused: templates are never machine-translated."
        )
    cat = CATALOGUES[language]
    missing = set(CATALOGUE_EN) - set(cat["templates"])
    if missing:
        raise CatalogueUnavailableError(f"Catalogue {language!r} lacks templates {sorted(missing)}.")
    return cat


def render_template(language: str, template_id: str, **values: Any) -> dict[str, Any]:
    """Returns a text_block {text, template_id}. Every placeholder must be supplied."""
    text = catalogue(language)["templates"][template_id]
    fields = {f for _, f, _, _ in string.Formatter().parse(text) if f}
    missing = fields - set(values)
    if missing:
        raise DossierRuleError(f"Template {template_id} missing values {sorted(missing)}")
    return {"template_id": template_id, "text": text.format(**values)}


def verbatim_block(text: str, source_field: str, citation_ids: Iterable[str] | None = None) -> dict[str, Any]:
    block: dict[str, Any] = {"source_field": source_field, "text": text}
    if citation_ids:
        block["citation_ids"] = list(citation_ids)
    return block


# ---------------------------------------------------------------------------
# Status labels (R-03, R-04, R-06)
# ---------------------------------------------------------------------------

PHASE6_STATUS_LABELS = {
    "REPRODUCED": "Reproduced",
    "NOT_REPRODUCED": "Not reproduced",
    "PARTIALLY_REPRODUCED": "Partially reproduced (scope-limited)",
    "NOT_ASSESSABLE": "Not assessable (no executable scientific check)",
    "INVALID_INPUT": "Invalid input",
    "STALE_INPUT": "Stale input",
}
DIMENSION_LABEL_TRANSCRIPTION_ONLY = "Transcription verified"
DIMENSION_LABEL_LIMITED_SCOPE = "Limited-scope checks passed"
DIMENSION_LABEL_EXECUTED_IN_PARTIAL = "Executed checks within tolerance (scope-limited)"
SCIENTIFIC_CATEGORIES = (
    "transcription", "internal_consistency", "recomputation_from_counts", "original_analysis_reproduction",
)
CATEGORY_PROVENANCE = "provenance"


def phase6_status_label(status: str) -> str:
    if status not in PHASE6_STATUS_LABELS:
        raise DossierRuleError(f"Unknown Phase 6 status {status!r}")
    return PHASE6_STATUS_LABELS[status]


def dimension_display_label(claim_status: str, dimension: Mapping[str, Any],
                            scientific_checks: Iterable[Mapping[str, Any]]) -> str:
    """Fixed display label for a Phase 6 dimension (mirrors the R1 UI rule, R-06).

    A REPRODUCED dimension never displays the bare word "Reproduced" inside a claim
    that is PARTIALLY_REPRODUCED or NOT_ASSESSABLE (R-03).
    """
    d_status = dimension["status"]
    if claim_status == "NOT_ASSESSABLE" and d_status == "REPRODUCED":
        executed = [c for c in scientific_checks
                    if c["dimension"] == dimension["dimension"] and c["status"] == "REPRODUCED"]
        if executed and all(c["category"] == "transcription" for c in executed):
            return DIMENSION_LABEL_TRANSCRIPTION_ONLY
        return DIMENSION_LABEL_LIMITED_SCOPE
    if claim_status == "PARTIALLY_REPRODUCED" and d_status == "REPRODUCED":
        return DIMENSION_LABEL_EXECUTED_IN_PARTIAL
    return phase6_status_label(d_status)


# ---------------------------------------------------------------------------
# Classification of gaps and problems (§4). Only structured codes; never free text.
# ---------------------------------------------------------------------------

INFORMATION_GAP_CODES = (
    "missing_underlying_data",
    "related_table_lacks_required_variables",
    "analysis_not_reproducible_from_summary_data",
    "compound_claim_partially_unverifiable",
)
SCOPE_NOTE_GAP_CODES = (
    "non_empirical_interpretation_or_hypothesis",
    "external_literature_reference",
    "prose_repetition_only",
    "ambiguous_or_ocr_corrupted_claim",
)
UNCERTAINTY_CODES = (
    "pdf_token_concatenation_artifact",
    "missing_explicit_section_heading",
    "competing_category_signals",  # prefix: competing_category_signals:*
    "tabular_row_without_prose_context",
    "mixed_empirical_and_interpretive_clause",
)
QUESTION_TEMPLATE_BY_CODE = {
    "missing_underlying_data": "Q-DATA-01",
    "related_table_lacks_required_variables": "Q-VARS-01",
    "analysis_not_reproducible_from_summary_data": "Q-ANALYSIS-01",
    "compound_claim_partially_unverifiable": "Q-COMPOUND-01",
    "Contradicted": "Q-DISC-01",
    "NOT_REPRODUCED": "Q-DISC-01",
    "discrepancy_category": "Q-DISC-01",
}


def classify_gap_reason(code: str | None) -> str | None:
    """Maps a Phase 5 ``assessment_gap_reason`` to its group. Unknown codes fail (§4)."""
    if code is None:
        return None
    if code in INFORMATION_GAP_CODES:
        return "information_gap"
    if code in SCOPE_NOTE_GAP_CODES:
        return "scope_or_pipeline_note"
    raise DossierRuleError(f"Unrecognised Phase 5 assessment_gap_reason {code!r}: refusing to classify by default.")


def uncertainty_code(raw: str) -> str:
    """Normalises an uncertainty reason/flag to its table code. Unknown codes fail (§4)."""
    base = raw.split(":", 1)[0]
    if base not in UNCERTAINTY_CODES:
        raise DossierRuleError(f"Unrecognised uncertainty code {raw!r}: refusing to classify by default.")
    return base


# ---------------------------------------------------------------------------
# Principal claims (§3.2): deterministic, no score thresholds.
# ---------------------------------------------------------------------------

PRINCIPAL_PROSE_SECTIONS = ("abstract", "results", "unsectioned_body", "discussion", "conclusions")
NON_PRINCIPAL_SECTIONS = ("tabular_data", "figure_caption", "table_caption")


def document_order_key(claim: Mapping[str, Any]) -> tuple:
    prov = claim.get("provenance") or {}
    return (
        0 if prov.get("document_role") == "main_document" else 1,
        prov.get("source_file") or "",
        prov.get("page_number") or 0,
        prov.get("char_start") if prov.get("char_start") is not None else (prov.get("row_number") or 0),
        claim["claim_id"],
    )


def select_principal_claims(claims: Iterable[Mapping[str, Any]]) -> list[tuple[Mapping[str, Any], str]]:
    """Returns up to 10 (claim, selection_rule) pairs, in the order C1..Cn."""
    ordered = sorted(claims, key=document_order_key)
    eligible = [c for c in ordered if (c.get("provenance") or {}).get("section") not in NON_PRINCIPAL_SECTIONS]
    chosen: list[tuple[Mapping[str, Any], str]] = [
        (c, "primary_finding_document_order") for c in eligible if c.get("category") == "primary_finding"
    ]
    if len(chosen) < MAX_PRINCIPAL_CLAIMS:
        for c in eligible:
            prov = c.get("provenance") or {}
            if (c.get("category") == "secondary_finding" and prov.get("document_role") == "main_document"
                    and prov.get("section") in PRINCIPAL_PROSE_SECTIONS):
                chosen.append((c, "secondary_prose_document_order"))
    return chosen[:MAX_PRINCIPAL_CLAIMS]


# ---------------------------------------------------------------------------
# Editorial recommendation (§5.2) and support_basis
# ---------------------------------------------------------------------------

ALLOWED_SUPPORT_BASIS = {
    "CLARIFICATION_REQUESTED": ("independent_evidence", "internal_evidence_only"),
    "ADDITIONAL_MATERIALS_REQUESTED": ("documented_absence", "internal_evidence_only", "independent_evidence"),
    "NOT_DETERMINABLE": ("none",),
}
RULE_BY_CATEGORY = {
    "CLARIFICATION_REQUESTED": "REC-01",
    "ADDITIONAL_MATERIALS_REQUESTED": "REC-02",
    "NOT_DETERMINABLE": "REC-03",
}
EXECUTED_PHASE6_STATUSES = ("REPRODUCED", "NOT_REPRODUCED", "PARTIALLY_REPRODUCED")


def recommendation_category(reporting_problems: list[Mapping[str, Any]],
                            information_gaps: list[Mapping[str, Any]]) -> tuple[str, list[str]]:
    """Ordered rules REC-01 → REC-02 → REC-03. Returns (category, justification issue ids)."""
    if reporting_problems:
        return "CLARIFICATION_REQUESTED", [p["issue_id"] for p in reporting_problems]
    principal_gaps = [g["issue_id"] for g in information_gaps if g["affects_principal"]]
    if principal_gaps:
        return "ADDITIONAL_MATERIALS_REQUESTED", principal_gaps
    return "NOT_DETERMINABLE", []


def claim_support_level(phase5_result: Mapping[str, Any], phase6_scientific_checks: Iterable[Mapping[str, Any]]) -> str:
    """Per-claim support level used by ``support_basis`` (DOSSIER_SPEC §5.2.1)."""
    if phase5_result.get("independence") == "independent_source" or phase5_result.get("independently_verified_subclaim_ids"):
        return "independent_evidence"
    if phase5_result.get("internal_consistency_subclaim_ids") or any(
        c.get("status") in EXECUTED_PHASE6_STATUSES for c in phase6_scientific_checks
    ):
        return "internal_evidence_only"
    return "documented_absence"


def support_basis(category: str, claim_levels: Iterable[str]) -> str:
    """Strongest level among the claims affected by the justification items (§5.2.1)."""
    if category == "NOT_DETERMINABLE":
        return "none"
    levels = set(claim_levels)
    if not levels:
        raise DossierRuleError(f"{category} requires justification items with affected claims.")
    basis = next((lv for lv in ("independent_evidence", "internal_evidence_only", "documented_absence")
                  if lv in levels), None)
    if basis not in ALLOWED_SUPPORT_BASIS[category]:
        raise DossierRuleError(
            f"support_basis {basis!r} is not allowed for {category}; refusing to coerce (§5.2.1)."
        )
    return basis


# ---------------------------------------------------------------------------
# Word count (R-12) and forbidden terms (R-03, R-04, R-16)
# ---------------------------------------------------------------------------


def word_count(text: str) -> int:
    """A word is a whitespace-separated token of the final text (numbers and signs included)."""
    return len(text.split())


FORBIDDEN_EDITORIAL_TERMS = re.compile(r"\b(accept(ed|ance)?|minor revision|major revision|reject(ed|ion)?)\b", re.I)
FORBIDDEN_NA_TERMS = re.compile(r"\b(failed|not reproduced|refuted)\b", re.I)
FORBIDDEN_PARTIAL_TERMS = re.compile(r"\b(replicated|confirmed|validated)\b", re.I)


def assert_no_editorial_terms(text: str, where: str) -> None:
    if FORBIDDEN_EDITORIAL_TERMS.search(text):
        raise DossierRuleError(f"R-16: editorial decision term in {where}: {text!r}")


# ---------------------------------------------------------------------------
# Code check (§3.5) and collection terms (§6)
# ---------------------------------------------------------------------------

CODE_EXTENSIONS = (".r", ".rmd", ".py", ".ipynb", ".m", ".do", ".sas", ".jl", ".sh")
PACKAGE_DATA_EXTENSIONS = (".rda", ".rdata")
PACKAGE_DOC_EXTENSIONS = (".rd",)
PACKAGE_DOC_NAMES = ("DESCRIPTION",)
CODE_AVAILABILITY_PATTERN = re.compile(
    r"github\.com|gitlab\.com|bitbucket\.org|zenodo\.org|figshare\.com|bioconductor\.org|"
    r"code is available|source code",
    re.I,
)
SHARED_TERM_PATTERN = re.compile(r"(?<![A-Za-z0-9-])[A-Z][A-Z0-9-]{2,}(?![A-Za-z0-9-])")
STATISTICAL_ABBREVIATIONS = frozenset({
    "AUC", "ROC", "ANOVA", "ANCOVA", "SEM", "IQR", "FDR", "GLM", "AIC", "BIC", "MLE", "ICC",
    "PCA", "NNT", "CIS", "SDS", "OR", "HR", "RR", "CI", "SD", "SE",
})


def shared_term_candidates(quote: str) -> set[str]:
    return {t for t in SHARED_TERM_PATTERN.findall(quote) if t.rstrip("-") == t and t not in STATISTICAL_ABBREVIATIONS}
