"""P3 tests on synthetic fixtures (DOSSIER_SPEC.md §13): T-SCH, T-SUM, T-MD, T-HASH, T-CIT,
T-PATH and the scientific rules R-01..R-19. Nothing here reads or writes the real Data/ or
outputs/ folders: every project is built under pytest's tmp_path.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from pathlib import Path

import pytest

from dossier_fixtures import build_synthetic, synthetic_collection
from src import dossier_rules as rules
from src.collection_summary import generate_deliverables
from src.deliverables_io import (
    DeliverableConflictError,
    DeliverablePathError,
    resolve_output_dir,
    write_bundle,
)
from src.dossier_builder import (
    DossierBuildError,
    build_dossier,
    compute_content_hash,
    load_deliverable,
    make_summary,
    schema_registry,
    serialize,
    validate_dossier,
    verify_content_hash,
)
from src.dossier_citations import CitationValidationError, SourceReader, validate_citation
from src.dossier_render import render_dossier_markdown
from src.json_schema_subset import SchemaDefinitionError, SchemaRegistry

REGISTRY = schema_registry()


@pytest.fixture()
def synth(tmp_path):
    inputs = build_synthetic(tmp_path)
    reader = SourceReader(tmp_path)
    dossier = build_dossier(inputs, reader=reader, project_root=tmp_path)
    return {"root": tmp_path, "inputs": inputs, "reader": reader, "dossier": dossier}


def _rehash(d):
    d["content_hash"] = compute_content_hash(d)
    return d


# ---------------------------------------------------------------------------
# Schema validator itself (fail-closed)
# ---------------------------------------------------------------------------


def test_validator_rejects_unsupported_keywords():
    with pytest.raises(SchemaDefinitionError):
        SchemaRegistry({"x.json": {"type": "object", "uniqueItems": True}})


def test_validator_basic_semantics():
    reg = SchemaRegistry({"x.json": {
        "type": "object", "required": ["a"], "additionalProperties": False,
        "properties": {"a": {"type": "integer", "minimum": 1}, "b": {"oneOf": [{"const": 1}, {"const": 2}]}},
    }})
    assert reg.errors({"a": 1, "b": 2}, "x.json") == []
    assert reg.errors({"a": True}, "x.json")  # bool is not an integer
    assert reg.errors({"a": 0}, "x.json")
    assert reg.errors({"a": 1, "c": 1}, "x.json")
    assert reg.errors({"a": 1, "b": 3}, "x.json")


# ---------------------------------------------------------------------------
# T-SCH-01 / T-SCH-02
# ---------------------------------------------------------------------------


def test_sch01_minimal_and_complete_dossiers_are_valid(tmp_path, synth):
    assert REGISTRY.errors(synth["dossier"], "dossier.schema.json") == []
    empty = build_synthetic(tmp_path, paper_id="02_Empty_2021_None", with_claims=False)
    minimal = build_dossier(empty, reader=SourceReader(tmp_path), project_root=tmp_path)
    assert REGISTRY.errors(minimal, "dossier.schema.json") == []
    assert minimal["payload"]["principal_claims"] == []
    assert minimal["payload"]["editorial_recommendation"]["category"] == "NOT_DETERMINABLE"


def _rec(d):
    return d["payload"]["editorial_recommendation"]


INVALID_MUTATIONS = {
    "additional_with_none": lambda d: _rec(d).update(category="ADDITIONAL_MATERIALS_REQUESTED", rule_id="REC-02",
                                                     support_basis="none"),
    "clarification_documented_absence": lambda d: _rec(d).update(
        category="CLARIFICATION_REQUESTED", rule_id="REC-01", support_basis="documented_absence"),
    "clarification_without_justification": lambda d: _rec(d).update(
        category="CLARIFICATION_REQUESTED", rule_id="REC-01", support_basis="internal_evidence_only",
        justification_issue_ids=[]),
    "not_determinable_with_justification": lambda d: _rec(d).update(
        category="NOT_DETERMINABLE", rule_id="REC-03", support_basis="none", justification_issue_ids=["GAP-001"]),
    "not_determinable_with_basis": lambda d: _rec(d).update(
        category="NOT_DETERMINABLE", rule_id="REC-03", support_basis="documented_absence", justification_issue_ids=[]),
    "partial_with_original_reproduced": lambda d: next(
        a for a in d["payload"]["claim_assessments"] if a["reproducibility"]["status"] == "PARTIALLY_REPRODUCED"
    )["reproducibility"]["assessment_scope"].update(original_analysis_reproduced=True),
    "partial_with_other_label": lambda d: next(
        a for a in d["payload"]["claim_assessments"] if a["reproducibility"]["status"] == "PARTIALLY_REPRODUCED"
    )["reproducibility"].update(status_label="Reproduced"),
    "provenance_in_scientific_checks": lambda d: next(
        a for a in d["payload"]["claim_assessments"] if a["reproducibility"]["provenance_checks"]
    )["reproducibility"]["scientific_checks"].append(
        next(a for a in d["payload"]["claim_assessments"] if a["reproducibility"]["provenance_checks"]
             )["reproducibility"]["provenance_checks"][0]),
    "phase6_note_not_na": lambda d: d["payload"]["unclassified_phase6_notes"][0].update(status="REPRODUCED"),
    "word_count_151": lambda d: d["payload"]["summary"].update(word_count=151),
    "eleven_principal_claims": lambda d: d["payload"]["principal_claims"].extend(
        [copy.deepcopy(d["payload"]["principal_claims"][0])] * 10),
    "eleven_questions": lambda d: d["payload"]["author_questions"].extend(
        [copy.deepcopy(d["payload"]["author_questions"][0])] * 9),
    "template_q_p6_01": lambda d: d["payload"]["author_questions"][0].update(template_id="Q-P6-01"),
    "pdf_citation_without_page": lambda d: next(
        c for c in d["payload"]["citations"] if c["kind"] == "pdf_text").pop("page"),
    "pdf_citation_without_offsets": lambda d: next(
        c for c in d["payload"]["citations"] if c["kind"] == "pdf_text").pop("char_start"),
    "text_block_without_origin": lambda d: d["payload"]["limitations"][0].pop("template_id"),
    "text_block_with_two_origins": lambda d: d["payload"]["limitations"][0].update(source_field="x.y"),
    "language_fr": lambda d: d.update(language="fr"),
    "missing_language": lambda d: d.pop("language"),
    "wrong_artifact_type": lambda d: d.update(artifact_type="phase4_paper_claims"),
    "wrong_schema_version": lambda d: d.update(schema_version="2.0.0"),
}


@pytest.mark.parametrize("name", sorted(INVALID_MUTATIONS))
def test_sch02_invalid_instances_are_rejected(synth, name):
    d = copy.deepcopy(synth["dossier"])
    INVALID_MUTATIONS[name](d)
    assert REGISTRY.errors(d, "dossier.schema.json"), name


# ---------------------------------------------------------------------------
# T-SCH-03 / T-HASH-05 / T-CIT-10 (synthetic collection summary)
# ---------------------------------------------------------------------------


@pytest.fixture()
def synth_summary(tmp_path):
    from src.collection_summary import build_collection_summary, canonical

    reader = SourceReader(tmp_path)
    dossiers = []
    for pid in ("01_Synth_2020_Example", "02_Other_2021_Example"):
        inputs = build_synthetic(tmp_path, paper_id=pid)
        dossiers.append(canonical(build_dossier(inputs, reader=reader, project_root=tmp_path)))
    summary = canonical(build_collection_summary(
        dossiers=dossiers, run_index=inputs.run_index, dataset_origins={}, language="en", project_root=tmp_path))
    return summary, {d["payload"]["paper"]["paper_id"]: d for d in dossiers}


def test_sch03_collection_summary_valid_and_invalid(synth_summary):
    from src.collection_summary import validate_collection_summary

    summary, dossiers = synth_summary
    assert REGISTRY.errors(summary, "collection_summary.schema.json") == []
    validate_collection_summary(summary, REGISTRY, dossiers)
    terms = summary["payload"]["concordant_findings"]["shared_terms"]
    assert [t["term"] for t in terms] == ["APOE"]  # literal token in both synthetic principal quotes
    mutations = {
        "single_occurrence": lambda s: s["payload"]["concordant_findings"]["shared_terms"][0].update(
            occurrences=s["payload"]["concordant_findings"]["shared_terms"][0]["occurrences"][:1]),
        "no_match_type": lambda s: s["payload"]["concordant_findings"]["shared_terms"][0].pop("match_type"),
        "concordance_assessed": lambda s: s["payload"]["concordant_findings"].update(status="CONCORDANT"),
        "contradictions_assessed": lambda s: s["payload"]["cross_paper_contradictions"].update(status="NONE_FOUND"),
        "no_language": lambda s: s.pop("language"),
    }
    for name, mutate in mutations.items():
        s = copy.deepcopy(summary)
        mutate(s)
        assert REGISTRY.errors(s, "collection_summary.schema.json"), name


def test_hash05_and_cit10_synthetic_summary(synth_summary):
    from src.collection_summary import CollectionSummaryError, check_shared_terms, validate_collection_summary

    summary, dossiers = synth_summary
    assert {r["paper_id"]: r["dossier_content_hash"] for r in summary["payload"]["papers"]} == \
        {pid: d["content_hash"] for pid, d in dossiers.items()}
    tampered = copy.deepcopy(summary)
    tampered["payload"]["papers"][0]["dossier_content_hash"] = "0" * 64
    _rehash(tampered)
    with pytest.raises(CollectionSummaryError, match="T-HASH-05"):
        validate_collection_summary(tampered, REGISTRY, dossiers)
    tampered = copy.deepcopy(summary)
    tampered["payload"]["concordant_findings"]["shared_terms"][0]["term"] = "BRCA1"
    with pytest.raises(CollectionSummaryError):
        check_shared_terms(tampered, dossiers)


# ---------------------------------------------------------------------------
# T-SUM
# ---------------------------------------------------------------------------


def _words(n):
    return {"template_id": "SUM-01", "text": " ".join(["w"] * n)}


def test_sum01_exactly_150_words_accepted():
    assert make_summary([_words(100), _words(50)])["word_count"] == 150


def test_sum02_151_words_fails_without_truncation():
    with pytest.raises(DossierBuildError, match="151 words"):
        make_summary([_words(100), _words(51)])


def test_sum_builder_limit_through_paper_label(tmp_path):
    """T-SUM-01/02 end to end: a longer paper label pushes the real summary to 150 / 151 words."""
    base = build_synthetic(tmp_path)
    reader = SourceReader(tmp_path)
    count = build_dossier(base, reader=reader, project_root=tmp_path)["payload"]["summary"]["word_count"]
    label_words = len(base.paper_id.split("_", 1)[1].split("_"))
    for target, ok in ((150, True), (151, False)):
        extra = target - count
        pid = "01_" + "_".join(["W"] * (label_words + extra))
        inputs = build_synthetic(tmp_path, paper_id=pid, folder=base.paper_id)
        if ok:
            d = build_dossier(inputs, reader=reader, project_root=tmp_path)
            assert d["payload"]["summary"]["word_count"] == 150
        else:
            with pytest.raises(DossierBuildError, match="151 words"):
                build_dossier(inputs, reader=reader, project_root=tmp_path)


def test_sum03_word_count_matches_whitespace_tokens(synth):
    s = synth["dossier"]["payload"]["summary"]
    assert s["word_count"] == len(" ".join(x["text"] for x in s["sentences"]).split())
    assert all("template_id" in x for x in s["sentences"])  # R-12: templates only


# ---------------------------------------------------------------------------
# T-MD
# ---------------------------------------------------------------------------


def test_md01_rendering_is_byte_identical(synth, tmp_path):
    from src.collection_summary import canonical

    d = canonical(synth["dossier"])
    path = tmp_path / "d.dossier.json"
    path.write_bytes(serialize(d))
    loaded = load_deliverable(path, registry=REGISTRY)
    assert render_dossier_markdown(loaded) == render_dossier_markdown(d) == render_dossier_markdown(copy.deepcopy(d))


def test_md02_md03_hash_and_citation_references(synth):
    d = synth["dossier"]
    md = render_dossier_markdown(d)
    assert f"`{d['content_hash']}`" in md
    assert set(re.findall(r"\[(Q-\d{4})\]", md)) == {c["citation_id"] for c in d["payload"]["citations"]}
    validate_dossier(d, reader=synth["reader"], registry=REGISTRY, markdown=md)
    with pytest.raises(DossierBuildError, match="VAL-07"):
        validate_dossier(d, reader=synth["reader"], registry=REGISTRY, markdown=md.replace("[Q-0001]", "[Q-9999]"))


def test_md04_counts_category_labels_and_numbers(synth):
    d = synth["dossier"]
    p = d["payload"]
    md = render_dossier_markdown(d)
    assert f"Category: `{p['editorial_recommendation']['category']}`" in md
    assert f"({p['summary']['word_count']} words)" in md
    for pc in p["principal_claims"]:
        assert f"**{pc['number']}** · `{pc['claim_ref']}`" in md
        assert f"### {pc['number']} · {pc['claim_ref']}" in md
    for a in p["claim_assessments"]:
        assert f"Status: {a['reproducibility']['status_label']} (`{a['reproducibility']['status']}`)" in md
    for g in p["information_gaps"]:
        assert f"**{g['issue_id']}**" in md and f"{len(g['claim_uids'])} claims" in md
    table_rows = [l for l in md.splitlines() if re.match(r"^\| CLM-\d{4} \|", l)]
    assert len(table_rows) == len(p["all_claims"])


def test_md05_every_sentence_has_an_origin(synth):
    """R-01 / T-MD-05: plain sentences in the Markdown are JSON text blocks, questions or catalogue strings."""
    d = synth["dossier"]
    p = d["payload"]
    md = render_dossier_markdown(d)
    allowed = {b["text"] for b in _blocks(p)} | {q["text"] for q in p["author_questions"]}
    cat = rules.catalogue("en")
    allowed |= set(cat["templates"].values()) | set(cat["labels"].values())
    allowed.add(" ".join(s["text"] for s in p["summary"]["sentences"]))
    in_fence = False
    checked = 0
    for line in md.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence or not stripped or stripped.startswith(("#", "|", "**", "*", "(")):
            continue
        body = stripped[2:] if stripped.startswith("- ") else stripped
        if any(ch in body for ch in "`[:·") or body.startswith("**"):
            continue  # structured "label: value" lines (values come from JSON fields)
        assert body in allowed, body
        checked += 1
    assert checked >= 5


def _blocks(obj):
    if isinstance(obj, dict):
        if "text" in obj and ("template_id" in obj or "source_field" in obj):
            yield obj
        for v in obj.values():
            yield from _blocks(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _blocks(v)


def test_md_verbatim_quotes_are_preserved_byte_for_byte(synth):
    md = render_dossier_markdown(synth["dossier"])
    for c in synth["dossier"]["payload"]["citations"]:
        if c["quote"]:
            assert "\n".join("  " + line for line in c["quote"].split("\n")) in md


# ---------------------------------------------------------------------------
# T-HASH
# ---------------------------------------------------------------------------


def test_hash01_recomputation_matches(synth):
    assert compute_content_hash(synth["dossier"]) == synth["dossier"]["content_hash"]


def test_hash02_tampering_is_rejected_by_the_loader(synth, tmp_path):
    out = tmp_path / "x.dossier.json"
    tampered = copy.deepcopy(synth["dossier"])
    tampered["payload"]["all_claims"][0]["phase5_verdict"] = "Verified"
    out.write_bytes(serialize(tampered))
    with pytest.raises(DossierBuildError, match="content_hash"):
        load_deliverable(out, registry=REGISTRY)
    good = tmp_path / "y.dossier.json"
    good.write_bytes(serialize(synth["dossier"]))
    assert load_deliverable(good, registry=REGISTRY)["content_hash"] == synth["dossier"]["content_hash"]


def test_hash03_generated_at_is_outside_the_hash(synth):
    d = copy.deepcopy(synth["dossier"])
    d["generated_at"] = "2026-12-09T00:00:00Z"
    verify_content_hash(d)
    assert REGISTRY.errors(d, "dossier.schema.json") == []


def test_hash04_two_independent_builds_are_identical(synth):
    other = build_dossier(synth["inputs"], reader=SourceReader(synth["root"]), project_root=synth["root"])
    assert serialize(other) == serialize(synth["dossier"])
    assert render_dossier_markdown(other) == render_dossier_markdown(synth["dossier"])


# ---------------------------------------------------------------------------
# T-CIT (synthetic)
# ---------------------------------------------------------------------------


def _claim(inputs, n):
    return next(c for c in inputs.phase4["payload"]["documents"][0]["claims"] if c["claim_id"].endswith(f"{n:04d}"))


def test_cit02_shifted_offset_fails_and_nothing_is_written(tmp_path):
    inputs = build_synthetic(tmp_path)
    _claim(inputs, 1)["provenance"]["char_start"] += 1
    report = generate_deliverables(project_root=tmp_path, output_root=tmp_path / "deliv",
                                   inputs=synthetic_collection(tmp_path, [inputs]))
    assert report.exit_code == 1 and "VAL-02" in report.failures[inputs.paper_id]
    assert not list((tmp_path / "deliv").rglob("*.dossier.*"))


def test_cit02_tampered_citation_offset_fails_validation(synth):
    c = copy.deepcopy(next(c for c in synth["dossier"]["payload"]["citations"] if c["kind"] == "pdf_text"))
    c["char_start"] += 2
    with pytest.raises(CitationValidationError, match="VAL-02"):
        validate_citation(c, synth["reader"])


def test_cit03_altered_file_fails_val01(tmp_path):
    inputs = build_synthetic(tmp_path)
    csv_path = tmp_path / "Data/Papers/01_Synth_2020_Example/data/table.csv"
    csv_path.write_bytes(csv_path.read_bytes() + b"Extra,1,1\n")
    with pytest.raises(DossierBuildError, match="VAL-01"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)


def test_cit04_modified_cell_snapshot_fails_val04(tmp_path, synth):
    c = copy.deepcopy(next(c for c in synth["dossier"]["payload"]["citations"] if c["kind"] == "tabular_row"))
    c["quote"] = c["quote"].replace("events=12", "events=13")
    with pytest.raises(CitationValidationError, match="VAL-04"):
        validate_citation(c, synth["reader"])
    inputs = build_synthetic(tmp_path)
    _claim(inputs, 2)["verbatim_text"] = "group=Treated; people=100; events=13"
    with pytest.raises(DossierBuildError, match="VAL-04"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)


def _replace_value(obj, old, new):
    """Replaces every occurrence of a string value in nested artifact dicts/lists (in place)."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if v == old:
                obj[k] = new
            else:
                _replace_value(v, old, new)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            if v == old:
                obj[i] = new
            else:
                _replace_value(v, old, new)


