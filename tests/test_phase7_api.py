"""Tests for the Phase 7 read-only results repository and JSON API."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import urllib.error
import urllib.request

import pytest

from src.api_server import create_server, route
from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_engine import generator_record
from src.reproducibility_store import (
    ARTIFACT_TYPE_PHASE6_RUN_INDEX,
    PHASE6_SCHEMA_VERSION,
    save_phase6_artifact,
    seal_envelope,
)
from src.results_repository import (
    AmbiguousRunError,
    NoCurrentRunError,
    ResultsRepository,
    ResultsRepositoryError,
    build_paper_views,
    find_current_run_index,
)

REAL_INDEX_DIR = DEFAULT_PROJECT_ROOT / "outputs" / "phase6_reproducibility"
needs_real = pytest.mark.skipif(not REAL_INDEX_DIR.is_dir(), reason="persisted Phase 6 outputs absent")


def _index(root: Path, *, schema: str = PHASE6_SCHEMA_VERSION, generator=None, tag: str = "a") -> Path:
    env = seal_envelope({
        "artifact_type": ARTIFACT_TYPE_PHASE6_RUN_INDEX,
        "schema_version": schema,
        "generator": generator or generator_record(),
        "recipes": [tag],
        "determinism": {"independent_runs": 2, "identical_content_hashes": True},
        "papers": [],
    })
    path, _ = save_phase6_artifact(env, stem="run_index", project_root=root)
    return path


# Run-index selection -----------------------------------------------------------

def test_no_run_index_is_an_explicit_error(tmp_path):
    with pytest.raises(NoCurrentRunError):
        find_current_run_index(project_root=tmp_path)


def test_superseded_and_stale_run_indexes_are_ignored(tmp_path):
    _index(tmp_path, schema="1.0.0")
    stale_gen = {"engine": "x", "modules": {"src/reproduction_kernels.py": "0" * 64}}
    _index(tmp_path, generator=stale_gen, tag="stale")
    with pytest.raises(NoCurrentRunError) as exc:
        find_current_run_index(project_root=tmp_path)
    assert "superseded schema 1.0.0" in str(exc.value) and "stale" in str(exc.value)

    current = _index(tmp_path, tag="current")
    path, env = find_current_run_index(project_root=tmp_path)
    assert path == current and env["schema_version"] == PHASE6_SCHEMA_VERSION


def test_two_current_run_indexes_are_ambiguous(tmp_path):
    _index(tmp_path, tag="one")
    _index(tmp_path, tag="two")
    with pytest.raises(AmbiguousRunError):
        find_current_run_index(project_root=tmp_path)


# View building -----------------------------------------------------------------

UID = "1" * 64


def _envelopes(extra_phase6_claim: bool = False):
    p4 = {"content_hash": "4" * 64, "payload": {"documents": [{
        "claims": [{"claim_uid": UID, "claim_id": "P::CLM-0001", "category": "primary_finding",
                    "display_excerpt": "x", "verbatim_text": "x 1", "provenance": {"source_file": "Data/p.pdf", "page_number": 2}}],
        "dataset_references": [{"reference_id": "P::DS-0001", "columns": ["a"]}],
    }]}}
    p5 = {"content_hash": "5" * 64, "payload": {
        "results": [{"claim_uid": UID, "claim_id": "P::CLM-0001", "verdict": "Verified",
                     "verification_scope": "published_report_consistency_verification",
                     "confidence": {"level": "moderate"}, "matched_evidence": [{"source_file": "Data/t.csv"}]}],
        "summary": {"by_verdict": {"Verified": 1}},
    }}
    claim_results = [{
        "claim_uid": UID, "status": "PARTIALLY_REPRODUCED", "check_ids": ["r/hash", "r/sum"], "recipe_ids": ["r"],
        "dimensions": [], "reasons": [],
        "assessment_scope": {"highest_executed_scope": "internal_consistency", "executed_scopes": ["internal_consistency"],
                             "notice": "PARTIALLY_REPRODUCED does NOT mean ...", "provenance_checks": {"verified": 1}},
    }]
    if extra_phase6_claim:
        claim_results.append({**claim_results[0], "claim_uid": "9" * 64})
    p6 = {"content_hash": "6" * 64, "schema_version": PHASE6_SCHEMA_VERSION, "payload": {
        "input_status": "VALID", "recipes": [{"recipe_id": "r"}],
        "checks": [
            {"check_id": "r/hash", "category": "provenance", "status": "REPRODUCED"},
            {"check_id": "r/sum", "category": "internal_consistency", "status": "REPRODUCED"},
        ],
        "claim_results": claim_results,
        "summary": {"claims_by_status": {"PARTIALLY_REPRODUCED": 1}},
    }}
    return p4, p5, p6


def _views(**kw):
    p4, p5, p6 = _envelopes(**kw)
    return build_paper_views(paper_id="99_Test_Paper", phase4=p4, phase5=p5, phase6=p6, phase6_path="p6",
                             phase4_path="p4", phase5_path="p5", inventory_entry=None)


def test_views_separate_verification_reproducibility_and_provenance():
    views = _views()
    detail = views["claims"]["CLM-0001"]["detail"]
    assert detail["verification"]["verdict"] == "Verified"
    assert detail["verification"]["evidence"] == [{"source_file": "Data/t.csv"}]
    assert detail["reproducibility"]["status"] == "PARTIALLY_REPRODUCED"
    assert [c["check_id"] for c in detail["reproducibility"]["scientific_checks"]] == ["r/sum"]
    assert [c["check_id"] for c in detail["provenance"]["checks"]] == ["r/hash"]
    assert "not scientific reproducibility" in detail["provenance"]["note"]
    assert "does NOT mean" in views["claims"]["CLM-0001"]["summary"]["reproducibility"]["notice"]
    assert views["paper"]["provenance"]["checks_by_status"] == {"REPRODUCED": 1}
    assert views["paper"]["counts"] == {"claims": 1, "datasets": 1, "documents": 0}


def test_views_reject_mismatched_phase6_claims():
    with pytest.raises(ResultsRepositoryError):
        _views(extra_phase6_claim=True)


def _repo() -> ResultsRepository:
    return ResultsRepository(run={"run_index_path": "x", "schema_version": PHASE6_SCHEMA_VERSION},
                             papers={"99_Test_Paper": _views()})


def test_repository_returns_copies():
    repo = _repo()
    repo.get_claim("99_Test_Paper", "CLM-0001")["verification"]["verdict"] = "Contradicted"
    assert repo.get_claim("99_Test_Paper", UID)["verification"]["verdict"] == "Verified"


# Router ------------------------------------------------------------------------

def test_router_endpoints_and_errors():
    repo = _repo()
    assert route(repo, "GET", "/api/health")[0] == 200
    assert route(repo, "GET", "/api/meta")[1]["provenance_category"] == "provenance"
    assert [p["paper_id"] for p in route(repo, "GET", "/api/papers")[1]["papers"]] == ["99_Test_Paper"]
    assert route(repo, "GET", "/api/papers/99_Test_Paper/datasets")[1]["datasets"][0]["reference_id"] == "P::DS-0001"
    status, body = route(repo, "GET", "/api/papers/99_Test_Paper/claims?status=PARTIALLY_REPRODUCED&verdict=Verified")
    assert status == 200 and body["count"] == 1
    assert route(repo, "GET", "/api/papers/99_Test_Paper/claims?status=NOT_ASSESSABLE")[1]["count"] == 0
    assert route(repo, "GET", "/api/papers/99_Test_Paper/claims/CLM-0001")[1]["claim_uid"] == UID
    for method, path, expected in (
        ("POST", "/api/papers", 405),
        ("DELETE", "/api/papers/99_Test_Paper", 405),
        ("GET", "/nope", 404),
        ("GET", "/api/papers/unknown", 404),
        ("GET", "/api/papers/99_Test_Paper/claims/CLM-9999", 404),
        ("GET", "/api/papers/99_Test_Paper/claims?status=BAD", 400),
        ("GET", "/api/papers/99_Test_Paper/claims?sort=x", 400),
    ):
        status, body = route(repo, method, path)
        assert status == expected and body["error"]["status"] == expected


def test_http_server_serves_json_and_rejects_writes():
    server = create_server(_repo(), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urllib.request.urlopen(f"{base}/api/papers") as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"].startswith("application/json")
            assert resp.headers["Access-Control-Allow-Origin"] == "*"
            assert json.loads(resp.read())["papers"][0]["paper_id"] == "99_Test_Paper"
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(urllib.request.Request(f"{base}/api/papers", data=b"{}", method="POST"))
        assert exc.value.code == 405
        with urllib.request.urlopen(urllib.request.Request(f"{base}/api/papers", method="OPTIONS")) as resp:
            assert resp.status == 204 and "GET" in resp.headers["Access-Control-Allow-Methods"]
    finally:
        server.shutdown()
        server.server_close()


# Real artifacts (read-only) ------------------------------------------------------

def _tree_hash(*folders: Path) -> str:
    digest = hashlib.sha256()
    for folder in folders:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            digest.update(path.as_posix().encode())
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


@pytest.fixture(scope="module")
def real_repo():
    before = _tree_hash(DEFAULT_PROJECT_ROOT / "outputs", DEFAULT_PROJECT_ROOT / "Data")
    repo = ResultsRepository.load()
    return repo, before


@needs_real
def test_real_repository_serves_current_results_read_only(real_repo):
    repo, before = real_repo
    assert repo.run["schema_version"] == PHASE6_SCHEMA_VERSION and repo.run["freshness_verified"]
    papers = route(repo, "GET", "/api/papers")[1]["papers"]
    assert len(papers) == 5 and sum(p["counts"]["claims"] for p in papers) == 303
    assert all(p["artifacts"]["phase6"]["schema_version"] == PHASE6_SCHEMA_VERSION for p in papers)

    z = route(repo, "GET", "/api/papers/03_Strittmatter_1993_APOE_Alzheimers/claims/CLM-0006")[1]
    assert z["reproducibility"]["status"] == "PARTIALLY_REPRODUCED"
    assert any(c["check_id"].endswith("z_statistic_recomputation") for c in z["reproducibility"]["scientific_checks"])
    meigs = route(repo, "GET", "/api/papers/01_Meigs_2008_Type_2_Diabetes/claims/CLM-0022")[1]
    assert meigs["reproducibility"]["status"] == "NOT_ASSESSABLE"
    assert "transcription_only" in meigs["reproducibility"]["reasons"]

    for paper in papers:
        for summary in route(repo, "GET", f"/api/papers/{paper['paper_id']}/claims")[1]["claims"]:
            detail = repo.get_claim(paper["paper_id"], summary["claim_ref"])
            assert detail["reproducibility"]["assessment_scope"]["notice"]
            assert all(c["category"] == "provenance" for c in detail["provenance"]["checks"])
            assert all(c["category"] != "provenance" for c in detail["reproducibility"]["scientific_checks"])

    assert _tree_hash(DEFAULT_PROJECT_ROOT / "outputs", DEFAULT_PROJECT_ROOT / "Data") == before
