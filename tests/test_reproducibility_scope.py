"""Tests for the Phase 6 C1/C2 adjustments: Z-recomputation gap, assessment scope,
transcription-only claims and provenance separation."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_classifier import assessment_scope, classify_claim, scope_notice
from src.reproducibility_engine import assess_loaded_paper, build_paper_report, execute_recipe
from src.reproducibility_loader import JoinedClaim, LoadedPaper
from src.reproducibility_store import load_phase6_artifact
from src.reproducibility_types import ReproducibilityDimension as Dim
from src.reproducibility_types import ReproducibilityStatus as Status
from src.reproduction_kernels import (
    CATEGORY_INTERNAL_CONSISTENCY,
    CATEGORY_ORIGINAL_ANALYSIS,
    CATEGORY_PROVENANCE,
    CATEGORY_RECOMPUTATION_FROM_COUNTS,
    CATEGORY_TRANSCRIPTION,
    KernelCheck,
    check_z_two_sided_p,
    parse_reported_number,
)
from src.reproduction_recipes import (
    SOURCE_KIND_CLAIM_TEXT,
    SOURCE_KIND_CSV,
    RecipeValidationError,
    ReproductionRecipe,
    TextComparison,
)

PAPER = "98_Scope_Paper"
PDF_REL = "Data/synthetic/paper.pdf"
CSV_REL = "Data/synthetic/table.csv"
Z_UID = "a" * 64
TXT_UID = "b" * 64
PHASE6_DIR = DEFAULT_PROJECT_ROOT / "outputs" / "phase6_reproducibility"
needs_real = pytest.mark.skipif(
    not (DEFAULT_PROJECT_ROOT / "outputs" / "phase4_claims").is_dir(), reason="persisted outputs absent"
)


def _check(cid, dim, status, category=CATEGORY_INTERNAL_CONSISTENCY):
    return KernelCheck(check_id=cid, dimension=dim, status=status, description="d",
                       explanation=f"e {cid}", category=category)


def _write(root: Path, rel: str, data: bytes) -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def _claim(uid, cid, text, source, sha=None, row=None):
    p4 = {"claim_uid": uid, "claim_id": f"{PAPER}::{cid}", "category": "primary_finding", "verbatim_text": text,
          "provenance": {"source_file": source, "source_sha256": sha, "row_number": row}}
    return JoinedClaim(uid, p4["claim_id"], p4, {"claim_uid": uid, "claim_id": p4["claim_id"], "final_verdict": "Verified"})


def _loaded(*claims):
    return LoadedPaper(PAPER, "p4", "p5", "c" * 64, "d" * 64, tuple(claims))


def _z_recipe(sha):
    return ReproductionRecipe(
        recipe_id="scope_z", paper_id=PAPER, source_kind=SOURCE_KIND_CLAIM_TEXT, source_file=PDF_REL,
        source_sha256=sha, kernel="z_two_sided_p", description="z", methodological_gap="test unknown",
        params={"claim_uid": Z_UID, "anchor": "(Z = 2.44,P = 0.014)", "z_literal": "2.44",
                "p_literal": "0.014", "z_recomputation_gap": "Z not recomputed: test undocumented."},
    )


# C1 ---------------------------------------------------------------------------

def test_z_to_p_recipe_requires_explicit_recomputation_gap():
    params = dict(_z_recipe("e" * 64).params)
    del params["z_recomputation_gap"]
    with pytest.raises(RecipeValidationError):
        ReproductionRecipe(**{**{f: getattr(_z_recipe("e" * 64), f) for f in ReproductionRecipe.__dataclass_fields__},
                              "params": params})


def test_z_claim_statistical_dimension_is_partial_not_reproduced(tmp_path):
    sha = _write(tmp_path, PDF_REL, b"%PDF synthetic")
    loaded = _loaded(_claim(Z_UID, "CLM-0006", "controls 0.16 ± 0.03(Z = 2.44,P = 0.014).", PDF_REL, sha))
    execution = execute_recipe(_z_recipe(sha), loaded, project_root=tmp_path, sources={PDF_REL: sha})
    by_id = {c.check_id.split("/", 1)[1]: c for c in execution.checks}
    gap = by_id["z_statistic_recomputation"]
    assert gap.status is Status.NOT_ASSESSABLE and gap.dimension is Dim.STATISTICAL
    assert gap.category == CATEGORY_ORIGINAL_ANALYSIS and gap.claim_uids == (Z_UID,)
    z = by_id["z_to_p"]
    assert z.status is Status.REPRODUCED and z.reported == {"z": "2.44", "p": "0.014"}  # published values kept
    assert z.reproduced["convention_dependent"] is True
    assert z.reproduced["point_value_displays_as_reported"] is False
    assert 0 < z.reproduced["overlap_width"] < 2e-5

    results, _, _, _ = assess_loaded_paper(loaded, [_z_recipe(sha)], project_root=tmp_path, sources={PDF_REL: sha})
    (claim,) = results
    dims = {d["dimension"]: d["status"] for d in claim["dimensions"]}
    assert dims["statistical"] == Status.PARTIALLY_REPRODUCED.value
    assert dims["data"] == Status.NOT_ASSESSABLE.value  # passing hash checks are not science
    assert claim["status"] == Status.PARTIALLY_REPRODUCED.value
    assert claim["assessment_scope"]["executed_scopes"] == [CATEGORY_INTERNAL_CONSISTENCY]
    assert claim["assessment_scope"]["original_analysis_reproduced"] is False


def test_z_overlap_margin_is_reported_when_inconsistent():
    bad = check_z_two_sided_p("z", z=parse_reported_number("2.44", context="z"),
                              p=parse_reported_number("0.03", context="p"))
    assert bad.status is Status.NOT_REPRODUCED
    assert bad.reproduced["overlap"] is None and bad.reproduced["overlap_width"] == 0.0


# C2 ---------------------------------------------------------------------------

def test_passing_provenance_checks_never_count_as_reproduction():
    status, dims = classify_claim(
        [_check("h1", Dim.DATA, Status.REPRODUCED, CATEGORY_PROVENANCE),
         _check("h2", Dim.DATA, Status.REPRODUCED, CATEGORY_PROVENANCE)],
        unassessed_explanation="none",
    )
    assert status is Status.NOT_ASSESSABLE
    assert all(d.status is Status.NOT_ASSESSABLE for d in dims)
    failing = [_check("h", Dim.DATA, Status.NOT_REPRODUCED, CATEGORY_PROVENANCE)]
    assert classify_claim(failing, unassessed_explanation="x")[0] is Status.NOT_REPRODUCED
    stale = [_check("h", Dim.DATA, Status.STALE_INPUT, CATEGORY_PROVENANCE)]
    assert classify_claim(stale, unassessed_explanation="x")[0] is Status.STALE_INPUT
    scope = assessment_scope(failing + [_check("ok", Dim.DATA, Status.REPRODUCED, CATEGORY_PROVENANCE)])
    assert scope["executed_scopes"] == []
    assert scope["provenance_checks"]["verified"] == 1 and scope["provenance_checks"]["failed"] == 1


def test_transcription_only_claim_is_not_assessable_and_flagged():
    checks = [_check("t", Dim.DATA, Status.REPRODUCED, CATEGORY_TRANSCRIPTION),
              _check("h", Dim.DATA, Status.REPRODUCED, CATEGORY_PROVENANCE),
              _check("m", Dim.METHODOLOGICAL, Status.NOT_ASSESSABLE, CATEGORY_ORIGINAL_ANALYSIS)]
    status, dims = classify_claim(checks, unassessed_explanation="x")
    assert status is Status.NOT_ASSESSABLE
    assert {d.dimension: d.status for d in dims}[Dim.DATA] is Status.REPRODUCED  # fidelity still shown
    notice = scope_notice(status, assessment_scope(checks))
    assert "transcription" in notice and "says nothing" in notice

    mismatch = [_check("t", Dim.DATA, Status.NOT_REPRODUCED, CATEGORY_TRANSCRIPTION)]
    assert classify_claim(mismatch, unassessed_explanation="x")[0] is Status.NOT_REPRODUCED


def test_every_claim_result_carries_scope_and_warning(tmp_path):
    sha = _write(tmp_path, CSV_REL, b"smin,smax,n,e\n1,4,40,4\n5,9,60,12\n")
    recipe = ReproductionRecipe(
        recipe_id="scope_csv", paper_id=PAPER, source_kind=SOURCE_KIND_CSV, source_file=CSV_REL,
        source_sha256=sha, kernel="stratum_counts", description="s", methodological_gap="none available",
        params={"score_min_column": "smin", "score_max_column": "smax", "at_risk_column": "n", "event_column": "e"},
        text_comparisons=(
            TextComparison(claim_uid=TXT_UID, anchor="40 of 100", literals=("40", "100"),
                           derived_keys=("at_risk:row2", "total_at_risk"), description="mixed"),
        ),
    )
    loaded = _loaded(
        _claim("1" * 64, "CLM-0001", "row", CSV_REL, sha, row=2),
        _claim(TXT_UID, "CLM-0002", "Of the cohort, 40 of 100 were low.", "Data/synthetic/paper.pdf"),
        _claim("3" * 64, "CLM-0003", "uncovered", "Data/synthetic/paper.pdf"),
    )
    results, checks, _, _ = assess_loaded_paper(loaded, [recipe], project_root=tmp_path, sources={CSV_REL: sha})
    by = {r["claim_id"].rsplit("::", 1)[-1]: r for r in results}
    for r in results:
        assert {"executed_scopes", "highest_executed_scope", "notice", "provenance_checks"} <= set(r["assessment_scope"])
    mixed = by["CLM-0002"]
    assert mixed["status"] == Status.PARTIALLY_REPRODUCED.value
    assert mixed["assessment_scope"]["executed_scopes"] == [CATEGORY_TRANSCRIPTION, CATEGORY_RECOMPUTATION_FROM_COUNTS]
    assert "does NOT mean the scientific claim was reproduced" in mixed["assessment_scope"]["notice"]
    assert by["CLM-0003"]["assessment_scope"]["highest_executed_scope"] is None
    hashes = [c for c in checks if c.check_id.endswith(("source_hash_matches_recipe", "source_hash_matches_manifest"))]
    assert hashes and all(c.category == CATEGORY_PROVENANCE for c in hashes)
    assert next(c for c in checks if c.check_id.endswith("method_reexecution")).category == CATEGORY_ORIGINAL_ANALYSIS


def test_invalid_category_is_rejected():
    with pytest.raises(ValueError):
        _check("x", Dim.DATA, Status.REPRODUCED, category="hash_reproduction")


# Real artifacts (read-only) --------------------------------------------------------

@needs_real
def test_real_reports_apply_c1_and_c2():
    meigs = {r["claim_id"].rsplit("::", 1)[-1]: r
             for r in build_paper_report("01_Meigs_2008_Type_2_Diabetes")["payload"]["claim_results"]}
    assert meigs["CLM-0022"]["status"] == "NOT_ASSESSABLE"
    assert "transcription_only" in meigs["CLM-0022"]["reasons"]
    stritt = build_paper_report("03_Strittmatter_1993_APOE_Alzheimers")["payload"]
    z = {r["claim_id"].rsplit("::", 1)[-1]: r for r in stritt["claim_results"]}["CLM-0006"]
    assert z["status"] == "PARTIALLY_REPRODUCED"
    assert {d["dimension"]: d["status"] for d in z["dimensions"]}["statistical"] == "PARTIALLY_REPRODUCED"
    assert any(c["check_id"].endswith("z_statistic_recomputation") and c["status"] == "NOT_ASSESSABLE"
               for c in stritt["checks"])
    assert not any(r["status"] == "REPRODUCED" for r in stritt["claim_results"])


@needs_real
def test_schema_1_0_0_artifacts_remain_loadable():
    old = sorted(PHASE6_DIR.glob("*.json")) if PHASE6_DIR.is_dir() else []
    old = [p for p in old if json.loads(p.read_text(encoding="utf-8")).get("schema_version") == "1.0.0"]
    if not old:
        pytest.skip("no schema 1.0.0 Phase 6 artifacts present")
    for path in old:
        assert load_phase6_artifact(path)["schema_version"] == "1.0.0"
