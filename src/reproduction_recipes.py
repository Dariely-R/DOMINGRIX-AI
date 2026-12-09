"""Phase 6 declarative reproduction recipes for DOMINGRIX AI.

A recipe states exactly which published values are recomputed, from which source
file, with which kernel. It applies only when BOTH ``paper_id`` and the source
file's SHA-256 match; a modified source makes the recipe stale, never silently
re-targeted.

Text comparisons reference Phase 4 claims by ``claim_uid`` (content-addressed)
and locate each quoted number through an exact anchor substring of the claim's
``verbatim_text``. No number is typed in by hand as "the published value": every
reported literal is read from the hash-verified Phase 4 artifact at run time.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping, Sequence

from src.reproduction_kernels import TABLE_KERNELS, TEXT_KERNELS

SOURCE_KIND_CSV = "csv_table"
SOURCE_KIND_CLAIM_TEXT = "phase4_claim_text"
VALID_SOURCE_KINDS = (SOURCE_KIND_CSV, SOURCE_KIND_CLAIM_TEXT)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")


class RecipeValidationError(ValueError):
    """A recipe definition is internally inconsistent."""


def _require_hex64(value: str, what: str) -> None:
    if not isinstance(value, str) or not _HEX64_RE.match(value):
        raise RecipeValidationError(f"{what} must be a lowercase 64-character hex SHA-256 digest.")


@dataclass(frozen=True, slots=True)
class TextComparison:
    """Numbers quoted in one Phase 4 claim, each paired with a derived-value key."""

    claim_uid: str
    anchor: str
    literals: tuple[str, ...]
    derived_keys: tuple[str, ...]
    description: str
    assumptions: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_hex64(self.claim_uid, "TextComparison.claim_uid")
        if not self.anchor or not self.description.strip():
            raise RecipeValidationError("TextComparison needs a non-empty anchor and description.")
        if not self.literals or len(self.literals) != len(self.derived_keys):
            raise RecipeValidationError("TextComparison literals and derived_keys must be non-empty and aligned.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim_uid": self.claim_uid,
            "anchor": self.anchor,
            "literals": list(self.literals),
            "derived_keys": list(self.derived_keys),
            "description": self.description,
            "assumptions": list(self.assumptions),
        }


@dataclass(frozen=True, slots=True)
class ReproductionRecipe:
    recipe_id: str
    paper_id: str
    source_kind: str
    source_file: str
    source_sha256: str
    kernel: str
    description: str
    methodological_gap: str
    params: Mapping[str, Any] = field(default_factory=dict)
    text_comparisons: tuple[TextComparison, ...] = ()
    assumptions: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not _ID_RE.match(self.recipe_id or "") or not _ID_RE.match(self.paper_id or ""):
            raise RecipeValidationError(f"Invalid recipe_id/paper_id: {self.recipe_id!r}/{self.paper_id!r}.")
        if self.source_kind not in VALID_SOURCE_KINDS:
            raise RecipeValidationError(f"Invalid source_kind {self.source_kind!r}.")
        parts = self.source_file.split("/")
        if parts[0] != "Data" or ".." in parts or "\\" in self.source_file:
            raise RecipeValidationError(f"source_file must be a project-relative POSIX path under Data/: {self.source_file!r}.")
        _require_hex64(self.source_sha256, f"{self.recipe_id}.source_sha256")
        known = TABLE_KERNELS if self.source_kind == SOURCE_KIND_CSV else TEXT_KERNELS
        if self.kernel not in known:
            raise RecipeValidationError(f"Unknown kernel {self.kernel!r} for source_kind {self.source_kind!r}.")
        if self.source_kind == SOURCE_KIND_CLAIM_TEXT:
            for key in ("claim_uid", "anchor", "z_literal", "p_literal", "z_recomputation_gap"):
                if key not in self.params:
                    raise RecipeValidationError(f"{self.recipe_id}: text recipe needs param {key!r}.")
            _require_hex64(self.params["claim_uid"], f"{self.recipe_id}.params.claim_uid")
        if not self.description.strip() or not self.methodological_gap.strip():
            raise RecipeValidationError(f"{self.recipe_id}: description and methodological_gap are required.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "recipe_id": self.recipe_id,
            "paper_id": self.paper_id,
            "source_kind": self.source_kind,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "kernel": self.kernel,
            "description": self.description,
            "methodological_gap": self.methodological_gap,
            "params": dict(self.params),
            "text_comparisons": [tc.to_dict() for tc in self.text_comparisons],
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
        }


def validate_recipe_set(recipes: Sequence[ReproductionRecipe]) -> tuple[ReproductionRecipe, ...]:
    ids = [r.recipe_id for r in recipes]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise RecipeValidationError(f"Duplicate recipe_id(s): {duplicates}.")
    return tuple(sorted(recipes, key=lambda r: r.recipe_id))


def recipes_for_paper(
    paper_id: str, recipes: Sequence[ReproductionRecipe] | None = None
) -> tuple[ReproductionRecipe, ...]:
    pool = DEFAULT_RECIPES if recipes is None else recipes
    return tuple(r for r in pool if r.paper_id == paper_id)


# ---------------------------------------------------------------------------
# Starter recipes (source hashes match Data/AI_Robotix_Hackathon_Papers/sources.csv)
# ---------------------------------------------------------------------------

_PAPERS = "Data/AI_Robotix_Hackathon_Papers"
_MEIGS = "01_Meigs_2008_Type_2_Diabetes"
_STRITT = "03_Strittmatter_1993_APOE_Alzheimers"

_MEIGS_FIG1B = ReproductionRecipe(
    recipe_id="meigs2008_fig1b_stratum_counts",
    paper_id=_MEIGS,
    source_kind=SOURCE_KIND_CSV,
    source_file=f"{_PAPERS}/{_MEIGS}/data/figure_1b_diabetes_incidence_counts.csv",
    source_sha256="8521b8ef8aab3997fa58b1bf6a582987a3a277a14ecc13c6a8af7791cc560527",
    kernel="stratum_counts",
    description=(
        "Validate the Figure 1B genotype-score strata and recompute total participants at risk, "
        "total incident cases and each stratum's share of participants."
    ),
    methodological_gap=(
        "Figure 1B cumulative-incidence curves need individual follow-up times; only per-stratum "
        "totals are available, so the incidence analysis itself cannot be re-executed."
    ),
    params={
        "score_min_column": "genotype_score_min",
        "score_max_column": "genotype_score_max",
        "at_risk_column": "participants_at_risk",
        "event_column": "incident_diabetes_cases",
    },
    text_comparisons=(
        TextComparison(
            claim_uid="cad60ab41502c52d8fff059f4494722372130a61361a9e8999a05ab82213bd39",
            anchor=(
                "among the 2434 participants at risk, 24.9% had a low \ngenotype score, "
                "64.2% had a medium score, and 11.0%"
            ),
            literals=("2434", "24.9", "64.2", "11.0"),
            derived_keys=("total_at_risk", "share_pct:row2", "share_pct:row3", "share_pct:row4"),
            description="Article text (p. 6) total and stratum percentages vs counts recomputed from Figure 1B",
            assumptions=(
                "'low', 'medium' and 'high' genotype score correspond to the strata ordered by score "
                "(rows 2, 3 and 4 of the extract).",
            ),
        ),
    ),
    limitations=(
        "Score limits are the minimum and maximum observed scores (sources.csv), not design cut-points.",
    ),
)

_MEIGS_TABLE3 = ReproductionRecipe(
    recipe_id="meigs2008_table3_discrimination",
    paper_id=_MEIGS,
    source_kind=SOURCE_KIND_CSV,
    source_file=f"{_PAPERS}/{_MEIGS}/data/table_3_model_discrimination.csv",
    source_sha256="18b538d9cb9ba9b63b890888cbefe3ecf2eeb95569bbb28ba28436b068bdbc31",
    kernel="ci_table",
    description=(
        "Check Table 3 C statistics against their 95% CIs and the [0, 1] domain, check p-value "
        "ranges, compute the with-minus-without C-statistic differences and compare the sex-adjusted "
        "row with the article text."
    ),
    methodological_gap=(
        "The logistic models, covariate definitions and individual-level Framingham Offspring data "
        "behind Table 3 are not available, so the analysis cannot be re-executed."
    ),
    params={
        "entity_column": "model",
        "intervals": [
            {
                "label": "without_score",
                "estimate": "c_statistic_without_score",
                "lower": "ci95_lower_without_score",
                "upper": "ci95_upper_without_score",
            },
            {
                "label": "with_score",
                "estimate": "c_statistic_with_score",
                "lower": "ci95_lower_with_score",
                "upper": "ci95_upper_with_score",
            },
        ],
        "domain": [0.0, 1.0],
        "p_value_column": "p_value_for_difference",
        "difference": {
            "label": "with_minus_without",
            "minuend": "c_statistic_with_score",
            "subtrahend": "c_statistic_without_score",
        },
        "model_refit_gap": (
            "C statistics and their 95% CIs come from models fitted to individual-level cohort data "
            "that is not available. Only the internal consistency of the published values was "
            "checked; the statistics themselves were NOT recomputed."
        ),
        "p_value_gap": (
            "The p-value for the difference between two correlated C statistics requires paired "
            "individual-level predictions (e.g. a DeLong-type test); it cannot be recomputed from "
            "published summaries."
        ),
    },
    text_comparisons=(
        TextComparison(
            claim_uid="b0be1908405c4b7f98321385f1ee1600be7f14f8a11c59443aa192da8c44154e",
            anchor=(
                "adjusted model was low (0.534) but improved \nsignificantly with the addition of "
                "the genotype \nscore (0.581, P = 0.01)"
            ),
            literals=("0.534", "0.581", "0.01"),
            derived_keys=(
                "reported:Sex:c_statistic_without_score",
                "reported:Sex:c_statistic_with_score",
                "reported:Sex:p_value_for_difference",
            ),
            description="Article text (p. 5) sex-adjusted C statistics and P vs Table 3 extract",
            assumptions=("The 'sex-adjusted model' in the text is the Table 3 row 'Sex'.",),
        ),
    ),
)

_STRITT_E4 = ReproductionRecipe(
    recipe_id="strittmatter1993_e4_one_patient_per_family",
    paper_id=_STRITT,
    source_kind=SOURCE_KIND_CSV,
    source_file=f"{_PAPERS}/{_STRITT}/data/reported_e4_frequency_one_patient_per_family.csv",
    source_sha256="b4be98eb6ea8829ea839e0a282a31c11f257116e3edc6357465f3217323c99e9",
    kernel="group_allele_frequency",
    description=(
        "Validate group sizes, APOE-e4 frequencies and reported +/- magnitudes, check that integer "
        "allele counts can produce each frequency, and compare the extract with the article text."
    ),
    methodological_gap=(
        "Genotype-level data and the exact association test are not available, so the "
        "group comparison cannot be re-executed."
    ),
    params={
        "group_column": "group",
        "people_column": "people",
        "frequency_column": "reported_e4_allele_frequency",
        "plus_minus_column": "reported_plus_minus_value",
        "ploidy": 2,
        "plus_minus_gap": (
            "Neither the CSV nor the extracted article text documents whether the +/- value is a "
            "standard deviation, a standard error or a confidence half-width. It is validated "
            "only as a reported magnitude; no interpretation was tested."
        ),
    },
    text_comparisons=(
        TextComparison(
            claim_uid="d713c0bf503ac69e4a1e4561baf10768a845db08b50cbfa6209d29cdfb508ff2",
            anchor="the 30patients (0.50 ± 0.06)",
            literals=("30", "0.50", "0.06"),
            derived_keys=("people:row2", "frequency:row2", "plus_minus:row2"),
            description="Article text (p. 3) affected-group size, e4 frequency and +/- vs extract",
        ),
        TextComparison(
            claim_uid="d713c0bf503ac69e4a1e4561baf10768a845db08b50cbfa6209d29cdfb508ff2",
            anchor="frequencyfoundinthe91controls(0.16 ± 0.03",
            literals=("91", "0.16", "0.03"),
            derived_keys=("people:row3", "frequency:row3", "plus_minus:row3"),
            description="Article text (p. 3) control-group size, e4 frequency and +/- vs extract",
        ),
    ),
)

_STRITT_TABLE1 = ReproductionRecipe(
    recipe_id="strittmatter1993_table1_allele_frequencies",
    paper_id=_STRITT,
    source_kind=SOURCE_KIND_CSV,
    source_file=f"{_PAPERS}/{_STRITT}/data/table_1_allele_frequencies.csv",
    source_sha256="1bea710231bb06b1d58c57fbd11550d30e64136af25e0319a2c51a2def4a8b1d",
    kernel="allele_frequency_table",
    description=(
        "Recompute per-population allele-frequency sums with a rounding tolerance derived from the "
        "published precision, check chromosome denominators and integer-count feasibility, and "
        "compare the extract with the Table 1 text."
    ),
    methodological_gap=(
        "Individual genotypes and genotyping protocols are not available; the allele counts behind "
        "Table 1 cannot be re-derived from raw data."
    ),
    params={
        "allele_column": "allele",
        "ploidy": 2,
        "populations": [
            {"label": "familial_alzheimers", "frequency_column": "familial_alzheimers_frequency",
             "denominator_column": "familial_alzheimers_chromosomes"},
            {"label": "study_controls", "frequency_column": "study_controls_frequency",
             "denominator_column": "study_controls_chromosomes"},
            {"label": "reference_20_controls", "frequency_column": "reference_20_controls_frequency",
             "denominator_column": "reference_20_controls_chromosomes"},
        ],
    },
    text_comparisons=tuple(
        TextComparison(
            claim_uid="875b5635d3c05b4508b9bfff18bf77ffc4e27484563257f49fdffa087cce8482",
            anchor=anchor,
            literals=literals,
            derived_keys=tuple(
                f"frequency:{pop}:{allele}"
                for pop in ("familial_alzheimers", "study_controls", "reference_20_controls")
            ),
            description=f"Table 1 text (p. 4) {allele} frequencies vs extract",
        )
        for allele, anchor, literals in (
            ("E2", "E2 0.04 0.10 0.08", ("0.04", "0.10", "0.08")),
            ("E3", "E3 0.44 0.73 0.78", ("0.44", "0.73", "0.78")),
            ("E4", "E4 0.52 0.16 0.14", ("0.52", "0.16", "0.14")),
        )
    )
    + (
        TextComparison(
            claim_uid="875b5635d3c05b4508b9bfff18bf77ffc4e27484563257f49fdffa087cce8482",
            anchor="(n = 166) (n = 182) (n = 2000)",
            literals=("166", "182", "2000"),
            derived_keys=(
                "denominator:familial_alzheimers",
                "denominator:study_controls",
                "denominator:reference_20_controls",
            ),
            description="Table 1 text (p. 4) chromosome denominators vs extract",
        ),
        TextComparison(
            claim_uid="875b5635d3c05b4508b9bfff18bf77ffc4e27484563257f49fdffa087cce8482",
            anchor="of83 patients",
            literals=("83",),
            derived_keys=("individuals_from_chromosomes:familial_alzheimers",),
            description="Familial patients stated in the Table 1 title vs 166 chromosomes / 2",
            assumptions=("Each patient contributes two chromosomes to the familial denominator.",),
        ),
        TextComparison(
            claim_uid="d713c0bf503ac69e4a1e4561baf10768a845db08b50cbfa6209d29cdfb508ff2",
            anchor="from91age-matchedunrelated",
            literals=("91",),
            derived_keys=("individuals_from_chromosomes:study_controls",),
            description="Unrelated controls stated in the text (p. 3) vs 182 study-control chromosomes / 2",
            assumptions=(
                "The Table 1 study controls ('Ninety-one unrelated grandparents', table footnote) are "
                "the same 91 age-matched unrelated controls named in the text.",
                "Each control contributes two chromosomes.",
            ),
        ),
    ),
)

_STRITT_Z = ReproductionRecipe(
    recipe_id="strittmatter1993_e4_z_to_p",
    paper_id=_STRITT,
    source_kind=SOURCE_KIND_CLAIM_TEXT,
    source_file=f"{_PAPERS}/{_STRITT}/paper.pdf",
    source_sha256="eae0ad00edd03674819b133cbd682a1e19913a32ae679582e13b30db8505ad2b",
    kernel="z_two_sided_p",
    description="Check that the reported Z statistic and P value for the APOE-e4 comparison agree.",
    methodological_gap=(
        "The test that produced Z = 2.44 is not described in the extracted text, and the +/- "
        "values are undocumented, so Z itself cannot be recomputed."
    ),
    params={
        "claim_uid": "fa42b8bbf372a65c8dc8c6e6f3d1c82b3d6c4522de9af38cf6d161280e972e2a",
        "anchor": "(Z = 2.44,P = 0.014)",
        "z_literal": "2.44",
        "p_literal": "0.014",
        "z_recomputation_gap": (
            "Z = 2.44 was not recomputed. The extracted text does not name the test or its inputs, "
            "and the meaning of the +/- values (0.50 +/- 0.06; 0.16 +/- 0.03) is undocumented, so no "
            "interpretation was assumed. Only the agreement between the two published numbers Z and P "
            "was checked; that agreement holds only under assumed two-sided and half-up rounding "
            "conventions, within a narrow rounding window."
        ),
    },
)

DEFAULT_RECIPES: tuple[ReproductionRecipe, ...] = validate_recipe_set(
    (_MEIGS_FIG1B, _MEIGS_TABLE3, _STRITT_E4, _STRITT_TABLE1, _STRITT_Z)
)
