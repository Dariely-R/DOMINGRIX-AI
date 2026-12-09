"""P0 scientific review: authorized PDF viewer, extraction diagnostics, verdict panel.

Everything runs over temporary job workspaces or reads the official corpus read-only;
the official Data/, outputs/, config/, eval/ and deliverables/ trees are digested before
and after to prove nothing changes.
"""

from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
import threading

import pytest

from src.analysis_jobs import AnalysisStore, Part, validate_upload
from src.app_server import FRONTEND_DIR, create_app_server
from src.document_inventory import DEFAULT_PAPERS_REL_DIR, DEFAULT_PROJECT_ROOT
from src.reproducibility_store import PHASE6_SCHEMA_VERSION
from src.results_repository import ResultsRepository
from src.review_service import (
    SCOPE_DESCRIPTIONS, job_pdf_files, official_pdf_files, resolve_authorized_pdf, review_payload, safe_relative,
)

sys.path.insert(0, str(Path(__file__).parent))
from dossier_fixtures import write_pdf  # noqa: E402

ROOT = DEFAULT_PROJECT_ROOT
PAPERS = ROOT / DEFAULT_PAPERS_REL_DIR
REAL_PID = "03_Strittmatter_1993_APOE_Alzheimers"
REAL_PDF = PAPERS / REAL_PID / "paper.pdf"
HAS_CORPUS = REAL_PDF.is_file() and (ROOT / "outputs" / "phase6_reproducibility").is_dir()
PROTECTED = ("Data", "outputs", "config", "eval", "deliverables")
ZERO_ES = ("No se extrajeron afirmaciones con el extractor actual. Esto no significa que el documento carezca de "
           "información científica. El extractor utiliza patrones heurísticos y puede omitir contenido, "
           "especialmente en documentos en otros idiomas")

TRAVERSALS = [
    "../01_Meigs_2008_Type_2_Diabetes/paper.pdf",
    "%2e%2e/%2e%2e/%2e%2e/README.md",
    "..%2F..%2F..%2F.env",
    "..%5C..%5C..%5C.env",
    "%2Fetc%2Fpasswd",
    "C:%2FWindows%2Fwin.ini",
    "paper.pdf%00.txt",
    "./paper.pdf/../paper.pdf",
]


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts:
                h.update(p.relative_to(root).as_posix().encode())
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


def _req(srv, path, method="GET"):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=60)
    try:
        conn.request(method, path)
        resp = conn.getresponse()
        data = resp.read()
        body = json.loads(data) if data[:1] in (b"{", b"[") else data
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


def _serve(repo, **kw):
    srv = create_app_server(repo, port=0, **kw)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------------------------------------------------------------------
# Synthetic repository covering the three verdicts and their scopes
# ---------------------------------------------------------------------------

SYN_PID = "01_Synth_2020_Review"


def _claim(ref, verdict, scope, *, source, page, gap=None, evidence=(), checks=(), status="NOT_ASSESSABLE",
           sha="ab" * 32):
    loc = {"paper_id": SYN_PID, "source_file": source, "source_sha256": sha, "page_number": page,
           "section": "results", "raw_section_heading": "Results", "table_or_figure_id": "Table 2" if page else None,
           "row_number": None if page else 2, "row_range": None, "worksheet_name": None,
           "char_start": 10 if page else None, "char_end": 60 if page else None,
           "document_role": "main_document" if page else "data", "dataset_reference_id": None}
    summary = {"claim_ref": ref, "claim_uid": f"uid-{ref}", "claim_id": f"{SYN_PID}::{ref}", "category": "primary_finding",
               "excerpt": f"text {ref}", "page_number": page, "section": "results", "source_file": source,
               "verification": {"verdict": verdict, "verification_scope": scope},
               "reproducibility": {"status": status, "highest_executed_scope": None}}
    detail = {**summary, "verbatim_text": f"Verbatim claim {ref}.", "is_ambiguous": False, "uncertainty_reasons": [],
              "provenance_location": loc, "stated_metrics": [], "supporting_references": [], "provenance": {},
              "verification": {"verdict": verdict, "verification_scope": scope, "assessment_gap_reason": gap,
                               "reasoning_summary": f"Reasoning for {ref}.", "evidence_strength": "direct_evidence",
                               "independence": "independent_source", "confidence_level": "moderate",
                               "evidence": list(evidence), "checks": list(checks), "limitations_and_assumptions": [],
                               "unavailable_data": [], "discrepancy_categories": []},
              "reproducibility": {"status": status, "highest_executed_scope": None, "executed_scopes": [],
                                  "notice": "PARTIALLY_REPRODUCED does NOT mean the scientific claim was reproduced."}}
    return ref, {"summary": summary, "detail": detail}