@pytest.mark.parametrize("rehash_artifacts", [True, False], ids=["val04_snapshot_stale", "val01_hash_mismatch"])
def test_cit04_modified_cell_after_evidence_blocks_only_that_dossier(tmp_path, rehash_artifacts):
    """VAL-04 negative test (end to end, synthetic tabular file in tmp_path).

    1. Two valid papers are generated and published.
    2. One cell of paper B's CSV is modified AFTER its evidence was recorded.
       - val04_snapshot_stale: the artifacts' recorded sha256 is updated too, so only the cell
         snapshot is stale and VAL-04 must detect it;
       - val01_hash_mismatch: the recorded sha256 is left as is, so VAL-01 blocks first.
    3. Regeneration into a fresh folder and into the original folder: B is not written, no partial
       or temporary files remain, the summary is not produced, and A's dossier stays byte-identical.
    """
    a = build_synthetic(tmp_path, paper_id="01_Alpha_2020_Example")
    b = build_synthetic(tmp_path, paper_id="02_Beta_2021_Example")
    out1 = tmp_path / "deliv1"
    first = generate_deliverables(project_root=tmp_path, output_root=out1,
                                  inputs=synthetic_collection(tmp_path, [a, b]))
    assert first.exit_code == 0
    original = {p: p.read_bytes() for p in first.output_dir.rglob("*") if p.is_file()}
    assert len(original) == 6

    csv_path = tmp_path / "Data/Papers/02_Beta_2021_Example/data/table.csv"
    old_sha = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    csv_path.write_bytes(csv_path.read_bytes().replace(b"Treated,100,12", b"Treated,100,13"))
    if rehash_artifacts:
        _replace_value(b.phase4, old_sha, hashlib.sha256(csv_path.read_bytes()).hexdigest())
        _replace_value(b.phase5, old_sha, hashlib.sha256(csv_path.read_bytes()).hexdigest())
    expected = "VAL-04" if rehash_artifacts else "VAL-01"

    # Direct check of the failing validation.
    with pytest.raises(DossierBuildError, match=expected):
        build_dossier(b, reader=SourceReader(tmp_path), project_root=tmp_path)

    # Fresh folder: only A is published, nothing partial from B.
    second = generate_deliverables(project_root=tmp_path, output_root=tmp_path / "deliv2",
                                   inputs=synthetic_collection(tmp_path, [a, b]), reader=SourceReader(tmp_path))
    assert second.exit_code == 1 and expected in second.failures[b.paper_id]
    assert "collection_summary" in second.failures
    files2 = sorted(p.relative_to(second.output_dir).as_posix() for p in second.output_dir.rglob("*") if p.is_file())
    assert files2 == [f"dossiers/{a.paper_id}.dossier.json", f"dossiers/{a.paper_id}.dossier.md"]
    for rel in files2:
        assert (second.output_dir / rel).read_bytes() == (first.output_dir / rel).read_bytes()

    # Original folder: A is reported as already present, B's earlier files are untouched, nothing new.
    third = generate_deliverables(project_root=tmp_path, output_root=out1,
                                  inputs=synthetic_collection(tmp_path, [a, b]), reader=SourceReader(tmp_path))
    assert third.exit_code == 1 and expected in third.failures[b.paper_id]
    assert set(third.written.values()) == {"already_present"}
    assert {p: p.read_bytes() for p in first.output_dir.rglob("*") if p.is_file()} == original
    for folder in (tmp_path / "deliv1", tmp_path / "deliv2"):
        assert not [p for p in folder.rglob("*") if p.name.endswith(".tmp")]


