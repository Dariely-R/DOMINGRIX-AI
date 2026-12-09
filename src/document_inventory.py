"""Inventario automatizado de documentos, datos y suplementos por artículo.

Recorre las carpetas de artículos científicos en ``Data/AI_Robotix_Hackathon_Papers/``
en modo de solo lectura, clasifica los formatos y roles documentales, detecta
archivos vacíos o no reconocidos y genera ``outputs/document_inventory.json``.
"""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

SCHEMA_VERSION = "1.0.0"

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PAPERS_REL_DIR = Path("Data") / "AI_Robotix_Hackathon_Papers"
DEFAULT_OUTPUT_REL_PATH = Path("outputs") / "document_inventory.json"

EXTENSION_FORMAT_MAP: dict[str, str] = {
    ".pdf": "PDF",
    ".csv": "CSV",
    ".xlsx": "XLSX",
    ".xls": "XLS",
    ".rda": "RDA",
    ".rd": "RD",
    ".md": "MD",
}

SPECIAL_FILENAME_FORMATS: dict[str, str] = {
    "DESCRIPTION": "DESCRIPTION",
}

RECOGNIZED_FORMATS: list[str] = [
    "PDF",
    "CSV",
    "XLSX",
    "XLS",
    "RDA",
    "RD",
    "MD",
    "DESCRIPTION",
]

CORRECTION_KEYWORDS: tuple[str, ...] = (
    "correction",
    "erratum",
    "errata",
    "corrigendum",
    "retraction",
)

SUPPLEMENT_KEYWORDS: tuple[str, ...] = (
    "supplement",
    "supp",
    "appendix",
    "reporting_summary",
)

MAIN_DOCUMENT_STEMS: frozenset[str] = frozenset(
    {"paper", "article", "manuscript", "main"}
)

DATA_FORMATS: frozenset[str] = frozenset({"CSV", "XLSX", "XLS", "RDA"})
DOCUMENTATION_FORMATS: frozenset[str] = frozenset({"MD", "RD", "DESCRIPTION"})
NO_EXTENSION_LABEL = "(no_extension)"


def _safe_relative_posix(target: Path, base: Path) -> str:
    """Devuelve ``target`` relativo a ``base`` en formato POSIX sin fallar entre unidades."""
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        try:
            return Path(os.path.relpath(target, base)).as_posix()
        except (ValueError, OSError):
            return target.as_posix()


def detect_file_format(file_name: str) -> tuple[str, str, bool, bool]:
    """Detecta extensión normalizada y formato documental.

    Returns:
        Tupla ``(extension, file_format, is_recognized_format, has_unrecognized_extension)``.
    """
    raw_suffix = Path(file_name).suffix
    normalized_ext = raw_suffix.lower()

    if normalized_ext in EXTENSION_FORMAT_MAP:
        return normalized_ext, EXTENSION_FORMAT_MAP[normalized_ext], True, False

    if normalized_ext == "" and file_name in SPECIAL_FILENAME_FORMATS:
        return "", SPECIAL_FILENAME_FORMATS[file_name], True, False

    return normalized_ext, "OTHER", False, True


def classify_document_role(
    file_name: str,
    paper_relative_path: str,
    file_format: str,
    is_recognized_format: bool,
) -> tuple[str, bool]:
    """Clasifica el rol del archivo dentro del artículo y si es material suplementario.

    Roles posibles:
        - ``main_document``
        - ``correction``
        - ``supplement``
        - ``data``
        - ``documentation``
        - ``unknown``
    """
    rel_posix = paper_relative_path.replace("\\", "/")
    rel_lower = rel_posix.lower()
    parts = [part.lower() for part in Path(rel_posix).parts]
    parent_dirs = parts[:-1]
    stem_lower = Path(file_name).stem.lower()

    is_supplementary = (
        "supplements" in parent_dirs
        or any(keyword in rel_lower for keyword in SUPPLEMENT_KEYWORDS)
    )

    if not is_recognized_format:
        return "unknown", is_supplementary

    if any(keyword in stem_lower for keyword in CORRECTION_KEYWORDS):
        return "correction", is_supplementary

    if file_format == "PDF":
        if len(parts) == 1 and (
            stem_lower in MAIN_DOCUMENT_STEMS or not is_supplementary
        ):
            return "main_document", False
        if is_supplementary:
            return "supplement", True
        if any(
            token in rel_lower
            for token in ("doc", "documentation", "readme", "manual", "guide")
        ):
            return "documentation", is_supplementary
        return "unknown", is_supplementary

    if file_format in DOCUMENTATION_FORMATS:
        return "documentation", is_supplementary

    if file_format in DATA_FORMATS:
        return "data", is_supplementary

    return "unknown", is_supplementary