def _synthetic_repo(pdf_rel="paper.pdf", sha="ab" * 32, extra=()):
    pdf_src = f"{DEFAULT_PAPERS_REL_DIR.as_posix()}/{SYN_PID}/{pdf_rel}"
    csv_src = f"{DEFAULT_PAPERS_REL_DIR.as_posix()}/{SYN_PID}/data/t.csv"
    ev_pdf = {"source_file": pdf_src, "page_number": 2, "table_or_figure_id": "Table 2", "row_numbers": [],
              "section": "results", "excerpt_or_row_snapshot": "value=0.595", "evidence_origin": "published_table_or_figure_extract"}
    check_ok = {"check_id": "c1", "check_type": "exact_value_match", "passed": True, "explanation": "Matched 0.595."}
    check_bad = {"check_id": "c2", "check_type": "exact_value_match", "passed": False, "explanation": "0.61 != 0.595."}
    claims = dict([
        _claim("CLM-0001", "Verified", "published_report_consistency_verification", source=pdf_src, page=2,
               evidence=[ev_pdf], checks=[check_ok]),
        _claim("CLM-0002", "Contradicted", "author_processed_data_verification", source=pdf_src, page=1,
               evidence=[ev_pdf], checks=[check_bad]),
        _claim("CLM-0003", "Cannot be assessed", "unverified", source=csv_src, page=None,
               gap="missing_underlying_data"),
        _claim("CLM-0004", "Verified", "some_future_scope", source=pdf_src, page=3, checks=[check_ok], sha=sha),
        *[_claim(*a, source=pdf_src, sha=sha, **k) for a, k in extra],
    ])
    views = {"paper": {"paper_id": SYN_PID, "title": "Synthetic review", "artifacts": {}},
             "documents": [{"relative_path": pdf_src, "file_format": "PDF", "document_role": "main_document"},
                           {"relative_path": csv_src, "file_format": "CSV", "document_role": "data"}],
             "claims": claims, "datasets": []}
    return ResultsRepository(run={"run_index_path": "x", "schema_version": PHASE6_SCHEMA_VERSION},
                             papers={SYN_PID: views})


@pytest.fixture()
def synth(tmp_path):
    paper_dir = tmp_path / DEFAULT_PAPERS_REL_DIR / SYN_PID
    write_pdf(paper_dir / "paper.pdf", [["Page one"], ["Page two"], ["Page three"]])
    (paper_dir / "data").mkdir()
    (paper_dir / "data" / "t.csv").write_bytes(b"a,b\n1,2\n")
    (paper_dir / "secret.pdf").write_bytes(b"%PDF-1.4 not listed\n")  # a real PDF that is not authorized
    (tmp_path / ".env").write_bytes(b"SECRET=1\n")
    sha = hashlib.sha256((paper_dir / "paper.pdf").read_bytes()).hexdigest()
    repo = _synthetic_repo(sha=sha, extra=[
        (("CLM-0005", "Verified", None), {"page": 7}),                       # out of range, no scope
        (("CLM-0006", "Cannot be assessed", "unverified"), {"page": 3, "gap": "missing_underlying_data",
                                                            "status": "PARTIALLY_REPRODUCED"}),
    ])
    srv = _serve(repo, corpus_root=tmp_path, analyses=None, deliverables_dir=None)
    yield srv, repo, tmp_path
    srv.shutdown()
    srv.server_close()


# ---------------------------------------------------------------------------
# Path security (unit level)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rel", ["", "/abs.pdf", "../x.pdf", "a/../../x.pdf", "a\\b.pdf", "C:/x.pdf",
                                 "a//b.pdf", "./a.pdf", "a\x00.pdf"])
