"""Citations for dossiers, validated against the ORIGINAL documents (DOSSIER_SPEC §7).

Every citation is built from artifact fields and then checked by re-reading the
original file with ``src.document_reader``:

- VAL-01: file exists and its sha256 equals ``source_sha256``;
- VAL-02: PDF ``page_text[char_start:char_end] == quote`` exactly;
- VAL-03: PDF lines recomputed from the re-read page text (CSV: record == file line);
- VAL-04: table rows re-read; the cited row snapshot equals the cells;
- VAL-05: Phase 5 page evidence found on the re-read page, exactly or after
  whitespace normalisation (recorded as ``verified_normalized``);
- VAL-06: ``section`` / ``table_or_figure_id`` copied from artifact fields only.

Any mismatch raises ``CitationValidationError``; the caller must not write the dossier.
Read-only: nothing here writes files.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any, Mapping

from src.document_reader import CONTENT_PDF, ReaderConfig, read_document

ROW_DESCRIPTION_PATTERN = re.compile(r"^Matched \d+ (?:event )?rows?(?:\(s\))? ")


class CitationValidationError(Exception):
    def __init__(self, val_id: str, message: str):
        self.val_id = val_id
        super().__init__(f"{val_id}: {message}")


def row_snapshot(values: Mapping[str, Any]) -> str:
    """Same formatting Phase 4 uses for tabular claims (``col=val; col=val``)."""
    return "; ".join(f"{c}={v}" for c, v in values.items() if v is not None and str(v).strip() != "")


def _normalise_with_map(text: str) -> tuple[str, list[int]]:
    """Collapses whitespace runs to one space; returns the string and an index map to ``text``."""
    out: list[str] = []
    index: list[int] = []
    in_space = False
    for i, ch in enumerate(text):
        if ch.isspace():
            if out and not in_space:
                out.append(" ")
                index.append(i)
            in_space = True
        else:
            out.append(ch)
            index.append(i)
            in_space = False
    return "".join(out), index


class SourceReader:
    """Read-only access to original files with per-run caching."""

    def __init__(self, project_root: Path):
        self.root = Path(project_root).resolve()
        self._config = ReaderConfig(
            max_rows_per_table=None, count_total_rows=True, max_text_chars=None, project_root=self.root
        )
        self._docs: dict[str, Any] = {}
        self._sha: dict[str, str] = {}

    def path(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if not p.is_relative_to(self.root):
            raise CitationValidationError("VAL-01", f"Source outside project: {rel}")
        return p

    def sha256(self, rel: str) -> str:
        if rel not in self._sha:
            p = self.path(rel)
            if not p.is_file():
                raise CitationValidationError("VAL-01", f"File does not exist: {rel}")
            h = hashlib.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            self._sha[rel] = h.hexdigest()
        return self._sha[rel]

    def document(self, rel: str):
        if rel not in self._docs:
            result = read_document(self.path(rel), config=self._config)
            if not result.success:
                raise CitationValidationError("VAL-01", f"Cannot read {rel}: {result.error_message}")
            self._docs[rel] = result
        return self._docs[rel]

    def page_text(self, rel: str, page: int) -> str:
        doc = self.document(rel)
        if doc.content_kind != CONTENT_PDF:
            raise CitationValidationError("VAL-02", f"{rel} is not a PDF")
        for p in doc.pages:
            if p.page_number == page:
                return p.text
        raise CitationValidationError("VAL-02", f"Page {page} does not exist in {rel}")

    def pdf_pages(self, rel: str):
        doc = self.document(rel)
        return list(doc.pages) if doc.content_kind == CONTENT_PDF else []

    def table_rows(self, rel: str, worksheet: str | None, rows: list[int]) -> list[Mapping[str, Any]]:
        doc = self.document(rel)
        tables = [t for t in doc.tables if (t.sheet_name == worksheet if worksheet else True)]
        if worksheet and not tables:
            raise CitationValidationError("VAL-04", f"Worksheet {worksheet!r} not found in {rel}")
        by_number = {r.row_number: r.values for t in tables for r in t.rows}
        out = []
        for n in rows:
            if n not in by_number:
                raise CitationValidationError("VAL-04", f"Row {n} not found in {rel}")
            out.append(by_number[n])
        return out

    def sheet_names(self, rel: str) -> list[str]:
        return list(self.document(rel).sheet_names)

    def csv_records_equal_lines(self, rel: str) -> bool:
        """True when no CSV record spans several physical lines (record number == file line)."""
        import csv
        import io

        # Only newline structure matters here, so undecodable bytes are replaced, never interpreted.
        raw = self.path(rel).read_bytes().decode("utf-8-sig", errors="replace")
        physical = len(raw.splitlines())
        records = sum(1 for _ in csv.reader(io.StringIO(raw, newline="")))
        return physical == records


def line_numbers(page_text: str, char_start: int, char_end: int) -> tuple[int, int]:
    """1-based lines of the extracted page text (newlines counted before each offset)."""
    return page_text.count("\n", 0, char_start) + 1, page_text.count("\n", 0, char_end) + 1


def _require_source_fields(prov: Mapping[str, Any], fields: tuple[str, ...], where: str) -> None:
    missing = [f for f in fields if f not in prov]
    if missing:
        raise CitationValidationError("VAL-06", f"{where}: no source field for {missing}; never inferred")


def _is_csv(rel: str) -> bool:
    return rel.lower().endswith((".csv", ".tsv"))


# ---------------------------------------------------------------------------
# Builders (artifact fields -> citation draft, verified against the original)
# ---------------------------------------------------------------------------


def claim_citation(claim: Mapping[str, Any], reader: SourceReader) -> dict[str, Any]:
    """Citation for a Phase 4 claim (its exact verbatim text at its recorded location)."""
    prov = claim.get("provenance") or {}
    where = f"claim {claim.get('claim_id')}"
    _require_source_fields(prov, ("section", "table_or_figure_id", "source_file", "source_sha256"), where)
    base = {
        "source_file": prov["source_file"],
        "source_sha256": prov["source_sha256"],
        "section": prov["section"],
        "table_or_figure_id": prov["table_or_figure_id"],
        "quote": claim["verbatim_text"],
    }
    if prov.get("char_start") is not None and prov.get("page_number") is not None:
        cit = {**base, "kind": "pdf_text", "page": prov["page_number"], "char_start": prov["char_start"],
               "char_end": prov["char_end"], "line_basis": "pdf_extracted_page_text",
               "verification": {"status": "verified_exact", "method": "VAL-02"}}
        text = reader.page_text(cit["source_file"], cit["page"])
        cit["line_start"], cit["line_end"] = line_numbers(text, cit["char_start"], cit["char_end"])
    elif prov.get("row_number") is not None:
        worksheet = prov.get("worksheet_name")
        csv_like = _is_csv(prov["source_file"])
        cit = {**base, "kind": "tabular_row", "rows": [prov["row_number"]], "worksheet": worksheet,
               "line_start": prov["row_number"] if csv_like else None,
               "line_end": prov["row_number"] if csv_like else None,
               "line_basis": "file_line" if csv_like else None,
               "verification": {"status": "verified_exact", "method": "VAL-04"}}
    else:
        raise CitationValidationError("VAL-06", f"{where}: no page/offset or row location recorded")
    validate_citation(cit, reader)
    return cit


def evidence_citation(evidence: Mapping[str, Any], reader: SourceReader) -> dict[str, Any]:
    """Citation for one Phase 5 ``matched_evidence`` entry."""
    where = f"evidence in {evidence.get('source_file')}"
    _require_source_fields(evidence, ("section", "table_or_figure_id", "source_file", "source_sha256"), where)
    rel = evidence["source_file"]
    if evidence.get("source_sha256") is None:
        raise CitationValidationError("VAL-01", f"{where}: no source_sha256 recorded")
    base = {
        "source_file": rel,
        "source_sha256": evidence["source_sha256"],
        "section": evidence["section"],
        "table_or_figure_id": evidence["table_or_figure_id"],
    }
    excerpt = evidence.get("excerpt_or_row_snapshot") or ""
    if evidence.get("page_number"):
        if reader.sha256(rel) != evidence["source_sha256"]:
            raise CitationValidationError("VAL-01", f"sha256 mismatch for {rel}")
        page = evidence["page_number"]
        text = reader.page_text(rel, page)
        start = text.find(excerpt) if excerpt else -1
        if start >= 0:
            end, status, method = start + len(excerpt), "verified_exact", "VAL-02"
        else:
            norm_text, index = _normalise_with_map(text)
            norm_excerpt = " ".join(excerpt.split())
            pos = norm_text.find(norm_excerpt) if norm_excerpt else -1
            if pos < 0:
                raise CitationValidationError("VAL-05", f"{where}: excerpt not found on page {page}")
            start = index[pos]
            end = index[pos + len(norm_excerpt) - 1] + 1
            status, method = "verified_normalized", "VAL-05"
        cit = {**base, "kind": "pdf_text", "page": page, "char_start": start, "char_end": end,
               "line_basis": "pdf_extracted_page_text", "quote": text[start:end],
               "verification": {"status": status, "method": method}}
        cit["line_start"], cit["line_end"] = line_numbers(text, start, end)
    elif evidence.get("row_numbers"):
        rows = list(evidence["row_numbers"])
        worksheet = evidence.get("worksheet_or_object")
        rebuilt = " | ".join(row_snapshot(v) for v in reader.table_rows(rel, worksheet, rows))
        if ROW_DESCRIPTION_PATTERN.match(excerpt):
            # Phase 5 recorded a description ("Matched N row(s) in ...") instead of a snapshot:
            # the quote is the snapshot of the cited rows re-read from the original file.
            quote = rebuilt
        else:
            quote = excerpt
        csv_like = _is_csv(rel) and len(rows) == 1
        cit = {**base, "kind": "tabular_row", "rows": rows, "worksheet": worksheet, "quote": quote,
               "line_start": rows[0] if csv_like else None, "line_end": rows[0] if csv_like else None,
               "line_basis": "file_line" if csv_like else None,
               "verification": {"status": "verified_exact", "method": "VAL-04"}}
    else:
        cit = {**base, "kind": "file", "worksheet": evidence.get("worksheet_or_object"), "quote": "",
               "verification": {"status": "verified_file_level", "method": "VAL-01"}}
    validate_citation(cit, reader)
    return cit


def mention_citation(rel: str, sha256: str, page: int, char_start: int, char_end: int,
                     reader: SourceReader) -> dict[str, Any]:
    """Citation for a code-availability mention (the extracted line containing the match)."""
    text = reader.page_text(rel, page)
    cit = {"kind": "pdf_text", "source_file": rel, "source_sha256": sha256, "page": page,
           "char_start": char_start, "char_end": char_end, "line_basis": "pdf_extracted_page_text",
           "section": None, "table_or_figure_id": None, "quote": text[char_start:char_end],
           "verification": {"status": "verified_exact", "method": "VAL-02"}}
    cit["line_start"], cit["line_end"] = line_numbers(text, char_start, char_end)
    validate_citation(cit, reader)
    return cit


# ---------------------------------------------------------------------------
# Validation of a finished citation (re-run on every dossier before writing)
# ---------------------------------------------------------------------------


def validate_citation(cit: Mapping[str, Any], reader: SourceReader) -> None:
    rel = cit["source_file"]
    if reader.sha256(rel) != cit["source_sha256"]:
        raise CitationValidationError("VAL-01", f"sha256 mismatch for {rel}")
    kind = cit["kind"]
    if kind == "pdf_text":
        text = reader.page_text(rel, cit["page"])
        start, end = cit["char_start"], cit["char_end"]
        if not (0 <= start <= end <= len(text)):
            raise CitationValidationError("VAL-02", f"offsets {start}:{end} outside page {cit['page']} of {rel}")
        if text[start:end] != cit["quote"]:
            raise CitationValidationError("VAL-02", f"quote differs from page {cit['page']}[{start}:{end}] of {rel}")
        if (cit["line_start"], cit["line_end"]) != line_numbers(text, start, end):
            raise CitationValidationError("VAL-03", f"line numbers differ from re-read text of {rel}")
    elif kind == "tabular_row":
        rebuilt = " | ".join(row_snapshot(v) for v in reader.table_rows(rel, cit.get("worksheet"), cit["rows"]))
        if rebuilt != cit["quote"]:
            raise CitationValidationError("VAL-04", f"row snapshot differs from cells of {rel} rows {cit['rows']}")
        if cit.get("line_basis") == "file_line":
            if cit["line_start"] != cit["rows"][0] or not reader.csv_records_equal_lines(rel):
                raise CitationValidationError("VAL-03", f"CSV line numbers cannot be confirmed for {rel}")
    elif kind == "file":
        if cit.get("worksheet") and cit["worksheet"] not in reader.sheet_names(rel):
            raise CitationValidationError("VAL-01", f"worksheet {cit['worksheet']!r} not in {rel}")
    else:
        raise CitationValidationError("VAL-06", f"unknown citation kind {kind!r}")


class CitationRegistry:
    """Assigns ``Q-0001``… in order of first appearance; identical locations share an id."""

    def __init__(self) -> None:
        self._by_key: dict[tuple, str] = {}
        self.citations: list[dict[str, Any]] = []

    def add(self, cit: Mapping[str, Any]) -> str:
        key = (cit["kind"], cit["source_file"], cit.get("worksheet"), cit.get("page"), cit.get("char_start"),
               cit.get("char_end"), tuple(cit.get("rows") or ()), cit["quote"], cit["verification"]["status"])
        if key not in self._by_key:
            cid = f"Q-{len(self.citations) + 1:04d}"
            self._by_key[key] = cid
            self.citations.append({"citation_id": cid, **cit})
        return self._by_key[key]
