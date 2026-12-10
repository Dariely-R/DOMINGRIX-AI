"""Stage 1 reliability-hardened unit and end-to-end tests for ``src.evidence_verifier``."""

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
    SearchableDatasetReference,
    SupportingReference,
    extract_claims_from_file,
)
from src.document_inventory import (
    DEFAULT_PAPERS_REL_DIR,
    DEFAULT_PROJECT_ROOT,
)
from src.evidence_verifier import (
    AtomicClaimUnit,
    AtomicVerificationResult,
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    CONFIDENCE_MODERATE,
    ConfidenceAssessment,
    DEFAULT_PROFILES_REL_PATH,
    DISCREPANCY_INCONSISTENT_UNEXPLAINED,
    DISCREPANCY_PUBLISHED_REPORTING,
    DISCREPANCY_SOURCE_DATA,
    DatasetProfileRegistry,
    EVIDENCE_DIRECT,
    EVIDENCE_INDIRECT,
    EVIDENCE_NONE,
    EXEC_EXECUTED_ON_DATA,
    EXEC_INTERNAL_ARITHMETIC,
    EXEC_TABLE_CROSS_CHECKED,
    EvidenceProvenance,
    GAP_AFFECTED_BY_CORRECTION,
    GAP_AMBIGUOUS_OR_OCR_CORRUPTED,
    GAP_COLUMN_AMBIGUITY,
    GAP_EXTERNAL_LITERATURE,
    GAP_INCONSISTENT_UNEXPLAINED,
    GAP_PARTIAL_COMPOUND_VERIFICATION,
    GAP_PROSE_REPETITION_ONLY,
    GAP_RELATED_TABLE_LACKS_VARIABLES,
    INDEPENDENCE_INDEPENDENT_SOURCE,
    INDEPENDENCE_INTERNAL_CONSISTENCY,
    NON_FALSIFICATION_NOTICE,
    ORIGIN_AUTHOR_PROCESSED_DATA,
    ORIGIN_ORIGINAL_UNDERLYING_DATA,
    ORIGIN_PUBLISHED_TABLE_OR_FIGURE,
    SCOPE_AUTHOR_PROCESSED_DATA,
    SCOPE_INDEPENDENT_RAW_DATA,
    SCOPE_INTERNAL_ARITHMETIC,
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


from src.document_inventory import DEFAULT_PAPERS_REL_DIR as _PAPERS_DIR_FOR_CORPUS  # noqa: E402
from src.document_inventory import DEFAULT_PROJECT_ROOT as _PROJECT_ROOT_FOR_CORPUS  # noqa: E402

def _snapshot_directory(target_dir: Path) -> dict[str, tuple[int, int, str]]:
    snapshot: dict[str, tuple[int, int, str]] = {}
    for path in sorted(target_dir.rglob("*")):
        if path.is_file():
            rel = path.relative_to(target_dir).as_posix()
            stat = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            snapshot[rel] = (stat.st_size, stat.st_mtime_ns, digest)
    return snapshot


class TestStage1ConservativeMatchingAndInvariants(unittest.TestCase):
    """Synthetic unseen-domain tests for every P0/P1 false-positive safeguard."""

    def test_explainable_confidence_and_internal_consistency_separation(self) -> None:
        unit = AtomicClaimUnit(
            unit_id="p1::CLM-1::U01",
            parent_claim_id="p1::CLM-1",
            verbatim_clause="ratio=10/20; pct=50",
            parent_relative_char_span=(0, 19),
            assertion_modality="quantitative",
        )
        ev = EvidenceProvenance(
            paper_id="p1",
            source_file="table.csv",
            source_sha256="a" * 64,
            document_role="data",
            source_type=SOURCE_TYPE_STRUCTURED_EVIDENCE,
            evidence_origin=ORIGIN_AUTHOR_PROCESSED_DATA,
            origin_classification_basis="test",
        )

        # Internal consistency can NEVER be labeled as independent scientific verification
        mod_conf = ConfidenceAssessment(
            level=CONFIDENCE_MODERATE,
            highest_evidence_origin=ORIGIN_AUTHOR_PROCESSED_DATA,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_INTERNAL_ARITHMETIC,
        )
        self.assertNotIn("score", mod_conf.to_dict())

        for forbidden_scope in (
            SCOPE_PUBLISHED_REPORT_CONSISTENCY,
            SCOPE_AUTHOR_PROCESSED_DATA,
            SCOPE_INDEPENDENT_RAW_DATA,
        ):
            with self.assertRaises(ValueError):
                AtomicVerificationResult(
                    unit=unit,
                    verdict=VERDICT_VERIFIED,
                    verification_scope=forbidden_scope,
                    independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                    evidence_strength=EVIDENCE_DIRECT,
                    confidence=mod_conf,
                    matched_evidence=[ev],
                    reasoning="Internal consistency must not claim external scope.",
                )

        # Internal consistency can NEVER claim 'high' confidence
        high_conf = ConfidenceAssessment(
            level=CONFIDENCE_HIGH,
            highest_evidence_origin=ORIGIN_AUTHOR_PROCESSED_DATA,
            evidence_strength=EVIDENCE_DIRECT,
            execution_status=EXEC_INTERNAL_ARITHMETIC,
        )
        with self.assertRaises(ValueError):
            AtomicVerificationResult(
                unit=unit,
                verdict=VERDICT_VERIFIED,
                verification_scope=SCOPE_INTERNAL_ARITHMETIC,
                independence=INDEPENDENCE_INTERNAL_CONSISTENCY,
                evidence_strength=EVIDENCE_DIRECT,
                confidence=high_conf,
                matched_evidence=[ev],
                reasoning="Internal consistency must not claim high confidence.",
            )

    def test_starter_profiles_strictly_gated_by_both_paper_id_and_sha256(self) -> None:
        reg = DatasetProfileRegistry.from_json_path(
            DEFAULT_PROJECT_ROOT / DEFAULT_PROFILES_REL_PATH
        )
        real_sha = "18b538d9cb9ba9b63b890888cbefe3ecf2eeb95569bbb28ba28436b068bdbc31"

        exact_ds = SearchableDatasetReference(
            reference_id="ds1",
            paper_id="01_Meigs_2008_Type_2_Diabetes",
            source_file="Data/table_3.csv",
            source_sha256=real_sha,
            detected_format="CSV",
            worksheet_or_object=None,
            inferred_artifact_id="Table 3",
            header_row_number=1,
            row_range=(2, 4),
            extracted_row_count=3,
            total_row_count=3,
            is_large_dataset=False,
            columns=["model", "c_statistic_without_score"],
        )
        self.assertIsNotNone(reg.lookup(exact_ds))

        # Unknown paper_id with identical SHA-256 -> ZERO influence (None)
        unknown_paper_ds = SearchableDatasetReference(
            **{**exact_ds.__dict__, "paper_id": "99_Unknown_Robotics_Paper"}
        )
        self.assertIsNone(reg.lookup(unknown_paper_ds))

        # Known paper_id with 1-hex-char altered SHA-256 -> ZERO influence (None)
        altered_sha_ds = SearchableDatasetReference(
            **{**exact_ds.__dict__, "source_sha256": "f" + real_sha[1:]}
        )
        self.assertIsNone(reg.lookup(altered_sha_ds))

    def test_undeclared_origin_never_auto_assigns_raw_data_scope(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            # Even though named raw_trials.csv with trial_id column, without manifest
            # it must NOT auto-assign original_underlying_data!
            raw_csv = tmp_dir / "raw_trials.csv"
            lines = ["trial_id,grasp_outcome"] + [
                f"T{i:02d},{'Yes' if i <= 9 else 'No'}" for i in range(1, 13)
            ]
            raw_csv.write_text("\n".join(lines) + "\n", encoding="utf-8")

            txt = tmp_dir / "paper.txt"
            txt.write_text(
                "Results\n"
                "We found that grasp outcome succeeded in 9 (75%) of these 12 trials (Table 1).\n",
                encoding="utf-8",
            )
            claim_cfg = ClaimExtractionConfig(
                project_root=tmp_dir,
                include_documentation_files=True,
                include_tabular_summary_claims=False,
            )
            d_csv = extract_claims_from_file(raw_csv, paper_id="unseen_p", config=claim_cfg)
            d_csv.dataset_references[0].inferred_artifact_id = "Table 1"
            d_txt = extract_claims_from_file(txt, paper_id="unseen_p", config=claim_cfg)

            rep_undeclared = verify_paper(
                PaperClaimsResult(paper_id="unseen_p", documents=[d_csv, d_txt]),
                config=VerificationConfig(project_root=tmp_dir),
            )
            self.assertEqual(
                rep_undeclared.dataset_origins["raw_trials.csv"],
                ORIGIN_AUTHOR_PROCESSED_DATA,
            )
            self.assertEqual(rep_undeclared.results[0].verdict, VERDICT_VERIFIED)
            self.assertEqual(
                rep_undeclared.results[0].verification_scope,
                SCOPE_AUTHOR_PROCESSED_DATA,
            )

            # Now provide an explicit sources.csv manifest declaring raw study data -> unlocks raw scope!
            manifest = tmp_dir / "sources.csv"
            manifest.write_text(
                "file,material_type\nraw_trials.csv,Original underlying data\n",
                encoding="utf-8",
            )
            rep_declared = verify_paper(
                PaperClaimsResult(paper_id="unseen_p", documents=[d_csv, d_txt]),
                config=VerificationConfig(
                    project_root=tmp_dir, manifest_csv_path=manifest
                ),
            )
            self.assertEqual(
                rep_declared.dataset_origins["raw_trials.csv"],
                ORIGIN_ORIGINAL_UNDERLYING_DATA,
            )
            self.assertEqual(
                rep_declared.results[0].verification_scope,
                SCOPE_INDEPENDENT_RAW_DATA,
            )

    def test_lone_unrelated_dataset_and_small_n_and_numeric_one_and_column_ambiguity(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            claim_cfg = ClaimExtractionConfig(
                project_root=tmp_dir,
                include_documentation_files=True,
                include_tabular_summary_claims=False,
            )

            # 1. Lone unrelated dataset sharing only generic word "sample" must NOT match
            lone_csv = tmp_dir / "lone.csv"
            lone_csv.write_text("sample,temperature_kelvin\nA,300\nB,310\n", encoding="utf-8")
            unrelated_txt = tmp_dir / "unrelated.txt"
            unrelated_txt.write_text(
                "Results\nWe found that catalyst yield increased by 45% in our sample.\n",
                encoding="utf-8",
            )
            rep_lone = verify_paper(
                PaperClaimsResult(
                    paper_id="chem_01",
                    documents=[
                        extract_claims_from_file(lone_csv, paper_id="chem_01", config=claim_cfg),
                        extract_claims_from_file(unrelated_txt, paper_id="chem_01", config=claim_cfg),
                    ],
                ),
                config=VerificationConfig(project_root=tmp_dir),
            )
            self.assertEqual(rep_lone.results[0].verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(rep_lone.results[0].evidence_strength, EVIDENCE_NONE)
            self.assertEqual(rep_lone.results[0].matched_evidence, [])

            # 2. Small-n (n=4 < 10) WITHOUT explicit table citation must be rejected;
            #    AND numeric "1" column must NEVER be counted as binary positive!
            small_csv = tmp_dir / "trials_metrics.csv"
            small_csv.write_text(
                "trial_id,stage_number,recovery_detected\n"
                "T1,1,Yes\nT2,1,Yes\nT3,1,No\nT4,2,No\n",
                encoding="utf-8",
            )
            uncited_small_txt = tmp_dir / "small_uncited.txt"
            uncited_small_txt.write_text(
                "Results\n"
                "We found that recovery detected succeeded in 2 (50%) of these 4 trials.\n"
                "As shown in Table 1, we found that stage number succeeded in 3 (75%) of these 4 trials.\n",
                encoding="utf-8",
            )
            d_small = extract_claims_from_file(small_csv, paper_id="rob_02", config=claim_cfg)
            d_small.dataset_references[0].inferred_artifact_id = "Table 1"
            d_uncited = extract_claims_from_file(
                uncited_small_txt, paper_id="rob_02", config=claim_cfg
            )
            rep_small = verify_paper(
                PaperClaimsResult(paper_id="rob_02", documents=[d_small, d_uncited]),
                config=VerificationConfig(project_root=tmp_dir),
            )
            # Claim 1 (uncited n=4) -> Cannot be assessed
            self.assertEqual(rep_small.results[0].verdict, VERDICT_CANNOT_BE_ASSESSED)
            # Claim 2 (tries to match numeric stage_number==1 three times) -> disqualified numeric column -> Cannot be assessed!
            self.assertEqual(rep_small.results[1].verdict, VERDICT_CANNOT_BE_ASSESSED)

            # 3. Tied semantic binary columns -> GAP_COLUMN_AMBIGUITY (never picks column fitting k!)
            ambig_csv = tmp_dir / "ambig.csv"
            ambig_rows = ["id,sensor_alpha_detected,sensor_beta_detected"] + [
                f"S{i},{'Yes' if i <= 8 else 'No'},{'Yes' if i <= 5 else 'No'}"
                for i in range(1, 11)
            ]
            ambig_csv.write_text("\n".join(ambig_rows) + "\n", encoding="utf-8")
            ambig_txt = tmp_dir / "ambig.txt"
            ambig_txt.write_text(
                "Results\nAs shown in Table 1, we found that sensor signal was detected in 8 (80%) of these 10 trials.\n",
                encoding="utf-8",
            )
            d_amb = extract_claims_from_file(ambig_csv, paper_id="rob_03", config=claim_cfg)
            d_amb.dataset_references[0].inferred_artifact_id = "Table 1"
            rep_amb = verify_paper(
                PaperClaimsResult(
                    paper_id="rob_03",
                    documents=[
                        d_amb,
                        extract_claims_from_file(ambig_txt, paper_id="rob_03", config=claim_cfg),
                    ],
                ),
                config=VerificationConfig(project_root=tmp_dir),
            )
            self.assertEqual(rep_amb.results[0].verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                rep_amb.results[0].assessment_gap_reason, GAP_COLUMN_AMBIGUITY
            )

    def test_previously_excluded_numbers_20_95pct_checked_and_inconsistent_unexplained(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_str:
            tmp_dir = Path(tmp_str)
            claim_cfg = ClaimExtractionConfig(
                project_root=tmp_dir,
                include_documentation_files=True,
                include_tabular_summary_claims=False,
            )

            # 1. Real values "95%" and "20" must NOT be ignored!
            bench_csv = tmp_dir / "table_1_bench.csv"
            bench_csv.write_text(
                "controller,accuracy_pct,num_trials\nPolicyX,82.0,20\n",
                encoding="utf-8",
            )
            bench_txt = tmp_dir / "bench.txt"
            bench_txt.write_text(
                "Results\n"
                "As shown in Table 1, PolicyX achieved accuracy of 95% across 20 trials.\n",
                encoding="utf-8",
            )
            d_b = extract_claims_from_file(bench_csv, paper_id="ml_01", config=claim_cfg)
            d_b.dataset_references[0].inferred_artifact_id = "Table 1"
            rep_b = verify_paper(
                PaperClaimsResult(
                    paper_id="ml_01",
                    documents=[
                        d_b,
                        extract_claims_from_file(bench_txt, paper_id="ml_01", config=claim_cfg),
                    ],
                ),
                config=VerificationConfig(project_root=tmp_dir),
            )
            # If 95% had been dropped, 20==20 alone would have falsely marked this Verified!
            # Instead, 95% conflicts directly with PolicyX accuracy_pct=82.0% -> Contradicted!
            self.assertEqual(rep_b.results[0].verdict, VERDICT_CONTRADICTED)
            self.assertIn(
                DISCREPANCY_SOURCE_DATA, rep_b.results[0].discrepancy_categories
            )

            # 2. Executed concordance calculation mismatch -> inconsistent_unexplained (NOT Contradicted, NOT Verified)
            conc_csv = tmp_dir / "trials_log.csv"
            conc_lines = ["sample_id,grasp_detected"] + [
                f"S{i:02d},{'Present' if i <= 9 else 'Not detected'}"
                for i in range(1, 13)
            ]
            conc_csv.write_text("\n".join(conc_lines) + "\n", encoding="utf-8")
            conc_txt = tmp_dir / "conc.txt"
            conc_txt.write_text(
                "Results\n"
                "As shown in Table 2, we found that grasp was detected in 7 (58%) of these 12 samples.\n",
                encoding="utf-8",
            )
            d_c = extract_claims_from_file(conc_csv, paper_id="ml_02", config=claim_cfg)
            d_c.dataset_references[0].inferred_artifact_id = "Table 2"
            rep_c = verify_paper(
                PaperClaimsResult(
                    paper_id="ml_02",
                    documents=[
                        d_c,
                        extract_claims_from_file(conc_txt, paper_id="ml_02", config=claim_cfg),
                    ],
                ),
                config=VerificationConfig(project_root=tmp_dir),
            )
            r_unexp = rep_c.results[0]
            self.assertEqual(r_unexp.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                r_unexp.assessment_gap_reason, GAP_INCONSISTENT_UNEXPLAINED
            )
            self.assertIn(
                DISCREPANCY_INCONSISTENT_UNEXPLAINED,
                r_unexp.discrepancy_categories,
            )
            self.assertIn(NON_FALSIFICATION_NOTICE, r_unexp.reasoning_summary)

    def test_conservative_correction_handling_mention_vs_erroneous_value(self) -> None:
        corr_claim = ScientificClaim(
            claim_id="corr_p::CLM-0001",
            category="limitation",
            verbatim_text="In Table 2, for rs999111, the value under P Value should read 0.0004 instead of 0.04.",
            display_excerpt="In Table 2, for rs999111, the value under P Value should read 0.0004 instead of 0.04.",
            provenance=ClaimProvenance(
                paper_id="corr_p",
                source_file="supplements/correction.pdf",
                source_sha256="c" * 64,
                document_role="correction",
                section="correction_notice",
                page_number=1,
            ),
            evidence_reference_status="has_supporting_references",
            supporting_references=[SupportingReference("table", "Table 2")],
        )
        # Claim A merely mentions rs999111 without quoting an erroneous number -> Cannot be assessed!
        mention_claim = ScientificClaim(
            claim_id="corr_p::CLM-0002",
            category="methodological_claim",
            verbatim_text="We genotyped locus rs999111 in the validation cohort.",
            display_excerpt="We genotyped locus rs999111 in the validation cohort.",
            provenance=ClaimProvenance(
                paper_id="corr_p",
                source_file="paper.pdf",
                source_sha256="p" * 64,
                document_role="main_document",
                section="methods",
                page_number=2,
            ),
            evidence_reference_status="no_evidence_references_identified",
        )
        # Claim B quotes the superseded erroneous P-value 0.04 -> Contradicted!
        wrong_val_claim = ScientificClaim(
            claim_id="corr_p::CLM-0003",
            category="secondary_finding",
            verbatim_text="Locus rs999111 was associated with outcome (P = 0.04).",
            display_excerpt="Locus rs999111 was associated with outcome (P = 0.04).",
            provenance=ClaimProvenance(
                paper_id="corr_p",
                source_file="paper.pdf",
                source_sha256="p" * 64,
                document_role="main_document",
                section="results",
                page_number=3,
            ),
            evidence_reference_status="no_evidence_references_identified",
        )

        from src.claim_extractor import DocumentClaimsResult

        doc_bundle = DocumentClaimsResult(
            paper_id="corr_p",
            source_file="paper.pdf",
            source_sha256="p" * 64,
            document_role="main_document",
            reader_status="ok",
            claims=[corr_claim, mention_claim, wrong_val_claim],
        )
        rep = verify_paper(PaperClaimsResult(paper_id="corr_p", documents=[doc_bundle]))
        by_id = {r.claim_id: r for r in rep.results}

        self.assertEqual(
            by_id["corr_p::CLM-0002"].verdict, VERDICT_CANNOT_BE_ASSESSED
        )
        self.assertEqual(
            by_id["corr_p::CLM-0002"].assessment_gap_reason,
            GAP_AFFECTED_BY_CORRECTION,
        )
        self.assertEqual(by_id["corr_p::CLM-0003"].verdict, VERDICT_CONTRADICTED)
        self.assertIn(
            DISCREPANCY_PUBLISHED_REPORTING,
            by_id["corr_p::CLM-0003"].discrepancy_categories,
        )


@unittest.skipUnless(
    (_PROJECT_ROOT_FOR_CORPUS / _PAPERS_DIR_FOR_CORPUS).is_dir(),
    "CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers "
    "(not distributed with the repository)",
)
class TestStage1FiveStarterPapersEndToEnd(unittest.TestCase):
    """End-to-end validation across all five starter papers under Stage 1 strict rules."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.papers_dir = DEFAULT_PROJECT_ROOT / DEFAULT_PAPERS_REL_DIR
        cls.before_snapshot = _snapshot_directory(cls.papers_dir)
        cls.report = verify_collection()
        cls.after_snapshot = _snapshot_directory(cls.papers_dir)
        cls.papers_by_id = {p.paper_id: p for p in cls.report.papers}

    def test_all_38_files_unchanged_and_deterministic_payload_has_no_timestamp(
        self,
    ) -> None:
        self.assertEqual(len(self.before_snapshot), 38)
        self.assertEqual(self.before_snapshot, self.after_snapshot)

        payload = self.report.to_dict()
        self.assertNotIn("generated_at", payload)

        with tempfile.TemporaryDirectory() as tmp_str:
            out_file = Path(tmp_str) / "verification.json"
            save_verification_report(self.report, out_file)
            loaded = json.loads(out_file.read_text(encoding="utf-8"))

        self.assertEqual(loaded["summary"]["total_papers"], 5)
        self.assertEqual(loaded["summary"]["total_claims"], 303)
        for p in self.report.papers:
            for r in p.results:
                self.assertIn(r.verdict, VALID_FINAL_VERDICTS)
                if r.verdict == VERDICT_VERIFIED:
                    # No Verified parent claim in the starter collection is merely self-row internal consistency
                    self.assertEqual(
                        r.independence, INDEPENDENCE_INDEPENDENT_SOURCE
                    )

    def test_paper_01_meigs_verified_claims_and_preserved_subclaims(self) -> None:
        p1 = self.papers_by_id["01_Meigs_2008_Type_2_Diabetes"]
        by_id = {r.claim_id: r for r in p1.results}

        # CLM-0023 & CLM-0027 have 100% assertion coverage against companion tables -> Verified!
        clm_27 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0027"]
        self.assertEqual(clm_27.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_27.independence, INDEPENDENCE_INDEPENDENT_SOURCE)
        self.assertEqual(
            clm_27.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        self.assertEqual(clm_27.confidence.level, CONFIDENCE_MODERATE)
        self.assertEqual(
            clm_27.checks[0].observed_or_computed_value["sum_participants"],
            2434,
        )

        clm_23 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0023"]
        self.assertEqual(clm_23.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_23.independence, INDEPENDENCE_INDEPENDENT_SOURCE)

        # CLM-0026 has verified stratum counts/cutoffs PLUS unchecked "28-year" follow-up duration ->
        # parent rolls up conservatively to Cannot be assessed while preserving ::U01!
        clm_26 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0026"]
        self.assertEqual(clm_26.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_26.independently_verified_subclaim_ids,
            ["01_Meigs_2008_Type_2_Diabetes::CLM-0026::U01"],
        )

        # CLM-0022 preserves ::U01 (0.534 -> 0.581, P=0.01) while keeping ::U02 (12% IDI) unassessed
        clm_22 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0022"]
        self.assertEqual(clm_22.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_22.independently_verified_subclaim_ids,
            ["01_Meigs_2008_Type_2_Diabetes::CLM-0022::U01"],
        )

        # Self-row tabular claims preserve internal consistency subclaim without falsely verifying parent!
        clm_04 = by_id["01_Meigs_2008_Type_2_Diabetes::CLM-0004"]
        self.assertEqual(clm_04.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_04.internal_consistency_subclaim_ids,
            ["01_Meigs_2008_Type_2_Diabetes::CLM-0004::U01"],
        )
        self.assertEqual(
            clm_04.atomic_results[0].verification_scope,
            SCOPE_INTERNAL_ARITHMETIC,
        )

    def test_paper_02_cohen_author_workbook_semantic_binary_concordance(
        self,
    ) -> None:
        p2 = self.papers_by_id["02_Cohen_2018_CancerSEEK"]
        by_id = {r.claim_id: r for r in p2.results}

        # CLM-0035: explicitly cites table S7; all 3 numbers (138, 90%, 153) verified!
        clm_35 = by_id["02_Cohen_2018_CancerSEEK::CLM-0035"]
        self.assertEqual(clm_35.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_35.independence, INDEPENDENCE_INDEPENDENT_SOURCE)
        self.assertEqual(clm_35.verification_scope, SCOPE_AUTHOR_PROCESSED_DATA)
        self.assertEqual(clm_35.confidence.level, CONFIDENCE_HIGH)
        obs = clm_35.checks[0].observed_or_computed_value
        self.assertEqual(obs["total_rows"], 153)
        self.assertEqual(obs["positive_rows"], 138)
        self.assertEqual(
            obs["selected_column"], "Mutation identified in tumor tissue"
        )

        # CLM-0034 (uncited "153 patients in whom ctDNA could be detected at statistically significant levels")
        # must NOT be falsely verified!
        clm_34 = by_id["02_Cohen_2018_CancerSEEK::CLM-0034"]
        self.assertEqual(clm_34.verdict, VERDICT_CANNOT_BE_ASSESSED)

    def test_paper_03_strittmatter_unchecked_z_statistic_not_hidden(self) -> None:
        p3 = self.papers_by_id["03_Strittmatter_1993_APOE_Alzheimers"]
        by_id = {r.claim_id: r for r in p3.results}

        # CLM-0006 & CLM-0012 assert 30/91 frequencies AND unchecked (Z = 2.44, P = 0.014) ->
        # Parent rolls up to Cannot be assessed while preserving ::U01 as independently Verified!
        for cid in (
            "03_Strittmatter_1993_APOE_Alzheimers::CLM-0006",
            "03_Strittmatter_1993_APOE_Alzheimers::CLM-0012",
        ):
            res = by_id[cid]
            self.assertEqual(res.verdict, VERDICT_CANNOT_BE_ASSESSED)
            self.assertEqual(
                res.assessment_gap_reason, GAP_PARTIAL_COMPOUND_VERIFICATION
            )
            self.assertEqual(
                res.independently_verified_subclaim_ids, [f"{cid}::U01"]
            )
            self.assertEqual(
                res.atomic_results[0].checks[0].observed_or_computed_value,
                {"cases": (30, 0.5), "controls": (91, 0.16)},
            )

        # Table 1 allele simplex check is preserved strictly as internal_consistency
        clm_05 = by_id["03_Strittmatter_1993_APOE_Alzheimers::CLM-0005"]
        self.assertEqual(clm_05.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_05.internal_consistency_subclaim_ids,
            ["03_Strittmatter_1993_APOE_Alzheimers::CLM-0005::U01"],
        )

        # Cohort-vs-control single-allele frequencies (0.50 vs 0.16) must NOT be summed as a simplex
        clm_01 = by_id["03_Strittmatter_1993_APOE_Alzheimers::CLM-0001"]
        self.assertNotIn(
            DISCREPANCY_INCONSISTENT_UNEXPLAINED,
            clm_01.discrepancy_categories,
        )

    def test_paper_04_parsons_full_range_coverage_and_rda_subclaims(self) -> None:
        p4 = self.papers_by_id["04_Parsons_2008_Glioblastoma"]
        by_id = {r.claim_id: r for r in p4.results}

        # CLM-0034: 100% of exact (50%) and interval range assertions (30-40%, 12-15%, 8-10%) + superlative verified!
        clm_34 = by_id["04_Parsons_2008_Glioblastoma::CLM-0034"]
        self.assertEqual(clm_34.verdict, VERDICT_VERIFIED)
        self.assertEqual(clm_34.independence, INDEPENDENCE_INDEPENDENT_SOURCE)
        self.assertEqual(
            clm_34.verification_scope, SCOPE_PUBLISHED_REPORT_CONSISTENCY
        )
        self.assertEqual(len(clm_34.checks), 5)

        # CLM-0003 (CDKN2A): ::U01 independently verified against ParsonsGBM08.rda (11/22 Del),
        # ::U02 internal ratio consistency, ::U03 unchecked passenger_probability=<0.01 -> parent Cannot be assessed!
        clm_03 = by_id["04_Parsons_2008_Glioblastoma::CLM-0003"]
        self.assertEqual(clm_03.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_03.independently_verified_subclaim_ids,
            ["04_Parsons_2008_Glioblastoma::CLM-0003::U01"],
        )
        self.assertEqual(
            clm_03.atomic_results[0].verification_scope,
            SCOPE_AUTHOR_PROCESSED_DATA,
        )
        self.assertEqual(
            clm_03.atomic_results[0].confidence.level, CONFIDENCE_HIGH
        )

    def test_paper_05_mathys_panel_split_and_bonferroni_assumption(self) -> None:
        p5 = self.papers_by_id["05_Mathys_2019_Alzheimers_Single_Cell"]
        by_id = {r.claim_id: r for r in p5.results}

        # CLM-0040: Panel a (48 individuals) independently Verified against S1,
        # Panel b (FDR < 0.01 / 0.05 DEG counts) Cannot be assessed -> parent Cannot be assessed!
        clm_40 = by_id["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0040"]
        self.assertEqual(clm_40.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_40.independently_verified_subclaim_ids,
            ["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0040::U01"],
        )
        self.assertEqual(
            clm_40.atomic_results[0].checks[0].observed_or_computed_value, 48
        )

        # CLM-0001: Bonferroni check preserved strictly as internal_consistency with explicit m=6 assumption!
        clm_01 = by_id["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0001"]
        self.assertEqual(clm_01.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_01.internal_consistency_subclaim_ids,
            ["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0001::U01"],
        )
        self.assertTrue(
            any("m=6" in asm for asm in clm_01.assumptions),
            f"Expected explicit m=6 Bonferroni assumption in {clm_01.assumptions}",
        )

        # Bibliographic reference entry (Davies, G. et al. 300,486 individuals) must be classified as external literature, not mismatched against Mathys S1 (n=48)
        clm_69 = by_id["05_Mathys_2019_Alzheimers_Single_Cell::CLM-0069"]
        self.assertEqual(clm_69.verdict, VERDICT_CANNOT_BE_ASSESSED)
        self.assertEqual(
            clm_69.assessment_gap_reason, GAP_EXTERNAL_LITERATURE
        )
        self.assertNotIn(
            DISCREPANCY_INCONSISTENT_UNEXPLAINED,
            clm_69.discrepancy_categories,
        )


if __name__ == "__main__":
    unittest.main()