def test_safe_relative_rejects_escapes(rel):
    assert safe_relative(rel) is None


def test_resolve_authorized_pdf_requires_listing_folder_and_signature(tmp_path):
    paper = tmp_path / DEFAULT_PAPERS_REL_DIR / "P1"
    write_pdf(paper / "paper.pdf", [["x"]])
    (paper / "fake.pdf").write_bytes(b"not a pdf")
    (paper / "unlisted.pdf").write_bytes(b"%PDF-1.4\n")
    outside = tmp_path / "outside.pdf"
    outside.write_bytes(b"%PDF-1.4\n")
    allowed = ["paper.pdf", "fake.pdf", "../../../outside.pdf"]
    assert resolve_authorized_pdf(tmp_path, "P1", "paper.pdf", allowed) == (paper / "paper.pdf").resolve()
    assert resolve_authorized_pdf(tmp_path, "P1", "fake.pdf", allowed) is None        # wrong signature
    assert resolve_authorized_pdf(tmp_path, "P1", "unlisted.pdf", allowed) is None    # not listed
    assert resolve_authorized_pdf(tmp_path, "P1", "../../../outside.pdf", allowed) is None  # traversal, even if listed
    assert resolve_authorized_pdf(tmp_path, "../P1", "paper.pdf", allowed) is None
    assert resolve_authorized_pdf(tmp_path, "P1", "missing.pdf", ["missing.pdf"]) is None


def test_job_pdf_listing_comes_only_from_job_json():
    job = {"papers": [{"paper_id": "U01_A", "files": [
        {"kind": "pdf", "stored_as": "paper.pdf"}, {"kind": "supplements", "stored_as": "supplements/s.pdf"},
        {"kind": "supplements", "stored_as": "supplements/n.md"}, {"kind": "code", "stored_as": "code/x.py"}]}]}
    assert job_pdf_files(job, "U01_A") == ["paper.pdf", "supplements/s.pdf"]
    assert job_pdf_files(job, "U02_B") == []


# ---------------------------------------------------------------------------
# PDF viewer routes (synthetic corpus)
# ---------------------------------------------------------------------------

def test_authorized_pdf_is_served_inline_read_only(synth):
    srv, _, root = synth
    status, headers, body = _req(srv, f"/api/pdf/{SYN_PID}/paper.pdf")
    assert status == 200 and body == (root / DEFAULT_PAPERS_REL_DIR / SYN_PID / "paper.pdf").read_bytes()
    assert headers["Content-Type"] == "application/pdf"
    assert headers["Content-Disposition"].startswith("inline")
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in headers["Content-Security-Policy"]
    status, headers, body = _req(srv, f"/api/pdf/{SYN_PID}/paper.pdf", method="HEAD")
    assert status == 200 and body == b"" and int(headers["Content-Length"]) > 0


@pytest.mark.parametrize("rel", TRAVERSALS + ["secret.pdf", "data/t.csv", "", "paper.PDF.exe"])
def test_unauthorized_or_traversal_pdf_requests_are_refused(synth, rel):
    srv, _, _ = synth
    status, _, body = _req(srv, f"/api/pdf/{SYN_PID}/{rel}")
    assert status == 404
    assert b"SECRET" not in json.dumps(body).encode()


@pytest.mark.parametrize("path", ["/api/pdf/Unknown_Paper/paper.pdf", "/api/pdf/..%2F..%2F/paper.pdf",
                                  f"/api/pdf/{SYN_PID}", "/api/pdf"])
def test_pdf_route_rejects_unknown_papers(synth, path):
    srv, _, _ = synth
    assert _req(srv, path)[0] == 404


def test_writes_stay_refused_on_pdf_routes(synth):
    srv, _, _ = synth
    for method in ("POST", "PUT", "DELETE", "PATCH"):
        assert _req(srv, f"/api/pdf/{SYN_PID}/paper.pdf", method=method)[0] == 405


# ---------------------------------------------------------------------------
# Verdict panel: three verdicts, scopes and page navigation
# ---------------------------------------------------------------------------

