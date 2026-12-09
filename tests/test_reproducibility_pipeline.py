"""Tests for the Phase 6 loader, classifier, store and engine.

Synthetic data is written only under pytest's ``tmp_path``. The real-artifact
tests read (never write) the persisted Phase 4/5 outputs and are skipped when
those git-ignored outputs are absent.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from src import reproducibility_loader as loader_mod
from src.artifact_store import StalenessReport, serialize_canonical_json
from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_classifier import classify_claim, classify_dimension
from src.reproducibility_engine import (
    assess_loaded_paper,
    build_paper_report,
    execute_recipe,
    run_collection,
)
from src.reproducibility_loader import (
    InvalidInputError,
    JoinedClaim,
    LoadedPaper,
    StaleInputError,
    join_claims,
    load_paper,
)
from src.reproducibility_store import (
    ARTIFACT_TYPE_PHASE6_PAPER,
    OverwriteRefusedError,
    Phase6TamperError,
    ReproducibilityStoreError,
    check_phase6_staleness,
    load_phase6_artifact,
    phase6_output_dir,
    save_phase6_artifact,
    seal_envelope,
)
from src.reproducibility_types import ReproducibilityDimension as Dim
from src.reproducibility_types import ReproducibilityStatus as Status
from src.reproduction_kernels import KernelCheck
from src.reproduction_recipes import SOURCE_KIND_CSV, ReproductionRecipe, TextComparison

PAPER = "99_Synthetic_Paper"
SRC_REL = "Data/synthetic/strata.csv"
PROSE_UID = "b" * 64
REAL_PHASE4 = DEFAULT_PROJECT_ROOT / "outputs" / "phase4_claims" / "01_Meigs_2008_Type_2_Diabetes.claims.json"
needs_real_artifacts = pytest.mark.skipif(not REAL_PHASE4.is_file(), reason="persisted Phase 4/5 outputs absent")


def _write_csv(root: Path, text: str) -> str:
    path = root / SRC_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _recipe(sha: str) -> ReproductionRecipe:
    return ReproductionRecipe(
        recipe_id="synthetic_strata",
        paper_id=PAPER,
        source_kind=SOURCE_KIND_CSV,
        source_file=SRC_REL,
        source_sha256=sha,
        kernel="stratum_counts",
        description="Synthetic strata",
        methodological_gap="Synthetic: method not available.",
        params={"score_min_column": "smin", "score_max_column": "smax", "at_risk_column": "n", "event_column": "e"},
        text_comparisons=(
            TextComparison(claim_uid=PROSE_UID, anchor="total of 100 participants, 40.0%",
                           literals=("100", "40.0"), derived_keys=("total_at_risk", "share_pct:row2"),
                           description="text vs table"),
        ),
    )


def _claim(uid: str, claim_id: str, *, row: int | None, text: str) -> JoinedClaim:
    p4 = {
        "claim_uid": uid,
        "claim_id": f"{PAPER}::{claim_id}",
        "category": "secondary_finding",
        "verbatim_text": text,
        "provenance": {"source_file": SRC_REL if row else "Data/synthetic/paper.pdf", "row_number": row},
    }
    p5 = {"claim_uid": uid, "claim_id": p4["claim_id"], "final_verdict": "Verified", "checks": [{"passed": True}]}
    return JoinedClaim(uid, p4["claim_id"], p4, p5)


def _loaded() -> LoadedPaper:
    return LoadedPaper(
        paper_id=PAPER,
        phase4_path="outputs/phase4_claims/x.json",
        phase5_path="outputs/phase5_verification/x.json",
        phase4_content_hash="c" * 64,
        phase5_content_hash="d" * 64,
        claims=(
            _claim("1" * 64, "CLM-0001", row=2, text="smin=1; n=40"),
            _claim("2" * 64, "CLM-0002", row=3, text="smin=5; n=60"),
            _claim(PROSE_UID, "CLM-0003", row=None, text="In a total of 100 participants, 40.0% were low."),
            _claim("3" * 64, "CLM-0004", row=None, text="An interpretation without numbers."),
        ),
    )


GOOD_CSV = "smin,smax,n,e\n1,4,40,4\n5,9,60,12\n"


def _assess(root: Path, sha: str):
    results, checks, inputs, _ = assess_loaded_paper(_loaded(), [_recipe(sha)], project_root=root, sources={})
    return {r["claim_id"].rsplit("::", 1)[-1]: r for r in results}, checks, inputs


def _dims(result):
    return {d["dimension"]: d["status"] for d in result["dimensions"]}


# 10. NOT_ASSESSABLE classification ----------------------------------------------

def test_not_assessable_is_never_reported_as_not_reproduced():
    status, dims = classify_claim([], unassessed_explanation="No recipe.")
    assert status is Status.NOT_ASSESSABLE
    assert all(d.status is Status.NOT_ASSESSABLE and d.explanation == "No recipe." for d in dims)

    def check(cid, dim, st):
        return KernelCheck(check_id=cid, dimension=dim, status=st, description="d", explanation=f"e {cid}")

    only_na = [check("a", Dim.STATISTICAL, Status.NOT_ASSESSABLE)]
    assert classify_dimension(Dim.STATISTICAL, only_na, unassessed_explanation="x").status is Status.NOT_ASSESSABLE
    mixed = [check("a", Dim.STATISTICAL, Status.REPRODUCED), check("b", Dim.STATISTICAL, Status.NOT_ASSESSABLE)]
    assert classify_dimension(Dim.STATISTICAL, mixed, unassessed_explanation="x").status is Status.PARTIALLY_REPRODUCED
    full = [check(d.value, d, Status.REPRODUCED) for d in Dim]
    assert classify_claim(full, unassessed_explanation="x")[0] is Status.REPRODUCED
    assert classify_claim(full[:3], unassessed_explanation="x")[0] is Status.PARTIALLY_REPRODUCED
    failing = full + [check("f", Dim.DATA, Status.NOT_REPRODUCED)]
    assert classify_claim(failing, unassessed_explanation="x")[0] is Status.NOT_REPRODUCED


def test_missing_source_and_uncovered_claims_are_not_assessable(tmp_path):
    results, checks, inputs = _assess(tmp_path, "e" * 64)  # source file never written
    assert inputs == []
    assert all(r["status"] == Status.NOT_ASSESSABLE.value for r in results.values())
    assert not any(c.status is Status.NOT_REPRODUCED for c in checks)
    assert results["CLM-0004"]["reasons"] == ["no_reproduction_recipe"]


def test_engine_recomputes_independently_of_phase5(tmp_path):
    sha = _write_csv(tmp_path, GOOD_CSV)
    results, checks, inputs = _assess(tmp_path, sha)
    assert inputs == [{"relative_path": SRC_REL, "sha256": sha}]
    prose = results["CLM-0003"]
    assert prose["status"] == Status.PARTIALLY_REPRODUCED.value
    assert _dims(prose)["computational"] == Status.REPRODUCED.value
    assert _dims(prose)["methodological"] == Status.NOT_ASSESSABLE.value
    assert prose["phase5_context"]["final_verdict"] == "Verified"
    assert "not used as reproducibility evidence" in prose["phase5_context"]["note"]
    assert results["CLM-0004"]["status"] == Status.NOT_ASSESSABLE.value

    # Phase 5 says "Verified", but recomputation disagrees with the text -> NOT_REPRODUCED.
    sha_bad = _write_csv(tmp_path, "smin,smax,n,e\n1,4,45,4\n5,9,55,12\n")
    bad, _, _ = _assess(tmp_path, sha_bad)
    assert bad["CLM-0003"]["status"] == Status.NOT_REPRODUCED.value


# 11. Stale artifacts ------------------------------------------------------------

def test_stale_upstream_artifacts_are_rejected(monkeypatch, tmp_path):
    def fake_load(path, **_kw):
        return {"artifact_type": "x", "paper_id": PAPER, "content_hash": "f" * 64, "upstream": {"content_hash": "f" * 64}}

    monkeypatch.setattr(loader_mod, "load_artifact", fake_load)
    monkeypatch.setattr(
        loader_mod, "check_artifact_staleness",
        lambda path, **_kw: StalenessReport(str(path), "x", PAPER, True, ["modified_input:Data/x.csv"]),
    )
    with pytest.raises(StaleInputError, match="modified_input"):
        load_paper(PAPER, project_root=tmp_path)
    report = build_paper_report(PAPER, project_root=tmp_path, recipes=[])
    assert report["payload"]["input_status"] == Status.STALE_INPUT.value
    assert report["payload"]["claim_results"] == []


def test_modified_source_makes_recipe_stale(tmp_path):
    sha = _write_csv(tmp_path, GOOD_CSV)
    _write_csv(tmp_path, GOOD_CSV.replace("40,4", "41,4"))
    results, checks, _ = _assess(tmp_path, sha)
    assert any(c.status is Status.STALE_INPUT for c in checks)
    assert results["CLM-0001"]["status"] == Status.STALE_INPUT.value


def test_phase6_staleness_detects_modified_inputs(tmp_path):
    sha = _write_csv(tmp_path, GOOD_CSV)
    env = seal_envelope({
        "artifact_type": ARTIFACT_TYPE_PHASE6_PAPER, "schema_version": "1.0.0", "paper_id": PAPER,
        "inputs": [{"relative_path": SRC_REL, "sha256": sha}], "upstream": {}, "generator": {"modules": {}},
    })
    assert not check_phase6_staleness(env, project_root=tmp_path).is_stale
    _write_csv(tmp_path, GOOD_CSV + "10,12,5,1\n")
    report = check_phase6_staleness(env, project_root=tmp_path)
    assert report.is_stale and report.reasons == [f"modified_input:{SRC_REL}"]


# 12. Duplicate / missing claims -------------------------------------------------

def test_claim_join_detects_duplicates_missing_and_orphans():
    p4 = [
        {"claim_uid": "u1", "claim_id": "C1"},
        {"claim_uid": "u1", "claim_id": "C1b"},
        {"claim_uid": "u2", "claim_id": "C2"},
        {"claim_uid": "", "claim_id": "C3"},
        {"claim_uid": "u4", "claim_id": "C4"},
    ]
    p5 = [{"claim_uid": "u2", "claim_id": "C2"}, {"claim_uid": "u4", "claim_id": "WRONG"}, {"claim_uid": "u9", "claim_id": "C9"}]
    report = join_claims(p4, p5)
    assert not report.ok
    assert report.duplicate_phase4_uids == ("u1",)
    assert report.missing_in_phase5 == ("u1",)
    assert report.orphan_in_phase5 == ("u9",)
    assert report.claim_id_mismatches == ("u4",)
    assert report.missing_uids == ("phase4[3]:C3",)
    assert [j.claim_uid for j in report.joined] == ["u2"]

    clean = join_claims([{"claim_uid": "u1", "claim_id": "C1"}], [{"claim_uid": "u1", "claim_id": "C1"}])
    assert clean.ok and clean.problems() == []


def test_missing_upstream_artifacts_are_invalid_input(tmp_path):
    with pytest.raises(InvalidInputError):
        load_paper(PAPER, project_root=tmp_path)
    report = build_paper_report(PAPER, project_root=tmp_path, recipes=[])
    assert report["payload"]["input_status"] == Status.INVALID_INPUT.value


# 13. Determinism ----------------------------------------------------------------

def test_outputs_are_deterministic(tmp_path):
    sha = _write_csv(tmp_path, GOOD_CSV)
    first = serialize_canonical_json(_assess(tmp_path, sha)[0])
    second = serialize_canonical_json(_assess(tmp_path, sha)[0])
    assert first == second
    a = seal_envelope({"artifact_type": ARTIFACT_TYPE_PHASE6_PAPER, "b": 1, "a": [1, 2]})
    b = seal_envelope({"a": [1, 2], "b": 1, "artifact_type": ARTIFACT_TYPE_PHASE6_PAPER})
    assert a["content_hash"] == b["content_hash"]


@needs_real_artifacts
def test_real_meigs_report_is_deterministic_and_conservative():
    first = build_paper_report("01_Meigs_2008_Type_2_Diabetes")
    second = build_paper_report("01_Meigs_2008_Type_2_Diabetes")
    assert first["content_hash"] == second["content_hash"]
    payload = first["payload"]
    assert payload["input_status"] == "VALID"
    by_id = {r["claim_id"].rsplit("::", 1)[-1]: r for r in payload["claim_results"]}
    totals = by_id["CLM-0027"]
    assert {d["dimension"]: d["status"] for d in totals["dimensions"]}["computational"] == "REPRODUCED"
    assert totals["status"] == "PARTIALLY_REPRODUCED"  # methodology cannot be re-executed
    assert not any(r["status"] == "REPRODUCED" for r in payload["claim_results"])
    covered = {r["claim_id"] for r in payload["claim_results"] if r["recipe_ids"]}
    assert all(r["status"] == "NOT_ASSESSABLE" for r in payload["claim_results"] if r["claim_id"] not in covered)


# 14. Persistence without overwrite ----------------------------------------------

def _paper_env(value: int) -> dict:
    return seal_envelope({"artifact_type": ARTIFACT_TYPE_PHASE6_PAPER, "schema_version": "1.0.0",
                          "paper_id": PAPER, "payload": {"value": value}})


def test_persistence_is_atomic_idempotent_and_never_overwrites(tmp_path):
    env = _paper_env(1)
    path, written = save_phase6_artifact(env, stem=f"{PAPER}.reproducibility", project_root=tmp_path)
    assert written and path.parent == phase6_output_dir(tmp_path).resolve()
    assert env["content_hash"][:16] in path.name
    original = path.read_bytes()

    again, written_again = save_phase6_artifact(env, stem=f"{PAPER}.reproducibility", project_root=tmp_path)
    assert again == path and not written_again and path.read_bytes() == original

    other, _ = save_phase6_artifact(_paper_env(2), stem=f"{PAPER}.reproducibility", project_root=tmp_path)
    assert other != path and path.read_bytes() == original

    path.write_bytes(original.replace(b'"value": 1', b'"value": 3'))  # simulate a conflicting occupant
    with pytest.raises(OverwriteRefusedError):
        save_phase6_artifact(env, stem=f"{PAPER}.reproducibility", project_root=tmp_path)
    with pytest.raises(Phase6TamperError):
        load_phase6_artifact(path)
    assert load_phase6_artifact(other)["payload"] == {"value": 2}
    assert not list(phase6_output_dir(tmp_path).glob("*.tmp"))


def test_store_rejects_unsealed_timestamped_or_unsafe_artifacts(tmp_path):
    env = _paper_env(1)
    with pytest.raises(Phase6TamperError):
        save_phase6_artifact({**env, "payload": {"value": 9}}, stem="x", project_root=tmp_path)
    with pytest.raises(ReproducibilityStoreError):
        seal_envelope({**env, "generated_at": "2026-01-01T00:00:00Z"})
    with pytest.raises(ReproducibilityStoreError):
        save_phase6_artifact(env, stem="../escape", project_root=tmp_path)
    with pytest.raises(ReproducibilityStoreError):
        seal_envelope({"artifact_type": "phase5_paper_verification"})


def test_run_collection_persists_once_and_is_reproducible(tmp_path):
    run = run_collection(project_root=tmp_path, paper_ids=[PAPER], recipes=[])
    assert run.run_index["determinism"]["identical_content_hashes"] is True
    rerun = run_collection(project_root=tmp_path, paper_ids=[PAPER], recipes=[])
    assert rerun.paths == run.paths and rerun.run_index_path == run.run_index_path
    index = load_phase6_artifact(run.run_index_path)
    assert index["papers"][0]["input_status"] == Status.INVALID_INPUT.value
    assert json.loads(run.paths[PAPER].read_text(encoding="utf-8"))["paper_id"] == PAPER


# 15. Malformed inputs through the engine -----------------------------------------

def test_malformed_source_table_is_invalid_input(tmp_path):
    sha = _write_csv(tmp_path, "smin,smax,n,e\n1,4,forty,4\n5,9,60,12\n")
    results, checks, _ = _assess(tmp_path, sha)
    assert any(c.status is Status.INVALID_INPUT and c.check_id.endswith("kernel_input") for c in checks)
    assert results["CLM-0001"]["status"] == Status.INVALID_INPUT.value
    assert results["CLM-0004"]["status"] == Status.NOT_ASSESSABLE.value


def test_recipe_referencing_unknown_claim_or_missing_anchor_is_invalid(tmp_path):
    sha = _write_csv(tmp_path, GOOD_CSV)
    recipe = _recipe(sha)
    broken = ReproductionRecipe(**{
        **{f: getattr(recipe, f) for f in recipe.__dataclass_fields__},
        "text_comparisons": (
            TextComparison(claim_uid="9" * 64, anchor="x 1", literals=("1",), derived_keys=("total_at_risk",), description="d"),
            TextComparison(claim_uid=PROSE_UID, anchor="not in text 7", literals=("7",), derived_keys=("total_at_risk",), description="d"),
        ),
    })
    execution = execute_recipe(broken, _loaded(), project_root=tmp_path, sources={})
    invalid = [c for c in execution.checks if c.status is Status.INVALID_INPUT]
    assert len(invalid) == 2
