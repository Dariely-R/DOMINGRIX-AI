"""P3/P4 integration tests on the REAL collection (read-only).

Dossiers and the collection summary are generated into pytest temporary folders only.
The official Data/, outputs/ and config/ folders are hashed before and after (T-PATH-04).
Test texts of the papers are never printed; assertions use counts and identifiers.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest

from src import dossier_rules as rules
from src.collection_summary import (
    CollectionSummaryError,
    check_shared_terms,
    generate_deliverables,
    validate_collection_summary,
)
from src.dossier_builder import load_collection_inputs, load_deliverable, schema_registry
from src.dossier_citations import SourceReader, validate_citation
from src.dossier_render import render_collection_markdown, render_dossier_markdown

ROOT = Path(__file__).resolve().parent.parent
OFFICIAL = ("Data", "outputs", "config")
REGISTRY = schema_registry(ROOT)

pytestmark = pytest.mark.skipif(not (ROOT / "outputs" / "phase6_reproducibility").is_dir(),
                                reason="Real Phase 6 outputs are not available.")


def _tree_hashes() -> dict[str, str]:
    out = {}
    for name in OFFICIAL:
        for p in sorted((ROOT / name).rglob("*")):
            if p.is_file():
                out[p.relative_to(ROOT).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


@pytest.fixture(scope="module")
def official_before():
    return _tree_hashes()


@pytest.fixture(scope="module")
def run(official_before, tmp_path_factory):
    inputs = load_collection_inputs(ROOT)
    out_root = tmp_path_factory.mktemp("deliverables")
    report = generate_deliverables(project_root=ROOT, output_root=out_root, inputs=inputs)
    return {"inputs": inputs, "report": report, "out_root": out_root}


def _files(report):
    return sorted(p for p in report.output_dir.rglob("*") if p.is_file())


def test_generation_succeeds_and_writes_all_deliverables(run):
    report = run["report"]
    assert report.failures == {} and report.exit_code == 0
    names = [p.relative_to(report.output_dir).as_posix() for p in _files(report)]
    assert len(names) == 12 and "collection_summary.json" in names and "collection_summary.md" in names
    assert report.output_dir.parent.name == run["inputs"].run_index["content_hash"][:16]
    assert report.output_dir.name == "en"
    assert not any(n.endswith(".tmp") for n in names)


def test_sch04_every_written_artifact_validates(run):
    report = run["report"]
    for p in (report.output_dir / "dossiers").glob("*.dossier.json"):
        d = load_deliverable(p, registry=REGISTRY)
        assert d["artifact_type"] == "domingrix_paper_dossier" and d["language"] == "en"
    s = load_deliverable(report.output_dir / "collection_summary.json", registry=REGISTRY,
                         schema_name="collection_summary.schema.json")
    validate_collection_summary(s, REGISTRY, report.dossiers,
                                (report.output_dir / "collection_summary.md").read_text(encoding="utf-8"))


def test_cit01_all_citations_valid_against_originals_with_fresh_reader(run):
    reader = SourceReader(ROOT)
    total = 0
    kinds = set()
    for d in run["report"].dossiers.values():
        for c in d["payload"]["citations"]:
            validate_citation(c, reader)
            kinds.add(c["kind"])
            total += 1
    assert total > 300 and kinds == {"pdf_text", "tabular_row", "file"}


def test_md01_to_md04_markdown_matches_json(run):
    report = run["report"]
    for pid, d in report.dossiers.items():
        md_path = report.output_dir / "dossiers" / f"{pid}.dossier.md"
        md = md_path.read_text(encoding="utf-8")
        loaded = load_deliverable(md_path.with_suffix(".json"), registry=REGISTRY)
        assert render_dossier_markdown(loaded).encode("utf-8") == md_path.read_bytes()  # T-MD-01
        assert f"`{d['content_hash']}`" in md  # T-MD-02
        import re

        assert set(re.findall(r"\[(Q-\d{4})\]", md)) == {c["citation_id"] for c in d["payload"]["citations"]}
        p = d["payload"]
        assert f"Category: `{p['editorial_recommendation']['category']}`" in md  # T-MD-04
        assert len([l for l in md.splitlines() if re.match(r"^\| CLM-\d{4} \|", l)]) == len(p["all_claims"])
        assert md.count("### C") == len(p["claim_assessments"])
    s_path = report.output_dir / "collection_summary.json"
    loaded_summary = load_deliverable(s_path, registry=REGISTRY, schema_name="collection_summary.schema.json")
    assert render_collection_markdown(loaded_summary).encode("utf-8") == s_path.with_suffix(".md").read_bytes()


def test_hash04_independent_rerun_is_byte_identical_and_never_overwrites(run, tmp_path):
    first = run["report"]
    second = generate_deliverables(project_root=ROOT, output_root=tmp_path, inputs=load_collection_inputs(ROOT),
                                   reader=SourceReader(ROOT))
    assert second.exit_code == 0
    a = {p.relative_to(first.output_dir): p.read_bytes() for p in _files(first)}
    b = {p.relative_to(second.output_dir): p.read_bytes() for p in _files(second)}
    assert a == b
    third = generate_deliverables(project_root=ROOT, output_root=run["out_root"], inputs=run["inputs"])
    assert third.exit_code == 0 and set(third.written.values()) == {"already_present"}


def test_hash05_summary_references_dossier_hashes(run):
    s = run["report"].summary
    by_pid = {pid: d["content_hash"] for pid, d in run["report"].dossiers.items()}
    assert {r["paper_id"]: r["dossier_content_hash"] for r in s["payload"]["papers"]} == by_pid
    assert {i["content_hash"] for i in s["inputs"]["dossiers"]} == set(by_pid.values())


def test_cit09_one_failing_paper_does_not_block_the_others(run, tmp_path):
    inputs = copy.deepcopy(run["inputs"])
    victim = inputs.papers[0]
    claim = next(c for doc in victim.phase4["payload"]["documents"] for c in doc["claims"]
                 if c["provenance"].get("char_start") is not None)
    claim["provenance"]["char_start"] += 3
    report = generate_deliverables(project_root=ROOT, output_root=tmp_path, inputs=inputs, reader=SourceReader(ROOT))
    assert report.exit_code == 1
    assert "VAL-02" in report.failures[victim.paper_id]
    assert "collection_summary" in report.failures
    written = {p.name for p in report.output_dir.rglob("*") if p.is_file()}
    assert not any(n.startswith(victim.paper_id) for n in written)
    assert len(written) == 2 * (len(inputs.papers) - 1) and "collection_summary.json" not in written


def test_cit10_shared_terms_are_literal_in_their_quotes(run):
    s = run["report"].summary
    check_shared_terms(s, run["report"].dossiers)
    for t in s["payload"]["concordant_findings"]["shared_terms"]:
        assert t["match_type"] == "exact_token_in_verified_quote"
        assert len({o["paper_id"] for o in t["occurrences"]}) >= 2
    tampered = copy.deepcopy(s)
    terms = tampered["payload"]["concordant_findings"]["shared_terms"]
    if terms:
        terms[0]["term"] = "ZZZNOTPRESENT"
        with pytest.raises(CollectionSummaryError):
            check_shared_terms(tampered, run["report"].dossiers)


def test_collection_never_claims_semantic_analysis(run):
    p = run["report"].summary["payload"]
    assert p["concordant_findings"]["status"] == "NOT_ASSESSED"
    assert p["cross_paper_contradictions"]["status"] == "NOT_ASSESSED"
    assert p["concordant_findings"]["statement"]["template_id"] == "COLL-01"


def test_real_rules_r04_r06_r19(run):
    dossiers = run["report"].dossiers
    meigs = dossiers["01_Meigs_2008_Type_2_Diabetes"]["payload"]
    c22 = next(a for a in meigs["claim_assessments"]
               if any(c["claim_uid"] == a["claim_uid"] and c["claim_ref"] == "CLM-0022" for c in meigs["all_claims"]))
    data_dim = next(d for d in c22["reproducibility"]["dimensions"] if d["dimension"] == "data")
    assert data_dim["display_label"] == "Transcription verified"  # R-06
    assert c22["reproducibility"]["status_label"] == "Not assessable (no executable scientific check)"
    assert sum(len(d["payload"]["unclassified_phase6_notes"]) for d in dossiers.values()) == 14
    for d in dossiers.values():
        p = d["payload"]
        assert p["reporting_problems"] == []  # 0 Contradicted, 0 NOT_REPRODUCED in the current artifacts
        assert p["editorial_recommendation"]["support_basis"] in \
            rules.ALLOWED_SUPPORT_BASIS[p["editorial_recommendation"]["category"]]
        assert p["code_check"]["state"] != "CODE_EXECUTED_WITH_RESULTS"
        for a in p["claim_assessments"]:
            if a["reproducibility"]["status"] == "PARTIALLY_REPRODUCED":
                assert a["reproducibility"]["assessment_scope"]["original_analysis_reproduced"] is False
                assert a["reproducibility"]["assessment_scope"]["notice"]
        for q in p["author_questions"]:
            assert all(i.startswith(("GAP-", "REP-")) for i in q["issue_ids"])


def test_path04_official_artifacts_unchanged(run, official_before):
    # Depends on `run` so it executes after generation in this module.
    assert _tree_hashes() == official_before