def test_review_groups_all_three_verdicts_with_scope(synth):
    srv, _, _ = synth
    status, _, r = _req(srv, f"/api/review/{SYN_PID}")
    assert status == 200
    assert r["counts"] == {"Verified": 3, "Contradicted": 1, "Cannot be assessed": 2, "other": 0}
    by_ref = {c["claim_ref"]: c for g in r["groups"].values() for c in g}
    assert [c["claim_ref"] for c in r["groups"]["Contradicted"]] == ["CLM-0002"]
    v = by_ref["CLM-0001"]
    assert v["verdict"] == "Verified" and v["scope"] == "published_report_consistency_verification"
    assert v["scope_description"] == SCOPE_DESCRIPTIONS[v["scope"]] and "not a scientific reproduction" in v["scope_description"]
    assert v["reasoning"] == "Reasoning for CLM-0001." and v["text"] == "Verbatim claim CLM-0001."
    assert v["location"]["table_or_figure_id"] == "Table 2" and v["location"]["section"] == "results"
    assert v["checks"][0]["passed"] is True and v["evidence"][0]["excerpt_or_row_snapshot"] == "value=0.595"
    c = by_ref["CLM-0002"]
    assert c["scope"] == "author_processed_data_verification" and c["checks"][0]["passed"] is False
    n = by_ref["CLM-0003"]
    assert n["scope"] == "unverified" and n["assessment_gap_reason"] == "missing_underlying_data"
    unknown = by_ref["CLM-0004"]
    assert unknown["scope"] == "some_future_scope" and unknown["scope_description"] is None  # shown raw, never relabelled
    # Every Verified claim exposes its scope status; a missing scope is flagged, never hidden or relabelled.
    status = {x["claim_ref"]: x["scope_status"] for x in r["groups"]["Verified"]}
    assert status == {"CLM-0001": "described", "CLM-0004": "unknown", "CLM-0005": "missing"}
    assert by_ref["CLM-0005"]["scope"] is None and by_ref["CLM-0005"]["scope_description"] is None
    assert by_ref["CLM-0006"]["reproducibility"]["status"] == "PARTIALLY_REPRODUCED"
    assert "not a full scientific reproduction" in r["notice"]


def test_claim_page_navigation_targets_authorized_pdf_page(synth):
    srv, _, _ = synth
    r = _req(srv, f"/api/review/{SYN_PID}")[2]
    by_ref = {c["claim_ref"]: c for g in r["groups"].values() for c in g}
    assert by_ref["CLM-0001"]["pdf"]["url"] == f"/api/pdf/{SYN_PID}/paper.pdf"
    assert by_ref["CLM-0001"]["pdf"]["page"] == 2 and by_ref["CLM-0001"]["pdf"]["file"] == "paper.pdf"
    assert by_ref["CLM-0002"]["pdf"]["page"] == 1
    assert by_ref["CLM-0003"]["pdf"] is None  # a CSV row has no PDF page: no invented link
    assert by_ref["CLM-0001"]["evidence"][0]["pdf"]["page"] == 2
    assert r["pdfs"] == [{"file": "paper.pdf", "url": f"/api/pdf/{SYN_PID}/paper.pdf", "page_count": 3}]
    # The navigation target is itself servable.
    assert _req(srv, by_ref["CLM-0001"]["pdf"]["url"])[0] == 200


def test_unknown_paper_review_and_diagnostics_are_404(synth):
    srv, _, _ = synth
    assert _req(srv, "/api/review/Nope")[0] == 404
    assert _req(srv, "/api/diagnostics/Nope")[0] == 404


def test_review_payload_never_hides_unexpected_verdicts():
    repo = _synthetic_repo()
    views = repo.papers[SYN_PID]
    ref, entry = _claim("CLM-0009", "Mystery", "unverified", source="x", page=None)
    views["claims"][ref] = entry
    r = review_payload(repo, SYN_PID, pdf_base="/api/pdf", pdf_files=official_pdf_files(repo, SYN_PID))
    assert [c["claim_ref"] for c in r["other"]] == ["CLM-0009"] and r["counts"]["other"] == 1


