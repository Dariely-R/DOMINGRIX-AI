"""Single-command review (`python -m src.run_review`) and clean-start behaviour.

Everything runs on synthetic papers in temporary folders with the real, unchanged
pipeline; the input folders are digested before and after to prove they are never
modified, and the official Data/, outputs/, config/ and deliverables/ trees too.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import pytest

from src import run_review
from src.analysis_jobs import AnalysisStore, Part, validate_upload
from src.document_inventory import DEFAULT_PAPERS_REL_DIR, DEFAULT_PROJECT_ROOT
from src.dossier_builder import _paper_label
from src.results_repository import ResultsRepository

sys.path.insert(0, str(Path(__file__).parent))
from dossier_fixtures import PAGE1, PAGE2, write_pdf  # noqa: E402

ROOT = DEFAULT_PROJECT_ROOT
PROTECTED = ("Data", "outputs", "config", "deliverables")


def _digest(root: Path) -> str:
    h = hashlib.sha256()
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                h.update(p.relative_to(root).as_posix().encode())
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _paper(folder: Path, *, corrupt: bool = False, code: bool = False) -> Path:
    folder.mkdir(parents=True)
    if corrupt:
        (folder / "paper.pdf").write_bytes(b"this is not a pdf")
    else:
        write_pdf(folder / "paper.pdf", [PAGE1, PAGE2])
    if code:
        (folder / "code").mkdir()
        (folder / "code" / "analysis.py").write_text("raise SystemExit('must never run')\n", encoding="utf-8")
    return folder


# ---------------------------------------------------------------------------
# Folder discovery and paper ids
# ---------------------------------------------------------------------------

def test_discovers_single_paper_collection_and_wrapper_folder(tmp_path):
    single = _paper(tmp_path / "one")
    assert run_review.discover_papers(single) == ([single.resolve()], [])

    coll = tmp_path / "coll"
    a, b = _paper(coll / "A_2020"), _paper(coll / "B_2021")
    (coll / "sources.csv").write_text("x\n", encoding="utf-8")
    (coll / ".hidden").mkdir()
    papers, files = run_review.discover_papers(coll)
    assert papers == [a.resolve(), b.resolve()] and [f.name for f in files] == ["sources.csv"]

    wrapper = tmp_path / "Data"
    inner = _paper(wrapper / "Papers" / "C_2019")
    assert run_review.discover_papers(wrapper)[0] == [inner.resolve()]


@pytest.mark.parametrize("make", ["missing", "empty", "only_empty_subfolders"])
def test_invalid_inputs_are_rejected_clearly(tmp_path, make):
    target = tmp_path / "in"
    if make != "missing":
        target.mkdir()
    if make == "only_empty_subfolders":
        (target / "x").mkdir()
    with pytest.raises(run_review.InputError):
        run_review.discover_papers(target)


def test_unsafe_folder_names_become_unique_safe_ids(tmp_path):
    folders = [tmp_path / n for n in ("Pérez et al 2021 – Estudio", "Perez_et_al_2021_Estudio",
                                      "01_Meigs_2008_Type_2_Diabetes", "###")]
    ids = run_review.assign_ids(folders)
    assert ids[folders[2]] == "01_Meigs_2008_Type_2_Diabetes"  # safe ids are kept (recipes are id-gated)
    assert all(run_review.SAFE_ID.match(v) for v in ids.values())
    assert len({v.lower() for v in ids.values()}) == len(folders)
    assert ids[folders[0]].startswith("Perez_et_al_2021")


@pytest.mark.parametrize("pid, title", [
    ("01_Meigs_2008_Type_2_Diabetes", "Meigs 2008 Type 2 Diabetes"), ("U01_field_guide", "field guide"),
    ("Corrupt_2018", "Corrupt 2018"), ("Smith2020", "Smith2020"), ("2018_Study", "2018 Study"), ("A", "A"),
])
def test_titles_keep_the_first_word_unless_it_is_an_index(pid, title):
    from src.results_repository import _INDEX_PREFIX
    assert _paper_label(pid) == title
    assert _INDEX_PREFIX.sub("", pid).replace("_", " ") == title  # the app uses the same rule


# ---------------------------------------------------------------------------
# End-to-end single command (real pipeline, synthetic papers)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def e2e(tmp_path_factory):
    official_before = {d: _digest(ROOT / d) for d in PROTECTED}
    base = tmp_path_factory.mktemp("rr")
    coll = base / "judges_collection"
    _paper(coll / "Paper One (2020) – Ñandú", code=True)
    _paper(coll / "Corrupt_2018", corrupt=True)
    _paper(coll / "Good_2018")
    source_before = _digest(coll)
    out = base / "out"
    code = run_review.main([str(coll), "--runs-root", str(base / "runs"), "--output", str(out)])
    run_root = next((base / "runs").iterdir())
    return {"code": code, "coll": coll, "source_before": source_before, "out": out, "run_root": run_root,
            "official_before": official_before, "base": base}


def test_single_command_reviews_every_paper(e2e):
    assert e2e["code"] == 0
    dossiers = sorted(p.name for p in (e2e["out"] / "dossiers").glob("*.dossier.md"))
    manifest = json.loads((e2e["run_root"] / "run_input.json").read_text(encoding="utf-8"))
    ids = [m["paper_id"] for m in manifest["papers"]]
    assert len(dossiers) == 3 and dossiers == sorted(f"{i}.dossier.md" for i in ids)
    assert (e2e["out"] / "collection_summary.md").is_file() and (e2e["out"] / "collection_summary.json").is_file()
    assert manifest["code_executed"] is False and manifest["extractor"].startswith("heuristic_v1")
    renamed = next(m for m in manifest["papers"] if "Ñandú" in m["source"])
    assert run_review.SAFE_ID.match(renamed["paper_id"])


def test_one_unreadable_pdf_does_not_block_other_dossiers_or_the_summary(e2e):
    corrupt = (e2e["out"] / "dossiers" / "Corrupt_2018.dossier.md").read_text(encoding="utf-8")
    assert "0 claims were extracted" in corrupt and "NOT_DETERMINABLE" in corrupt
    assert "# DOMINGRIX AI dossier: Corrupt 2018" in corrupt  # title keeps its first word
    good = (e2e["out"] / "dossiers" / "Good_2018.dossier.md").read_text(encoding="utf-8")
    assert "## 3. Evidence and verdict per principal claim" in good


def test_code_is_reported_but_never_executed(e2e):
    md = next(p for p in (e2e["out"] / "dossiers").glob("Paper_One*.dossier.md")).read_text(encoding="utf-8")
    assert "CODE_AVAILABLE_NOT_EXECUTED" in md and "it was not executed by this system" in md


def test_source_folder_and_official_trees_are_untouched(e2e):
    assert _digest(e2e["coll"]) == e2e["source_before"]
    assert {d: _digest(ROOT / d) for d in PROTECTED} == e2e["official_before"]


def test_output_folder_is_never_overwritten(e2e, capsys):
    code = run_review.main([str(e2e["coll"]), "--runs-root", str(e2e["base"] / "runs2"), "--output", str(e2e["out"])])
    assert code == 2 and "nothing was overwritten" in capsys.readouterr().err
    assert not (e2e["base"] / "runs2").exists()


def test_missing_input_exits_with_code_2(tmp_path, capsys):
    assert run_review.main([str(tmp_path / "nope"), "--runs-root", str(tmp_path / "runs")]) == 2
    assert "ERROR" in capsys.readouterr().err


def test_a_single_pdf_file_is_reviewed_as_one_paper(tmp_path):
    pdf = tmp_path / "in" / "Smith 2020.pdf"
    pdf.parent.mkdir()
    write_pdf(pdf, [PAGE1])
    assert run_review.discover_papers(pdf) == ([pdf.resolve()], [])
    assert run_review.main([str(pdf), "--runs-root", str(tmp_path / "runs"), "--output", str(tmp_path / "out")]) == 0
    assert [p.name for p in (tmp_path / "out" / "dossiers").glob("*.dossier.md")] == ["Smith_2020.dossier.md"]
    notes = tmp_path / "in" / "notes.txt"
    notes.write_text("x", encoding="utf-8")
    with pytest.raises(run_review.InputError):
        run_review.discover_papers(notes)  # neither a folder nor a PDF


def test_loose_pdfs_warn_by_default_and_split_on_request(tmp_path, capsys):
    loose = tmp_path / "loose"
    loose.mkdir()
    for name in ("alpha.pdf", "beta.pdf", "beta_supplement.pdf"):
        write_pdf(loose / name, [PAGE1])
    assert [p.name for p in run_review.main_like_pdfs(loose)] == ["alpha.pdf", "beta.pdf"]  # supplement excluded
    assert run_review.main([str(loose), "--runs-root", str(tmp_path / "r1")]) == 0
    out = capsys.readouterr().out
    assert "WARNING: 'loose' has 2 main PDFs" in out and "--split-pdfs" in out
    assert run_review.main([str(loose), "--runs-root", str(tmp_path / "r2"), "--split-pdfs",
                            "--output", str(tmp_path / "split")]) == 0
    names = sorted(p.name for p in (tmp_path / "split" / "dossiers").glob("*.dossier.md"))
    assert names == ["alpha.dossier.md", "beta.dossier.md", "beta_supplement.dossier.md"]
    assert "WARNING" not in capsys.readouterr().out


def test_relative_paths_are_resolved_from_the_working_folder(tmp_path, monkeypatch):
    _paper(tmp_path / "coll" / "P1_2020")
    monkeypatch.chdir(tmp_path)
    assert run_review.main(["coll", "--runs-root", "runs", "--output", "out"]) == 0
    assert (tmp_path / "out" / "dossiers" / "P1_2020.dossier.md").is_file()
    assert any((tmp_path / "runs").iterdir())


# ---------------------------------------------------------------------------
# App start-up on a clean root and on a run produced by the single command
# ---------------------------------------------------------------------------

def _serve(root: Path, port: int):
    proc = subprocess.Popen([sys.executable, "-B", "-m", "src.app_server", "--project-root", str(root),
                             "--port", str(port), "--no-uploads"], cwd=str(ROOT),
                            stderr=subprocess.PIPE, text=True)
    lines, t0 = [], time.time()
    while time.time() - t0 < 90:
        line = proc.stderr.readline()
        lines.append(line)
        if "ready on" in line or proc.poll() is not None:
            break
    return proc, "".join(lines)


def _get(port: int, path: str):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=60) as r:
        return r.status, json.loads(r.read())


def test_app_starts_on_a_clean_root_with_instructions(tmp_path):
    proc, log = _serve(tmp_path, 8791)
    try:
        assert "Starting with an empty corpus" in log and "python -m src.run_review" in log
        status, body = _get(8791, "/api/papers")
        assert status == 200 and body["papers"] == [] and body["run"]["run_index_path"] is None
    finally:
        proc.terminate()
        proc.wait(10)


def test_app_serves_a_run_from_the_single_command(e2e):
    proc, log = _serve(e2e["run_root"], 8792)
    try:
        assert "ready on" in log, log
        status, body = _get(8792, "/api/papers")
        assert status == 200 and len(body["papers"]) == 3
        assert _get(8792, "/api/review/Good_2018")[0] == 200
        assert _get(8792, "/api/dossiers")[1]["files"]
    finally:
        proc.terminate()
        proc.wait(10)


def test_app_refuses_ambiguous_results_with_a_clear_message(tmp_path, monkeypatch, capsys):
    from src import app_server
    from src.results_repository import AmbiguousRunError

    def ambiguous(**kwargs):
        raise AmbiguousRunError("2 current run indexes")

    monkeypatch.setattr(app_server.ResultsRepository, "load", staticmethod(ambiguous))
    assert app_server.main(["--project-root", str(tmp_path), "--port", "0", "--no-uploads"]) == 2
    err = capsys.readouterr().err
    assert "cannot be served safely" in err and "python -m src.run_review" in err


# ---------------------------------------------------------------------------
# Analysis jobs: dossier failures are reported, never hidden
# ---------------------------------------------------------------------------

def test_job_summary_reports_dossier_failures(tmp_path):
    def pipeline(job_root, on_step):
        return {"deliverables_dir": str(job_root / "deliverables"), "dossier_failures": {"X": "DossierBuildError: boom"}}

    store = AnalysisStore(tmp_path, pipeline=pipeline, start_worker=False)
    pdf = tmp_path / "p.pdf"
    write_pdf(pdf, [["x"]])
    job = store.create(validate_upload([Part("article-1-pdf", "p.pdf", pdf.read_bytes())]))
    store.run_job(job["job_id"])
    done = store.get(job["job_id"])
    assert done["status"] == "done" and done["summary"]["dossier_failures"] == {"X": "DossierBuildError: boom"}
