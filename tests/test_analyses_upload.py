"""Tests for 'New analysis' uploads, isolated job workspaces and the i18n/theme frontend."""

from __future__ import annotations

import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import threading
import uuid

import pytest

from src.analysis_jobs import (
    MAX_ARTICLES, MAX_FILES, MAX_UPLOAD_BYTES, AnalysisStore, Part, UploadError,
    paper_slug, parse_multipart, safe_filename, validate_upload,
)
from src.app_server import FRONTEND_DIR, create_app_server
from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_store import PHASE6_SCHEMA_VERSION
from src.results_repository import ResultsRepository

PDF = b"%PDF-1.4\n\x00\r\n--not-a-boundary\r\n\xff\xfe binary \r\n%%EOF\n"
REAL_PDF = DEFAULT_PROJECT_ROOT / "Data" / "AI_Robotix_Hackathon_Papers" / "03_Strittmatter_1993_APOE_Alzheimers" / "paper.pdf"


def _multipart(fields: list[tuple[str, bytes, str | None]]) -> tuple[str, bytes]:
    boundary = uuid.uuid4().hex
    body = b""
    for name, data, filename in fields:
        disp = f'form-data; name="{name}"' + (f'; filename="{filename}"' if filename is not None else "")
        body += f"--{boundary}\r\nContent-Disposition: {disp}\r\n\r\n".encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return f"multipart/form-data; boundary={boundary}", body


def _noop_pipeline(job_root: Path, on_step) -> None:
    for step in ("inventory", "phase4", "phase5", "persist", "phase6", "dossiers"):
        on_step(step)


# ---------------------------------------------------------------------------
# Parsing and validation
# ---------------------------------------------------------------------------

def test_multipart_roundtrip_preserves_binary_bytes():
    ctype, body = _multipart([("article-1-title", "Título".encode(), None), ("article-1-pdf", PDF, "a.pdf")])
    parts = parse_multipart(ctype, body)
    assert [(p.name, p.filename) for p in parts] == [("article-1-title", None), ("article-1-pdf", "a.pdf")]
    assert parts[1].data == PDF and parts[0].data.decode() == "Título"


@pytest.mark.parametrize("ctype, body", [
    ("application/json", b"{}"),
    ("multipart/form-data", b"x"),
    ("multipart/form-data; boundary=abc", b"garbage"),
])
def test_malformed_multipart_is_rejected(ctype, body):
    with pytest.raises(UploadError):
        parse_multipart(ctype, body)


@pytest.mark.parametrize("parts, code", [
    ([], "no_article"),
    ([Part("article-1-title", None, b"x")], "missing_pdf"),
    ([Part("article-1-pdf", "a.pdf", b"hello")], "invalid_pdf"),
    ([Part("article-1-pdf", "a.exe", PDF)], "extension_not_allowed"),
    ([Part("article-1-pdf", "a.pdf", PDF), Part("article-1-data", "d.pdf", PDF)], "extension_not_allowed"),
    ([Part("article-1-pdf", "a.pdf", PDF), Part("article-1-code", "run.py", b"")], "empty_file"),
    ([Part("article-1-pdf", "a.pdf", PDF), Part("article-1-pdf", "b.pdf", PDF)], "missing_pdf"),
    ([Part(f"article-{MAX_ARTICLES + 1}-pdf", "a.pdf", PDF)], "too_many_articles"),
    ([Part("article-1-pdf", "a.pdf", PDF)] + [Part("article-1-data", f"d{i}.csv", b"a,b\n") for i in range(MAX_FILES)], "too_many_files"),
])
def test_upload_validation_errors(parts, code):
    with pytest.raises(UploadError) as exc:
        validate_upload(parts)
    assert exc.value.code == code


def test_unknown_field_rejected_and_empty_inputs_ignored():
    with pytest.raises(UploadError):
        validate_upload([Part("paper", "a.pdf", PDF)])
    arts = validate_upload([Part("article-1-pdf", "a.pdf", PDF), Part("article-1-supplements", "", b"")])
    assert list(arts[0].files) == ["pdf"]