# ---------------------------------------------------------------------------
# Real pipeline in an isolated job: a document with claims and one with zero claims
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def real_job(tmp_path_factory):
    if not REAL_PDF.is_file():
        pytest.skip("official corpus PDF not available")
    before = {d: _tree_digest(ROOT / d) for d in PROTECTED}
    tmp = tmp_path_factory.mktemp("p0job")
    es_pdf = tmp / "guia.pdf"
    write_pdf(es_pdf, [["Guia de trabajo", "Este documento describe las tareas del taller."],
                       ["Las sesiones se realizan los martes por la tarde."]])
    store = AnalysisStore(tmp / "ws", start_worker=False)
    job = store.create(validate_upload([
        Part("article-1-title", None, b"Strittmatter copy"), Part("article-1-pdf", "paper.pdf", REAL_PDF.read_bytes()),
        Part("article-2-title", None, "Guía".encode()), Part("article-2-pdf", "guia.pdf", es_pdf.read_bytes()),
    ]))
    repo = _synthetic_repo()  # the official repo is irrelevant here; job routes use the job's own results
    srv = _serve(repo, analyses=store, corpus_root=None, deliverables_dir=None)
    yield srv, store, job, es_pdf, before
    srv.shutdown()
    srv.server_close()


def test_job_pdf_readable_while_queued_and_results_wait(real_job):
    srv, store, job, es_pdf, _ = real_job
    jid = job["job_id"]
    assert store.get(jid)["status"] == "queued"
    status, headers, body = _req(srv, f"/api/analyses/{jid}/pdf/U02_Guia/paper.pdf")
    assert status == 200 and headers["Content-Type"] == "application/pdf" and body == es_pdf.read_bytes()
    assert _req(srv, f"/api/analyses/{jid}/review/U02_Guia")[0] == 409
    assert _req(srv, f"/api/analyses/{jid}/diagnostics/U02_Guia")[2]["error"]["code"] == "not_ready"


@pytest.mark.parametrize("suffix", ["../../job.json", "..%2F..%2F..%2Fjob.json", "x.pdf", "code/x.py"])
def test_job_pdf_traversal_and_unlisted_files_refused(real_job, suffix):
    srv, store, job, _, _ = real_job
    jid = job["job_id"]
    if suffix == "x.pdf":  # a PDF dropped into the job folder but not listed in job.json
        (store.job_dir(jid) / DEFAULT_PAPERS_REL_DIR / "U01_Strittmatter_copy" / "x.pdf").write_bytes(b"%PDF-1.4\n")
    assert _req(srv, f"/api/analyses/{jid}/pdf/U01_Strittmatter_copy/{suffix}")[0] == 404


@pytest.mark.parametrize("path", ["/api/analyses/20990101T000000-abcdef/pdf/U01_X/paper.pdf",
                                  "/api/analyses/..%2F..%2F/pdf/U01_X/paper.pdf"])
def test_job_pdf_unknown_job_refused(real_job, path):
    assert _req(real_job[0], path)[0] == 404


def test_job_pdf_other_paper_id_refused(real_job):
    srv, _, job, _, _ = real_job
    assert _req(srv, f"/api/analyses/{job['job_id']}/pdf/{REAL_PID}/paper.pdf")[0] == 404


