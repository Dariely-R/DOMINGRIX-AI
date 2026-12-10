"""Phase 8 application launcher for DOMINGRIX AI (standard library only).

Serves the static frontend in ``frontend/`` and the unchanged Phase 7 read-only API
(``/api/...``, via ``api_server.make_handler``) from one origin, so the browser
needs no CORS configuration. Static serving is restricted to known file types
inside ``frontend/``; path traversal is refused.

Additions (the Phase 7 router itself is untouched):
    POST /api/analyses                      upload articles -> isolated job workspace
    GET  /api/analyses                      list analyses
    GET  /api/analyses/{job_id}             job status
    GET  /api/analyses/{job_id}/papers/...  Phase 7 routes over the job's own results
    GET  /api/analyses/{job_id}/dossiers[/{path}]   job dossiers (read-only)
    GET  /api/dossiers[/{path}]             official deliverables (read-only)
    GET  /api/pdf/{paper_id}/{file}         authorized original PDF (inline, read-only)
    GET  /api/diagnostics/{paper_id}        per-document extraction diagnostics (Phase 4)
    GET  /api/review/{paper_id}             claims grouped by Phase 5 verdict, with scope
    GET  /api/analyses/{job_id}/pdf|diagnostics|review/...   the same over a job
         (job PDFs are served from job.json while the analysis is still running)
The only write path is ``workspace/analyses/`` (see ``src.analysis_jobs``); every
other POST/PUT/PATCH/DELETE still returns 405.

Run:  .\\.venv\\Scripts\\python.exe -m src.app_server   ->  http://127.0.0.1:8000/
"""

from __future__ import annotations

import argparse
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from src.analysis_jobs import (
    FIELD_EXTENSIONS, MAX_ARTICLES, MAX_FILES, MAX_UPLOAD_BYTES, WORKSPACE_ROOT, AnalysisStore, UploadError,
    list_deliverable_files, parse_multipart, read_deliverable_file, validate_upload,
)
from src.api_server import make_handler, route
from src.document_inventory import DEFAULT_PROJECT_ROOT
from src.reproducibility_store import PHASE6_SCHEMA_VERSION
from src.results_repository import NoCurrentRunError, ResultsRepository, ResultsRepositoryError
from src.review_service import (
    extraction_diagnostics, job_paper_ids, job_pdf_files, official_pdf_files, resolve_authorized_pdf, review_payload,
)

FRONTEND_DIR = DEFAULT_PROJECT_ROOT / "frontend"
OFFICIAL_DELIVERABLES_DIR = DEFAULT_PROJECT_ROOT / "deliverables"
UPLOAD_HEADER = "X-Domingrix-Upload"
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; base-uri 'none'; frame-ancestors 'none'"
)


def resolve_static(raw_path: str, frontend_dir: Path = FRONTEND_DIR) -> Path | None:
    """Maps a URL path to a servable file inside ``frontend_dir``, or ``None``."""
    root = frontend_dir.resolve()
    rel = unquote(urlsplit(raw_path).path).lstrip("/") or "index.html"
    if "\\" in rel or "\x00" in rel:
        return None
    target = (root / rel).resolve()
    if not target.is_relative_to(root) or not target.is_file() or target.suffix.lower() not in CONTENT_TYPES:
        return None
    return target


def _err(status: int, message: str, code: str | None = None) -> tuple[int, dict[str, Any]]:
    error: dict[str, Any] = {"status": status, "message": message}
    if code:
        error["code"] = code
    return status, {"error": error}


def _segments(raw_path: str) -> list[str]:
    return [unquote(s) for s in urlsplit(raw_path).path.strip("/").split("/") if s]


def _review_route(repo: Any, root: Path, kind: str, paper_id: str, pdf_base: str, pdf_files: list[str]):
    if kind == "review":
        body = review_payload(repo, paper_id, pdf_base=pdf_base, pdf_files=pdf_files, project_root=root)
    else:
        body = extraction_diagnostics(root, repo, paper_id, pdf_base=pdf_base, pdf_files=pdf_files)
    return (200, body) if body is not None else _err(404, f"Unknown paper {paper_id!r}.")


def pdf_route(repo: Any, analyses: AnalysisStore | None, corpus_root: Path | None, raw_path: str):
    """Resolves an authorized PDF: ``Path`` to serve, an error tuple, or ``None`` (not a PDF route)."""
    segs = _segments(raw_path)
    if segs[:2] == ["api", "pdf"]:
        if corpus_root is None or len(segs) < 4:
            return _err(404, "Unknown document.")
        pid = segs[2]
        target = resolve_authorized_pdf(corpus_root, pid, "/".join(segs[3:]), official_pdf_files(repo, pid))
        return target or _err(404, "Unknown or unauthorized document.")
    if segs[:2] == ["api", "analyses"] and len(segs) >= 6 and segs[3] == "pdf":
        job = analyses.get(segs[2]) if analyses is not None else None
        job_dir = analyses.job_dir(segs[2]) if job is not None else None
        pid = segs[4]
        if job is None or job_dir is None or pid not in job_paper_ids(job):
            return _err(404, "Unknown or unauthorized document.")
        target = resolve_authorized_pdf(job_dir, pid, "/".join(segs[5:]), job_pdf_files(job, pid))
        return target or _err(404, "Unknown or unauthorized document.")
    return None


