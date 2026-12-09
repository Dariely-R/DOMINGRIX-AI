"""Universal, read-only document reader for scientific papers, tables, and docs.

Supports streaming and bounded-memory extraction across:
- PDF files (preserving 1-based page numbers and metadata)
- CSV and TSV files (preserving row numbers, column headers, and preambles)
- Excel workbooks (.xlsx / .xlsm via openpyxl streaming; .xls when xlrd is available)
- Markdown, README, DESCRIPTION, Rd (.Rd), LICENSE, plain-text, and DOCX documentation

Never modifies source files and never calls external AI APIs.
"""

from __future__ import annotations

from collections.abc import Iterator
import csv
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
import gzip
import hashlib
import importlib
import logging
import math
import os
from pathlib import Path
import re
from typing import Any
import warnings
import xml.etree.ElementTree as ET
import zipfile

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException
import pypdf
from pypdf.errors import LimitReachedError, PdfReadError, PdfStreamError, PyPdfError
from pypdf.generic import DecodedStreamObject, NameObject

from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
    classify_document_role,
    detect_file_format as detect_inventory_format,
)

# Read status constants
STATUS_OK = "ok"
STATUS_EMPTY = "empty_file"
STATUS_MISSING = "missing_file"
STATUS_UNREADABLE = "unreadable_file"
STATUS_CORRUPTED = "corrupted_file"
STATUS_UNSUPPORTED = "unsupported_format"
STATUS_MISSING_DEPENDENCY = "missing_dependency"

# Content kind constants
CONTENT_PDF = "pdf"
CONTENT_TABULAR = "tabular"
CONTENT_TEXT = "text"

# Streaming chunk size (64 KiB)
STREAM_CHUNK_BYTES = 65_536
TEXT_SAMPLE_BYTES = 8_192
HEADER_LOOKAHEAD_ROWS = 10
LARGE_PDF_STREAM_BYTES = 1_000_000
_BT_ET_PATTERN = re.compile(rb"BT\b.*?\bET", flags=re.DOTALL)

OLE2_SIGNATURE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
GZIP_SIGNATURE = b"\x1f\x8b"
RAW_RDATA_SIGNATURES = (b"RDX2", b"RDX3", b"RDA2", b"RDA3", b"RDB2", b"RDB3")

READER_EXTENSION_MAP: dict[str, str] = {
    ".pdf": "PDF",
    ".csv": "CSV",
    ".tsv": "TSV",
    ".xlsx": "XLSX",
    ".xlsm": "XLSX",
    ".xls": "XLS",
    ".md": "MD",
    ".markdown": "MD",
    ".rd": "RD",
    ".txt": "TEXT_DOC",
    ".text": "TEXT_DOC",
    ".rst": "TEXT_DOC",
    ".docx": "DOCX",
    ".rda": "RDA",
    ".rdata": "RDA",
}

SPECIAL_DOC_FILENAMES: dict[str, str] = {
    "DESCRIPTION": "DESCRIPTION",
    "README": "TEXT_DOC",
    "LICENSE": "TEXT_DOC",
    "LICENCE": "TEXT_DOC",
    "COPYING": "TEXT_DOC",
    "NOTICE": "TEXT_DOC",
    "AUTHORS": "TEXT_DOC",
    "NEWS": "TEXT_DOC",
    "CHANGELOG": "TEXT_DOC",
}

SUPPORTED_READER_FORMATS: tuple[str, ...] = (
    "PDF",
    "CSV",
    "TSV",
    "XLSX",
    "XLS",
    "RDA",
    "MD",
    "RD",
    "DESCRIPTION",
    "TEXT_DOC",
    "DOCX",
)

OPTIONAL_DEPENDENCY_FORMATS: dict[str, str] = {
    "XLS": "xlrd (or python-calamine)",
    "RDA": "rdata (or pyreadr)",
}


class DocumentReaderError(Exception):
    """Base exception for universal document reader errors."""

    status: str = "error"


class MissingDocumentError(DocumentReaderError):
    """Raised when a target document does not exist or is a directory."""

    status = STATUS_MISSING


class EmptyDocumentError(DocumentReaderError):
    """Raised when a target document is empty (0 bytes or no content)."""

    status = STATUS_EMPTY


class UnreadableDocumentError(DocumentReaderError):
    """Raised when OS permissions or I/O errors prevent reading a document."""

    status = STATUS_UNREADABLE


class CorruptedDocumentError(DocumentReaderError):
    """Raised when a document's binary or text structure is malformed."""

    status = STATUS_CORRUPTED


class UnsupportedFormatError(DocumentReaderError):
    """Raised when a document's format is not supported by the reader."""

    status = STATUS_UNSUPPORTED


class MissingDependencyError(DocumentReaderError):
    """Raised when reading a known format requires an uninstalled package."""

    status = STATUS_MISSING_DEPENDENCY


@dataclass(frozen=True)
class ReaderConfig:
    """Configuration controlling memory limits and provenance options."""

    max_rows_per_table: int | None = 1_000
    count_total_rows: bool = False
    max_text_chars: int | None = 500_000
    max_pdf_pages: int | None = None
    compute_sha256: bool = True
    max_sha256_bytes: int | None = 100 * 1024 * 1024
    project_root: Path | None = None


@dataclass
class SourceMetadata:
    """Provenance metadata linking extracted data back to its source file."""

    file_name: str
    source_path: str
    resolved_path: str
    relative_path: str
    paper_id: str | None
    extension: str
    detected_format: str
    document_role: str
    size_bytes: int | None = None
    sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_name": self.file_name,
            "source_path": self.source_path,
            "resolved_path": self.resolved_path,
            "relative_path": self.relative_path,
            "paper_id": self.paper_id,
            "extension": self.extension,
            "detected_format": self.detected_format,
            "document_role": self.document_role,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
        }


@dataclass
class PDFPageContent:
    """Extracted text from a single 1-based PDF page."""

    page_number: int
    text: str
    char_count: int
    source_relative_path: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "text": self.text,
            "char_count": self.char_count,
            "source_relative_path": self.source_relative_path,
        }