def test_job_diagnostics_with_claims_and_zero_claims(real_job):
    srv, store, job, _, _ = real_job
    jid = job["job_id"]
    store.run_job(jid)  # the real, unchanged pipeline (heuristic_v1)
    done = store.get(jid)
    assert done["status"] == "done", done.get("error")

    status, _, d = _req(srv, f"/api/analyses/{jid}/diagnostics/U01_Strittmatter_copy")
    assert status == 200 and d["available"] and d["extractor"] == "heuristic_v1"
    (doc,) = [x for x in d["documents"] if x["file"] == "paper.pdf"]
    claims = store.repository(jid).list_claims("U01_Strittmatter_copy")
    assert d["total_claims"] == doc["claims_extracted"] == len(claims) > 0 and d["zero_claims"] is False
    assert doc["reader_status"] == "ok" and doc["detected_sections"]
    m = doc["read_metrics"]
    assert m["status"] == "ok" and m["page_count"] >= 1 and m["total_extracted_chars"] > 0
    assert isinstance(doc["rejected_candidates"], int) and isinstance(doc["unreliable_spans"], int)
    assert doc["pdf"]["url"] == f"/api/analyses/{jid}/pdf/U01_Strittmatter_copy/paper.pdf"

    status, _, z = _req(srv, f"/api/analyses/{jid}/diagnostics/U02_Guia")
    assert status == 200 and z["zero_claims"] is True and z["total_claims"] == 0
    (zdoc,) = z["documents"]
    assert zdoc["claims_extracted"] == 0 and zdoc["read_metrics"]["page_count"] == 2
    assert zdoc["read_metrics"]["total_extracted_chars"] > 0

    status, _, r = _req(srv, f"/api/analyses/{jid}/review/U02_Guia")
    assert status == 200 and r["counts"] == {"Verified": 0, "Contradicted": 0, "Cannot be assessed": 0, "other": 0}
    status, _, r = _req(srv, f"/api/analyses/{jid}/review/U01_Strittmatter_copy")
    assert sum(r["counts"].values()) == len(claims)
    paged = [c for g in r["groups"].values() for c in g if c["pdf"] and c["pdf"]["page"]]
    assert paged and all(c["pdf"]["page"] == c["location"]["page_number"] for c in paged)
    assert _req(srv, paged[0]["pdf"]["url"])[0] == 200


def test_diagnostics_never_report_metrics_for_a_changed_file(real_job):
    srv, store, job, _, _ = real_job
    jid = job["job_id"]
    if store.get(jid)["status"] != "done":
        store.run_job(jid)
    pdf = store.job_dir(jid) / DEFAULT_PAPERS_REL_DIR / "U02_Guia" / "paper.pdf"
    original = pdf.read_bytes()
    try:
        pdf.write_bytes(original + b"\n% changed\n")
        doc = _req(srv, f"/api/analyses/{jid}/diagnostics/U02_Guia")[2]["documents"][0]
        assert doc["read_metrics"] == {"status": "source_changed"}
    finally:
        pdf.write_bytes(original)


def test_real_job_left_official_artifacts_untouched(real_job):
    *_, before = real_job
    assert {d: _tree_digest(ROOT / d) for d in PROTECTED} == before


# ---------------------------------------------------------------------------
# Official corpus (read-only)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def official():
    if not HAS_CORPUS:
        pytest.skip("official corpus not available")
    before = {d: _tree_digest(ROOT / d) for d in PROTECTED}
    repo = ResultsRepository.load()
    srv = _serve(repo, analyses=None)
    yield srv, repo, before
    srv.shutdown()
    srv.server_close()


def test_official_pdf_viewer_and_traversal(official):
    srv, repo, _ = official
    status, headers, body = _req(srv, f"/api/pdf/{REAL_PID}/paper.pdf")
    assert status == 200 and body[:5] == b"%PDF-" and headers["Content-Disposition"].startswith("inline")
    for rel in TRAVERSALS + ["README.md", "data/table_1_allele_frequencies.csv"]:
        assert _req(srv, f"/api/pdf/{REAL_PID}/{rel}")[0] == 404, rel
    for pid in (p["paper_id"] for p in repo.list_papers()):
        for rel in official_pdf_files(repo, pid):
            assert _req(srv, f"/api/pdf/{pid}/{rel}", method="HEAD")[0] == 200


def test_official_review_matches_repository_verdicts(official):
    srv, repo, _ = official
    for p in repo.list_papers():
        pid = p["paper_id"]
        r = _req(srv, f"/api/review/{pid}")[2]
        assert {k: v for k, v in r["counts"].items() if k != "other"} == \
            {k: p["verification"]["by_verdict"].get(k, 0) for k in ("Verified", "Contradicted", "Cannot be assessed")}
        assert r["counts"]["other"] == 0
        for c in r["groups"]["Verified"]:
            assert c["scope"] in SCOPE_DESCRIPTIONS and c["scope"] != "unverified" and c["reasoning"]
            assert c["evidence"] and c["checks"]
        for c in r["groups"]["Cannot be assessed"]:
            assert c["assessment_gap_reason"]
        for c in (c for g in r["groups"].values() for c in g):
            detail = repo.get_claim(pid, c["claim_ref"])
            assert c["text"] == detail["verbatim_text"]  # quoted exactly, never rewritten
            if c["pdf"]:
                assert c["pdf"]["page"] == detail["provenance_location"]["page_number"]