def test_cit05_missing_page_or_row_fails(tmp_path):
    inputs = build_synthetic(tmp_path)
    _claim(inputs, 1)["provenance"]["page_number"] = 99
    with pytest.raises(DossierBuildError, match="Page 99"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)
    inputs = build_synthetic(tmp_path)
    _claim(inputs, 2)["provenance"]["row_number"] = 99
    with pytest.raises(DossierBuildError, match="Row 99"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)


def test_cit06_line_mismatch_fails_val03(synth):
    c = copy.deepcopy(next(c for c in synth["dossier"]["payload"]["citations"] if c["kind"] == "pdf_text"))
    c["line_start"] += 1
    with pytest.raises(CitationValidationError, match="VAL-03"):
        validate_citation(c, synth["reader"])


def test_cit07_normalized_evidence_is_never_exact(synth):
    cits = synth["dossier"]["payload"]["citations"]
    norm = [c for c in cits if c["verification"]["status"] == "verified_normalized"]
    assert len(norm) == 1 and norm[0]["verification"]["method"] == "VAL-05"
    page = synth["reader"].page_text(norm[0]["source_file"], norm[0]["page"])
    assert norm[0]["quote"] == page[norm[0]["char_start"]:norm[0]["char_end"]]
    assert "\n" in norm[0]["quote"]  # the original text differs in whitespace from the Phase 5 excerpt