def app_route(analyses: AnalysisStore | None, deliverables_dir: Path | None, raw_path: str, *,
              repo: Any = None, corpus_root: Path | None = None) -> tuple[int, Any] | None:
    """GET routes added by the app; ``None`` means "not ours" (fall back to Phase 7)."""
    parts = urlsplit(raw_path)
    segs = _segments(raw_path)
    if segs[:2] in (["api", "review"], ["api", "diagnostics"]):
        if repo is None or corpus_root is None or len(segs) != 3:
            return _err(404, "Unknown path.")
        return _review_route(repo, corpus_root, segs[1], segs[2], "/api/pdf", official_pdf_files(repo, segs[2]))
    if segs[:2] == ["api", "dossiers"]:
        if deliverables_dir is None:
            return _err(404, "Official deliverables are not available.")
        if len(segs) == 2:
            return 200, {"files": list_deliverable_files(deliverables_dir)}
        doc = read_deliverable_file(deliverables_dir, "/".join(segs[2:]))
        return (200, doc) if doc else _err(404, "Unknown deliverable file.")
    if segs[:2] != ["api", "analyses"]:
        return None
    if analyses is None:
        return _err(404, "Analyses are not enabled on this server.")
    if len(segs) == 2:
        return 200, {
            "analyses": analyses.list(),
            "limits": {"max_upload_bytes": MAX_UPLOAD_BYTES, "max_files": MAX_FILES, "max_articles": MAX_ARTICLES,
                       "extensions": {k: sorted(v) for k, v in FIELD_EXTENSIONS.items()}},
        }
    job_id, rest = segs[2], segs[3:]
    job = analyses.get(job_id)
    if job is None:
        return _err(404, f"Unknown analysis {job_id!r}.")
    if not rest:
        return 200, job
    if rest[0] == "dossiers":
        if len(rest) == 1:
            return 200, {"job_id": job_id, "files": analyses.list_dossiers(job_id)}
        doc = analyses.read_dossier(job_id, "/".join(rest[1:]))
        return (200, doc) if doc else _err(404, "Unknown dossier file.")
    if rest[0] in ("review", "diagnostics") and len(rest) == 2:
        if job["status"] != "done":
            return _err(409, f"Analysis {job_id!r} is {job['status']}; results are not available.", "not_ready")
        repo = analyses.repository(job_id)
        job_dir = analyses.job_dir(job_id)
        if repo is None or job_dir is None:
            return _err(404, "This analysis produced no results.")
        return _review_route(repo, job_dir, rest[0], rest[1], f"/api/analyses/{quote(job_id, safe='')}/pdf",
                             job_pdf_files(job, rest[1]))
    if rest[0] in ("papers", "health", "meta"):
        if job["status"] != "done":
            return _err(409, f"Analysis {job_id!r} is {job['status']}; results are not available.", "not_ready")
        repo = analyses.repository(job_id)
        if repo is None:
            return _err(404, "This analysis produced no results.")
        sub = "/api/" + "/".join(quote(s, safe="") for s in rest) + (f"?{parts.query}" if parts.query else "")
        return route(repo, "GET", sub)  # unchanged Phase 7 router over the job's repository
    return _err(404, "Unknown path.")