def test_official_diagnostics_match_phase4(official):
    srv, repo, _ = official
    d = _req(srv, f"/api/diagnostics/{REAL_PID}")[2]
    assert d["available"] and d["extractor"] == "heuristic_v1"
    assert d["phase4_content_hash"] == repo.get_paper(REAL_PID)["artifacts"]["phase4"]["content_hash"]
    assert d["total_claims"] == len(repo.list_claims(REAL_PID))
    (pdf_doc,) = [x for x in d["documents"] if x["file"] == "paper.pdf"]
    assert pdf_doc["read_metrics"]["status"] == "ok" and pdf_doc["read_metrics"]["page_count"] >= 1
    assert all(x["read_metrics"]["status"] == "not_pdf" for x in d["documents"] if x["file"] != "paper.pdf")


def test_official_artifacts_unchanged_after_review_routes(official):
    *_, before = official
    assert {d: _tree_digest(ROOT / d) for d in PROTECTED} == before


# ---------------------------------------------------------------------------
# Frontend wiring
# ---------------------------------------------------------------------------

def test_frontend_review_view_is_wired():
    app = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    for needle in ('section === "review"', 'sub === "review"', "#page=", "data-pdf-url", "data-page",
                   "/review/${enc(id)}", "/diagnostics/${enc(id)}", "rv.zeroClaims", "rv.notFull", "rv.scopeLabel"):
        assert needle in app, needle
    assert "localStorage" not in app and "method:" not in app
    assert "<iframe" in app and "sandbox" not in app


def test_zero_claims_notice_text_is_exact():
    i18n = (FRONTEND_DIR / "i18n.js").read_text(encoding="utf-8")
    es = i18n[i18n.index("const es = {"):]
    assert re.search(r'"rv\.zeroClaims": "' + re.escape(ZERO_ES) + r'\.?"', es)
    for scope in SCOPE_DESCRIPTIONS:
        assert i18n.count(f'"rv.scope.{scope}"') == 2  # en + es


def test_out_of_range_page_is_flagged_and_reference_kept(synth):
    srv, _, _ = synth
    r = _req(srv, f"/api/review/{SYN_PID}")[2]
    by_ref = {c["claim_ref"]: c for g in r["groups"].values() for c in g}
    oor = by_ref["CLM-0005"]
    assert oor["location"]["page_number"] == 7                       # recorded reference preserved
    assert oor["pdf"]["page"] == 7 and oor["pdf"]["page_count"] == 3 and oor["pdf"]["page_in_range"] is False
    assert by_ref["CLM-0004"]["pdf"]["page_in_range"] is True and by_ref["CLM-0006"]["pdf"]["page_in_range"] is True


def test_page_range_unknown_when_hash_does_not_match(tmp_path):
    paper_dir = tmp_path / DEFAULT_PAPERS_REL_DIR / SYN_PID
    write_pdf(paper_dir / "paper.pdf", [["only page"]])
    repo = _synthetic_repo()  # recorded SHA-256 does not match the file on disk
    r = review_payload(repo, SYN_PID, pdf_base="/api/pdf", pdf_files=["paper.pdf"], project_root=tmp_path)
    claim = r["groups"]["Verified"][0]
    assert claim["pdf"]["page"] == 2 and claim["pdf"]["page_count"] is None and claim["pdf"]["page_in_range"] is None
    assert r["pdfs"][0]["page_count"] == 1  # the file's own page count, never applied to another version