def test_cit08_missing_section_source_field_fails_val06(tmp_path):
    inputs = build_synthetic(tmp_path)
    del _claim(inputs, 1)["provenance"]["section"]
    with pytest.raises(DossierBuildError, match="VAL-06"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)


def test_cit_row_description_quotes_original_rows(synth):
    """Phase 5 row evidence recorded as a description is quoted from the re-read original rows."""
    rows = [c for c in synth["dossier"]["payload"]["citations"] if c["kind"] == "tabular_row" and len(c["rows"]) == 2]
    assert rows and rows[0]["quote"] == "group=Treated; people=100; events=12 | group=Control; people=100; events=20"
    files = [c for c in synth["dossier"]["payload"]["citations"] if c["kind"] == "file"]
    assert files and files[0]["quote"] == "" and files[0]["verification"]["status"] == "verified_file_level"


# ---------------------------------------------------------------------------
# T-PATH
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_project(tmp_path):
    root = tmp_path / "proj"
    for name in ("Data", "outputs", "config", "src", "tests", "frontend", "eval", ".git"):
        (root / name).mkdir(parents=True)
    return root


@pytest.mark.parametrize("target", ["Data", "outputs", "config", "src", "tests", "frontend", "eval", ".git",
                                    "Data/sub", "outputs/phase6_reproducibility", "."])
