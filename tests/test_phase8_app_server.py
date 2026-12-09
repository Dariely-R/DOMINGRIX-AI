"""Tests for the Phase 8 single-origin launcher (static frontend + Phase 7 API)."""

from __future__ import annotations

import http.client
import json
import re
import threading

import pytest

from src.app_server import FRONTEND_DIR, create_app_server, resolve_static
from src.reproducibility_store import PHASE6_SCHEMA_VERSION
from src.results_repository import ResultsRepository

FRONTEND_FILES = ("index.html", "app.js", "ui.js", "styles.css")


def _repo() -> ResultsRepository:
    paper = {"paper_id": "99_Test_Paper", "title": "Test paper"}
    return ResultsRepository(
        run={"run_index_path": "x", "schema_version": PHASE6_SCHEMA_VERSION},
        papers={"99_Test_Paper": {"paper": paper, "documents": [], "claims": {}, "datasets": []}},
    )


@pytest.fixture(scope="module")
def server():
    srv = create_app_server(_repo(), port=0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _request(server, method: str, path: str):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
    try:
        conn.request(method, path)  # raw path: no client-side normalisation
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


@pytest.mark.parametrize("path, ctype", [
    ("/", "text/html"),
    ("/index.html", "text/html"),
    ("/app.js", "text/javascript"),
    ("/ui.js", "text/javascript"),
    ("/styles.css", "text/css"),
])
def test_frontend_files_served_with_types_and_security_headers(server, path, ctype):
    status, headers, body = _request(server, "GET", path)
    assert status == 200 and body
    assert headers["Content-Type"].startswith(ctype)
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'self'" in headers["Content-Security-Policy"]


@pytest.mark.parametrize("path", [
    "/../src/api_server.py",
    "/%2e%2e/src/api_server.py",
    "/%2E%2E%2Fsrc%2Fapi_server.py",
    "/..%5csrc%5capi_server.py",
    "/%00index.html",
    "/missing.js",
    "/../.env",
])
def test_traversal_and_unknown_files_are_refused(server, path):
    status, _, body = _request(server, "GET", path)
    assert status == 404 and b"def " not in body


def test_unknown_extension_refused_even_inside_frontend(tmp_path):
    (tmp_path / "index.html").write_text("<!DOCTYPE html>", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("x", encoding="utf-8")
    assert resolve_static("/", tmp_path) == (tmp_path / "index.html").resolve()
    assert resolve_static("/notes.txt", tmp_path) is None


def test_api_is_served_through_app_and_stays_read_only(server):
    status, headers, body = _request(server, "GET", "/api/papers")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert [p["paper_id"] for p in json.loads(body)["papers"]] == ["99_Test_Paper"]
    for method in ("POST", "PUT", "DELETE"):
        assert _request(server, method, "/api/papers")[0] == 405
    assert _request(server, "GET", "/api/nope")[0] == 404


def test_frontend_loads_no_external_resources():
    for name in FRONTEND_FILES:
        text = (FRONTEND_DIR / name).read_text(encoding="utf-8")
        # Only the SVG XML namespace URI is allowed; it is an identifier, not a fetch.
        urls = [u for u in re.findall(r"https?://[^\s\"'`)]+", text) if not u.startswith("http://www.w3.org/")]
        assert urls == [], f"{name} references external resources: {urls}"


def test_frontend_reads_data_only_from_the_api():
    app = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    assert 'fetch(' in app and 'API_BASE' in app
    assert "localStorage" not in app and "method:" not in app  # no writes, no hidden data source
