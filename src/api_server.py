"""Phase 7 read-only JSON API for DOMINGRIX AI (standard library only).

Serves the immutable ``ResultsRepository`` snapshot to the frontend. Only GET,
HEAD and OPTIONS are accepted; every other method gets 405. The server binds to
127.0.0.1 by default and never writes to disk.

Endpoints:
    GET /api/health
    GET /api/meta
    GET /api/papers
    GET /api/papers/{paper_id}
    GET /api/papers/{paper_id}/claims?status=&scope=&verdict=&category=
    GET /api/papers/{paper_id}/claims/{claim_ref | claim_uid}
    GET /api/papers/{paper_id}/datasets

Run:  .\\.venv\\Scripts\\python.exe -m src.api_server --port 8000
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sys
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlsplit

from src.results_repository import META, PHASE5_VERDICTS, ResultsRepository

ALLOWED_FILTERS = {"status", "scope", "verdict", "category"}
_FILTER_VALUES = {
    "status": set(META["phase6_statuses"]),
    "scope": set(META["scientific_scopes"]),
    "verdict": set(PHASE5_VERDICTS),
}


def _error(status: HTTPStatus, message: str) -> tuple[int, dict[str, Any]]:
    return int(status), {"error": {"status": int(status), "message": message}}


def route(repo: ResultsRepository, method: str, raw_path: str) -> tuple[int, Any]:
    """Pure request router: returns (HTTP status, JSON-serialisable body)."""
    if method not in ("GET", "HEAD"):
        return _error(HTTPStatus.METHOD_NOT_ALLOWED, "This API is read-only.")
    parts = urlsplit(raw_path)
    segments = [unquote(s) for s in parts.path.strip("/").split("/") if s]
    if not segments or segments[0] != "api":
        return _error(HTTPStatus.NOT_FOUND, "Unknown path.")
    segments = segments[1:]

    if segments == ["health"]:
        return 200, {"status": "ok", "run": repo.run_info(), "papers": len(repo.papers)}
    if segments == ["meta"]:
        return 200, META
    if segments == ["papers"]:
        return 200, {"run": repo.run_info(), "papers": repo.list_papers()}
    if len(segments) < 2 or segments[0] != "papers":
        return _error(HTTPStatus.NOT_FOUND, "Unknown path.")

    paper_id = segments[1]
    if paper_id not in repo.papers:
        return _error(HTTPStatus.NOT_FOUND, f"Unknown paper {paper_id!r}.")
    rest = segments[2:]
    if not rest:
        return 200, repo.get_paper(paper_id)
    if rest == ["datasets"]:
        return 200, {"paper_id": paper_id, "datasets": repo.list_datasets(paper_id)}
    if rest == ["claims"]:
        query = parse_qs(parts.query, keep_blank_values=False)
        unknown = set(query) - ALLOWED_FILTERS
        if unknown:
            return _error(HTTPStatus.BAD_REQUEST, f"Unknown filter(s): {sorted(unknown)}.")
        filters = {k: v[-1] for k, v in query.items()}
        for key, value in filters.items():
            allowed = _FILTER_VALUES.get(key)
            if allowed is not None and value not in allowed:
                return _error(HTTPStatus.BAD_REQUEST, f"Invalid {key} {value!r}; allowed: {sorted(allowed)}.")
        claims = repo.list_claims(paper_id, **filters)
        return 200, {"paper_id": paper_id, "filters": filters, "count": len(claims), "claims": claims}
    if len(rest) == 2 and rest[0] == "claims":
        claim = repo.get_claim(paper_id, rest[1])
        if claim is None:
            return _error(HTTPStatus.NOT_FOUND, f"Unknown claim {rest[1]!r} in {paper_id!r}.")
        return 200, claim
    return _error(HTTPStatus.NOT_FOUND, "Unknown path.")


def make_handler(repo: ResultsRepository, *, allow_origin: str = "*") -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "DomingrixResultsAPI/1.0"

        def _send(self, status: int, body: Any, *, include_body: bool = True) -> None:
            payload = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Access-Control-Allow-Origin", allow_origin)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if include_body:
                self.wfile.write(payload)

        def do_GET(self) -> None:  # noqa: N802
            self._send(*route(repo, "GET", self.path))

        def do_HEAD(self) -> None:  # noqa: N802
            self._send(*route(repo, "GET", self.path), include_body=False)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(int(HTTPStatus.NO_CONTENT))
            self.send_header("Access-Control-Allow-Origin", allow_origin)
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def _reject(self) -> None:
            self._send(*route(repo, self.command, self.path))

        do_POST = do_PUT = do_PATCH = do_DELETE = _reject

        def log_message(self, format: str, *args: Any) -> None:  # quieter default logging
            sys.stderr.write("[api] " + (format % args) + "\n")

    return Handler


def create_server(
    repo: ResultsRepository, *, host: str = "127.0.0.1", port: int = 8000, allow_origin: str = "*"
) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(repo, allow_origin=allow_origin))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DOMINGRIX AI read-only results API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--allow-origin", default="*", help="CORS origin for the frontend dev server.")
    args = parser.parse_args(argv)
    print("Loading and verifying current results...", file=sys.stderr)
    repo = ResultsRepository.load()
    server = create_server(repo, host=args.host, port=args.port, allow_origin=args.allow_origin)
    print(f"Serving {len(repo.papers)} papers from {repo.run['run_index_path']} "
          f"on http://{args.host}:{server.server_address[1]}/api", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
