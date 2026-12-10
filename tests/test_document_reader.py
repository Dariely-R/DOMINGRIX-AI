"""Automated unit and integration tests for ``src.document_reader``."""

from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import docx
import openpyxl
import pypdf
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
    build_document_inventory,
)
from src.document_reader import (
    CONTENT_PDF,
    CONTENT_TABULAR,
    CONTENT_TEXT,
    CorruptedDocumentError,
    EmptyDocumentError,
    MissingDocumentError,
    OLE2_SIGNATURE,
    ReaderConfig,
    STATUS_CORRUPTED,
    STATUS_EMPTY,
    STATUS_MISSING,
    STATUS_MISSING_DEPENDENCY,
    STATUS_OK,
    STATUS_UNREADABLE,
    STATUS_UNSUPPORTED,
    UnsupportedFormatError,
    iter_csv_rows,
    iter_pdf_pages,
    iter_xlsx_sheet_rows,
    read_document,
    read_inventory_documents,
)


from src.document_inventory import DEFAULT_PAPERS_REL_DIR as _PAPERS_DIR_FOR_CORPUS  # noqa: E402
from src.document_inventory import DEFAULT_PROJECT_ROOT as _PROJECT_ROOT_FOR_CORPUS  # noqa: E402

def _create_synthetic_pdf(target_path: Path, page_texts: list[str]) -> None:
    """Builds a valid multi-page PDF with extractable Helvetica text using pypdf."""
    writer = pypdf.PdfWriter()
    for text in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        resources = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject(
                    {NameObject("/F1"): font_ref}
                )
            }
        )
        page[NameObject("/Resources")] = resources

        escaped = (
            text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        )
        stream = DecodedStreamObject()
        stream.set_data(
            f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("latin-1")
        )
        stream_ref = writer._add_object(stream)
        page[NameObject("/Contents")] = stream_ref

    with target_path.open("wb") as handle:
        writer.write(handle)