def inspect_single_file(
    file_path: Path,
    project_root: Path,
    paper_dir: Path | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspecciona un archivo en modo de solo lectura sin modificarlo."""
    file_name = file_path.name
    relative_path = _safe_relative_posix(file_path, project_root)
    paper_relative_path = (
        _safe_relative_posix(file_path, paper_dir)
        if paper_dir is not None
        else file_name
    )

    extension, file_format, is_recognized_format, has_unrecognized_extension = (
        detect_file_format(file_name)
    )
    document_role, is_supplementary = classify_document_role(
        file_name=file_name,
        paper_relative_path=paper_relative_path,
        file_format=file_format,
        is_recognized_format=is_recognized_format,
    )
    is_unknown = (not is_recognized_format) or (document_role == "unknown")

    size_bytes: int | None = None
    is_empty = False
    is_readable = False
    read_error: str | None = None

    try:
        stat_result = file_path.stat()
        size_bytes = int(stat_result.st_size)
        is_empty = size_bytes == 0

        with file_path.open("rb") as handle:
            handle.read(1)
        is_readable = True
    except OSError as exc:
        read_error = f"{type(exc).__name__}: {exc}"
        if errors is not None:
            errors.append(
                {
                    "path": relative_path,
                    "stage": "file_read",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            )

    return {
        "name": file_name,
        "relative_path": relative_path,
        "paper_relative_path": paper_relative_path,
        "extension": extension,
        "file_format": file_format,
        "document_role": document_role,
        "is_supplementary": is_supplementary,
        "is_recognized_format": is_recognized_format,
        "has_unrecognized_extension": has_unrecognized_extension,
        "is_unknown": is_unknown,
        "is_empty": is_empty,
        "is_readable": is_readable,
        "size_bytes": size_bytes,
        "read_error": read_error,
    }


def _extension_key(extension: str) -> str:
    """Normaliza la clave de extensión para resúmenes agregados."""
    return extension if extension else NO_EXTENSION_LABEL


def _summarize_file_records(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Construye contadores agregados para una lista de registros de archivos."""
    by_extension: Counter[str] = Counter()
    by_format: Counter[str] = Counter()
    by_role: Counter[str] = Counter()
    total_size_bytes = 0
    empty_count = 0
    unrecognized_ext_count = 0
    unknown_count = 0
    error_count = 0

    for record in files:
        by_extension[_extension_key(record["extension"])] += 1
        by_format[record["file_format"]] += 1
        by_role[record["document_role"]] += 1
        if isinstance(record["size_bytes"], int):
            total_size_bytes += record["size_bytes"]
        if record["is_empty"]:
            empty_count += 1
        if record["has_unrecognized_extension"]:
            unrecognized_ext_count += 1
        if record["is_unknown"]:
            unknown_count += 1
        if record["read_error"] is not None:
            error_count += 1

    return {
        "file_count": len(files),
        "total_size_bytes": total_size_bytes,
        "by_extension": dict(sorted(by_extension.items())),
        "by_format": dict(sorted(by_format.items())),
        "by_role": dict(sorted(by_role.items())),
        "empty_files_count": empty_count,
        "unrecognized_extension_count": unrecognized_ext_count,
        "unknown_files_count": unknown_count,
        "error_count": error_count,
    }


def _scan_paper_directory(
    paper_dir: Path,
    project_root: Path,
    errors: list[dict[str, Any]],
) -> dict[str, Any]:
    """Recorre recursivamente la carpeta de un artículo manejando errores de ruta."""
    paper_rel_path = _safe_relative_posix(paper_dir, project_root)
    files: list[dict[str, Any]] = []

    def _on_walk_error(exc: OSError) -> None:
        failed_target = getattr(exc, "filename", None)
        failed_path = (
            _safe_relative_posix(Path(failed_target), project_root)
            if failed_target
            else paper_rel_path
        )
        errors.append(
            {
                "path": failed_path,
                "stage": "directory_walk",
                "error_type": type(exc).__name__,
                "message": str(exc),
            }
        )

    for current_root, dirnames, filenames in os.walk(
        paper_dir,
        topdown=True,
        onerror=_on_walk_error,
        followlinks=False,
    ):
        dirnames.sort()
        filenames.sort()
        root_path = Path(current_root)
        for filename in filenames:
            file_path = root_path / filename
            record = inspect_single_file(
                file_path=file_path,
                project_root=project_root,
                paper_dir=paper_dir,
                errors=errors,
            )
            files.append(record)

    files.sort(key=lambda item: item["paper_relative_path"])
    paper_summary = _summarize_file_records(files)

    return {
        "paper_id": paper_dir.name,
        "folder_name": paper_dir.name,
        "relative_path": paper_rel_path,
        "file_count": paper_summary["file_count"],
        "total_size_bytes": paper_summary["total_size_bytes"],
        "summary": paper_summary,
        "files": files,
    }


def build_document_inventory(
    papers_dir: Path | str | None = None,
    project_root: Path | str | None = None,
) -> dict[str, Any]:
    """Construye el inventario completo de documentos sin modificar archivos fuente.

    Args:
        papers_dir: Carpeta raíz que contiene las subcarpetas de los artículos.
            Si no se indica, usa ``<project_root>/Data/AI_Robotix_Hackathon_Papers``.
        project_root: Raíz del proyecto usada para calcular rutas relativas.
            Si no se indica, se resuelve automáticamente desde la ubicación de ``src/``.

    Returns:
        Diccionario serializable a JSON con el inventario completo y resúmenes.
    """
    resolved_root = (
        Path(project_root).resolve()
        if project_root is not None
        else DEFAULT_PROJECT_ROOT
    )
    if papers_dir is None:
        resolved_papers_dir = resolved_root / DEFAULT_PAPERS_REL_DIR
    else:
        candidate = Path(papers_dir)
        resolved_papers_dir = (
            candidate if candidate.is_absolute() else (resolved_root / candidate)
        )

    errors: list[dict[str, Any]] = []
    papers: list[dict[str, Any]] = []
    collection_root_files: list[dict[str, Any]] = []
    papers_root_rel = _safe_relative_posix(resolved_papers_dir, resolved_root)

    if not resolved_papers_dir.exists():
        errors.append(
            {
                "path": papers_root_rel,
                "stage": "papers_root",
                "error_type": "FileNotFoundError",
                "message": f"La ruta de artículos no existe: {resolved_papers_dir}",
            }
        )
    elif not resolved_papers_dir.is_dir():
        errors.append(
            {
                "path": papers_root_rel,
                "stage": "papers_root",
                "error_type": "NotADirectoryError",
                "message": f"La ruta de artículos no es un directorio: {resolved_papers_dir}",
            }
        )
    else:
        try:
            entries = sorted(resolved_papers_dir.iterdir(), key=lambda p: p.name)
        except OSError as exc:
            entries = []
            errors.append(
                {
                    "path": papers_root_rel,
                    "stage": "papers_root_iterdir",
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                }
            )

        for entry in entries:
            try:
                is_dir = entry.is_dir()
                is_file = entry.is_file()
            except OSError as exc:
                errors.append(
                    {
                        "path": _safe_relative_posix(entry, resolved_root),
                        "stage": "entry_stat",
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )
                continue

            if is_dir:
                if entry.name.startswith("."):
                    continue
                papers.append(
                    _scan_paper_directory(
                        paper_dir=entry,
                        project_root=resolved_root,
                        errors=errors,
                    )
                )
            elif is_file:
                collection_root_files.append(
                    inspect_single_file(
                        file_path=entry,
                        project_root=resolved_root,
                        paper_dir=resolved_papers_dir,
                        errors=errors,
                    )
                )

    all_paper_files = [
        file_record for paper in papers for file_record in paper["files"]
    ]
    global_counts = _summarize_file_records(all_paper_files)

    by_paper_summary = {
        paper["paper_id"]: paper["summary"] for paper in papers
    }
    empty_files = [
        record["relative_path"] for record in all_paper_files if record["is_empty"]
    ]
    unrecognized_extension_files = [
        record["relative_path"]
        for record in all_paper_files
        if record["has_unrecognized_extension"]
    ]
    unknown_files = [
        record["relative_path"] for record in all_paper_files if record["is_unknown"]
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "papers_root": papers_root_rel,
        "recognized_formats": list(RECOGNIZED_FORMATS),
        "collection_root_files": collection_root_files,
        "papers": papers,
        "summary": {
            "total_papers": len(papers),
            "total_files": global_counts["file_count"],
            "total_size_bytes": global_counts["total_size_bytes"],
            "collection_root_files_count": len(collection_root_files),
            "by_paper": by_paper_summary,
            "by_extension": global_counts["by_extension"],
            "by_format": global_counts["by_format"],
            "by_role": global_counts["by_role"],
            "empty_files": empty_files,
            "unrecognized_extension_files": unrecognized_extension_files,
            "unknown_files": unknown_files,
            "error_count": len(errors),
            "errors": errors,
        },
    }


def save_document_inventory(
    inventory: dict[str, Any],
    output_path: Path | str | None = None,
    project_root: Path | str | None = None,
) -> Path:
    """Guarda el inventario en disco como JSON UTF-8 formateado."""
    resolved_root = (
        Path(project_root).resolve()
        if project_root is not None
        else DEFAULT_PROJECT_ROOT
    )
    if output_path is None:
        resolved_output = resolved_root / DEFAULT_OUTPUT_REL_PATH
    else:
        candidate = Path(output_path)
        resolved_output = (
            candidate if candidate.is_absolute() else (resolved_root / candidate)
        )

    resolved_output.parent.mkdir(parents=True, exist_ok=True)
    with resolved_output.open("w", encoding="utf-8") as handle:
        json.dump(inventory, handle, indent=2, ensure_ascii=False)
        handle.write("\n")

    return resolved_output


def run_inventory(
    papers_dir: Path | str | None = None,
    output_path: Path | str | None = None,
    project_root: Path | str | None = None,
) -> tuple[dict[str, Any], Path]:
    """Ejecuta el inventario completo y escribe ``outputs/document_inventory.json``."""
    inventory = build_document_inventory(
        papers_dir=papers_dir,
        project_root=project_root,
    )
    saved_path = save_document_inventory(
        inventory=inventory,
        output_path=output_path,
        project_root=project_root,
    )
    return inventory, saved_path


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Genera el inventario estructurado de artículos científicos, "
            "datos, suplementos y documentación."
        )
    )
    parser.add_argument(
        "--papers-dir",
        type=Path,
        default=None,
        help="Ruta a la carpeta de artículos (por defecto: Data/AI_Robotix_Hackathon_Papers).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Ruta del JSON de salida (por defecto: outputs/document_inventory.json).",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suprime el resumen impreso en consola.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Punto de entrada CLI."""
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    inventory, saved_path = run_inventory(
        papers_dir=args.papers_dir,
        output_path=args.output,
    )

    if not args.quiet:
        summary = inventory["summary"]
        print(f"Inventario generado en: {saved_path}")
        print(f"Artículos detectados: {summary['total_papers']}")
        print(f"Archivos en artículos: {summary['total_files']}")
        print(f"Resumen por extensión: {summary['by_extension']}")
        print(f"Archivos vacíos: {len(summary['empty_files'])}")
        print(
            "Archivos con extensión no reconocida: "
            f"{len(summary['unrecognized_extension_files'])}"
        )
        print(f"Errores registrados: {summary['error_count']}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