@dataclass
class TableRowRecord:
    """Single row from a CSV/Excel table with its 1-based source row number."""

    row_number: int
    values: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_number": self.row_number,
            "values": dict(self.values),
        }


@dataclass
class TableSheetContent:
    """Structured content of a CSV table or a single Excel worksheet."""

    sheet_name: str | None
    source_relative_path: str
    header_row_number: int | None
    columns: list[str]
    rows: list[TableRowRecord]
    preamble: list[dict[str, Any]] = field(default_factory=list)
    extracted_row_count: int = 0
    total_row_count: int | None = 0
    truncated: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "sheet_name": self.sheet_name,
            "source_relative_path": self.source_relative_path,
            "header_row_number": self.header_row_number,
            "columns": list(self.columns),
            "rows": [row.to_dict() for row in self.rows],
            "preamble": list(self.preamble),
            "extracted_row_count": self.extracted_row_count,
            "total_row_count": self.total_row_count,
            "truncated": self.truncated,
        }


@dataclass
class TextDocumentContent:
    """Extracted text and lightweight structural metadata for text documents."""

    text: str
    encoding: str
    char_count: int
    line_count: int
    truncated: bool
    source_relative_path: str
    structured_metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "encoding": self.encoding,
            "char_count": self.char_count,
            "line_count": self.line_count,
            "truncated": self.truncated,
            "source_relative_path": self.source_relative_path,
            "structured_metadata": dict(self.structured_metadata),
        }


@dataclass
class DocumentReadResult:
    """Unified output returned by ``read_document``."""

    success: bool
    status: str
    source: SourceMetadata
    content_kind: str | None = None
    pages: list[PDFPageContent] = field(default_factory=list)
    tables: list[TableSheetContent] = field(default_factory=list)
    text_content: TextDocumentContent | None = None
    format_metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error_type: str | None = None
    error_message: str | None = None

    @property
    def full_text(self) -> str:
        """Convenience accessor returning combined text for PDF or text docs."""
        if self.content_kind == CONTENT_PDF:
            return "\n\n".join(page.text for page in self.pages if page.text)
        if self.text_content is not None:
            return self.text_content.text
        return ""

    @property
    def sheet_names(self) -> list[str]:
        """List of worksheet names for workbook files."""
        return [
            table.sheet_name
            for table in self.tables
            if table.sheet_name is not None
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "status": self.status,
            "content_kind": self.content_kind,
            "source": self.source.to_dict(),
            "pages": [page.to_dict() for page in self.pages],
            "tables": [table.to_dict() for table in self.tables],
            "text_content": (
                self.text_content.to_dict()
                if self.text_content is not None
                else None
            ),
            "format_metadata": dict(self.format_metadata),
            "warnings": list(self.warnings),
            "error_type": self.error_type,
            "error_message": self.error_message,
        }


class _ListLogHandler(logging.Handler):
    """Captures third-party library warnings (such as pypdf font notices)."""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        if msg not in self.messages:
            self.messages.append(msg)


def _safe_relative_posix(target: Path, base: Path) -> str:
    try:
        return target.resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        try:
            return Path(os.path.relpath(target, base)).as_posix()
        except (ValueError, OSError):
            return target.as_posix()


def detect_reader_format(file_path: Path | str) -> tuple[str, str]:
    """Detects normalized extension and reader format code for ``file_path``."""
    path_obj = Path(file_path)
    ext = path_obj.suffix.lower()
    if ext in READER_EXTENSION_MAP:
        return ext, READER_EXTENSION_MAP[ext]

    upper_name = path_obj.name.upper()
    if ext == "" and upper_name in SPECIAL_DOC_FILENAMES:
        return "", SPECIAL_DOC_FILENAMES[upper_name]

    return ext, "UNSUPPORTED"


def _infer_paper_id_and_rel_path(
    resolved_path: Path,
    project_root: Path,
) -> tuple[str | None, str]:
    """Infers ``(paper_id, paper_relative_path)`` if under ``AI_Robotix_Hackathon_Papers``."""
    papers_root = (project_root / DEFAULT_PAPERS_REL_DIR).resolve()
    try:
        rel_to_papers = resolved_path.relative_to(papers_root)
        parts = rel_to_papers.parts
        if len(parts) >= 2:
            paper_id = parts[0]
            paper_rel = Path(*parts[1:]).as_posix()
            return paper_id, paper_rel
    except (ValueError, OSError):
        pass
    return None, resolved_path.name