def test_evidence_and_references_are_preserved_verbatim(synth):
    srv, repo, _ = synth
    r = _req(srv, f"/api/review/{SYN_PID}")[2]
    for c in (c for g in r["groups"].values() for c in g):
        detail = repo.get_claim(SYN_PID, c["claim_ref"])
        loc = detail["provenance_location"]
        assert {k: c["location"][k] for k in c["location"]} == {k: loc.get(k) for k in c["location"]}
        assert len(c["evidence"]) == len(detail["verification"]["evidence"])
        for got, src in zip(c["evidence"], detail["verification"]["evidence"]):
            assert all(got[k] == src.get(k) for k in got if k != "pdf")
        assert c["reasoning"] == detail["verification"]["reasoning_summary"]


def test_diagnostics_report_missing_fields_as_not_available(tmp_path, monkeypatch):
    import src.review_service as rs
    paper_dir = tmp_path / DEFAULT_PAPERS_REL_DIR / SYN_PID
    write_pdf(paper_dir / "paper.pdf", [["a"], ["b"]])
    sha = hashlib.sha256((paper_dir / "paper.pdf").read_bytes()).hexdigest()
    src_pdf = f"{DEFAULT_PAPERS_REL_DIR.as_posix()}/{SYN_PID}/paper.pdf"
    artifact = {"content_hash": "x", "generator": {"backend": "heuristic_v1"}, "payload": {"documents": [
        {"source_file": src_pdf, "source_sha256": sha, "document_role": "main_document"},          # fields absent
        {"source_file": src_pdf, "source_sha256": sha, "reader_status": "ok", "claims": [],
         "detected_sections": [], "rejected_candidates": [], "unreliable_spans": [], "warnings": []},
    ]}}
    monkeypatch.setattr(rs, "load_artifact", lambda *a, **k: artifact)
    repo = _synthetic_repo()
    repo.papers[SYN_PID]["paper"]["artifacts"] = {"phase4": {"path": "outputs/x.json"}}
    d = rs.extraction_diagnostics(tmp_path, repo, SYN_PID, pdf_base="/api/pdf", pdf_files=["paper.pdf"])
    missing, present = d["documents"]
    for key in ("reader_status", "detected_sections", "claims_extracted", "rejected_candidates",
                "rejected_reasons", "unreliable_spans", "unreliable_reasons", "warnings"):
        assert missing[key] is None, key                      # not available, never replaced by 0 / []
    assert present["claims_extracted"] == 0 and present["rejected_candidates"] == 0 and present["warnings"] == []
    assert d["total_claims"] is None and d["claims_count_complete"] is False and d["zero_claims"] is False
    assert missing["read_metrics"]["status"] == "ok" and missing["read_metrics"]["page_count"] == 2


def test_diagnostics_pdf_read_failure_is_reported_not_guessed(tmp_path, monkeypatch):
    import src.review_service as rs
    paper_dir = tmp_path / DEFAULT_PAPERS_REL_DIR / SYN_PID
    (paper_dir).mkdir(parents=True)
    (paper_dir / "paper.pdf").write_bytes(b"%PDF-1.4 broken")
    sha = hashlib.sha256(b"%PDF-1.4 broken").hexdigest()
    doc = {"source_file": f"{DEFAULT_PAPERS_REL_DIR.as_posix()}/{SYN_PID}/paper.pdf", "source_sha256": sha}

    def boom(path):
        raise RuntimeError("cannot parse")
    m = rs._read_metrics(tmp_path, SYN_PID, doc, boom)
    assert m == {"status": "read_failed", "error": "RuntimeError"}
    gone = rs._read_metrics(tmp_path, SYN_PID, {**doc, "source_file": doc["source_file"].replace("paper", "nope")}, boom)
    assert gone == {"status": "file_missing"}


def test_frontend_handles_out_of_range_and_unavailable_data():
    app = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    for needle in ("page_in_range === false", "data-page-oor", "rv.pageOutOfRange", "rv.na", "rv.notApplicable",
                   "rv.scopeMissingVerified", "rv.partialNote", "rv.countIncomplete"):
        assert needle in app, needle
    i18n = (FRONTEND_DIR / "i18n.js").read_text(encoding="utf-8")
    for key in ("rv.pageOutOfRange", "rv.na", "rv.scopeMissingVerified", "rv.partialNote"):
        assert i18n.count(f'"{key}"') == 2, key