def test_filenames_and_slugs_are_sanitised():
    assert safe_filename("../../etc/pass wd.PDF") == "pass_wd.pdf"
    assert safe_filename("C:\\x\\..\\evil.csv") == "evil.csv"
    assert not safe_filename(".env").startswith(".")
    assert paper_slug("Mi artículo: ¿prueba?") == "Mi_articulo_prueba"
    assert re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]*", paper_slug("!!!"))


# ---------------------------------------------------------------------------
# Job store
# ---------------------------------------------------------------------------

def _articles():
    return validate_upload([
        Part("article-1-title", None, "Mi artículo".encode()),
        Part("article-1-pdf", "main.pdf", PDF),
        Part("article-1-supplements", "supp.pdf", PDF),
        Part("article-1-data", "table.csv", b"a,b\n1,2\n"),
        Part("article-1-code", "analysis.R", b"x <- 1\n"),
        Part("article-2-pdf", "second.pdf", PDF),
    ])


def test_job_workspace_layout_and_completion(tmp_path):
    store = AnalysisStore(tmp_path, pipeline=_noop_pipeline, start_worker=False)
    job = store.create(_articles())
    paper_root = tmp_path / job["job_id"] / "Data" / "AI_Robotix_Hackathon_Papers"
    p1 = paper_root / "U01_Mi_articulo"
    assert (p1 / "paper.pdf").read_bytes() == PDF
    assert (p1 / "supplements" / "supp.pdf").is_file()
    assert (p1 / "data" / "table.csv").is_file() and (p1 / "code" / "analysis.R").is_file()
    assert (paper_root / "U02_second" / "paper.pdf").is_file()
    code = [f for f in job["papers"][0]["files"] if f["kind"] == "code"][0]
    assert code["analysed"] is False
    assert job["status"] == "queued"
    store.run_job(job["job_id"])
    done = store.get(job["job_id"])
    assert done["status"] == "done" and done["step"] == "done" and done["error"] is None
    assert [j["job_id"] for j in store.list()] == [job["job_id"]]


def test_failed_pipeline_is_reported(tmp_path):
    def boom(job_root, on_step):
        on_step("phase4")
        raise RuntimeError("extractor exploded")
    store = AnalysisStore(tmp_path, pipeline=boom, start_worker=False)
    job = store.create(_articles())
    store.run_job(job["job_id"])
    failed = store.get(job["job_id"])
    assert failed["status"] == "failed" and failed["step"] == "phase4"
    assert "RuntimeError: extractor exploded" in failed["error"]


def test_interrupted_jobs_are_marked_failed_on_restart(tmp_path):
    store = AnalysisStore(tmp_path, pipeline=_noop_pipeline, start_worker=False)
    job = store.create(_articles())
    again = AnalysisStore(tmp_path, pipeline=_noop_pipeline, start_worker=False)
    assert again.get(job["job_id"])["status"] == "failed"
    assert again.get("../../etc") is None and again.get("20260101T000000-zzzzzz") is None


def _tree_digest(root: Path) -> str:
    h = hashlib.sha256()
    if root.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file():
                h.update(p.relative_to(root).as_posix().encode())
                h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()


@pytest.mark.skipif(not REAL_PDF.is_file(), reason="official corpus PDF not available")
def test_real_pipeline_runs_in_isolation(tmp_path):
    official = [DEFAULT_PROJECT_ROOT / d for d in ("outputs", "deliverables", "config")]
    before = [_tree_digest(d) for d in official]
    store = AnalysisStore(tmp_path, start_worker=False)
    job = store.create(validate_upload([
        Part("article-1-title", None, b"Isolation check"),
        Part("article-1-pdf", "paper.pdf", REAL_PDF.read_bytes()),
        Part("article-1-code", "script.py", b"print('never executed')\n"),
    ]))
    store.run_job(job["job_id"])
    done = store.get(job["job_id"])
    assert done["status"] == "done", done.get("error")
    assert done["summary"]["papers"] == 1 and done["summary"]["claims"] > 0
    assert done["summary"]["dossier_files"] >= 2
    repo = store.repository(job["job_id"])
    assert [p["paper_id"] for p in repo.list_papers()] == ["U01_Isolation_check"]
    md = [f["path"] for f in store.list_dossiers(job["job_id"]) if f["path"].endswith(".dossier.md")]
    assert md and store.read_dossier(job["job_id"], md[0])["content"]
    assert store.read_dossier(job["job_id"], "../job.json") is None
    assert [_tree_digest(d) for d in official] == before  # official artifacts untouched


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------