def test_path01_protected_destinations_are_refused(fake_project, target):
    with pytest.raises(DeliverablePathError):
        resolve_output_dir(fake_project / target, run_index_hash="ab" * 32, language="en", project_root=fake_project)


def test_path01_allowed_destination(fake_project):
    out = resolve_output_dir(fake_project / "deliverables", run_index_hash="ab" * 32, language="en",
                             project_root=fake_project)
    assert out == (fake_project / "deliverables" / ("ab" * 8) / "en").resolve()


def test_path02_dotdot_and_links_are_refused(fake_project, tmp_path):
    with pytest.raises(DeliverablePathError, match=r"\.\."):
        resolve_output_dir(fake_project / "deliverables" / ".." / "Data", run_index_hash="ab" * 32,
                           language="en", project_root=fake_project)
    link = tmp_path / "link_to_data"
    try:
        os.symlink(fake_project / "Data", link, target_is_directory=True)
    except OSError:
        try:
            import _winapi
            _winapi.CreateJunction(str(fake_project / "Data"), str(link))
        except (ImportError, OSError):
            pytest.skip("Neither symlinks nor junctions can be created here.")
    with pytest.raises(DeliverablePathError):
        resolve_output_dir(link, run_index_hash="ab" * 32, language="en", project_root=fake_project)
    with pytest.raises(DeliverablePathError):
        resolve_output_dir(link / "x", run_index_hash="ab" * 32, language="en", project_root=fake_project)


