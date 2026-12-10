"""Automated unit and integration tests for ``src.claim_extractor`` (Phase 4)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import openpyxl
import pypdf
from pypdf.generic import (
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
)

from src.claim_extractor import (
    CATEGORY_HYPOTHESIS,
    CATEGORY_INTERPRETATION,
    CATEGORY_LIMITATION,
    CATEGORY_METHODOLOGICAL,
    CATEGORY_PRIMARY_FINDING,
    CATEGORY_SECONDARY_FINDING,
    CandidateClaim,
    ClaimExtractionConfig,
    ClaimProvenance,
    DocumentSegment,
    EVIDENCE_REF_IDENTIFIED,
    EVIDENCE_REF_NONE_YET,
    FORBIDDEN_PHASE4_VERDICTS,
    GEMINI_CLAIM_RESPONSE_SCHEMA,
    SECTION_CORRECTION,
    SECTION_FIGURE_CAPTION,
    SECTION_UNSECTIONED,
    ScientificClaim,
    UnreliableSpanRecord,
    VERIFICATION_STATUS_NOT_VERIFIED,
    extract_claims_for_collection,
    extract_claims_from_file,
    extract_claims_from_read_result,
    save_claims_report,
)
from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
)
from src.document_reader import read_document


from src.document_inventory import DEFAULT_PAPERS_REL_DIR as _PAPERS_DIR_FOR_CORPUS  # noqa: E402
from src.document_inventory import DEFAULT_PROJECT_ROOT as _PROJECT_ROOT_FOR_CORPUS  # noqa: E402

def _write_multi_page_pdf(target_path: Path, page_texts: list[str]) -> None:
    """Creates a valid multi-page PDF containing exact ASCII/Latin-1 text lines."""
    writer = pypdf.PdfWriter()
    for page_body in page_texts:
        page = writer.add_blank_page(width=612, height=792)
        font_dict = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        font_ref = writer._add_object(font_dict)
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref})}
        )

        ops = ["BT", "/F1 11 Tf", "50 740 Td", "14 TL"]
        for line in page_body.splitlines():
            escaped = (
                line.replace("\\", "\\\\")
                .replace("(", "\\(")
                .replace(")", "\\)")
            )
            ops.append(f"({escaped}) Tj T*")
        ops.append("ET")

        stream = DecodedStreamObject()
        stream.set_data("\n".join(ops).encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)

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


class TestClaimExtractorCategoriesAndProvenance(unittest.TestCase):
    """Tests conceptual distinction, exact character offsets, and evidence status."""

    def test_cross_domain_categories_provenance_and_interpretation_guard(self) -> None:
        # Synthetic robotics / ML benchmark paper (non-biomedical field test)
        paper_md = (
            "# Abstract\n"
            "Our closed-loop tactile controller achieved an accuracy of 94.2% (P < 0.001) across 400 grasp trials.\n\n"
            "# Methods\n"
            "We developed a recurrent force-feedback policy trained on 12,000 simulated trajectories.\n\n"
            "# Results\n"
            "As shown in Table 2 and Figure 3A, grasp recovery increased from 61.0% to 94.2% under slip perturbations.\n\n"
            "# Discussion\n"
            "These observations suggest that high-frequency shear sensing accounts for the stability gains.\n"
            "We hypothesize that compliant fingertips could potentially extend control to deformable objects.\n\n"
            "# Limitations\n"
            "A key limitation of our study is that outdoor wet-surface friction did not significantly improve performance.\n\n"
            "# References\n"
            "1. Smith et al. Robotics Benchmark. 2024; 10:100-112.\n"
        )

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            doc_path = tmp_dir / "robotics_paper.txt"
            doc_path.write_text(paper_md, encoding="utf-8")

            res = extract_claims_from_file(
                doc_path,
                paper_id="robotics_2026",
                config=ClaimExtractionConfig(
                    project_root=tmp_dir,
                    include_documentation_files=True,
                ),
            )

            self.assertGreaterEqual(len(res.claims), 6)
            raw_source = doc_path.read_text(encoding="utf-8")
            expected_sha = hashlib.sha256(doc_path.read_bytes()).hexdigest()

            categories_found = {c.category for c in res.claims}
            self.assertIn(CATEGORY_PRIMARY_FINDING, categories_found)
            self.assertIn(CATEGORY_METHODOLOGICAL, categories_found)
            self.assertIn(CATEGORY_INTERPRETATION, categories_found)
            self.assertIn(CATEGORY_HYPOTHESIS, categories_found)
            self.assertIn(CATEGORY_LIMITATION, categories_found)

            for claim in res.claims:
                # Exact verbatim character-offset grounding check
                self.assertEqual(claim.provenance.paper_id, "robotics_2026")
                self.assertEqual(claim.provenance.source_file, "robotics_paper.txt")
                self.assertEqual(claim.provenance.source_sha256, expected_sha)
                self.assertIsNotNone(claim.provenance.char_start)
                self.assertIsNotNone(claim.provenance.char_end)
                sliced = raw_source[
                    claim.provenance.char_start : claim.provenance.char_end
                ]
                self.assertEqual(sliced, claim.verbatim_text)

                # Phase 4 invariant: never verified/true/false/contradicted
                self.assertEqual(
                    claim.verification_status, VERIFICATION_STATUS_NOT_VERIFIED
                )
                self.assertNotIn("Smith et al.", claim.verbatim_text)

                # Interpretations and hypotheses must never become empirical findings
                if "suggest that" in claim.verbatim_text.lower():
                    self.assertEqual(claim.category, CATEGORY_INTERPRETATION)
                if "we hypothesize" in claim.verbatim_text.lower():
                    self.assertEqual(claim.category, CATEGORY_HYPOTHESIS)

            # Check evidence_reference_status separation
            ref_claims = [
                c
                for c in res.claims
                if "Table 2" in c.verbatim_text
            ]
            self.assertEqual(len(ref_claims), 1)
            self.assertEqual(
                ref_claims[0].evidence_reference_status, EVIDENCE_REF_IDENTIFIED
            )
            ref_ids = {r.identifier for r in ref_claims[0].supporting_references}
            self.assertIn("Table 2", ref_ids)
            self.assertIn("Figure 3A", ref_ids)

            no_ref_claims = [
                c
                for c in res.claims
                if c.evidence_reference_status == EVIDENCE_REF_NONE_YET
            ]
            self.assertGreaterEqual(len(no_ref_claims), 1)

    def test_pdf_page_numbers_captions_and_unsectioned_uncertainty(self) -> None:
        page1 = (
            "Continuous Science Letter Layout\n"
            "Mutational profiling detected somatic alterations in 82.5% (N = 120, P = 0.002) of tumors.\n"
        )
        page2 = (
            "Figure 2B. Kaplan-Meier analysis demonstrated median survival was 28.4 months (P < 0.001).\n"
        )

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            pdf_path = tmp_dir / "unsectioned_letter.pdf"
            _write_multi_page_pdf(pdf_path, [page1, page2])

            read_res = read_document(
                pdf_path,
                paper_id="letter_01",
            )
            claims_res = extract_claims_from_read_result(read_res)

            self.assertGreaterEqual(len(claims_res.claims), 2)
            p1_claims = [
                c for c in claims_res.claims if c.provenance.page_number == 1
            ]
            p2_claims = [
                c for c in claims_res.claims if c.provenance.page_number == 2
            ]
            self.assertGreaterEqual(len(p1_claims), 1)
            self.assertGreaterEqual(len(p2_claims), 1)

            # Page 1 has no explicit section heading -> unsectioned_body + explicit uncertainty
            self.assertEqual(p1_claims[0].provenance.section, SECTION_UNSECTIONED)
            self.assertTrue(p1_claims[0].is_ambiguous)
            self.assertIn(
                "missing_explicit_section_heading",
                p1_claims[0].uncertainty_reasons,
            )
            p1_text = read_res.pages[0].text
            self.assertEqual(
                p1_text[
                    p1_claims[0].provenance.char_start : p1_claims[0].provenance.char_end
                ],
                p1_claims[0].verbatim_text,
            )

            # Page 2 Figure 2B caption
            self.assertEqual(p2_claims[0].provenance.section, SECTION_FIGURE_CAPTION)
            self.assertEqual(p2_claims[0].provenance.table_or_figure_id, "Figure 2B")
            self.assertEqual(
                p2_claims[0].evidence_reference_status, EVIDENCE_REF_IDENTIFIED
            )


class TestClaimExtractorTablesCorrectionsAndGuards(unittest.TestCase):
    """Tests large dataset indexing, corrections, JSON schema, and ungrounded rejection."""

    def test_large_dataset_creates_searchable_reference_without_row_flooding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            xlsx_path = tmp_dir / "supplementary_tables.xlsx"

            wb = openpyxl.Workbook()
            ws_small = wb.active
            ws_small.title = "Table S1"
            ws_small.append(["Cohort", "c_statistic", "p_value"])
            ws_small.append(["Baseline", 0.71, 0.02])
            ws_small.append(["Combined", 0.89, 0.0001])

            ws_large = wb.create_sheet("Table S2")
            ws_large.append(["Table S2. Raw gene-level measurements across 300 genes.", None, None])
            ws_large.append(["Gene", "p_value", "fold_change"])
            for idx in range(1, 301):
                ws_large.append([f"GENE_{idx:04d}", 0.01, 1.5])

            wb.save(xlsx_path)
            wb.close()

            res = extract_claims_from_file(
                xlsx_path,
                paper_id="study_tables",
                config=ClaimExtractionConfig(
                    project_root=tmp_dir,
                    max_summary_table_rows=20,
                    reader_max_rows_per_table=50,
                ),
            )

            # Both worksheets are indexed as SearchableDatasetReference records
            self.assertEqual(len(res.dataset_references), 2)
            refs_by_sheet = {
                d.worksheet_or_object: d for d in res.dataset_references
            }

            small_ref = refs_by_sheet["Table S1"]
            self.assertFalse(small_ref.is_large_dataset)
            self.assertEqual(small_ref.columns, ["Cohort", "c_statistic", "p_value"])
            self.assertEqual(small_ref.row_range, (2, 3))

            large_ref = refs_by_sheet["Table S2"]
            self.assertTrue(large_ref.is_large_dataset)
            self.assertEqual(
                large_ref.columns, ["Gene", "p_value", "fold_change"]
            )
            self.assertEqual(
                large_ref.retrieval_descriptor["method"],
                "iter_xlsx_sheet_rows",
            )
            self.assertEqual(
                large_ref.retrieval_descriptor["sheet_name"],
                "Table S2",
            )

            # Small summary sheet produces 2 row claims; 300-row sheet produces 0 row claims!
            s1_claims = [
                c
                for c in res.claims
                if c.provenance.worksheet_name == "Table S1"
            ]
            s2_claims = [
                c
                for c in res.claims
                if c.provenance.worksheet_name == "Table S2"
            ]
            self.assertEqual(len(s1_claims), 2)
            self.assertEqual(s1_claims[0].provenance.row_number, 2)
            self.assertEqual(len(s2_claims), 0)

    def test_correction_notice_and_incomplete_documents(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            supplements_dir = (
                tmp_dir
                / "Data"
                / "AI_Robotix_Hackathon_Papers"
                / "01_Test_Paper"
                / "supplements"
            )
            supplements_dir.mkdir(parents=True)
            corr_pdf = supplements_dir / "author_correction.pdf"
            _write_multi_page_pdf(
                corr_pdf,
                [
                    "CORRECTION\n"
                    "In Table 2, the value under Published P Value should read 0.00046 instead of 0.046.\n"
                    "In Figure 1A, the curves are incorrect relative to the y axis.\n"
                ],
            )

            res = extract_claims_from_file(
                corr_pdf,
                config=ClaimExtractionConfig(project_root=tmp_dir),
            )
            self.assertEqual(len(res.claims), 2)
            for claim in res.claims:
                self.assertEqual(claim.category, CATEGORY_LIMITATION)
                self.assertEqual(claim.provenance.section, SECTION_CORRECTION)
                self.assertEqual(
                    claim.evidence_reference_status, EVIDENCE_REF_IDENTIFIED
                )

            # Missing/failed DocumentReadResult never crashes
            missing_res = extract_claims_from_file(
                tmp_dir / "nonexistent.pdf",
                config=ClaimExtractionConfig(project_root=tmp_dir),
            )
            self.assertEqual(missing_res.claims, [])
            self.assertGreaterEqual(len(missing_res.warnings), 1)

    def test_ungrounded_candidate_and_forbidden_verdict_rejection(self) -> None:
        class _MockFutureLLMBackend:
            backend_name = "mock_gemini_adapter"

            def extract_candidates(
                self,
                segments: list[DocumentSegment],
                config: ClaimExtractionConfig,
                unreliable_out: list[UnreliableSpanRecord] | None = None,
            ) -> list[CandidateClaim]:
                seg = segments[0]
                return [
                    # 1. Valid verbatim grounded claim
                    CandidateClaim(
                        segment=seg,
                        verbatim_text="Treatment reduced mortality by 14.0% (P = 0.03).",
                        category=CATEGORY_PRIMARY_FINDING,
                        confidence=0.90,
                    ),
                    # 2. Strengthened/invented quote NOT verbatim in source -> MUST BE REJECTED
                    CandidateClaim(
                        segment=seg,
                        verbatim_text="Treatment cured mortality by 50.0% (P = 0.0001).",
                        category=CATEGORY_PRIMARY_FINDING,
                        confidence=0.95,
                    ),
                    # 3. Forbidden Phase 4 judgment verdict -> MUST BE REJECTED
                    CandidateClaim(
                        segment=seg,
                        verbatim_text="Treatment reduced mortality by 14.0% (P = 0.03).",
                        category=CATEGORY_PRIMARY_FINDING,
                        confidence=0.90,
                        verification_status="verified",
                    ),
                ]

        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            doc_path = tmp_dir / "trial.txt"
            doc_path.write_text(
                "Results\nTreatment reduced mortality by 14.0% (P = 0.03).\n",
                encoding="utf-8",
            )

            res = extract_claims_from_file(
                doc_path,
                config=ClaimExtractionConfig(
                    project_root=tmp_dir,
                    include_documentation_files=True,
                ),
                backend=_MockFutureLLMBackend(),
            )

            self.assertEqual(len(res.claims), 1)
            self.assertEqual(res.claims[0].extractor_backend, "mock_gemini_adapter")
            self.assertEqual(len(res.rejected_candidates), 2)
            reasons = {r.reason for r in res.rejected_candidates}
            self.assertIn("ungrounded_or_altered_source_text", reasons)
            self.assertTrue(
                any("forbidden_phase4_verification_judgment" in r for r in reasons)
            )

        # Direct ScientificClaim instantiation also blocks forbidden verdicts
        for forbidden in FORBIDDEN_PHASE4_VERDICTS:
            with self.assertRaises(ValueError):
                ScientificClaim(
                    claim_id="test::1",
                    category=CATEGORY_PRIMARY_FINDING,
                    verbatim_text="Sample claim.",
                    display_excerpt="Sample claim.",
                    provenance=ClaimProvenance(
                        paper_id="p1",
                        source_file="paper.pdf",
                        source_sha256=None,
                        document_role="main_document",
                        section="results",
                    ),
                    evidence_reference_status=EVIDENCE_REF_NONE_YET,
                    verification_status=forbidden,
                )

        # Verify Gemini JSON schema export includes all valid categories
        schema_enum = GEMINI_CLAIM_RESPONSE_SCHEMA["properties"]["claims"]["items"][
            "properties"
        ]["category"]["enum"]
        self.assertIn(CATEGORY_HYPOTHESIS, schema_enum)
        self.assertIn(CATEGORY_INTERPRETATION, schema_enum)


@unittest.skipUnless(
    (_PROJECT_ROOT_FOR_CORPUS / _PAPERS_DIR_FOR_CORPUS).is_dir(),
    "CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers "
    "(not distributed with the repository)",
)
class TestClaimExtractorStarterCollection(unittest.TestCase):
    """Runs Phase 4 across all five starter papers and verifies file immutability."""

    def test_five_starter_papers_coverage_json_serialization_and_sha256_integrity(
        self,
    ) -> None:
        papers_dir = DEFAULT_PROJECT_ROOT / DEFAULT_PAPERS_REL_DIR
        before_snapshot = _snapshot_directory(papers_dir)

        report = extract_claims_for_collection()
        summary = report.summary()

        with tempfile.TemporaryDirectory() as tmp_str:
            out_json = Path(tmp_str) / "claims_report.json"
            save_claims_report(report, out_json)
            loaded = json.loads(out_json.read_text(encoding="utf-8"))

        after_snapshot = _snapshot_directory(papers_dir)

        # Zero modification of original research files
        self.assertEqual(before_snapshot, after_snapshot)

        # All 5 starter papers covered with claims and searchable dataset references
        self.assertEqual(summary["total_papers"], 5)
        self.assertEqual(loaded["summary"]["total_papers"], 5)
        self.assertGreater(summary["total_claims"], 100)
        self.assertEqual(summary["total_dataset_references"], 53)

        for paper_res in report.papers:
            p_sum = paper_res.summary()
            self.assertGreater(
                p_sum["claim_count"],
                0,
                f"Expected claims for {paper_res.paper_id}",
            )
            self.assertGreater(
                p_sum["dataset_reference_count"],
                0,
                f"Expected dataset references for {paper_res.paper_id}",
            )
            for claim in paper_res.claims:
                self.assertEqual(
                    claim.verification_status, VERIFICATION_STATUS_NOT_VERIFIED
                )
                self.assertIsNotNone(claim.provenance.source_sha256)


if __name__ == "__main__":
    unittest.main()