@pytest.fixture()
def app(tmp_path):
    repo = ResultsRepository(run={"run_index_path": "x", "schema_version": PHASE6_SCHEMA_VERSION}, papers={})
    store = AnalysisStore(tmp_path / "ws", pipeline=_noop_pipeline, start_worker=False)
    deliv = tmp_path / "deliverables" / "abc" / "en"
    deliv.mkdir(parents=True)
    (deliv / "collection_summary.md").write_bytes(b"# Summary\n")
    srv = create_app_server(repo, port=0, analyses=store, deliverables_dir=tmp_path / "deliverables")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv, store
    srv.shutdown()
    srv.server_close()


def _req(srv, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, json.loads(data) if data[:1] in (b"{", b"[") else data
    finally:
        conn.close()


def _upload(srv, fields, extra=None):
    ctype, body = _multipart(fields)
    headers = {"Content-Type": ctype, "X-Domingrix-Upload": "1", **(extra or {})}
    return _req(srv, "POST", "/api/analyses", body, headers)


def test_upload_flow_over_http(app):
    srv, store = app
    status, job = _upload(srv, [("article-1-title", b"Demo", None), ("article-1-pdf", PDF, "demo.pdf")])
    assert status == 202 and job["status"] == "queued"
    jid = job["job_id"]
    assert _req(srv, "GET", f"/api/analyses/{jid}/papers")[0] == 409  # not ready yet
    listing = _req(srv, "GET", "/api/analyses")[1]
    assert [j["job_id"] for j in listing["analyses"]] == [jid] and listing["limits"]["max_files"] == MAX_FILES
    store.run_job(jid)
    assert _req(srv, "GET", f"/api/analyses/{jid}")[1]["status"] == "done"
    assert _req(srv, "GET", "/api/analyses/20990101T000000-abcdef")[0] == 404
    assert _req(srv, "GET", f"/api/analyses/{jid}/dossiers")[1]["files"] == []


@pytest.mark.parametrize("fields, extra, status, code", [
    ([("article-1-pdf", PDF, "a.pdf")], {"X-Domingrix-Upload": ""}, 403, "forbidden"),
    ([("article-1-pdf", PDF, "a.pdf")], {"Origin": "http://evil.example"}, 403, "forbidden"),
    ([("article-1-pdf", b"not a pdf", "a.pdf")], None, 400, "invalid_pdf"),
    ([("article-1-pdf", PDF, "a.pdf"), ("article-1-data", b"x", "x.exe")], None, 400, "extension_not_allowed"),
    ([("article-1-title", b"only title", None)], None, 400, "missing_pdf"),
])
def test_upload_errors_over_http(app, fields, extra, status, code):
    srv, store = app
    got, body = _upload(srv, fields, extra)
    assert got == status and body["error"]["code"] == code
    assert store.list() == []


def test_oversized_upload_rejected_before_reading(app):
    srv, store = app
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
    conn.putrequest("POST", "/api/analyses")
    conn.putheader("Content-Type", "multipart/form-data; boundary=x")
    conn.putheader("X-Domingrix-Upload", "1")
    conn.putheader("Content-Length", str(MAX_UPLOAD_BYTES + 1))
    conn.endheaders()
    resp = conn.getresponse()
    assert resp.status == 413 and json.loads(resp.read())["error"]["code"] == "too_large"
    conn.close()
    assert store.list() == []


def test_rest_of_api_stays_read_only(app):
    srv, _ = app
    for method, path in [("POST", "/api/papers"), ("PUT", "/api/analyses"), ("DELETE", "/api/analyses"),
                         ("POST", "/api/analyses/x"), ("PATCH", "/api/dossiers")]:
        assert _req(srv, method, path)[0] == 405, (method, path)


def test_official_dossiers_read_only_and_traversal_refused(app):
    srv, _ = app
    files = _req(srv, "GET", "/api/dossiers")[1]["files"]
    assert files == [{"path": "abc/en/collection_summary.md", "size_bytes": 10}]
    assert _req(srv, "GET", "/api/dossiers/abc/en/collection_summary.md")[1]["content"] == "# Summary\n"
    for bad in ("/api/dossiers/../../x.md", "/api/dossiers/%2e%2e/%2e%2e/src/app_server.py", "/api/dossiers/abc/en/missing.md"):
        assert _req(srv, "GET", bad)[0] == 404


def test_server_without_uploads_keeps_post_405(tmp_path):
    repo = ResultsRepository(run={"run_index_path": "x", "schema_version": PHASE6_SCHEMA_VERSION}, papers={})
    srv = create_app_server(repo, port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        ctype, body = _multipart([("article-1-pdf", PDF, "a.pdf")])
        assert _req(srv, "POST", "/api/analyses", body, {"Content-Type": ctype, "X-Domingrix-Upload": "1"})[0] == 405
        assert _req(srv, "GET", "/api/analyses")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


# ---------------------------------------------------------------------------
# Frontend: i18n, theme, no external resources
# ---------------------------------------------------------------------------

NEW_FRONTEND = ("i18n.js", "prefs.js", "theme-init.js", "analyses.js")


@pytest.mark.parametrize("name", ("index.html", "app.js", "ui.js", "styles.css") + NEW_FRONTEND)
def test_frontend_files_have_no_external_resources(name):
    text = (FRONTEND_DIR / name).read_text(encoding="utf-8")
    urls = [u for u in re.findall(r"https?://[^\s\"'`)]+", text) if not u.startswith("http://www.w3.org/")]
    assert urls == []


def _dict_keys(source: str, name: str) -> set[str]:
    block = source.split(f"const {name} = {{", 1)[1].split("\n};", 1)[0]
    return set(re.findall(r'^\s*"([^"]+)":', block, re.M))


def test_translations_cover_every_interface_key():
    src = (FRONTEND_DIR / "i18n.js").read_text(encoding="utf-8")
    en, es = _dict_keys(src, "en"), _dict_keys(src, "es")
    assert len(en) > 200 and en <= es
    used = set()
    for name in ("app.js", "ui.js", "index.html"):
        text = (FRONTEND_DIR / name).read_text(encoding="utf-8")
        used |= set(re.findall(r'\bt\(\s*"([\w.\- ]+)"', text))
        used |= set(re.findall(r'data-i18n(?:-html)?="([\w.]+)"', text))
    assert used and used <= en, sorted(used - en)


def test_theme_and_language_preferences_are_wired():
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    assert '<script src="theme-init.js"></script>' in html  # external file: CSP forbids inline scripts
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html)
    assert 'data-lang="es"' in html and 'data-lang="en"' in html and 'data-theme-choice="light"' in html
    css = (FRONTEND_DIR / "styles.css").read_text(encoding="utf-8")
    assert ':root[data-theme="light"]' in css
    prefs = (FRONTEND_DIR / "prefs.js").read_text(encoding="utf-8")
    assert "localStorage" in prefs and "domingrix.theme" in prefs and "domingrix.lang" in prefs
    app = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    assert "localStorage" not in app and "method:" not in app  # app.js remains a read-only API client


@pytest.mark.parametrize("path", ["/i18n.js", "/prefs.js", "/theme-init.js", "/analyses.js"])
def test_new_frontend_files_are_served(app, path):
    srv, _ = app
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    conn.request("GET", path)
    resp = conn.getresponse()
    assert resp.status == 200 and resp.getheader("Content-Type").startswith("text/javascript")
    conn.close()