def test_path03_no_overwrite(tmp_path):
    base = tmp_path / "out"
    a, b = base / "a.json", base / "b.md"
    assert set(write_bundle({a: b"1", b: b"2"}, base_dir=base).values()) == {"written"}
    assert set(write_bundle({a: b"1", b: b"2"}, base_dir=base).values()) == {"already_present"}
    with pytest.raises(DeliverableConflictError):
        write_bundle({a: b"1", b: b"changed"}, base_dir=base)
    assert b.read_bytes() == b"2" and a.read_bytes() == b"1"
    c = base / "c.json"
    with pytest.raises(DeliverableConflictError):
        write_bundle({c: b"new", b: b"changed"}, base_dir=base)  # conflict detected before any write
    assert not c.exists()
    with pytest.raises(DeliverablePathError):
        write_bundle({base / ".." / "escape.json": b"x"}, base_dir=base)
    assert not list(base.glob(".*.tmp"))


def test_path03_bundle_is_all_or_nothing(tmp_path, monkeypatch):
    import src.deliverables_io as io_mod

    real = io_mod._publish_exclusive
    calls = []

    def flaky(target, data):
        calls.append(target)
        if len(calls) == 2:
            raise OSError("disk full")
        real(target, data)

    monkeypatch.setattr(io_mod, "_publish_exclusive", flaky)
    base = tmp_path / "out"
    with pytest.raises(OSError):
        write_bundle({base / "a.json": b"1", base / "b.md": b"2"}, base_dir=base)
    assert not (base / "a.json").exists() and not (base / "b.md").exists()


def test_generation_refuses_protected_output(tmp_path):
    inputs = build_synthetic(tmp_path)
    (tmp_path / "outputs").mkdir(exist_ok=True)
    with pytest.raises(DeliverablePathError):
        generate_deliverables(project_root=tmp_path, output_root=tmp_path / "outputs" / "deliv",
                              inputs=synthetic_collection(tmp_path, [inputs]))
    assert not (tmp_path / "outputs" / "deliv").exists()


# ---------------------------------------------------------------------------
# Scientific rules (§8)
# ---------------------------------------------------------------------------


def test_r02_verdict_always_with_scope(synth):
    md = render_dossier_markdown(synth["dossier"])
    for a in synth["dossier"]["payload"]["claim_assessments"]:
        v = a["verification"]
        assert v["verification_scope"]
        line = next(l for l in md.splitlines() if l.startswith("- Verdict:") and f"`{v['verdict']}`" in l)
        assert v["verification_scope"] in line


def test_r03_partial_keeps_scope_notice_and_qualified_labels(synth):
    a = next(a for a in synth["dossier"]["payload"]["claim_assessments"]
             if a["reproducibility"]["status"] == "PARTIALLY_REPRODUCED")
    r = a["reproducibility"]
    assert r["status_label"] == "Partially reproduced (scope-limited)"
    assert r["assessment_scope"]["original_analysis_reproduced"] is False
    assert r["assessment_scope"]["notice"].startswith("PARTIALLY_REPRODUCED does NOT mean")
    assert all(d["display_label"] != "Reproduced" for d in r["dimensions"])
    templated = [b["text"] for b in _blocks(a) if "template_id" in b] + [d["display_label"] for d in r["dimensions"]]
    for text in templated:
        assert not rules.FORBIDDEN_PARTIAL_TERMS.search(text)
        assert not re.search(r"(?<!Partially )\breproduced\b", text, re.I) or "scope-limited" in text


def test_r04_not_assessable_is_never_negative(synth):
    p = synth["dossier"]["payload"]
    for a in p["claim_assessments"]:
        if a["reproducibility"]["status"] == "NOT_ASSESSABLE":
            assert a["reproducibility"]["status_label"] == "Not assessable (no executable scientific check)"
            assert a["limitations"][0]["template_id"] == "NA-01"
            for b in _blocks(a):
                if "template_id" in b:
                    assert not rules.FORBIDDEN_NA_TERMS.search(b["text"])
    assert p["reporting_problems"] == []  # NOT_ASSESSABLE never becomes a reporting problem


def test_r05_provenance_only_in_its_subsections(synth):
    p = synth["dossier"]["payload"]
    assert "provenance" not in p["data_check"]["scientific_checks_summary"]
    for a in p["claim_assessments"]:
        assert all(c["category"] != "provenance" for c in a["reproducibility"]["scientific_checks"])
        assert all(c["category"] == "provenance" for c in a["reproducibility"]["provenance_checks"])
    assert p["data_check"]["provenance"]["notice"]["template_id"] == "PROV-01"