def make_app_handler(
    repo: ResultsRepository, *, frontend_dir: Path = FRONTEND_DIR, allow_origin: str = "http://127.0.0.1:8000",
    analyses: AnalysisStore | None = None, deliverables_dir: Path | None = OFFICIAL_DELIVERABLES_DIR,
    corpus_root: Path | None = DEFAULT_PROJECT_ROOT,
):
    # Same-origin app: CORS is only advertised for the app's own origin.
    api_handler = make_handler(repo, allow_origin=allow_origin)

    class AppHandler(api_handler):
        server_version = "DomingrixApp/1.0"

        def _try_app_route(self, include_body: bool) -> bool:
            pdf = pdf_route(repo, analyses, corpus_root, self.path)
            if isinstance(pdf, Path):
                self._send_pdf(pdf, include_body)
                return True
            result = pdf if pdf is not None else app_route(
                analyses, deliverables_dir, self.path, repo=repo, corpus_root=corpus_root)
            if result is None:
                return False
            self._send(*result, include_body=include_body)
            return True

        def _send_pdf(self, target: Path, include_body: bool) -> None:
            # Read-only, inline, same-origin only; never a download of arbitrary files.
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f"inline; filename*=UTF-8''{quote(target.name, safe='')}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
            self.end_headers()
            if include_body:
                self.wfile.write(data)

        def _upload_error(self, exc: UploadError) -> None:
            self._send(*_err(exc.status, str(exc), exc.code))

        def do_POST(self) -> None:  # noqa: N802
            if analyses is None or urlsplit(self.path).path.rstrip("/") != "/api/analyses":
                return super().do_POST()  # 405: the rest of the API stays read-only
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if self.headers.get(UPLOAD_HEADER) != "1" or (origin and origin != f"http://{host}"):
                self.close_connection = True
                return self._upload_error(UploadError("Uploads are only accepted from the DOMINGRIX app.", 403, "forbidden"))
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                self.close_connection = True
                return self._upload_error(UploadError("Content-Length is required.", 411, "length_required"))
            if length > MAX_UPLOAD_BYTES:
                self.close_connection = True
                return self._upload_error(UploadError(
                    f"Upload too large ({length} bytes); the limit is {MAX_UPLOAD_BYTES} bytes.", 413, "too_large"))
            body = self.rfile.read(length)
            try:
                articles = validate_upload(parse_multipart(self.headers.get("Content-Type", ""), body))
                job = analyses.create(articles)
            except UploadError as exc:
                return self._upload_error(exc)
            self._send(202, job)

        def _is_api(self) -> bool:
            path = urlsplit(self.path).path
            return path == "/api" or path.startswith("/api/")

        def _static(self, include_body: bool) -> None:
            target = resolve_static(self.path, frontend_dir)
            if target is None:
                body = b"Not found"
                self.send_response(404)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if include_body:
                    self.wfile.write(body)
                return
            data = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", CONTENT_TYPES[target.suffix.lower()])
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.end_headers()
            if include_body:
                self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self._is_api():
                if not self._try_app_route(include_body=True):
                    super().do_GET()
            else:
                self._static(include_body=True)

        def do_HEAD(self) -> None:  # noqa: N802
            if self._is_api():
                if not self._try_app_route(include_body=False):
                    super().do_HEAD()
            else:
                self._static(include_body=False)

    return AppHandler


def create_app_server(
    repo: ResultsRepository, *, host: str = "127.0.0.1", port: int = 8000, frontend_dir: Path = FRONTEND_DIR,
    analyses: AnalysisStore | None = None, deliverables_dir: Path | None = OFFICIAL_DELIVERABLES_DIR,
    corpus_root: Path | None = DEFAULT_PROJECT_ROOT,
) -> ThreadingHTTPServer:
    origin = f"http://{host}:{port}"
    return ThreadingHTTPServer((host, port), make_app_handler(
        repo, frontend_dir=frontend_dir, allow_origin=origin, analyses=analyses, deliverables_dir=deliverables_dir,
        corpus_root=corpus_root))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DOMINGRIX AI application (frontend + read-only API + isolated analyses)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-uploads", action="store_true", help="Disable the 'New analysis' upload endpoint.")
    parser.add_argument("--workspace", type=Path, default=WORKSPACE_ROOT,
                        help="Folder for uploaded analyses (default: workspace/analyses).")
    parser.add_argument("--project-root", type=Path, default=None,
                        help="Serve the results of another root, e.g. a run made by "
                             "`python -m src.run_review` (workspace/runs/<run_id>). Default: this project.")
    args = parser.parse_args(argv)
    root = (args.project_root or DEFAULT_PROJECT_ROOT).resolve()
    print(f"Loading and verifying results in {root} ...", file=sys.stderr)
    try:
        repo = ResultsRepository.load(project_root=root)
    except NoCurrentRunError:
        # A fresh clone has no outputs/: start anyway so "New analysis" can be used.
        print("No results found (outputs/phase6_reproducibility has no run). Starting with an empty corpus.\n"
              "  To review papers: python -m src.run_review <papers_folder>\n"
              "  then open them:   python -m src.app_server --project-root workspace/runs/<run_id>\n"
              "  or use 'New analysis' in the app.", file=sys.stderr)
        repo = ResultsRepository(run={"run_index_path": None, "run_index_content_hash": None,
                                      "schema_version": PHASE6_SCHEMA_VERSION, "determinism": None,
                                      "recipes": [], "freshness_verified": False}, papers={})
    except ResultsRepositoryError as exc:
        print(f"ERROR: the results in {root} cannot be served safely: {exc}\n"
              "  This happens when the pipeline was run twice in the same root (see docs/FAILURE_CASE.md, KF-2)\n"
              "  or when outputs are stale. Run `python -m src.run_review <papers_folder>`, which always uses\n"
              "  a fresh isolated root, and open it with --project-root.", file=sys.stderr)
        return 2
    analyses = None if args.no_uploads else AnalysisStore(args.workspace)
    server = create_app_server(repo, host=args.host, port=args.port, analyses=analyses, corpus_root=root,
                               deliverables_dir=root / "deliverables")
    print(f"DOMINGRIX AI ready on http://{args.host}:{server.server_address[1]}/  "
          f"({len(repo.papers)} papers, run {repo.run['run_index_path'] or 'none'})", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
