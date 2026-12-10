"""Single-command review of any folder of papers (DOMINGRIX AI).

    python -m src.run_review <folder> [--output <dir>] [--runs-root <dir>]

``<folder>`` may be
  * a collection folder whose sub-folders are papers (like the starter collection),
  * a single paper folder (it contains a PDF directly), or
  * a folder with a single sub-folder that is one of the above (e.g. ``Data/``).

The folder is never modified. Its files are copied into a fresh, isolated run
(``workspace/runs/<run_id>/``) and the unchanged pipeline is executed there:
inventory -> Phase 4 (heuristic_v1, default) -> Phase 5 -> persistence -> Phase 6 -> dossiers.
Every run gets its own project root, so repeated runs never collide.

Paper ids are the folder names. A name that is not a safe id (spaces, accents,
symbols) is converted to an ASCII slug; the mapping is printed and saved.
Code files are copied but never executed. Symbolic links are skipped.

Exit codes: 0 all dossiers generated, 1 some dossier failed, 2 invalid input or pipeline error.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import secrets
import shutil
import sys
import time
from typing import Any

from src.analysis_jobs import paper_slug, run_existing_pipeline
from src.document_inventory import DEFAULT_PAPERS_REL_DIR, DEFAULT_PROJECT_ROOT

RUNS_ROOT = DEFAULT_PROJECT_ROOT / "workspace" / "runs"
SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]*$")
IGNORED_NAMES = {".DS_Store", "Thumbs.db", "desktop.ini", "__pycache__", ".git", ".ipynb_checkpoints"}


class InputError(ValueError):
    """The input folder cannot be reviewed."""


def _visible(path: Path) -> bool:
    return path.name not in IGNORED_NAMES and not path.name.startswith(".") and not path.is_symlink()


def _has_pdf(folder: Path, recursive: bool) -> bool:
    pattern = "**/*" if recursive else "*"
    return any(p.is_file() and p.suffix.lower() == ".pdf" and not p.is_symlink() for p in folder.glob(pattern))


def discover_papers(folder: Path) -> tuple[list[Path], list[Path]]:
    """Returns (paper folders, collection-level files) for ``folder``."""
    folder = folder.resolve()
    if not folder.is_dir():
        raise InputError(f"Not a folder: {folder}")
    if _has_pdf(folder, recursive=False):
        return [folder], []  # a single paper folder
    subdirs = sorted(p for p in folder.iterdir() if p.is_dir() and _visible(p))
    files = sorted(p for p in folder.iterdir() if p.is_file() and _visible(p))
    if len(subdirs) == 1 and not _has_pdf(subdirs[0], recursive=False) and \
            any(p.is_dir() and _has_pdf(p, recursive=True) for p in subdirs[0].iterdir()):
        return discover_papers(subdirs[0])  # e.g. Data/ -> Data/AI_Robotix_Hackathon_Papers/
    papers = [d for d in subdirs if any(p.is_file() for p in d.rglob("*"))]
    if not papers:
        raise InputError(f"No paper found in {folder}: expected PDF files or paper sub-folders.")
    return papers, files


def assign_ids(papers: list[Path]) -> dict[Path, str]:
    """Folder name as paper id when it is a safe id, otherwise an ASCII slug (unique)."""
    out: dict[Path, str] = {}
    used: set[str] = set()
    for p in papers:
        base = p.name if SAFE_ID.match(p.name) else paper_slug(p.name)
        if not SAFE_ID.match(base):
            base = f"paper_{base}".strip("_")
        pid, n = base, 1
        while pid.lower() in used:
            n += 1
            pid = f"{base}_{n}"
        used.add(pid.lower())
        out[p] = pid
    return out


def _copy_tree(src: Path, dst: Path) -> int:
    count = 0
    dst.mkdir(parents=True, exist_ok=False)
    for item in sorted(src.iterdir()):
        if not _visible(item):
            continue
        if item.is_dir():
            count += _copy_tree(item, dst / item.name)
        elif item.is_file():
            shutil.copy2(item, dst / item.name)
            count += 1
    return count


def prepare_run(folder: Path, runs_root: Path) -> tuple[Path, dict[str, Any]]:
    papers, collection_files = discover_papers(folder)
    ids = assign_ids(papers)
    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{secrets.token_hex(3)}"
    run_root = (runs_root / run_id).resolve()
    papers_dir = run_root / DEFAULT_PAPERS_REL_DIR
    papers_dir.mkdir(parents=True)
    mapping = []
    for paper in papers:
        n = _copy_tree(paper, papers_dir / ids[paper])
        mapping.append({"source": str(paper), "paper_id": ids[paper], "files": n})
    for f in collection_files:  # e.g. sources.csv describing the datasets of the collection
        shutil.copy2(f, papers_dir / f.name)
    manifest = {"run_id": run_id, "input": str(folder.resolve()), "papers": mapping,
                "extractor": "heuristic_v1 (default)", "code_executed": False}
    (run_root / "run_input.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return run_root, manifest


def summarise(run_root: Path) -> list[dict[str, Any]]:
    from src.results_repository import ResultsRepository

    repo = ResultsRepository.load(project_root=run_root)
    rows = []
    for p in repo.list_papers():
        v = p["verification"]["by_verdict"]
        rows.append({"paper_id": p["paper_id"], "claims": p["counts"]["claims"],
                     "verified": v.get("Verified", 0), "contradicted": v.get("Contradicted", 0),
                     "cannot_be_assessed": v.get("Cannot be assessed", 0)})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m src.run_review",
        description="Review every paper in a folder and write one dossier per paper plus a collection summary.")
    parser.add_argument("folder", type=Path, help="Collection folder, single paper folder, or a folder containing one.")
    parser.add_argument("--output", type=Path, default=None,
                        help="Also copy the dossiers and collection summary to this new (or empty) folder.")
    parser.add_argument("--runs-root", type=Path, default=RUNS_ROOT,
                        help="Where isolated runs are created (default: workspace/runs).")
    args = parser.parse_args(argv)

    if args.output is not None and args.output.exists() and any(args.output.iterdir()):
        print(f"ERROR: --output {args.output} exists and is not empty; nothing was overwritten.", file=sys.stderr)
        return 2
    started = time.monotonic()
    try:
        run_root, manifest = prepare_run(args.folder, args.runs_root)
    except InputError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(f"DOMINGRIX AI run {manifest['run_id']}: {len(manifest['papers'])} paper(s) from {manifest['input']}")
    for m in manifest["papers"]:
        renamed = "" if Path(m["source"]).name == m["paper_id"] else f"  (from folder '{Path(m['source']).name}')"
        print(f"  - {m['paper_id']}: {m['files']} file(s){renamed}")
    print("Code files are copied but never executed.")

    try:
        result = run_existing_pipeline(run_root, lambda step: print(f"  [{time.monotonic() - started:6.1f}s] {step}",
                                                                    flush=True))
    except Exception as exc:  # noqa: BLE001 — reported with the run folder for inspection
        print(f"ERROR: the pipeline failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"Run folder kept for inspection: {run_root}", file=sys.stderr)
        return 2
    elapsed = time.monotonic() - started
    deliverables = Path(result["deliverables_dir"])
    failures = result.get("dossier_failures") or {}

    print(f"\nDone in {elapsed:.1f} s ({elapsed / max(len(manifest['papers']), 1):.1f} s per paper). "
          "Local processing only: no API calls, no API cost.")
    try:
        for r in summarise(run_root):
            print(f"  {r['paper_id']}: {r['claims']} claims · Verified {r['verified']} · "
                  f"Contradicted {r['contradicted']} · Cannot be assessed {r['cannot_be_assessed']}")
    except Exception as exc:  # noqa: BLE001
        print(f"  (summary unavailable: {type(exc).__name__}: {exc})")
    print(f"\nDossiers and collection summary: {deliverables}")
    if args.output is not None:
        shutil.copytree(deliverables, args.output, dirs_exist_ok=True)
        print(f"Copied to: {args.output.resolve()}")
    print(f"Open them in the web app: python -m src.app_server --project-root \"{run_root}\"")
    if failures:
        print("\nWARNING: some deliverables could not be generated:", file=sys.stderr)
        for key, msg in failures.items():
            print(f"  - {key}: {msg}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