def test_r06_dimension_label_rule():
    sci = [{"dimension": "data", "status": "REPRODUCED", "category": "transcription"}]
    dim = {"dimension": "data", "status": "REPRODUCED"}
    assert rules.dimension_display_label("NOT_ASSESSABLE", dim, sci) == "Transcription verified"
    sci2 = sci + [{"dimension": "data", "status": "REPRODUCED", "category": "internal_consistency"}]
    assert rules.dimension_display_label("NOT_ASSESSABLE", dim, sci2) == "Limited-scope checks passed"
    assert rules.dimension_display_label("PARTIALLY_REPRODUCED", dim, sci2) != "Reproduced"


def test_r08_r09_r19_classification(synth):
    p = synth["dossier"]["payload"]
    assert {g["source_code"] for g in p["information_gaps"]} <= set(rules.INFORMATION_GAP_CODES)
    assert all(g["source_code"] not in rules.INFORMATION_GAP_CODES for g in p["reporting_problems"])
    for q in p["author_questions"]:
        assert all(i.startswith(("GAP-", "REP-")) for i in q["issue_ids"])
    notes = p["unclassified_phase6_notes"]
    assert len(notes) == 1 and notes[0]["classification"] == "unclassified"
    na_check = notes[0]["check_id"]
    text = json.dumps({k: v for k, v in p.items() if k not in ("claim_assessments", "unclassified_phase6_notes")})
    assert na_check not in text and notes[0]["verbatim_explanation"] not in text


def test_unknown_codes_fail_instead_of_defaulting(tmp_path):
    inputs = build_synthetic(tmp_path)
    inputs.phase5["payload"]["results"][0]["assessment_gap_reason"] = "brand_new_code"
    with pytest.raises(DossierBuildError, match="Unrecognised"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)
    inputs = build_synthetic(tmp_path)
    _claim(inputs, 1)["uncertainty_reasons"] = ["unknown_flag"]
    with pytest.raises(DossierBuildError, match="Unrecognised"):
        build_dossier(inputs, reader=SourceReader(tmp_path), project_root=tmp_path)


def test_r10_recommendation_truth_table():
    gap_p = {"issue_id": "GAP-001", "affects_principal": ["C1"]}
    gap_n = {"issue_id": "GAP-002", "affects_principal": []}
    rep = {"issue_id": "REP-001", "affects_principal": []}
    assert rules.recommendation_category([rep], [gap_p]) == ("CLARIFICATION_REQUESTED", ["REP-001"])
    assert rules.recommendation_category([], [gap_p, gap_n]) == ("ADDITIONAL_MATERIALS_REQUESTED", ["GAP-001"])
    assert rules.recommendation_category([], [gap_n]) == ("NOT_DETERMINABLE", [])
    assert rules.support_basis("NOT_DETERMINABLE", []) == "none"
    assert rules.support_basis("ADDITIONAL_MATERIALS_REQUESTED", ["documented_absence"]) == "documented_absence"
    assert rules.support_basis("ADDITIONAL_MATERIALS_REQUESTED",
                               ["documented_absence", "internal_evidence_only"]) == "internal_evidence_only"
    assert rules.support_basis("CLARIFICATION_REQUESTED",
                               ["internal_evidence_only", "independent_evidence"]) == "independent_evidence"
    with pytest.raises(rules.DossierRuleError):
        rules.support_basis("CLARIFICATION_REQUESTED", ["documented_absence"])
    with pytest.raises(rules.DossierRuleError):
        rules.support_basis("ADDITIONAL_MATERIALS_REQUESTED", [])
    assert rules.claim_support_level({"independence": "independent_source"}, []) == "independent_evidence"
    assert rules.claim_support_level({"internal_consistency_subclaim_ids": ["u"]}, []) == "internal_evidence_only"
    assert rules.claim_support_level({}, [{"status": "REPRODUCED"}]) == "internal_evidence_only"
    assert rules.claim_support_level({}, [{"status": "NOT_ASSESSABLE"}]) == "documented_absence"


def test_r10_recommendation_has_justification_and_notes(synth):
    rec = synth["dossier"]["payload"]["editorial_recommendation"]
    assert rec["rule_id"] == rules.RULE_BY_CATEGORY[rec["category"]]
    assert rec["justification_issue_ids"] and rec["note"]["template_id"] == "REC-NOTE"
    assert rec["support_basis"] in rules.ALLOWED_SUPPORT_BASIS[rec["category"]]
    assert any(b.get("template_id") == "REC-NOTE-2" for b in synth["dossier"]["payload"]["limitations"])