def _compute_streaming_sha256(file_path: Path) -> str:
    """Computes SHA-256 in fixed 64 KiB chunks without loading file into RAM."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as handle:
        while True:
            chunk = handle.read(STREAM_CHUNK_BYTES)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _build_source_metadata(
    target_path: Path,
    raw_path: Path | str,
    project_root: Path,
    paper_id_override: str | None = None,
) -> SourceMetadata:
    try:
        resolved = target_path.resolve()
    except OSError:
        resolved = target_path

    ext, reader_fmt = detect_reader_format(target_path)
    relative_path = _safe_relative_posix(resolved, project_root)
    inferred_paper_id, paper_rel_path = _infer_paper_id_and_rel_path(
        resolved, project_root
    )
    paper_id = paper_id_override if paper_id_override is not None else inferred_paper_id

    _, inv_format, inv_recognized, _ = detect_inventory_format(target_path.name)
    if reader_fmt in ("MD", "RD", "DESCRIPTION", "TEXT_DOC", "DOCX") and not inv_recognized:
        role = "documentation"
    else:
        role, _ = classify_document_role(
            file_name=target_path.name,
            paper_relative_path=paper_rel_path,
            file_format=inv_format,
            is_recognized_format=inv_recognized,
        )

    return SourceMetadata(
        file_name=target_path.name,
        source_path=str(raw_path),
        resolved_path=str(resolved),
        relative_path=relative_path,
        paper_id=paper_id,
        extension=ext,
        detected_format=reader_fmt,
        document_role=role,
    )


def _normalize_cell_value(value: Any) -> Any:
    """Converts Python, NumPy, Pandas, and openpyxl scalar values into JSON-safe primitives."""
    if value is None:
        return None
    if hasattr(value, "item") and callable(value.item):
        try:
            value = value.item()
        except (ValueError, TypeError):
            pass
    if type(value).__name__ in ("NAType", "NaTType"):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, Decimal):
        float_val = float(value)
        return None if (math.isnan(float_val) or math.isinf(float_val)) else float_val
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _trim_trailing_empty(cells: list[Any]) -> list[Any]:
    """Removes trailing empty/None cells from a row."""
    end = len(cells)
    while end > 0 and (
        cells[end - 1] is None or str(cells[end - 1]).strip() == ""
    ):
        end -= 1
    return cells[:end]


def _count_populated_cells(cells: list[Any]) -> int:
    return sum(
        1 for cell in cells if cell is not None and str(cell).strip() != ""
    )


def _deduplicate_column_names(raw_headers: list[Any]) -> list[str]:
    """Produces clean, non-empty, unique column names from a header row."""
    columns: list[str] = []
    seen: dict[str, int] = {}
    for idx, cell in enumerate(raw_headers, start=1):
        base = "" if cell is None else str(cell).strip()
        if not base:
            base = f"unnamed_col_{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        col_name = base if count == 1 else f"{base}_{count}"
        columns.append(col_name)
    return columns


def _parse_tabular_row_stream(
    numbered_rows: Iterator[tuple[int, list[Any]]],
    source_relative_path: str,
    sheet_name: str | None,
    max_rows: int | None,
    count_total_rows: bool,
) -> TableSheetContent:
    """Parses a stream of ``(1-based row_number, cells)`` with preamble detection."""
    lookahead: list[tuple[int, list[Any]]] = []
    for row_num, raw_cells in numbered_rows:
        normalized = [_normalize_cell_value(c) for c in raw_cells]
        trimmed = _trim_trailing_empty(normalized)
        if not trimmed or _count_populated_cells(trimmed) == 0:
            continue
        lookahead.append((row_num, trimmed))
        if len(lookahead) >= HEADER_LOOKAHEAD_ROWS:
            break

    if not lookahead:
        return TableSheetContent(
            sheet_name=sheet_name,
            source_relative_path=source_relative_path,
            header_row_number=None,
            columns=[],
            rows=[],
            preamble=[],
            extracted_row_count=0,
            total_row_count=0,
            truncated=False,
        )

    # Detect single-cell title/banner rows preceding a multi-column header row
    header_idx = 0
    for idx, (_, candidate_cells) in enumerate(lookahead):
        if _count_populated_cells(candidate_cells) >= 2:
            header_idx = idx
            break
        if _count_populated_cells(candidate_cells) == 1:
            continue

    # Only treat leading rows as preamble if every skipped row was single-cell
    if header_idx > 0 and all(
        _count_populated_cells(lookahead[i][1]) == 1 for i in range(header_idx)
    ):
        preamble = [
            {
                "row_number": lookahead[i][0],
                "text": next(
                    str(c).strip()
                    for c in lookahead[i][1]
                    if c is not None and str(c).strip() != ""
                ),
            }
            for i in range(header_idx)
        ]
    else:
        header_idx = 0
        preamble = []

    header_row_number, header_cells = lookahead[header_idx]
    columns = _deduplicate_column_names(header_cells)
    remaining_buffered = lookahead[header_idx + 1 :]

    def _chained_data_rows() -> Iterator[tuple[int, list[Any]]]:
        yield from remaining_buffered
        for r_num, r_cells in numbered_rows:
            norm = [_normalize_cell_value(c) for c in r_cells]
            trim = _trim_trailing_empty(norm)
            if not trim or _count_populated_cells(trim) == 0:
                continue
            yield r_num, trim

    rows: list[TableRowRecord] = []
    total_seen = 0
    truncated = False

    for data_row_num, data_cells in _chained_data_rows():
        if max_rows is not None and len(rows) >= max_rows:
            truncated = True
            total_seen += 1
            if not count_total_rows:
                break
            continue

        # Expand columns dynamically if a data row is wider than the header row
        if len(data_cells) > len(columns):
            existing_set = set(columns)
            for extra_idx in range(len(columns) + 1, len(data_cells) + 1):
                candidate_name = f"unnamed_col_{extra_idx}"
                suffix = 2
                while candidate_name in existing_set:
                    candidate_name = f"unnamed_col_{extra_idx}_{suffix}"
                    suffix += 1
                columns.append(candidate_name)
                existing_set.add(candidate_name)

        row_dict = {
            col_name: (data_cells[i] if i < len(data_cells) else None)
            for i, col_name in enumerate(columns)
        }
        rows.append(TableRowRecord(row_number=data_row_num, values=row_dict))
        total_seen += 1

    total_row_count: int | None
    if not truncated or count_total_rows:
        total_row_count = total_seen
    else:
        total_row_count = None

    return TableSheetContent(
        sheet_name=sheet_name,
        source_relative_path=source_relative_path,
        header_row_number=header_row_number,
        columns=columns,
        rows=rows,
        preamble=preamble,
        extracted_row_count=len(rows),
        total_row_count=total_row_count,
        truncated=truncated,
    )


def _detect_text_encoding(file_path: Path) -> str:
    """Detects UTF-8, UTF-16 BOM, or Latin-1 fallback while rejecting binary blobs."""
    with file_path.open("rb") as handle:
        sample = handle.read(TEXT_SAMPLE_BYTES)

    if sample.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    if sample.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if b"\x00" in sample:
        raise CorruptedDocumentError(
            f"Binary null bytes detected in text/CSV file: {file_path}"
        )

    try:
        sample.decode("utf-8")
        return "utf-8-sig"
    except UnicodeDecodeError as exc:
        # If the failure is merely a multi-byte UTF-8 sequence split right at the end
        # of the sample buffer, keep UTF-8; otherwise fall back to cp1252/latin-1.
        if exc.end >= len(sample) - 3:
            try:
                sample[: exc.start].decode("utf-8")
                return "utf-8-sig"
            except UnicodeDecodeError:
                pass
        return "latin-1"


def _extract_markdown_headings(text: str) -> list[dict[str, Any]]:
    headings: list[dict[str, Any]] = []
    for line_idx, line in enumerate(text.splitlines(), start=1):
        match = re.match(r"^(#{1,6})\s+(.+?)\s*$", line)
        if match:
            headings.append(
                {
                    "level": len(match.group(1)),
                    "title": match.group(2),
                    "line_number": line_idx,
                }
            )
    return headings


def _parse_dcf_fields(text: str) -> dict[str, str]:
    """Parses Debian Control Format fields used by R package DESCRIPTION files."""
    fields: dict[str, str] = {}
    current_key: str | None = None
    for line in text.splitlines():
        if not line.strip():
            current_key = None
            continue
        if line[0].isspace() and current_key is not None:
            fields[current_key] = f"{fields[current_key]} {line.strip()}".strip()
        elif ":" in line:
            key, value = line.split(":", 1)
            key_clean = key.strip()
            if key_clean:
                current_key = key_clean
                fields[current_key] = value.strip()
    return fields


def _extract_rd_metadata(text: str) -> dict[str, Any]:
    """Extracts top-level ``\\name``, ``\\title``, and ``\\docType`` from R ``.Rd`` docs."""
    meta: dict[str, Any] = {}
    for tag in ("name", "docType", "title"):
        match = re.search(rf"\\{tag}\{{([^{{}}]*)\}}", text, flags=re.DOTALL)
        if match:
            cleaned = " ".join(match.group(1).split())
            meta[tag] = cleaned
    aliases = re.findall(r"\\alias\{([^{}]*)\}", text)
    if aliases:
        meta["aliases"] = [a.strip() for a in aliases]
    return meta


def _extract_text_via_bt_et(page: Any, raw_stream: bytes) -> str:
    """Extracts text from vector-heavy PDF streams by isolating ``BT..ET`` text blocks.

    Scientific papers (e.g., single-cell t-SNE/UMAP scatter plots) can embed
    10+ MB of vector drawing operators in a single page stream, exceeding
    ``pypdf``'s token budget while wasting memory on millions of path floats.
    Filtering to PDF ``BT ... ET`` text objects preserves text operators and
    font mappings in an in-memory transient page copy without modifying files.
    """
    bt_blocks = _BT_ET_PATTERN.findall(raw_stream)
    if not bt_blocks:
        return ""

    filtered_stream = b"\n".join(bt_blocks)
    temp_writer = pypdf.PdfWriter()
    page_copy = temp_writer.add_page(page)
    stream_obj = DecodedStreamObject()
    stream_obj.set_data(filtered_stream)
    page_copy[NameObject("/Contents")] = temp_writer._add_object(stream_obj)
    return page_copy.extract_text() or ""


def _extract_single_pdf_page_text(
    page: Any,
    page_number: int,
    warnings_out: list[str] | None = None,
) -> str:
    """Extracts text from one PDF page with bounded memory on vector-heavy figures."""
    contents = page.get_contents()
    raw_bytes: bytes | None = None
    if contents is not None and hasattr(contents, "get_data"):
        raw_bytes = contents.get_data()

    if raw_bytes is not None and len(raw_bytes) > LARGE_PDF_STREAM_BYTES:
        if warnings_out is not None:
            warnings_out.append(
                f"Page {page_number} has a {len(raw_bytes) / (1024 * 1024):.1f} MB "
                "content stream; used BT/ET text-block filtering to avoid vector memory spike."
            )
        return _extract_text_via_bt_et(page, raw_bytes)

    try:
        return page.extract_text() or ""
    except LimitReachedError:
        if raw_bytes is None and contents is not None and hasattr(contents, "get_data"):
            raw_bytes = contents.get_data()
        if raw_bytes is not None:
            if warnings_out is not None:
                warnings_out.append(
                    f"Page {page_number} hit pypdf stream token limit; "
                    "recovered text via BT/ET text-block filtering."
                )
            return _extract_text_via_bt_et(page, raw_bytes)
        return ""


def iter_pdf_pages(
    file_path: Path | str,
    max_pages: int | None = None,
    project_root: Path | None = None,
) -> Iterator[PDFPageContent]:
    """Streams extracted text page-by-page (1-based) from a PDF file."""
    resolved_root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    path_obj = Path(file_path)
    rel_path = _safe_relative_posix(path_obj, resolved_root)

    with path_obj.open("rb") as handle:
        reader = pypdf.PdfReader(handle)
        if reader.is_encrypted:
            decrypt_result = reader.decrypt("")
            if not decrypt_result:
                raise UnreadableDocumentError(
                    f"PDF is password-protected and cannot be decrypted: {path_obj}"
                )

        for idx, page in enumerate(reader.pages, start=1):
            if max_pages is not None and idx > max_pages:
                break
            page_text = _extract_single_pdf_page_text(page, idx)
            yield PDFPageContent(
                page_number=idx,
                text=page_text,
                char_count=len(page_text),
                source_relative_path=rel_path,
            )


def _read_pdf_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    warnings_handler = _ListLogHandler()
    pypdf_logger = logging.getLogger("pypdf")
    previous_propagate = pypdf_logger.propagate
    pypdf_logger.addHandler(warnings_handler)
    pypdf_logger.propagate = False

    try:
        with file_path.open("rb") as handle:
            header = handle.read(1024)
            if b"%PDF-" not in header:
                raise CorruptedDocumentError(
                    f"Invalid or missing '%PDF-' header in file: {file_path}"
                )
            handle.seek(0)

            reader = pypdf.PdfReader(handle)
            if reader.is_encrypted:
                decrypt_status = reader.decrypt("")
                if not decrypt_status:
                    raise UnreadableDocumentError(
                        f"PDF is encrypted with a non-empty password: {file_path}"
                    )

            total_pages = len(reader.pages)
            raw_meta = reader.metadata or {}
            pdf_meta: dict[str, str] = {}
            for key in ("/Title", "/Author", "/Subject", "/Creator", "/Producer"):
                val = raw_meta.get(key)
                if val is not None and str(val).strip():
                    pdf_meta[key.lstrip("/").lower()] = str(val).strip()

            pages: list[PDFPageContent] = []
            stream_notes: list[str] = []
            for idx, page in enumerate(reader.pages, start=1):
                if config.max_pdf_pages is not None and idx > config.max_pdf_pages:
                    break
                extracted = _extract_single_pdf_page_text(
                    page, idx, warnings_out=stream_notes
                )
                pages.append(
                    PDFPageContent(
                        page_number=idx,
                        text=extracted,
                        char_count=len(extracted),
                        source_relative_path=source.relative_path,
                    )
                )

        truncated = (
            config.max_pdf_pages is not None and total_pages > config.max_pdf_pages
        )
        total_chars = sum(p.char_count for p in pages)
        all_warnings = list(warnings_handler.messages) + stream_notes
        return DocumentReadResult(
            success=True,
            status=STATUS_OK,
            content_kind=CONTENT_PDF,
            source=source,
            pages=pages,
            format_metadata={
                "page_count": total_pages,
                "extracted_page_count": len(pages),
                "total_extracted_chars": total_chars,
                "has_extractable_text": total_chars > 0,
                "truncated": truncated,
                "pdf_metadata": pdf_meta,
            },
            warnings=all_warnings,
        )
    except DocumentReaderError:
        raise
    except (
        PyPdfError,
        PdfReadError,
        PdfStreamError,
        EOFError,
        ValueError,
        KeyError,
        IndexError,
        zlib_error_types(),
    ) as exc:
        raise CorruptedDocumentError(
            f"Corrupted or unreadable PDF structure in '{file_path.name}': {exc}"
        ) from exc
    finally:
        pypdf_logger.removeHandler(warnings_handler)
        pypdf_logger.propagate = previous_propagate


def zlib_error_types() -> type[BaseException]:
    import zlib

    return zlib.error


def _detect_csv_delimiter(file_path: Path, encoding: str, default_delim: str) -> str:
    with file_path.open("r", encoding=encoding, newline="") as handle:
        sample = handle.read(TEXT_SAMPLE_BYTES)
    if not sample.strip():
        return default_delim
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=[",", "\t", ";", "|"])
        return dialect.delimiter
    except csv.Error:
        return default_delim


def iter_csv_rows(
    file_path: Path | str,
    delimiter: str | None = None,
) -> Iterator[TableRowRecord]:
    """Streams all data rows from a CSV/TSV file with constant memory usage."""
    path_obj = Path(file_path)
    encoding = _detect_text_encoding(path_obj)
    default_delim = "\t" if path_obj.suffix.lower() == ".tsv" else ","
    actual_delim = delimiter or _detect_csv_delimiter(path_obj, encoding, default_delim)

    with path_obj.open("r", encoding=encoding, newline="") as handle:
        reader = csv.reader(handle, delimiter=actual_delim)
        sheet = _parse_tabular_row_stream(
            numbered_rows=enumerate(reader, start=1),
            source_relative_path=path_obj.as_posix(),
            sheet_name=None,
            max_rows=None,
            count_total_rows=True,
        )
        yield from sheet.rows


def _read_delimited_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
    default_delimiter: str,
) -> DocumentReadResult:
    encoding = _detect_text_encoding(file_path)
    delimiter = _detect_csv_delimiter(file_path, encoding, default_delimiter)

    try:
        with file_path.open("r", encoding=encoding, newline="") as handle:
            reader = csv.reader(handle, delimiter=delimiter)
            table = _parse_tabular_row_stream(
                numbered_rows=enumerate(reader, start=1),
                source_relative_path=source.relative_path,
                sheet_name=None,
                max_rows=config.max_rows_per_table,
                count_total_rows=config.count_total_rows,
            )
    except (csv.Error, UnicodeDecodeError) as exc:
        raise CorruptedDocumentError(
            f"Malformed delimited table '{file_path.name}': {exc}"
        ) from exc

    if not table.columns and table.extracted_row_count == 0:
        raise EmptyDocumentError(
            f"Delimited file contains only whitespace and no tabular rows: {file_path}"
        )

    return DocumentReadResult(
        success=True,
        status=STATUS_OK,
        content_kind=CONTENT_TABULAR,
        source=source,
        tables=[table],
        format_metadata={
            "encoding": encoding,
            "delimiter": delimiter,
            "table_count": 1,
        },
    )


def iter_xlsx_sheet_rows(
    file_path: Path | str,
    sheet_name: str,
) -> Iterator[TableRowRecord]:
    """Streams all data rows from a specific worksheet of an ``.xlsx`` workbook."""
    path_obj = Path(file_path)
    workbook = openpyxl.load_workbook(
        path_obj, read_only=True, data_only=True
    )
    try:
        if sheet_name not in workbook.sheetnames:
            raise KeyError(f"Worksheet '{sheet_name}' not found in {path_obj.name}")
        worksheet = workbook[sheet_name]
        row_iter = (
            (row_idx, list(row_vals))
            for row_idx, row_vals in enumerate(
                worksheet.iter_rows(values_only=True), start=1
            )
        )
        sheet = _parse_tabular_row_stream(
            numbered_rows=row_iter,
            source_relative_path=path_obj.as_posix(),
            sheet_name=sheet_name,
            max_rows=None,
            count_total_rows=True,
        )
        yield from sheet.rows
    finally:
        workbook.close()


def _read_xlsx_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    workbook = None
    try:
        workbook = openpyxl.load_workbook(
            file_path,
            read_only=True,
            data_only=True,
        )
        sheet_names = list(workbook.sheetnames)
        tables: list[TableSheetContent] = []

        for name in sheet_names:
            worksheet = workbook[name]
            numbered = (
                (row_idx, list(row_vals))
                for row_idx, row_vals in enumerate(
                    worksheet.iter_rows(values_only=True), start=1
                )
            )
            sheet_table = _parse_tabular_row_stream(
                numbered_rows=numbered,
                source_relative_path=source.relative_path,
                sheet_name=name,
                max_rows=config.max_rows_per_table,
                count_total_rows=config.count_total_rows,
            )
            tables.append(sheet_table)

        return DocumentReadResult(
            success=True,
            status=STATUS_OK,
            content_kind=CONTENT_TABULAR,
            source=source,
            tables=tables,
            format_metadata={
                "sheet_count": len(sheet_names),
                "sheet_names": sheet_names,
                "engine": "openpyxl_read_only",
            },
        )
    except (
        zipfile.BadZipFile,
        InvalidFileException,
        ET.ParseError,
        KeyError,
        EOFError,
        ValueError,
    ) as exc:
        raise CorruptedDocumentError(
            f"Corrupted or invalid XLSX workbook '{file_path.name}': {exc}"
        ) from exc
    finally:
        if workbook is not None:
            workbook.close()


def _read_xls_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    """Reads legacy binary ``.xls`` files if ``xlrd`` or ``python_calamine`` exists."""
    with file_path.open("rb") as handle:
        header = handle.read(512)

    if not header.startswith(OLE2_SIGNATURE):
        raise CorruptedDocumentError(
            f"Invalid OLE2/BIFF8 header in '.xls' file: {file_path.name}"
        )

    # Attempt python-calamine first if installed, then xlrd
    for module_name in ("python_calamine", "xlrd"):
        try:
            mod = importlib.import_module(module_name)
        except ImportError:
            continue

        if module_name == "xlrd":
            try:
                book = mod.open_workbook(str(file_path), on_demand=True)
                try:
                    sheet_names = list(book.sheet_names())
                    tables: list[TableSheetContent] = []
                    for s_name in sheet_names:
                        sheet = book.sheet_by_name(s_name)
                        numbered = (
                            (r_idx + 1, sheet.row_values(r_idx))
                            for r_idx in range(sheet.nrows)
                        )
                        tables.append(
                            _parse_tabular_row_stream(
                                numbered_rows=numbered,
                                source_relative_path=source.relative_path,
                                sheet_name=s_name,
                                max_rows=config.max_rows_per_table,
                                count_total_rows=config.count_total_rows,
                            )
                        )
                    return DocumentReadResult(
                        success=True,
                        status=STATUS_OK,
                        content_kind=CONTENT_TABULAR,
                        source=source,
                        tables=tables,
                        format_metadata={
                            "sheet_count": len(sheet_names),
                            "sheet_names": sheet_names,
                            "engine": "xlrd",
                        },
                    )
                finally:
                    book.release_resources()
            except Exception as exc:
                raise CorruptedDocumentError(
                    f"Failed to parse legacy XLS file '{file_path.name}': {exc}"
                ) from exc

        if module_name == "python_calamine":
            try:
                wb = mod.CalamineWorkbook.from_path(str(file_path))
                sheet_names = list(wb.sheet_names)
                tables = []
                for s_name in sheet_names:
                    raw_rows = wb.get_sheet_by_name(s_name).to_python()
                    tables.append(
                        _parse_tabular_row_stream(
                            numbered_rows=enumerate(raw_rows, start=1),
                            source_relative_path=source.relative_path,
                            sheet_name=s_name,
                            max_rows=config.max_rows_per_table,
                            count_total_rows=config.count_total_rows,
                        )
                    )
                return DocumentReadResult(
                    success=True,
                    status=STATUS_OK,
                    content_kind=CONTENT_TABULAR,
                    source=source,
                    tables=tables,
                    format_metadata={
                        "sheet_count": len(sheet_names),
                        "sheet_names": sheet_names,
                        "engine": "python_calamine",
                    },
                )
            except Exception as exc:
                raise CorruptedDocumentError(
                    f"Failed to parse legacy XLS file '{file_path.name}': {exc}"
                ) from exc

    raise MissingDependencyError(
        f"Cannot read legacy binary Excel (.xls) file '{file_path.name}': "
        "optional dependency 'xlrd' (or 'python-calamine') is not installed."
    )


def _read_text_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    encoding = _detect_text_encoding(file_path)
    chunks: list[str] = []
    chars_collected = 0
    truncated = False
    line_count = 0
    ended_with_newline = False

    try:
        with file_path.open("r", encoding=encoding, errors="strict") as handle:
            while True:
                piece = handle.read(STREAM_CHUNK_BYTES)
                if not piece:
                    break

                if config.max_text_chars is not None:
                    remaining = config.max_text_chars - chars_collected
                    if len(piece) > remaining:
                        kept = piece[:remaining]
                        if kept:
                            chunks.append(kept)
                            chars_collected += len(kept)
                            line_count += kept.count("\n")
                            ended_with_newline = kept.endswith("\n")
                        truncated = True
                        break

                chunks.append(piece)
                chars_collected += len(piece)
                line_count += piece.count("\n")
                ended_with_newline = piece.endswith("\n")
    except UnicodeDecodeError as exc:
        raise CorruptedDocumentError(
            f"Text decoding error in '{file_path.name}' ({encoding}): {exc}"
        ) from exc

    full_text = "".join(chunks)
    if chars_collected > 0 and not ended_with_newline:
        line_count += 1

    structured_meta: dict[str, Any] = {}
    if source.detected_format == "MD":
        structured_meta["headings"] = _extract_markdown_headings(full_text)
    elif source.detected_format == "DESCRIPTION":
        structured_meta["dcf_fields"] = _parse_dcf_fields(full_text)
    elif source.detected_format == "RD":
        structured_meta["rd_metadata"] = _extract_rd_metadata(full_text)

    text_content = TextDocumentContent(
        text=full_text,
        encoding=encoding,
        char_count=len(full_text),
        line_count=line_count,
        truncated=truncated,
        source_relative_path=source.relative_path,
        structured_metadata=structured_meta,
    )

    return DocumentReadResult(
        success=True,
        status=STATUS_OK,
        content_kind=CONTENT_TEXT,
        source=source,
        text_content=text_content,
        format_metadata={
            "encoding": encoding,
            "line_count": line_count,
            "truncated": truncated,
        },
    )


def _read_docx_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    try:
        docx_mod = importlib.import_module("docx")
    except ImportError as exc:
        raise MissingDependencyError(
            f"Cannot read DOCX file '{file_path.name}': 'python-docx' is not installed."
        ) from exc

    try:
        doc = docx_mod.Document(str(file_path))
        paragraphs = [p.text for p in doc.paragraphs if p.text]
    except Exception as exc:
        raise CorruptedDocumentError(
            f"Corrupted or invalid DOCX document '{file_path.name}': {exc}"
        ) from exc

    joined = "\n".join(paragraphs)
    truncated = False
    if config.max_text_chars is not None and len(joined) > config.max_text_chars:
        joined = joined[: config.max_text_chars]
        truncated = True

    text_content = TextDocumentContent(
        text=joined,
        encoding="utf-8",
        char_count=len(joined),
        line_count=len(joined.splitlines()),
        truncated=truncated,
        source_relative_path=source.relative_path,
        structured_metadata={"paragraph_count": len(paragraphs)},
    )
    return DocumentReadResult(
        success=True,
        status=STATUS_OK,
        content_kind=CONTENT_TEXT,
        source=source,
        text_content=text_content,
        format_metadata={"paragraph_count": len(paragraphs), "truncated": truncated},
    )


def _dataframe_to_table_sheet(
    obj_name: str,
    df: Any,
    source_relative_path: str,
    max_rows: int | None,
) -> TableSheetContent:
    """Converts a pandas DataFrame into a bounded ``TableSheetContent``."""
    total_rows = int(len(df))
    raw_col_names = [str(col) for col in df.columns]

    index_obj = df.index
    include_index = (
        type(index_obj).__name__ != "RangeIndex"
        and (
            getattr(index_obj, "name", None) is not None
            or getattr(getattr(index_obj, "dtype", None), "kind", "i") not in ("i", "u")
        )
    )

    index_col_name: str | None = None
    if include_index:
        base_idx_name = str(index_obj.name).strip() if index_obj.name else "row_name"
        candidate = base_idx_name
        suffix = 2
        existing = set(raw_col_names)
        while candidate in existing:
            candidate = f"{base_idx_name}_{suffix}"
            suffix += 1
        index_col_name = candidate

    columns = (
        [index_col_name] + _deduplicate_column_names(raw_col_names)
        if index_col_name is not None
        else _deduplicate_column_names(raw_col_names)
    )

    truncated = max_rows is not None and total_rows > max_rows
    subset_df = df.iloc[:max_rows] if truncated else df

    rows: list[TableRowRecord] = []
    data_col_names = columns[1:] if index_col_name is not None else columns
    for pos_idx, (idx_label, row_tuple) in enumerate(
        zip(subset_df.index, subset_df.itertuples(index=False, name=None)),
        start=1,
    ):
        row_values: dict[str, Any] = {}
        if index_col_name is not None:
            row_values[index_col_name] = _normalize_cell_value(idx_label)
        for col_key, cell_val in zip(data_col_names, row_tuple):
            row_values[col_key] = _normalize_cell_value(cell_val)
        rows.append(TableRowRecord(row_number=pos_idx, values=row_values))

    return TableSheetContent(
        sheet_name=obj_name,
        source_relative_path=source_relative_path,
        header_row_number=None,
        columns=columns,
        rows=rows,
        preamble=[],
        extracted_row_count=len(rows),
        total_row_count=total_rows,
        truncated=truncated,
    )


def _read_rda_document(
    file_path: Path,
    source: SourceMetadata,
    config: ReaderConfig,
) -> DocumentReadResult:
    """Validates and deserializes R workspace (``.rda`` / ``.rdata``) files."""
    with file_path.open("rb") as handle:
        magic = handle.read(16)

    rdata_header: str | None = None
    compression = "none"

    if magic.startswith(GZIP_SIGNATURE):
        compression = "gzip"
        try:
            with gzip.open(file_path, "rb") as gz_handle:
                inner_magic = gz_handle.read(5)
        except (OSError, EOFError) as exc:
            raise CorruptedDocumentError(
                f"Corrupted gzip stream in RData file '{file_path.name}': {exc}"
            ) from exc
        if any(inner_magic.startswith(sig) for sig in RAW_RDATA_SIGNATURES):
            rdata_header = inner_magic[:4].decode("ascii", errors="replace")
        else:
            raise CorruptedDocumentError(
                f"Invalid RData header inside gzip archive '{file_path.name}'."
            )
    elif any(magic.startswith(sig) for sig in RAW_RDATA_SIGNATURES):
        rdata_header = magic[:4].decode("ascii", errors="replace")
    else:
        raise CorruptedDocumentError(
            f"Invalid RData binary signature in '{file_path.name}'."
        )

    rda_objects: dict[str, Any] | None = None
    engine_used: str | None = None
    captured_warnings: list[str] = []

    for module_name in ("rdata", "pyreadr"):
        try:
            mod = importlib.import_module(module_name)
        except ImportError:
            continue

        engine_used = module_name
        try:
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                if module_name == "rdata":
                    rda_objects = dict(mod.read_rda(file_path))
                else:
                    rda_objects = dict(mod.read_r(str(file_path)))
                for w_item in caught:
                    msg = str(w_item.message)
                    if msg not in captured_warnings:
                        captured_warnings.append(msg)
            break
        except Exception as exc:
            raise CorruptedDocumentError(
                f"Failed to deserialize RData file '{file_path.name}': {exc}"
            ) from exc

    if rda_objects is None or engine_used is None:
        raise MissingDependencyError(
            f"R workspace file '{file_path.name}' (valid {rdata_header}, compression={compression}) "
            "cannot be deserialized without optional dependency 'rdata' or 'pyreadr'."
        )

    tables: list[TableSheetContent] = []
    object_summaries: list[dict[str, Any]] = []

    for obj_name, obj_val in rda_objects.items():
        name_str = str(obj_name)
        py_type = f"{type(obj_val).__module__}.{type(obj_val).__name__}"
        shape = (
            [int(dim) for dim in obj_val.shape]
            if hasattr(obj_val, "shape") and obj_val.shape is not None
            else None
        )
        obj_info: dict[str, Any] = {
            "name": name_str,
            "python_type": py_type,
            "shape": shape,
        }

        if hasattr(obj_val, "columns") and hasattr(obj_val, "iloc"):
            sheet = _dataframe_to_table_sheet(
                obj_name=name_str,
                df=obj_val,
                source_relative_path=source.relative_path,
                max_rows=config.max_rows_per_table,
            )
            obj_info["columns"] = list(sheet.columns)
            obj_info["row_count"] = sheet.total_row_count
            tables.append(sheet)
        elif hasattr(obj_val, "to_frame") and callable(obj_val.to_frame):
            df_conv = obj_val.to_frame(name=name_str)
            sheet = _dataframe_to_table_sheet(
                obj_name=name_str,
                df=df_conv,
                source_relative_path=source.relative_path,
                max_rows=config.max_rows_per_table,
            )
            obj_info["columns"] = list(sheet.columns)
            obj_info["row_count"] = sheet.total_row_count
            tables.append(sheet)

        object_summaries.append(obj_info)

    return DocumentReadResult(
        success=True,
        status=STATUS_OK,
        content_kind=CONTENT_TABULAR,
        source=source,
        tables=tables,
        format_metadata={
            "rdata_header": rdata_header,
            "compression": compression,
            "engine": engine_used,
            "object_count": len(object_summaries),
            "object_names": [item["name"] for item in object_summaries],
            "objects": object_summaries,
        },
        warnings=captured_warnings,
    )


def _failure_result(
    source: SourceMetadata,
    exc: DocumentReaderError,
    format_metadata: dict[str, Any] | None = None,
) -> DocumentReadResult:
    return DocumentReadResult(
        success=False,
        status=exc.status,
        content_kind=None,
        source=source,
        format_metadata=format_metadata or {},
        error_type=type(exc).__name__,
        error_message=str(exc),
    )


def read_document(
    file_path: Path | str,
    *,
    config: ReaderConfig | None = None,
    paper_id: str | None = None,
    raise_on_error: bool = False,
) -> DocumentReadResult:
    """Reads any supported research document in read-only mode.

    Args:
        file_path: Path to the target file.
        config: Optional ``ReaderConfig`` controlling memory bounds and hashing.
        paper_id: Optional explicit article identifier override.
        raise_on_error: When ``False`` (default), errors are returned gracefully
            inside ``DocumentReadResult`` instead of raising exceptions.

    Returns:
        ``DocumentReadResult`` containing extracted content and provenance metadata.
    """
    active_config = config or ReaderConfig()
    project_root = (active_config.project_root or DEFAULT_PROJECT_ROOT).resolve()
    path_obj = Path(file_path)
    if not path_obj.is_absolute() and not path_obj.exists():
        candidate = project_root / path_obj
        if candidate.exists():
            path_obj = candidate

    source = _build_source_metadata(
        target_path=path_obj,
        raw_path=file_path,
        project_root=project_root,
        paper_id_override=paper_id,
    )

    try:
        if not path_obj.exists():
            raise MissingDocumentError(f"File does not exist: {file_path}")
        if path_obj.is_dir():
            raise MissingDocumentError(
                f"Expected a file path, but received a directory: {file_path}"
            )

        try:
            stat_res = path_obj.stat()
            source.size_bytes = int(stat_res.st_size)
            with path_obj.open("rb") as probe:
                probe.read(1)
        except PermissionError as exc:
            raise UnreadableDocumentError(
                f"Permission denied reading '{path_obj.name}': {exc}"
            ) from exc
        except OSError as exc:
            raise UnreadableDocumentError(
                f"OS error accessing '{path_obj.name}': {exc}"
            ) from exc

        if source.size_bytes == 0:
            raise EmptyDocumentError(f"File is empty (0 bytes): {source.relative_path}")

        if active_config.compute_sha256 and (
            active_config.max_sha256_bytes is None
            or source.size_bytes <= active_config.max_sha256_bytes
        ):
            source.sha256 = _compute_streaming_sha256(path_obj)

        fmt = source.detected_format
        if fmt == "PDF":
            return _read_pdf_document(path_obj, source, active_config)
        if fmt == "CSV":
            return _read_delimited_document(path_obj, source, active_config, ",")
        if fmt == "TSV":
            return _read_delimited_document(path_obj, source, active_config, "\t")
        if fmt == "XLSX":
            return _read_xlsx_document(path_obj, source, active_config)
        if fmt == "XLS":
            return _read_xls_document(path_obj, source, active_config)
        if fmt in ("MD", "RD", "DESCRIPTION", "TEXT_DOC"):
            return _read_text_document(path_obj, source, active_config)
        if fmt == "DOCX":
            return _read_docx_document(path_obj, source, active_config)
        if fmt == "RDA":
            return _read_rda_document(path_obj, source, active_config)

        raise UnsupportedFormatError(
            f"Unsupported file format for '{source.file_name}' "
            f"(extension='{source.extension or '(none)'}')."
        )

    except DocumentReaderError as exc:
        if raise_on_error:
            raise
        return _failure_result(source, exc)


def read_inventory_documents(
    inventory: dict[str, Any],
    *,
    config: ReaderConfig | None = None,
) -> Iterator[DocumentReadResult]:
    """Lazily reads each article document recorded in ``document_inventory.json``."""
    active_config = config or ReaderConfig()
    project_root = (active_config.project_root or DEFAULT_PROJECT_ROOT).resolve()

    for paper in inventory.get("papers", []):
        paper_id = paper.get("paper_id")
        for file_entry in paper.get("files", []):
            rel_path = file_entry["relative_path"]
            yield read_document(
                project_root / rel_path,
                config=active_config,
                paper_id=paper_id,
                raise_on_error=False,
            )
