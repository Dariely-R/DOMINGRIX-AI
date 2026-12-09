"""Protected, no-clobber writing of deliverables (DOSSIER_SPEC §12).

- Output goes to ``<output_root>/<run_index_hash[:16]>/<language>/``.
- Destinations inside protected project folders (``Data/``, ``outputs/``, ``config/``,
  ``src/``, ``tests/``, ``frontend/``, ``eval/``, ``docs/``, ``.git/``, ``.venv/``) or equal to the
  project root are refused, as are paths containing ``..`` or symbolic links/junctions.
- Files are published with an exclusive hard link (``os.link`` fails if the target exists).
  An existing identical file is reported as ``already_present``; an existing different file
  makes the whole bundle fail before anything is written.
- A bundle (one paper's JSON + Markdown) is all-or-nothing: on any failure the files created
  by that bundle are removed, so no partial deliverable remains.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Mapping

PROTECTED_TOP_LEVEL = ("Data", "outputs", "config", "src", "tests", "frontend", "eval", "docs", ".git", ".venv")


class DeliverablePathError(Exception):
    """The requested destination is not allowed."""


class DeliverableConflictError(Exception):
    """A destination already exists with different content; nothing was overwritten."""


def _has_link_component(path: Path) -> bool:
    for p in (path, *path.parents):
        try:
            if p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction()):
                return True
        except OSError:
            return True
    return False


def resolve_output_dir(output_root: Path | str, *, run_index_hash: str, language: str,
                       project_root: Path) -> Path:
    """Validates ``output_root`` and returns the run/language folder (not created here)."""
    raw = Path(output_root)
    if ".." in raw.parts:
        raise DeliverablePathError(f"Output path must not contain '..': {output_root}")
    absolute = Path(os.path.abspath(raw))
    if _has_link_component(absolute):
        raise DeliverablePathError(f"Output path must not traverse symbolic links or junctions: {output_root}")
    resolved = absolute.resolve()
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise DeliverablePathError(f"Output path does not resolve to itself (link or alias): {output_root}")
    root = Path(project_root).resolve()
    if resolved == root:
        raise DeliverablePathError("Refusing to write deliverables into the project root itself.")
    for name in PROTECTED_TOP_LEVEL:
        if resolved.is_relative_to(root / name):
            raise DeliverablePathError(f"Refusing to write inside protected folder '{name}/': {resolved}")
    if not (len(run_index_hash) >= 16 and all(c in "0123456789abcdef" for c in run_index_hash)):
        raise DeliverablePathError("run_index hash must be lowercase hex.")
    if language not in ("en", "es"):
        raise DeliverablePathError(f"Unsupported language folder {language!r}")
    return resolved / run_index_hash[:16] / language


def _check_target(target: Path, base: Path) -> Path:
    t = Path(os.path.abspath(target))
    if ".." in Path(target).parts or not t.is_relative_to(base):
        raise DeliverablePathError(f"Target escapes the output folder: {target}")
    return t


def write_bundle(files: Mapping[Path, bytes], *, base_dir: Path) -> dict[str, str]:
    """Publishes all files or none. Returns {path: 'written' | 'already_present'}."""
    base = Path(os.path.abspath(base_dir))
    if _has_link_component(base):
        raise DeliverablePathError(f"Output folder traverses a link: {base}")
    plan: list[tuple[Path, bytes]] = []
    status: dict[str, str] = {}
    for target, data in files.items():
        t = _check_target(target, base)
        if t.exists() or t.is_symlink():
            if t.is_symlink() or not t.is_file():
                raise DeliverableConflictError(f"Destination exists and is not a regular file: {t}")
            if t.read_bytes() == data:
                status[str(t)] = "already_present"
                continue
            raise DeliverableConflictError(f"Destination exists with different content; not overwritten: {t}")
        plan.append((t, data))

    created: list[Path] = []
    try:
        for t, data in plan:
            t.parent.mkdir(parents=True, exist_ok=True)
            if _has_link_component(t.parent):
                raise DeliverablePathError(f"Output folder traverses a link: {t.parent}")
            _publish_exclusive(t, data)
            created.append(t)
            status[str(t)] = "written"
    except BaseException:
        for t in created:
            try:
                t.unlink()
            except OSError:
                pass
        raise
    return status


def _publish_exclusive(target: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, target)
        except FileExistsError as exc:
            raise DeliverableConflictError(f"Destination appeared concurrently; not overwritten: {target}") from exc
        except OSError:
            # Filesystems without hard links: exclusive create (fails if the target exists).
            with open(target, "xb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