def test_r11_code_states(tmp_path):
    inputs = build_synthetic(tmp_path)
    reader = SourceReader(tmp_path)
    assert build_dossier(inputs, reader=reader, project_root=tmp_path)["payload"]["code_check"]["state"] == "CODE_ABSENT"
    base = tmp_path / "Data/Papers/01_Synth_2020_Example"
    for name, body in (("analysis.R", b"x <- 1\n"), ("pkg.rda", b"RDX2"), ("DESCRIPTION", b"Package: x\n")):
        (base / name).write_bytes(body)
        inputs.inventory_entry["files"].append({"relative_path": f"Data/Papers/01_Synth_2020_Example/{name}",
                                                "file_format": "OTHER", "document_role": "documentation",
                                                "size_bytes": len(body)})
    cc = build_dossier(inputs, reader=reader, project_root=tmp_path)["payload"]["code_check"]
    assert cc["state"] == "CODE_AVAILABLE_NOT_EXECUTED"
    assert "not executed" in cc["statement"]["text"]
    assert [f["path"].rsplit("/", 1)[1] for f in cc["code_files"]] == ["analysis.R"]
    assert sorted(f["path"].rsplit("/", 1)[1] for f in cc["package_materials"]) == ["DESCRIPTION", "pkg.rda"]


def test_code_availability_mention_is_cited(synth):
    p = synth["dossier"]["payload"]
    mentions = p["code_check"]["availability_mentions"]
    assert len(mentions) == 1 and mentions[0]["status"] == "mentioned_not_retrieved"
    cit = next(c for c in p["citations"] if c["citation_id"] == mentions[0]["citation_id"])
    assert "github.com" in cit["quote"] and cit["verification"]["status"] == "verified_exact"


def test_r14_insufficient_information_is_explicit(tmp_path):
    empty = build_synthetic(tmp_path, paper_id="02_Empty_2021_None", with_claims=False)
    d = build_dossier(empty, reader=SourceReader(tmp_path), project_root=tmp_path)
    md = render_dossier_markdown(d)
    for tid in ("EMPTY-01", "EMPTY-02", "EMPTY-03", "EMPTY-06", "REC-03"):
        assert rules.CATALOGUE_EN[tid] in md
    assert d["payload"]["editorial_recommendation"]["support_basis"] == "none"


def test_r15_interpretation_listed_as_not_empirically_verifiable(synth):
    p = synth["dossier"]["payload"]
    note = next(n for n in p["scope_and_pipeline_notes"]
                if n["source_code"] == "non_empirical_interpretation_or_hypothesis")
    assert note["claim_uids"]
    assert "not empirically verifiable by its nature" in render_dossier_markdown(synth["dossier"])


def test_r16_no_editorial_decision_terms():
    for tid, text in rules.CATALOGUE_EN.items():
        assert not rules.FORBIDDEN_EDITORIAL_TERMS.search(text), tid
    for text in rules.LABELS_EN.values():
        assert not rules.FORBIDDEN_EDITORIAL_TERMS.search(text)
    with pytest.raises(rules.DossierRuleError):
        rules.assert_no_editorial_terms("Major revision recommended", "x")


def test_r17_language_rules(synth, tmp_path):
    with pytest.raises(rules.CatalogueUnavailableError):
        build_dossier(synth["inputs"], reader=synth["reader"], language="es", project_root=synth["root"])
    with pytest.raises(rules.CatalogueUnavailableError):
        generate_deliverables(project_root=tmp_path, output_root=tmp_path / "d", language="es",
                              inputs=synthetic_collection(tmp_path, [synth["inputs"]]))
    with pytest.raises(rules.DossierRuleError):
        rules.catalogue("fr")
    # Verbatim text is copied byte for byte from the artifacts (never translated or rewritten).
    p = synth["dossier"]["payload"]
    r5 = {r["claim_uid"]: r for r in synth["inputs"].phase5["payload"]["results"]}
    for a in p["claim_assessments"]:
        assert a["verification"]["reasoning_summary"]["text"] == r5[a["claim_uid"]]["reasoning_summary"]


def test_r18_overflow_never_drops_gaps(synth):
    from src.dossier_builder import _Builder

    b = _Builder(synth["inputs"], synth["reader"], "en", synth["root"])
    b.build()
    uid = next(iter(b.p4))
    gaps = [{"issue_id": f"GAP-{n:03d}", "group": "information_gap", "source_code": "missing_underlying_data",
             "verbatim": [], "dataset_or_check": None, "claim_uids": [uid], "affects_principal": []}
            for n in range(1, 13)]
    questions, overflow = b.questions(gaps, [])
    assert len(questions) == 10 and overflow == {"count": 2, "issue_ids": ["GAP-011", "GAP-012"],
                                                  "reason": "question_limit_reached"}
    d = copy.deepcopy(synth["dossier"])
    d["payload"]["author_questions_overflow"] = {"count": 0, "issue_ids": [], "reason": "none"}
    d["payload"]["author_questions"] = d["payload"]["author_questions"][:-1]
    _rehash(d)
    with pytest.raises(DossierBuildError, match="R-18"):
        validate_dossier(d, reader=synth["reader"], registry=REGISTRY)
    md = render_dossier_markdown(synth["dossier"])
    assert "Overflow" not in md  # synthetic paper has no overflow


def test_tampered_dossier_fails_final_validation(synth):
    d = copy.deepcopy(synth["dossier"])
    d["payload"]["citations"][0]["quote"] += " extra"
    _rehash(d)
    with pytest.raises(DossierBuildError, match="VAL-0"):
        validate_dossier(d, reader=synth["reader"], registry=REGISTRY)