def _snapshot_directory(target_dir: Path) -> dict[str, tuple[int, int, str]]:
    snapshot: dict[str, tuple[int, int, str]] = {}
    for path in sorted(target_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(target_dir).as_posix()
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[rel] = (stat.st_size, stat.st_mtime_ns, digest)
    return snapshot


class TestDocumentReaderSupportedFormats(unittest.TestCase):
    """Tests each supported format using temporary synthetic files."""

    def test_read_pdf_preserves_page_numbers_and_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            pdf_path = tmp_dir / "sample_paper.pdf"
            _create_synthetic_pdf(
                pdf_path,
                [
                    "Page 1: Abstract and Introduction",
                    "Page 2: Methods and Cohort Results",
                    "Page 3: Discussion and Limitations",
                ],
            )

            result = read_document(
                pdf_path,
                config=ReaderConfig(project_root=tmp_dir),
                paper_id="synthetic_01",
            )

            self.assertTrue(result.success)
            self.assertEqual(result.status, STATUS_OK)
            self.assertEqual(result.content_kind, CONTENT_PDF)
            self.assertEqual(result.source.relative_path, "sample_paper.pdf")
            self.assertEqual(result.source.paper_id, "synthetic_01")
            self.assertIsNotNone(result.source.sha256)
            self.assertEqual(result.format_metadata["page_count"], 3)
            self.assertEqual(len(result.pages), 3)
            self.assertEqual([p.page_number for p in result.pages], [1, 2, 3])
            self.assertIn("Abstract and Introduction", result.pages[0].text)
            self.assertIn("Methods and Cohort Results", result.pages[1].text)
            self.assertIn("Discussion and Limitations", result.pages[2].text)

            # Bounded page reading + streaming iterator
            capped = read_document(
                pdf_path,
                config=ReaderConfig(project_root=tmp_dir, max_pdf_pages=2),
            )
            self.assertEqual(len(capped.pages), 2)
            self.assertTrue(capped.format_metadata["truncated"])

            streamed_pages = list(iter_pdf_pages(pdf_path, max_pages=2, project_root=tmp_dir))
            self.assertEqual([p.page_number for p in streamed_pages], [1, 2])

    def test_read_csv_and_tsv_preserves_columns_and_row_numbers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            csv_path = tmp_dir / "metrics.csv"
            csv_path.write_text(
                "gene,cases,p_value\nIDH1,18,0.001\nTP53,42,0.0004\nEGFR,35,0.002\n",
                encoding="utf-8",
            )

            result = read_document(
                csv_path,
                config=ReaderConfig(project_root=tmp_dir),
            )
            self.assertTrue(result.success)
            self.assertEqual(result.status, STATUS_OK)
            self.assertEqual(result.content_kind, CONTENT_TABULAR)
            self.assertEqual(len(result.tables), 1)

            table = result.tables[0]
            self.assertIsNone(table.sheet_name)
            self.assertEqual(table.header_row_number, 1)
            self.assertEqual(table.columns, ["gene", "cases", "p_value"])
            self.assertEqual(table.extracted_row_count, 3)
            self.assertEqual(table.total_row_count, 3)
            self.assertFalse(table.truncated)
            self.assertEqual(table.rows[0].row_number, 2)
            self.assertEqual(
                table.rows[0].values,
                {"gene": "IDH1", "cases": "18", "p_value": "0.001"},
            )

            # Bounded memory row cap + streaming iterator
            capped = read_document(
                csv_path,
                config=ReaderConfig(project_root=tmp_dir, max_rows_per_table=2),
            )
            self.assertEqual(capped.tables[0].extracted_row_count, 2)
            self.assertTrue(capped.tables[0].truncated)

            streamed = list(iter_csv_rows(csv_path))
            self.assertEqual(len(streamed), 3)

            # TSV verification
            tsv_path = tmp_dir / "counts.tsv"
            tsv_path.write_text("group\tn\ncontrol\t120\ncase\t85\n", encoding="utf-8")
            tsv_res = read_document(tsv_path, config=ReaderConfig(project_root=tmp_dir))
            self.assertTrue(tsv_res.success)
            self.assertEqual(tsv_res.tables[0].columns, ["group", "n"])
            self.assertEqual(tsv_res.tables[0].rows[1].values["group"], "case")

    def test_read_xlsx_preserves_sheets_preambles_columns_and_rows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            xlsx_path = tmp_dir / "supplementary_tables.xlsx"

            wb = openpyxl.Workbook()
            ws1 = wb.active
            ws1.title = "Summary"
            ws1.append([None, None])
            ws1.append(["Column", "Explanation"])
            ws1.append(["age", "Age in years"])
            ws1.append(["score", "Genetic risk score"])

            ws2 = wb.create_sheet("Table S1")
            ws2.append(["Table S1. Biomarker measurements across cohorts.", None, None])
            ws2.append([None, None, None])
            ws2.append(["Sample_ID", "Marker", "Concentration"])
            for idx in range(1, 7):
                ws2.append([f"S_{idx:02d}", "CA19-9", idx * 1.5])

            wb.save(xlsx_path)
            wb.close()

            result = read_document(
                xlsx_path,
                config=ReaderConfig(project_root=tmp_dir, max_rows_per_table=4),
            )
            self.assertTrue(result.success)
            self.assertEqual(result.status, STATUS_OK)
            self.assertEqual(result.sheet_names, ["Summary", "Table S1"])

            summary_sheet = result.tables[0]
            self.assertEqual(summary_sheet.header_row_number, 2)
            self.assertEqual(summary_sheet.columns, ["Column", "Explanation"])
            self.assertEqual(summary_sheet.extracted_row_count, 2)
            self.assertFalse(summary_sheet.truncated)

            s1_sheet = result.tables[1]
            self.assertEqual(
                s1_sheet.preamble,
                [
                    {
                        "row_number": 1,
                        "text": "Table S1. Biomarker measurements across cohorts.",
                    }
                ],
            )
            self.assertEqual(s1_sheet.header_row_number, 3)
            self.assertEqual(
                s1_sheet.columns, ["Sample_ID", "Marker", "Concentration"]
            )
            self.assertEqual(s1_sheet.extracted_row_count, 4)
            self.assertTrue(s1_sheet.truncated)
            self.assertEqual(s1_sheet.rows[0].row_number, 4)
            self.assertEqual(s1_sheet.rows[0].values["Sample_ID"], "S_01")

            all_s1_rows = list(iter_xlsx_sheet_rows(xlsx_path, "Table S1"))
            self.assertEqual(len(all_s1_rows), 6)

            # Verify strict JSON serializability
            serialized = json.dumps(result.to_dict(), allow_nan=False)
            self.assertIn("Table S1", serialized)

    def test_read_markdown_readme_description_rd_license_txt_and_docx(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)

            # 1. Markdown (.md)
            md_path = tmp_dir / "README.md"
            md_path.write_text(
                "# Study Overview\n\n## Data Sources\nCohort summary details.\n",
                encoding="utf-8",
            )
            md_res = read_document(md_path, config=ReaderConfig(project_root=tmp_dir))
            self.assertTrue(md_res.success)
            self.assertEqual(md_res.content_kind, CONTENT_TEXT)
            self.assertEqual(
                md_res.text_content.structured_metadata["headings"][0]["title"],
                "Study Overview",
            )

            # 2. Extensionless README and LICENSE
            readme_plain = tmp_dir / "README"
            readme_plain.write_text("Plain README instructions.", encoding="utf-8")
            self.assertTrue(read_document(readme_plain).success)

            license_plain = tmp_dir / "LICENSE"
            license_plain.write_text("GPL (>= 2) license terms.", encoding="utf-8")
            lic_res = read_document(license_plain)
            self.assertTrue(lic_res.success)
            self.assertIn("GPL", lic_res.full_text)

            # 3. R package DESCRIPTION
            desc_path = tmp_dir / "DESCRIPTION"
            desc_path.write_text(
                "Package: TestPkg\nVersion: 1.2.0\nTitle: Multi-line\n  package title\n",
                encoding="utf-8",
            )
            desc_res = read_document(desc_path)
            self.assertTrue(desc_res.success)
            dcf = desc_res.text_content.structured_metadata["dcf_fields"]
            self.assertEqual(dcf["Package"], "TestPkg")
            self.assertEqual(dcf["Title"], "Multi-line package title")

            # 4. R documentation (.Rd)
            rd_path = tmp_dir / "GeneData.Rd"
            rd_path.write_text(
                "\\name{GeneData}\n\\docType{data}\n\\alias{GeneData}\n\\title{Gene matrix}\n",
                encoding="utf-8",
            )
            rd_res = read_document(rd_path)
            self.assertTrue(rd_res.success)
            self.assertEqual(
                rd_res.text_content.structured_metadata["rd_metadata"]["name"],
                "GeneData",
            )

            # 5. Bounded plain text (.txt)
            txt_path = tmp_dir / "notes.txt"
            txt_path.write_text("A" * 500, encoding="utf-8")
            txt_res = read_document(
                txt_path,
                config=ReaderConfig(project_root=tmp_dir, max_text_chars=120),
            )
            self.assertTrue(txt_res.success)
            self.assertEqual(txt_res.text_content.char_count, 120)
            self.assertTrue(txt_res.text_content.truncated)

            # 6. DOCX document
            docx_path = tmp_dir / "protocol.docx"
            doc_obj = docx.Document()
            doc_obj.add_paragraph("Clinical protocol section 1")
            doc_obj.add_paragraph("Statistical endpoint definitions")
            doc_obj.save(str(docx_path))
            docx_res = read_document(docx_path)
            self.assertTrue(docx_res.success)
            self.assertIn("Clinical protocol section 1", docx_res.full_text)


class TestDocumentReaderErrorsAndEdgeCases(unittest.TestCase):
    """Tests empty, missing, unsupported, unreadable, and corrupted files."""

    def test_empty_files_return_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            for filename in ("empty.pdf", "empty.csv", "empty.xlsx", "empty.md"):
                empty_file = tmp_dir / filename
                empty_file.write_bytes(b"")

                res = read_document(empty_file)
                self.assertFalse(res.success)
                self.assertEqual(res.status, STATUS_EMPTY)
                self.assertEqual(res.error_type, "EmptyDocumentError")
                self.assertIn("empty", (res.error_message or "").lower())

            # Whitespace-only CSV
            blank_csv = tmp_dir / "whitespace.csv"
            blank_csv.write_text("   \n\n  ", encoding="utf-8")
            blank_res = read_document(blank_csv)
            self.assertFalse(blank_res.success)
            self.assertEqual(blank_res.status, STATUS_EMPTY)

            with self.assertRaises(EmptyDocumentError):
                read_document(tmp_dir / "empty.md", raise_on_error=True)

    def test_missing_file_and_directory_path_return_clear_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            missing_file = tmp_dir / "does_not_exist.pdf"

            res = read_document(missing_file)
            self.assertFalse(res.success)
            self.assertEqual(res.status, STATUS_MISSING)
            self.assertEqual(res.error_type, "MissingDocumentError")

            dir_res = read_document(tmp_dir)
            self.assertFalse(dir_res.success)
            self.assertEqual(dir_res.status, STATUS_MISSING)

            with self.assertRaises(MissingDocumentError):
                read_document(missing_file, raise_on_error=True)

    def test_unsupported_formats_handled_gracefully(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            unsupported = tmp_dir / "archive.unknownfmt"
            unsupported.write_bytes(b"custom binary format payload")

            res = read_document(unsupported)
            self.assertFalse(res.success)
            self.assertEqual(res.status, STATUS_UNSUPPORTED)
            self.assertEqual(res.error_type, "UnsupportedFormatError")
            self.assertEqual(res.source.file_name, "archive.unknownfmt")

            with self.assertRaises(UnsupportedFormatError):
                read_document(unsupported, raise_on_error=True)

    def test_corrupted_files_and_optional_dependency_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)

            # Corrupted PDF
            bad_pdf = tmp_dir / "corrupt.pdf"
            bad_pdf.write_bytes(b"NOT_A_VALID_PDF_CONTENT")
            res_pdf = read_document(bad_pdf)
            self.assertFalse(res_pdf.success)
            self.assertEqual(res_pdf.status, STATUS_CORRUPTED)

            # Corrupted XLSX (random bytes and valid zip missing workbook XML)
            bad_xlsx = tmp_dir / "corrupt.xlsx"
            bad_xlsx.write_bytes(b"not a zip archive")
            self.assertEqual(read_document(bad_xlsx).status, STATUS_CORRUPTED)

            fake_xlsx = tmp_dir / "fake_archive.xlsx"
            with zipfile.ZipFile(fake_xlsx, "w") as zf:
                zf.writestr("hello.txt", "not an excel workbook")
            self.assertEqual(read_document(fake_xlsx).status, STATUS_CORRUPTED)

            # Corrupted CSV with null bytes
            bad_csv = tmp_dir / "binary.csv"
            bad_csv.write_bytes(b"col1,col2\x00\x00\xffbinary")
            self.assertEqual(read_document(bad_csv).status, STATUS_CORRUPTED)
            with self.assertRaises(CorruptedDocumentError):
                read_document(bad_csv, raise_on_error=True)

            # Corrupted XLS vs valid OLE2 signature XLS
            bad_xls = tmp_dir / "bad.xls"
            bad_xls.write_bytes(b"not ole2")
            self.assertEqual(read_document(bad_xls).status, STATUS_CORRUPTED)

            ole_xls = tmp_dir / "legacy.xls"
            ole_xls.write_bytes(OLE2_SIGNATURE + b"\x00" * 64)
            xls_res = read_document(ole_xls)
            self.assertIn(
                xls_res.status, (STATUS_MISSING_DEPENDENCY, STATUS_CORRUPTED)
            )

            # Corrupted RDA vs valid gzipped RDX2 header RDA
            bad_rda = tmp_dir / "bad.rda"
            bad_rda.write_bytes(b"not rdata")
            self.assertEqual(read_document(bad_rda).status, STATUS_CORRUPTED)

            valid_header_rda = tmp_dir / "sample.rda"
            with gzip.open(valid_header_rda, "wb") as gz:
                gz.write(b"RDX2\n" + b"\x00" * 32)
            rda_res = read_document(valid_header_rda)
            self.assertFalse(rda_res.success)
            self.assertIn(
                rda_res.status, (STATUS_MISSING_DEPENDENCY, STATUS_CORRUPTED)
            )

            # Explicitly verify STATUS_MISSING_DEPENDENCY when optional modules are absent
            real_import = importlib.import_module

            def _block_optional_deps(name: str, package: str | None = None):
                if name in ("xlrd", "python_calamine", "rdata", "pyreadr"):
                    raise ImportError(f"Simulated missing package: {name}")
                return real_import(name, package)

            with patch("importlib.import_module", side_effect=_block_optional_deps):
                self.assertEqual(
                    read_document(ole_xls).status, STATUS_MISSING_DEPENDENCY
                )
                self.assertEqual(
                    read_document(valid_header_rda).status,
                    STATUS_MISSING_DEPENDENCY,
                )

    def test_unreadable_file_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            secret_file = tmp_dir / "locked.md"
            secret_file.write_text("# Locked\n", encoding="utf-8")

            original_open = Path.open

            def _deny_open(path_self: Path, *args, **kwargs):
                if path_self.name == "locked.md":
                    raise PermissionError("Simulated permission error")
                return original_open(path_self, *args, **kwargs)

            with patch.object(Path, "open", autospec=True, side_effect=_deny_open):
                res = read_document(secret_file)

            self.assertFalse(res.success)
            self.assertEqual(res.status, STATUS_UNREADABLE)
            self.assertEqual(res.error_type, "UnreadableDocumentError")


@unittest.skipUnless(
    (_PROJECT_ROOT_FOR_CORPUS / _PAPERS_DIR_FOR_CORPUS).is_dir(),
    "CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers "
    "(not distributed with the repository)",
)
class TestDocumentReaderResearchCollectionIntegrity(unittest.TestCase):
    """Verifies read-only reading across the real dataset without modifying files."""

    def test_reads_collection_gracefully_without_modifying_any_file(self) -> None:
        papers_dir = DEFAULT_PROJECT_ROOT / DEFAULT_PAPERS_REL_DIR
        before_snapshot = _snapshot_directory(papers_dir)

        inventory = build_document_inventory()
        config = ReaderConfig(max_rows_per_table=25, max_pdf_pages=None)
        results = list(read_inventory_documents(inventory, config=config))

        after_snapshot = _snapshot_directory(papers_dir)

        self.assertEqual(before_snapshot, after_snapshot)
        self.assertEqual(len(results), 36)

        ok_results = [r for r in results if r.status == STATUS_OK]
        missing_dep_results = [
            r for r in results if r.status == STATUS_MISSING_DEPENDENCY
        ]

        has_xls_support = any(
            importlib.util.find_spec(pkg) is not None
            for pkg in ("xlrd", "python_calamine")
        )
        has_rda_support = any(
            importlib.util.find_spec(pkg) is not None
            for pkg in ("rdata", "pyreadr")
        )
        expected_ok = (
            34 + (1 if has_xls_support else 0) + (1 if has_rda_support else 0)
        )
        expected_missing = 36 - expected_ok

        self.assertEqual(len(ok_results), expected_ok)
        self.assertEqual(len(missing_dep_results), expected_missing)
        for res in results:
            self.assertTrue(res.source.relative_path.startswith("Data/"))
            self.assertIsNotNone(res.source.paper_id)

    @unittest.skipUnless(
        importlib.util.find_spec("xlrd") is not None
        or importlib.util.find_spec("python_calamine") is not None,
        "Requires xlrd or python-calamine for .xls regression test",
    )
    def test_supplementary_table_08_xls_is_fully_parsed(self) -> None:
        xls_path = (
            DEFAULT_PROJECT_ROOT
            / DEFAULT_PAPERS_REL_DIR
            / "05_Mathys_2019_Alzheimers_Single_Cell"
            / "data"
            / "supplementary_table_08.xls"
        )
        before_sha = hashlib.sha256(xls_path.read_bytes()).hexdigest()

        result = read_document(xls_path, config=ReaderConfig(max_rows_per_table=50))

        after_sha = hashlib.sha256(xls_path.read_bytes()).hexdigest()
        self.assertEqual(before_sha, after_sha)

        self.assertTrue(result.success)
        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.content_kind, CONTENT_TABULAR)
        self.assertEqual(result.sheet_names, ["Summary", "S8"])
        self.assertEqual(result.tables[0].extracted_row_count, 11)
        self.assertEqual(result.tables[1].extracted_row_count, 36)
        self.assertIn("median.female", result.tables[1].columns)
        json.dumps(result.to_dict(), allow_nan=False)

    @unittest.skipUnless(
        importlib.util.find_spec("rdata") is not None
        or importlib.util.find_spec("pyreadr") is not None,
        "Requires rdata or pyreadr for .rda regression test",
    )
    def test_parsons_gbm08_rda_is_fully_parsed_with_bounded_rows(self) -> None:
        rda_path = (
            DEFAULT_PROJECT_ROOT
            / DEFAULT_PAPERS_REL_DIR
            / "04_Parsons_2008_Glioblastoma"
            / "data"
            / "ParsonsGBM08.rda"
        )
        before_sha = hashlib.sha256(rda_path.read_bytes()).hexdigest()

        result = read_document(rda_path, config=ReaderConfig(max_rows_per_table=15))

        after_sha = hashlib.sha256(rda_path.read_bytes()).hexdigest()
        self.assertEqual(before_sha, after_sha)

        self.assertTrue(result.success)
        self.assertEqual(result.status, STATUS_OK)
        self.assertEqual(result.content_kind, CONTENT_TABULAR)
        expected_objects = [
            "BackRatesGBM",
            "GeneAlterGBM",
            "GeneCovGBM",
            "GeneSampGBM",
        ]
        self.assertEqual(result.format_metadata["object_names"], expected_objects)
        self.assertEqual(result.sheet_names, expected_objects)

        tables_by_name = {t.sheet_name: t for t in result.tables}
        back_rates = tables_by_name["BackRatesGBM"]
        self.assertEqual(back_rates.total_row_count, 3)
        self.assertFalse(back_rates.truncated)
        self.assertEqual(back_rates.columns[0], "row_name")
        self.assertEqual(
            [r.values["row_name"] for r in back_rates.rows],
            ["LowerRates", "MedianRates", "UpperRates"],
        )

        gene_cov = tables_by_name["GeneCovGBM"]
        self.assertEqual(gene_cov.total_row_count, 372078)
        self.assertEqual(gene_cov.extracted_row_count, 15)
        self.assertTrue(gene_cov.truncated)
        json.dumps(result.to_dict(), allow_nan=False)


if __name__ == "__main__":
    unittest.main()
