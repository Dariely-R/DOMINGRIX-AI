"""Automated unit and end-to-end regression tests for ``src.evidence_verifier`` (Phase 5)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from src.claim_extractor import (
    ClaimExtractionConfig,
    ClaimProvenance,
    PaperClaimsResult,
    ScientificClaim,
    extract_claims_for_paper,
    extract_claims_from_file,
)
from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
    build_document_inventory,
)
from src.evidence_verifier import (
    AtomicClaimUnit,
    AtomicVerificationResult,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MODERATE,
    ConfidenceAssessment,
    DISCREPANCY_PUBLISHED_REPORTING,
    DISCREPANCY_SOURCE_DATA,
    EVIDENCE_DIRECT,
    EVIDENCE_INDIRECT,
    EVIDENCE_NONE,
    EXEC_EXECUTED_ON_DATA,
    EXEC_TABLE_CROSS_CHECKED,
    EvidenceProvenance,
    GAP_AMBIGUOUS_OR_OCR_CORRUPTED,
    GAP_PARTIAL_COMPOUND_VERIFICATION,
    GAP_PROSE_REPETITION_ONLY,
    GAP_RELATED_TABLE_LACKS_VARIABLES,
    ORIGIN_AUTHOR_PROCESSED_DATA,
    ORIGIN_ORIGINAL_UNDERLYING_DATA,
    ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    SCOPE_AUTHOR_PROCESSED_DATA,
    SCOPE_INDEPENDENT_RAW_DATA,
    SCOPE_PUBLISHED_REPORT_CONSISTENCY,
    SCOPE_UNVERIFIED,
    SOURCE_TYPE_MANUSCRIPT_NARRATIVE,
    SOURCE_TYPE_STRUCTURED_EVIDENCE,
    VALID_FINAL_VERDICTS,
    VERDICT_CANNOT_BE_ASSESSED,
    VERDICT_CONTRADICTED,
    VERDICT_VERIFIED,
    VerificationConfig,
    save_verification_report,
    verify_collection,
    verify_paper,
)


def _snapshot_directory(target_dir: Path) -> dict[str, tuple[int, int, str]]:
    snapshot: dict[str, tuple[int, int, str]] = {}
    for path in sorted(target_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(target_dir).as_posix()
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[rel] = (stat.st_size, stat.st_mtime_ns, digest)
    return snapshot


class TestEvidenceVerifierInvariantsAndRefinements(unittest.TestCase):
    """Tests confidence representation, origin/scope guards, decomposition, and conservative rules."""

    def test_explainable_confidence_has_no_numeric_score_and_enforces_origin_caps(
        self,
    ) -> None:
        conf = ConfidenceAssessment(
            level=CONFIDENCE_MODERATE,
            highest_evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_TABLE_CROSS_CHECKED,
            rationale_factors=["Checked against published table extract."],
            limiting_factors=["Raw primary data unavailable."],
        )
        as_dict = conf.to_dict()
        self.assertNotIn("score", as_dict)
        self.assertNotIn("confidence_score", as_dict)
        self.assertEqual(as_dict["level"], CONFIDENCE_MODERATE)

        # Published table extract can NEVER receive 'high' confidence on a Verified result
        pub_ev = EvidenceProvenance(
            paper_id="p1",
            source_file="table_1_extract.csv",
            source_sha256="abc",
            document_role="data",
            source_type=SOURCE_TYPE_STRUCTURED_EVIDENCE,
            evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            origin_classification_basis="test",
        )
        unit = AtomicClaimUnit(
            unit_id="p1::CLM-1::U01",
            parent_claim_id="p1::CLM-1",
            verbatim_clause="Sample metric was 0.85.",
            parent_relative_char_span=(0, 23),
            assertion_modality="quantitative",
        )
        invalid_high_conf = ConfidenceAssessment(
            level=CONFIDENCE_HIGH,
            highest_evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_TABLE_CROSS_CHECKED,
        )
        with self.assertRaises(ValueError):
            AtomicVerificationResult(
                unit=unit,
                verdict=VERDICT_VERIFIED,
                verification_scope=SCOPE_PUBLISHED_REPORT_CONSISTENCY,
                evidence_strength=EVIDENCE_DIRECT,
                confidence=invalid_high_conf,
                matched_evidence=[pub_ev],
                reasoning="Should fail confidence cap.",
            )

    def test_evidence_origin_tiers_prevent_overstated_verification_scope(self) -> None:
        unit = AtomicClaimUnit(
            unit_id="p1::CLM-1::U01",
            parent_claim_id="p1::CLM-1",
            verbatim_clause="Accuracy reached 94.0%.",
            parent_relative_char_span=(0, 23),
            assertion_modality="quantitative",
        )
        pub_ev = EvidenceProvenance(
            paper_id="p1",
            source_file="table_extract.csv",
            source_sha256="111",
            document_role="data",
            source_type=SOURCE_TYPE_STRUCTURED_EVIDENCE,
            evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            origin_classification_basis="manifest",
        )
        proc_ev = EvidenceProvenance(
            paper_id="p1",
            source_file="processed_workbook.xlsx",
            source_sha256="222",
            document_role="data",
            source_type=SOURCE_TYPE_STRUCTURED_EVIDENCE,
            evidence_origin=ORIGIN_AUTHOR_PROCESSED_DATA,
            origin_classification_basis="manifest",
        )
        narrative_ev = EvidenceProvenance(
            paper_id="p1",
            source_file="paper.pdf",
            source_sha256="333",
            document_role="main_document",
            source_type=SOURCE_TYPE_MANUSCRIPT_NARRATIVE,
            evidence_origin=None,
            origin_classification_basis="prose",
        )

        # 1. Manuscript narrative cannot carry a structured evidence_origin
        with self.assertRaises(ValueError):
            EvidenceProvenance(
                paper_id="p1",
                source_file="paper.pdf",
                source_sha256="333",
                document_role="main_document",
                source_type=SOURCE_TYPE_MANUSCRIPT_NARRATIVE,
                evidence_origin=ORIGIN_ORIGINAL_UNDERLYING_DATA,
                origin_classification_basis="invalid",
            )

        # 2. Published table extract cannot claim author_processed or independent_raw_data scope
        mod_conf = ConfidenceAssessment(
            level=CONFIDENCE_MODERATE,
            highest_evidence_origin=ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_TABLE_CROSS_CHECKED,
        )
        for overstated_scope in (SCOPE_AUTHOR_PROCESSED_DATA, SCOPE_INDEPENDENT_RAW_DATA):
            with self.assertRaises(ValueError):
                AtomicVerificationResult(
                    unit=unit,
                    verdict=VERDICT_VERIFIED,
                    verification_scope=overstated_scope,
                    evidence_strength=EVIDENCE_DIRECT,
                    confidence=mod_conf,
                    matched_evidence=[pub_ev],
                    reasoning="Overstated scope must fail.",
                )

        # 3. Author-processed data cannot claim independent_raw_data_verification scope
        proc_conf = ConfidenceAssessment(
            level=CONFIDENCE_HIGH,
            highest_evidence_origin=ORIGIN_AUTHOR_PROCESSED_DATA,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_EXECUTED_ON_DATA,
        )
        with self.assertRaises(ValueError):
            AtomicVerificationResult(
                unit=unit,
                verdict=VERDICT_VERIFIED,
                verification_scope=SCOPE_INDEPENDENT_RAW_DATA,
                evidence_strength=EVIDENCE_DIRECT,
                confidence=proc_conf,
                matched_evidence=[proc_ev],
                reasoning="Overstated raw scope on processed data must fail.",
            )

        # 4. Manuscript narrative alone can never produce Verified
        low_conf = ConfidenceAssessment(
            level=CONFIDENCE_LOW,
            highest_evidence_origin=None,
            evidence_strength=EVIDENCE_NONE,
            execution_status=EXEC_TABLE_CROSS_CHECKED,
        )
        with self.assertRaises(ValueError):
            AtomicVerificationResult(
                unit=unit,
                verdict=VERDICT_VERIFIED,
                verification_scope=SCOPE_PUBLISHED_REPORT_CONSISTENCY,
                evidence_strength=EVIDENCE_DIRECT,
                confidence=low_conf,
                matched_evidence=[narrative_ev],
                reasoning="Narrative prose cannot verify.",
            )

    def test_raw_underlying_data_origin_and_atomic_subclaim_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            # Raw observation-level trial dataset (original_underlying_data)
            raw_csv = tmp_dir / "raw_trials.csv"
            lines = ["trial_id,controller,grasp_succeeded"]
            for idx in range(1, 21):
                lines.append(f"T_{idx:03d},TactilePolicy,{'Yes' if idx <= 18 else 'No'}")
            raw_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

            prose_txt = tmp_dir / "study.txt"
            prose_txt.write_text(
                "Results\n"
                "We found that grasp recovery succeeded in 18 (90%) of these 20 trials, "
                "and we observed that energy consumption decreased by 34% in hardware endurance tests.\n"
                "We found that grasp recovery succeeded in 15 (75%) of these 20 trials, "
                "and latency remained stable.\n",
                encoding="utf-8",
            )

            claim_cfg = ClaimExtractionConfig(
                project_root=tmp_dir,
                include_documentation_files=True,
                include_tabular_summary_claims=False,
            )
            doc_data = extract_claims_from_file(
                raw_csv, paper_id="robotics_raw", config=claim_cfg
            )
            doc_prose = extract_claims_from_file(
                prose_txt, paper_id="robotics_raw", config=claim_cfg
            )
            paper_claims = PaperClaimsResult(
                paper_id="robotics_raw",
                documents=[doc_data, doc_prose],
            )

            report = verify_paper(
                paper_claims,
                config=VerificationConfig(project_root=tmp_dir),
            )
            self.assertEqual(
                report.dataset_origins["raw_trials.csv"],
                ORIGIN_ORIGINAL_UNDERLYING_DATA,
            )
            self.assertEqual(len(report.results), 2)

            # Claim 1: Unit 1 Verified against raw_trials.csv (18/20 = 90%, original_underlying_data -> independent_raw_data_verification),
            # Unit 2 Cannot be assessed (energy consumption not in raw_trials.csv) -> parent Cannot be assessed,
            # while verified_subclaim_ids preserves Unit 1!
            res1 = report.results[0]
            self.assertTrue(res1.is_decomposed)
            self.assertEqual(res1.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                res1.assessment_gap_reason, GAP_PARTIAL_COMPOUND_VERIFICATION
            )
            self.assertEqual(len(res1.verified_subclaim_ids), 1)
            self.assertEqual(res1.atomic_results[0].verdict, VERDICT_VERIFIED)
            self.assertEqual(
                res1.atomic_results[0].verification_scope,
                SCOPE_INDEPENDENT_RAW_DATA,
            )
            self.assertEqual(
                res1.atomic_results[0].confidence.level, CONFIDENCE_HIGH
            )
            self.assertEqual(
                res1.atomic_results[1].verdict, VERDICT_CANNOT_BE_ASSESSED
            )

            # Claim 2: Unit 1 claims 15 (75%) of 20 trials, actively contradicted by 18/20 (90%) -> Contradicted!
            res2 = report.results[1]
            self.assertEqual(res2.verdict, VERDICT_CONTRADICTED)
            self.assertIn(DISCREPANCY_SOURCE_DATA, res2.discrepancy_categories)
            self.assertEqual(len(res2.contradicted_subclaim_ids), 1)

    def test_prose_repetition_related_table_and_ocr_conservative_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            # Table has cohort counts only, NOT biomarker fold-change
            partial_csv = tmp_dir / "table_1_cohort.csv"
            partial_csv.write_text(
                "group,sample_count\nControl,50\nTreated,50\n",
                encoding="utf-8",
            )
            paper_txt = tmp_dir / "manuscript.txt"
            paper_txt.write_text(
                "Abstract\n"
                "Serum cytokine concentration increased by 42.5% after treatment.\n\n"
                "Results\n"
                "Serum cytokine concentration increased by 42.5% after treatment.\n"
                "As shown in Table 1, we found that serum cytokine levels increased 3.4-fold (P = 0.002).\n",
                encoding="utf-8",
            )

            claim_cfg = ClaimExtractionConfig(
                project_root=tmp_dir,
                include_documentation_files=True,
                include_tabular_summary_claims=False,
            )
            p_claims = PaperClaimsResult(
                paper_id="guards_test",
                documents=[
                    extract_claims_from_file(
                        partial_csv, paper_id="guards_test", config=claim_cfg
                    ),
                    extract_claims_from_file(
                        paper_txt, paper_id="guards_test", config=claim_cfg
                    ),
                ],
            )

            ver_rep = verify_paper(
                p_claims, config=VerificationConfig(project_root=tmp_dir)
            )

            # Abstract & Results prose echoes must NEVER verify each other
            echo_results = [
                r
                for r in ver_rep.results
                if "42.5%" in r.verbatim_claim_text
            ]
            self.assertGreaterEqual(len(echo_results), 2)
            for r in echo_results:
                self.assertEqual(r.verdict, VERDICT_CANNOT_BE_ASSESSED)
                self.assertEqual(
                    r.assessment_gap_reason, GAP_PROSE_REPETITION_ONLY
                )

            # Claim citing Table 1 when Table 1 lacks fold-change -> indirect_evidence + Cannot be assessed
            table1_res = [
                r
                for r in ver_rep.results
                if "Table 1" in r.verbatim_claim_text
            ][0]
            self.assertEqual(table1_res.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(table1_res.evidence_strength, EVIDENCE_INDIRECT)
            self.assertEqual(
                table1_res.assessment_gap_reason,
                GAP_RELATED_TABLE_LACKS_VARIABLES,
            )

            # OCR-corrupted claim with apparent numeric discrepancy must resolve to Cannot be assessed, NOT Contradicted
            table_acc = tmp_dir / "table_2_metrics.csv"
            table_acc.write_text(
                "model,accuracy_pct\nBaselineModel,88.0\n",
                encoding="utf-8",
            )
            ds_doc = extract_claims_from_file(
                table_acc, paper_id="ocr_test", config=claim_cfg
            )
            ocr_claim = ScientificClaim(
                claim_id="ocr_test::CLM-0001",
                category="primary_finding",
                verbatim_text="BaselineModel achieved accuracy of 81.0% inmergedOCRtokens.",
                display_excerpt="BaselineModel achieved accuracy of 81.0% inmergedOCRtokens.",
                provenance=ClaimProvenance(
                    paper_id="ocr_test",
                    source_file="manuscript.pdf",
                    source_sha256="abc",
                    document_role="main_document",
                    section="results",
                    page_number=1,
                ),
                evidence_reference_status="no_evidence_references_identified",
                is_ambiguous=True,
                uncertainty_reasons=["pdf_token_concatenation_artifact"],
            )
            ds_doc.claims.append(ocr_claim)
            ocr_rep = verify_paper(
                PaperClaimsResult(paper_id="ocr_test", documents=[ds_doc]),
                config=VerificationConfig(project_root=tmp_dir),
            )
            ocr_ver = [
                r
                for r in ocr_rep.results
                if r.claim_id == "ocr_test::CLM-0001"
            ][0]
            self.assertEqual(ocr_ver.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                ocr_ver.assessment_gap_reason, GAP_AMBIGUOUS_OR_OCR_CORRUPTED
            )
            self.assertEqual(ocr_ver.confidence.level, CONFIDENCE_LOW)


class TestEvidenceVerifierFiveStarterPapersEndToEnd(unittest.TestCase):
    """End-to-end assertions for specific values, origins, calculations, and SHA-256 immutability."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.papers_dir = DEFAULT_PROJECT_ROOT / DEFAULT_PAPERS_REL_DIR
        cls.before_snapshot = _snapshot_directory(cls.papers_dir)
        cls.report = verify_collection()
        cls.after_snapshot = _snapshot_directory(cls.papers_dir)
        cls.papers_by_id = {p.paper_id: p for p in cls.report.papers}

    def test_zero_original_files_modified_and_strict_json_serialization(self) -> None:
        self.assertEqual(self.before_snapshot, self.after_snapshot)
        self.assertEqual(len(self.report.papers), 5)

        with tempfile.TemporaryDirectory() as tmp_str:
            out_path = Path(tmp_str) / "evidence_verification.json"
            save_verification_report(self.report, out_path)
            loaded = json.loads(out_path.read_text(encoding="utf-8"))

        self.assertEqual(loaded["summary"]["total_papers"], 5)
        for paper in self.report.papers:
            for res in paper.results:
                self.assertIn(res.verdict, VALID_FINAL_VERDICTS)
                self.assertNotIn("score", res.confidence.to_dict())

    def test_paper_01_meigs_2008_specific_calculations_origins_and_decomposition(
        self,
    ) -> None:
        p1 = self.papers_by_id["01_Meigs_2008_Type_2_Diabetes"]
        by_id = {r.claim_id: r for r in p1.results}

        # 1. Figure 1B cohort partition & percentages: 605 + 1562 + 267 = 2434 (24.9%, 64.2%, 11.0%)
        clm_27 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0027"]
        self.assertEqual(clm_27.verdict, VERDICT_VERIFIED)
        self.assertEqual(
            clm_27.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        self.assertEqual(clm_27.confidence.level, CONFIDENCE_MODERATE)
        self.assertEqual(
            clm_27.matched_evidence[0].source_file,
            "Data/AI_Robotix_Hackathon_Papers/01_Meigs_2008_Type_2_Diabetes/data/figure_1b_diabetes_incidence_counts.csv",
        )
        self.assertEqual(
            clm_27.matched_evidence[0].evidence_origin,
            ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
        )
        self.assertEqual(
            clm_27.checks[0].observed_or_computed_value["sum_participants"],
            2434,
        )
        self.assertEqual(
            clm_27.checks[0].observed_or_computed_value["computed_percentages"],
            [24.86, 64.17, 10.97],
        )

        # 2. Compound claim CLM-0022: Unit 1 (sex-adjusted C-statistic 0.534 -> 0.581, P=0.01) Verified,
        # Unit 2 (relative IDI 12%) Cannot be assessed -> preserved in verified_subclaim_ids!
        clm_22 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0022"]
        self.assertTrue(clm_22.is_decomposed)
        self.assertEqual(clm_22.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertIn(
            "01_Meigs_2008_Type_2_Diabetes::CLM-0022::U01",
            clm_22.verified_subclaim_ids,
        )
        u1 = clm_22.atomic_results[0]
        self.assertEqual(u1.verdict, VERDICT_VERIFIED)
        self.assertEqual(
            u1.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        self.assertTrue(
            any(c.modality == "qualitative" and c.passed for c in u1.checks)
        )

    def test_paper_02_cohen_2018_author_workbook_streaming_concordance(self) -> None:
        p2 = self.papers_by_id["02_Cohen_2018_CancerSEEK"]
        by_id = {r.claim_id: r for r in p2.results}

        # CLM-0035: "138 (90%) of these 153 cases (table S7)" streamed from author workbook
        clm_35 = by_id["02_Cohen_2018_CancerSEEK::CLM-0035"]
        self.assertEqual(clm_35.verdict, VERDICT_VERIFIED)
        self.assertEqual(
            clm_35.verification_scope, SCOPE_AUTHOR_PROCESSED_DATA
        )
        self.assertEqual(clm_35.confidence.level, CONFIDENCE_HIGH)
        ev = clm_35.matched_evidence[0]
        self.assertEqual(
            ev.source_file,
            "Data/AI_Robotix_Hackathon_Papers/02_Cohen_2018_CancerSEEK/data/supplementary_tables_S1_to_S11.xlsx",
        )
        self.assertEqual(ev.worksheet_or_object, "Table S7")
        self.assertEqual(ev.evidence_origin, ORIGIN_AUTHOR_PROCESSED_DATA)
        obs = clm_35.checks[0].observed_or_computed_value
        self.assertEqual(obs["total_rows"], 153)
        self.assertEqual(obs["positive_rows"], 138)
        self.assertAlmostEqual(obs["computed_pct"], 90.2, places=1)

    def test_paper_03_strittmatter_1993_denominator_separation_and_simplex_sums(
        self,
    ) -> None:
        p3 = self.papers_by_id["03_Strittmatter_1993_APOE_Alzheimers"]
        by_id = {r.claim_id: r for r in p3.results}

        # CLM-0012: 30 one-per-family cases (0.50) vs 91 controls (0.16);
        # carries 'low' confidence due to 1993 PDF OCR token concatenation artifact,
        # while recording Z=2.44 pedigree limitation.
        clm_12 = by_id["03_Strittmatter_1993_APOE_Alzheimers::CLM-0012"]
        self.assertEqual(clm_12.verdict, VERDICT_VERIFIED)
        self.assertEqual(
            clm_12.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        self.assertEqual(clm_12.confidence.level, CONFIDENCE_LOW)
        self.assertIn("pdf_token_concatenation_artifact", clm_12.uncertainty_flags)
        self.assertTrue(
            clm_12.matched_evidence[0].source_file.endswith(
                "reported_e4_frequency_one_patient_per_family.csv"
            )
        )
        self.assertEqual(
            clm_12.checks[0].observed_or_computed_value,
            {"cases": (30, 0.5), "controls": (91, 0.16)},
        )
        self.assertTrue(
            any("2.44" in lim for lim in clm_12.limitations_and_assumptions)
        )

        # CLM-0005: Clean CSV Table 1 E4 allele row simplex check -> 'moderate' confidence cap
        clm_05 = by_id["03_Strittmatter_1993_APOE_Alzheimers::CLM-0005"]
        self.assertEqual(clm_05.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_05.confidence.level, CONFIDENCE_MODERATE)
        self.assertEqual(len(clm_05.checks), 3)
        self.assertEqual(
            [c.observed_or_computed_value for c in clm_05.checks],
            [1.0, 0.99, 1.0],
        )

    def test_paper_04_parsons_2008_rda_cross_check_and_superlative_ranking(
        self,
    ) -> None:
        p4 = self.papers_by_id["04_Parsons_2008_Glioblastoma"]
        by_id = {r.claim_id: r for r in p4.results}

        # CLM-0003: CDKN2A 11/22 deletions = 50% cross-checked directly against ParsonsGBM08.rda (GeneAlterGBM)
        clm_03 = by_id["04_Parsons_2008_Glioblastoma::CLM-0003"]
        self.assertEqual(clm_03.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_03.verification_scope, SCOPE_AUTHOR_PROCESSED_DATA)
        self.assertEqual(clm_03.confidence.level, CONFIDENCE_HIGH)
        rda_evs = [
            ev
            for ev in clm_03.matched_evidence
            if ev.source_file.endswith("ParsonsGBM08.rda")
        ]
        self.assertEqual(len(rda_evs), 1)
        self.assertEqual(rda_evs[0].worksheet_or_object, "GeneAlterGBM")
        self.assertEqual(rda_evs[0].evidence_origin, ORIGIN_AUTHOR_PROCESSED_DATA)
        del_chk = [
            c
            for c in clm_03.checks
            if "deletion_tumor_count=11/22" in c.claimed_expression
            and c.check_type == "cross_dataset_discovery_screen_count"
        ][0]
        self.assertEqual(del_chk.observed_or_computed_value, 11)

        # CLM-0011: PIK3CA 10/105 = 9.52% -> 10% (integer half-ULP rounding check)
        clm_11 = by_id["04_Parsons_2008_Glioblastoma::CLM-0011"]
        self.assertEqual(clm_11.verdict, VERDICT_VERIFIED)

        # CLM-0034: Qualitative superlative ("most frequently altered were CDKN2A (altered in 50% of GBMs)...")
        clm_34 = by_id["04_Parsons_2008_Glioblastoma::CLM-0034"]
        self.assertEqual(clm_34.verdict, VERDICT_VERIFIED)
        self.assertEqual(
            clm_34.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        sup_chk = [
            c for c in clm_34.checks if c.check_type == "superlative_ranking_check"
        ][0]
        self.assertEqual(sup_chk.modality, "qualitative")
        self.assertEqual(
            sup_chk.observed_or_computed_value,
            {"top_gene": "CDKN2A", "observed_pct": 50.0, "table_max_pct": 50.0},
        )

    def test_paper_05_mathys_2019_subject_streaming_bonferroni_and_correction(
        self,
    ) -> None:
        p5 = self.papers_by_id["05_Mathys_2019_Alzheimers_Single_Cell"]
        by_id = {r.claim_id: r for r in p5.results}

        # 1. CLM-0040: "Phenotypic clustering of 48 individuals" streamed from supplementary_table_01.xlsx (sheet S1)
        clm_40 = by_id["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0040"]
        self.assertEqual(clm_40.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_40.verification_scope, SCOPE_AUTHOR_PROCESSED_DATA)
        self.assertEqual(clm_40.confidence.level, CONFIDENCE_HIGH)
        self.assertEqual(clm_40.matched_evidence[0].worksheet_or_object, "S1")
        self.assertEqual(clm_40.checks[0].observed_or_computed_value, 48)

        # 2. CLM-0001: Ex cell-type Bonferroni p-value recomputation (m=6 cell types)
        clm_01 = by_id["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0001"]
        self.assertEqual(clm_01.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_01.verification_scope, SCOPE_AUTHOR_PROCESSED_DATA)
        self.assertEqual(
            clm_01.checks[0].check_type, "multiple_comparison_bonferroni_check"
        )
        self.assertAlmostEqual(
            clm_01.checks[0].observed_or_computed_value,
            4.49704265151444e-24,
            places=30,
        )

        # 3. Author correction claims carry 'correction_notice' source_type and conservative unassessed status
        corr_results = [
            r
            for r in p5.results
            if r.claim_provenance.document_role == "correction"
        ]
        self.assertEqual(len(corr_results), 3)
        for cr in corr_results:
            self.assertEqual(cr.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                cr.matched_evidence[0].source_type, "correction_notice"
            )
            self.assertEqual(
                cr.matched_evidence[0].evidence_origin,
                ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
            )


if __name__ == "__main__":
    unittest.main()
