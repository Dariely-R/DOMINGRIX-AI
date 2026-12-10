"""Stage 2 unit, security, determinism, and invariant tests for ``src.artifact_store``."""

from __future__ import annotations

import copy
import json
from pathlib import Path
import tempfile
import unittest

from src.artifact_store import (
    ARTIFACT_TYPE_PHASE4_CLAIMS,
    ARTIFACT_TYPE_PHASE5_VERIFICATION,
    ARTIFACT_TYPE_RUN_MANIFEST,
    ArtifactPathSecurityError,
    ArtifactSchemaVersionError,
    ArtifactSerializationError,
    ArtifactTamperError,
    ArtifactValidationError,
     atomic_write_json,
    check_artifact_staleness,
    compute_claim_uid,
    compute_envelope_content_hash,
    load_artifact,
    persist_collection_artifacts,
    save_phase4_paper_claims,
    save_phase5_paper_verification,
    serialize_canonical_json,
)
from src.claim_extractor import (
    ClaimExtractionConfig,
    CollectionClaimsReport,
    extract_claims_for_collection,
)
from src.evidence_verifier import (
    INDEPENDENCE_INTERNAL_CONSISTENCY,
    SCOPE_INDEPENDENT_RAW_DATA,
    SCOPE_PUBLISHED_REPORT_CONSISTENCY,
    VERDICT_VERIFIED,
    VerificationConfig,
    verify_collection,
)


from src.document_inventory import DEFAULT_PAPERS_REL_DIR as _PAPERS_DIR_FOR_CORPUS  # noqa: E402
from src.document_inventory import DEFAULT_PROJECT_ROOT as _PROJECT_ROOT_FOR_CORPUS  # noqa: E402

def _build_synthetic_workspace(root: Path) -> tuple[CollectionClaimsReport, VerificationConfig]:
    """Creates a minimal self-contained synthetic workspace inside ``root``."""
    paper_dir = root / "Data" / "AI_Robotix_Hackathon_Papers" / "synth_paper_01"
    data_dir = paper_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    md_path = paper_dir / "paper.md"
    md_path.write_text(
        "# Results\n\n"
        "We observed concordant mutations in 12 (80%) of 15 cases (Table 1).\n\n"
        "# Discussion\n\n"
        "A major limitation of our study is the absence of longitudinal plasma follow-up.\n",
        encoding="utf-8",
    )

    csv_path = data_dir / "table_1.csv"
    rows = ["case_id,concordant_mutation"]
    for idx in range(1, 16):
        status = "Yes" if idx <= 12 else "No"
        rows.append(f"C{idx:02d},{status}")
    csv_path.write_text("\n".join(rows) + "\n", encoding="utf-8")

    c_cfg = ClaimExtractionConfig(
        project_root=root, include_documentation_files=True
    )
    claims_rep = extract_claims_for_collection(config=c_cfg)
    v_cfg = VerificationConfig(project_root=root, enable_dataset_profiles=False)
    return claims_rep, v_cfg


class TestArtifactStoreDeterminismAndRoundTrip(unittest.TestCase):
    """Tests round-trip equality, byte-identical determinism, and timestamp isolation."""

    def test_round_trip_claim_uid_linkage_and_byte_identical_determinism(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_a, tempfile.TemporaryDirectory() as tmp_b:
            root_a = Path(tmp_a)
            root_b = Path(tmp_b)

            claims_a, v_cfg_a = _build_synthetic_workspace(root_a)
            ver_a = verify_collection(claims_a, config=v_cfg_a)

            claims_b, v_cfg_b = _build_synthetic_workspace(root_b)
            ver_b = verify_collection(claims_b, config=v_cfg_b)

            sum_a = persist_collection_artifacts(
                claims_a,
                ver_a,
                project_root=root_a,
                verification_config=v_cfg_a,
                generated_at="2026-01-01T00:00:00+00:00",
            )
            sum_b = persist_collection_artifacts(
                claims_b,
                ver_b,
                project_root=root_b,
                verification_config=v_cfg_b,
                generated_at="2026-12-31T23:59:59+00:00",
            )

            p4_bytes_a = sum_a.phase4_paths["synth_paper_01"].read_bytes()
            p4_bytes_b = sum_b.phase4_paths["synth_paper_01"].read_bytes()
            self.assertEqual(p4_bytes_a, p4_bytes_b)

            p5_bytes_a = sum_a.phase5_paths["synth_paper_01"].read_bytes()
            p5_bytes_b = sum_b.phase5_paths["synth_paper_01"].read_bytes()
            self.assertEqual(p5_bytes_a, p5_bytes_b)

            # Confirm CRLF never leaks and generated_at never appears in Phase 4/5 files
            self.assertNotIn(b"\r\n", p4_bytes_a)
            self.assertNotIn(b"\r\n", p5_bytes_a)
            self.assertNotIn(b"generated_at", p4_bytes_a)
            self.assertNotIn(b"generated_at", p5_bytes_a)

            # Confirm generated_at IS recorded in run_manifest.json only
            loaded_manifest = load_artifact(
                sum_a.manifest_path,
                expected_artifact_type=ARTIFACT_TYPE_RUN_MANIFEST,
                project_root=root_a,
            )
            self.assertEqual(
                loaded_manifest["generated_at"], "2026-01-01T00:00:00+00:00"
            )

            # Load Phase 4 & Phase 5 with upstream cross-check enabled
            loaded_p4 = load_artifact(
                sum_a.phase4_paths["synth_paper_01"],
                expected_artifact_type=ARTIFACT_TYPE_PHASE4_CLAIMS,
                project_root=root_a,
            )
            loaded_p5 = load_artifact(
                sum_a.phase5_paths["synth_paper_01"],
                expected_artifact_type=ARTIFACT_TYPE_PHASE5_VERIFICATION,
                project_root=root_a,
                verify_upstream=True,
            )

            self.assertEqual(
                loaded_p5["upstream"]["content_hash"], loaded_p4["content_hash"]
            )
            p4_uids = {
                c["claim_id"]: c["claim_uid"]
                for d in loaded_p4["payload"]["documents"]
                for c in d["claims"]
            }
            p5_uids = {
                r["claim_id"]: r["claim_uid"]
                for r in loaded_p5["payload"]["results"]
            }
            self.assertGreaterEqual(len(p4_uids), 2)
            self.assertEqual(p4_uids, p5_uids)
            for d in loaded_p4["payload"]["documents"]:
                for c in d["claims"]:
                    self.assertEqual(
                        c["claim_uid"],
                        compute_claim_uid(c["provenance"], c["verbatim_text"]),
                    )


class TestArtifactStoreSecurityTamperAndInvariants(unittest.TestCase):
    """Tests path security, atomic failure cleanup, strict JSON, tamper & invariant checks."""

    def test_path_containment_rejects_escapes_data_dir_and_protected_inventory(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            (root / "outputs").mkdir(parents=True)
            (root / "Data").mkdir(parents=True)
            inv_file = root / "outputs" / "document_inventory.json"
            inv_file.write_text('{"protected": true}\n', encoding="utf-8")

            dummy_env = {"hello": "world"}

            for forbidden_target in (
                root / "outside.json",
                root / "outputs" / ".." / "escape.json",
                root / "Data" / "evil.json",
                root / "outputs" / ".." / "Data" / "evil.json",
                inv_file,
            ):
                with self.assertRaises(ArtifactPathSecurityError):
                    atomic_write_json(forbidden_target, dummy_env, project_root=root)

            # Protected document_inventory.json must remain untouched
            self.assertEqual(
                inv_file.read_text(encoding="utf-8"), '{"protected": true}\n'
            )

            # Malicious paper_id slug must also be rejected
            claims_rep, _ = _build_synthetic_workspace(root)
            bad_dict = claims_rep.papers[0].to_dict()
            bad_dict["paper_id"] = "../Data/evil"
            with self.assertRaises(ArtifactPathSecurityError):
                save_phase4_paper_claims(bad_dict, project_root=root)

    def test_atomic_write_leaves_no_partial_or_tmp_files_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            claims_rep, _ = _build_synthetic_workspace(root)
            target = root / "outputs" / "phase4_claims" / "synth_paper_01.claims.json"

            def _boom(_tmp_path: Path) -> None:
                raise RuntimeError("Simulated mid-write crash")

            # 1. Crash during initial creation -> target does not exist and zero .tmp files remain
            with self.assertRaises(RuntimeError):
                save_phase4_paper_claims(
                    claims_rep.papers[0],
                    output_path=target,
                    project_root=root,
                    _fault_injector=_boom,
                )
            self.assertFalse(target.exists())
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

            # 2. Succeed once, then crash on overwrite -> original bytes remain intact!
            save_phase4_paper_claims(
                claims_rep.papers[0],
                output_path=target,
                project_root=root,
            )
            original_bytes = target.read_bytes()

            with self.assertRaises(RuntimeError):
                save_phase4_paper_claims(
                    claims_rep.papers[0],
                    output_path=target,
                    project_root=root,
                    _fault_injector=_boom,
                )
            self.assertEqual(target.read_bytes(), original_bytes)
            self.assertEqual(list(target.parent.glob("*.tmp")), [])

    def test_strict_json_rejects_nan_and_infinity_on_save_and_load(self) -> None:
        for bad_float in (float("nan"), float("inf"), float("-inf")):
            with self.assertRaises(ArtifactSerializationError):
                serialize_canonical_json({"metric": bad_float})

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            bad_file = root / "outputs" / "nan_artifact.json"
            bad_file.parent.mkdir(parents=True, exist_ok=True)
            bad_file.write_text(
                '{"artifact_type": "phase4_paper_claims", "val": NaN}\n',
                encoding="utf-8",
            )
            with self.assertRaises(ArtifactValidationError):
                load_artifact(bad_file, project_root=root)

    def test_tamper_schema_mismatch_and_scientific_invariant_rejection_on_load(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            claims_rep, v_cfg = _build_synthetic_workspace(root)
            ver_rep = verify_collection(claims_rep, config=v_cfg)
            summary = persist_collection_artifacts(
                claims_rep, ver_rep, project_root=root, verification_config=v_cfg
            )
            p5_path = summary.phase5_paths["synth_paper_01"]
            valid_env = load_artifact(p5_path, project_root=root)

            # 1. Byte tampering without updating content_hash -> ArtifactTamperError
            tampered_raw = copy.deepcopy(valid_env)
            tampered_raw["payload"]["results"][0]["reasoning_summary"] = "altered"
            p5_path.write_text(json.dumps(tampered_raw, indent=2), encoding="utf-8")
            with self.assertRaises(ArtifactTamperError):
                load_artifact(p5_path, project_root=root)

            # 2. Schema version mismatch -> ArtifactSchemaVersionError
            bad_schema = copy.deepcopy(valid_env)
            bad_schema["schema_version"] = "9.9.9"
            bad_schema["content_hash"] = compute_envelope_content_hash(bad_schema)
            p5_path.write_text(json.dumps(bad_schema, indent=2), encoding="utf-8")
            with self.assertRaises(ArtifactSchemaVersionError):
                load_artifact(p5_path, project_root=root)

            # 3. Forbidden generated_at smuggled into deterministic envelope (even with valid hash!)
            with_ts = copy.deepcopy(valid_env)
            with_ts["payload"]["generated_at"] = "2026-05-01T00:00:00Z"
            with_ts["content_hash"] = compute_envelope_content_hash(with_ts)
            p5_path.write_text(serialize_canonical_json(with_ts), encoding="utf-8")
            with self.assertRaises(ArtifactValidationError):
                load_artifact(p5_path, project_root=root)

            # 4. Overstated verification_scope smuggled (author_processed_data -> independent_raw_data_verification)
            overstated = copy.deepcopy(valid_env)
            r0 = overstated["payload"]["results"][0]
            self.assertEqual(r0["verdict"], VERDICT_VERIFIED)
            r0["verification_scope"] = SCOPE_INDEPENDENT_RAW_DATA
            r0["atomic_results"][0]["verification_scope"] = SCOPE_INDEPENDENT_RAW_DATA
            overstated["content_hash"] = compute_envelope_content_hash(overstated)
            p5_path.write_text(serialize_canonical_json(overstated), encoding="utf-8")
            with self.assertRaises(ArtifactValidationError):
                load_artifact(p5_path, project_root=root)

            # 5. Internal consistency smuggled as independent verification scope
            smuggled_int = copy.deepcopy(valid_env)
            r0_int = smuggled_int["payload"]["results"][0]
            r0_int["independence"] = INDEPENDENCE_INTERNAL_CONSISTENCY
            r0_int["verification_scope"] = SCOPE_PUBLISHED_REPORT_CONSISTENCY
            r0_int["atomic_results"][0]["independence"] = (
                INDEPENDENCE_INTERNAL_CONSISTENCY
            )
            r0_int["atomic_results"][0]["verification_scope"] = (
                SCOPE_PUBLISHED_REPORT_CONSISTENCY
            )
            smuggled_int["content_hash"] = compute_envelope_content_hash(smuggled_int)
            p5_path.write_text(serialize_canonical_json(smuggled_int), encoding="utf-8")
            with self.assertRaises(ArtifactValidationError):
                load_artifact(p5_path, project_root=root)

            # 6. Verified parent hiding an unassessed atomic subclaim -> rejected!
            hidden_unassessed = copy.deepcopy(valid_env)
            r0_hide = hidden_unassessed["payload"]["results"][0]
            u_extra = copy.deepcopy(r0_hide["atomic_results"][0])
            u_extra["unit"]["unit_id"] = "synth_paper_01::CLM-0001::U02"
            u_extra["verdict"] = "Cannot be assessed"
            u_extra["verification_scope"] = "unverified"
            u_extra["independence"] = "none"
            r0_hide["atomic_results"].append(u_extra)
            hidden_unassessed["content_hash"] = compute_envelope_content_hash(
                hidden_unassessed
            )
            p5_path.write_text(
                serialize_canonical_json(hidden_unassessed), encoding="utf-8"
            )
            with self.assertRaises(ArtifactValidationError):
                load_artifact(p5_path, project_root=root)

            # 7. Phase 4 claim smuggled with verification_status='Verified' -> rejected!
            p4_path = summary.phase4_paths["synth_paper_01"]
            valid_p4 = load_artifact(p4_path, project_root=root)
            bad_p4 = copy.deepcopy(valid_p4)
            for doc in bad_p4["payload"]["documents"]:
                if doc["claims"]:
                    doc["claims"][0]["verification_status"] = "Verified"
                    break
            bad_p4["content_hash"] = compute_envelope_content_hash(bad_p4)
            p4_path.write_text(serialize_canonical_json(bad_p4), encoding="utf-8")
            with self.assertRaises(ArtifactValidationError):
                load_artifact(p4_path, project_root=root)


class TestArtifactStoreStalenessDetection(unittest.TestCase):
    """Tests staleness detection across source edits, deletions, and upstream changes."""

    def test_staleness_detects_source_edit_upstream_change_and_deletion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            claims_rep, v_cfg = _build_synthetic_workspace(root)
            ver_rep = verify_collection(claims_rep, config=v_cfg)
            summary = persist_collection_artifacts(
                claims_rep, ver_rep, project_root=root, verification_config=v_cfg
            )
            p4_path = summary.phase4_paths["synth_paper_01"]
            p5_path = summary.phase5_paths["synth_paper_01"]

            # Initially fresh
            s4_fresh = check_artifact_staleness(p4_path, project_root=root)
            s5_fresh = check_artifact_staleness(p5_path, project_root=root)
            self.assertFalse(s4_fresh.is_stale)
            self.assertFalse(s5_fresh.is_stale)

            # 1. Modify source CSV -> both Phase 4 and Phase 5 become stale
            csv_file = (
                root
                / "Data"
                / "AI_Robotix_Hackathon_Papers"
                / "synth_paper_01"
                / "data"
                / "table_1.csv"
            )
            orig_csv = csv_file.read_text(encoding="utf-8")
            csv_file.write_text(orig_csv + "C16,Yes\n", encoding="utf-8")

            s4_mod = check_artifact_staleness(p4_path, project_root=root)
            s5_mod = check_artifact_staleness(p5_path, project_root=root)
            self.assertTrue(s4_mod.is_stale)
            self.assertTrue(any(r.startswith("modified_input:") for r in s4_mod.reasons))
            self.assertTrue(s5_mod.is_stale)
            self.assertTrue(
                any(r.startswith("modified_input:") for r in s5_mod.reasons)
                or any(r.startswith("upstream_stale:") for r in s5_mod.reasons)
            )

            # Re-extract and re-save ONLY Phase 4 -> Phase 4 is fresh again,
            # while Phase 5 detects modified_upstream!
            refreshed_claims = extract_claims_for_collection(
                config=ClaimExtractionConfig(
                    project_root=root, include_documentation_files=True
                )
            )
            save_phase4_paper_claims(
                refreshed_claims.papers[0],
                output_path=p4_path,
                project_root=root,
                claim_config=ClaimExtractionConfig(include_documentation_files=True),
            )

            s4_refreshed = check_artifact_staleness(p4_path, project_root=root)
            s5_up_stale = check_artifact_staleness(p5_path, project_root=root)
            self.assertFalse(s4_refreshed.is_stale)
            self.assertTrue(s5_up_stale.is_stale)
            self.assertTrue(
                any(r.startswith("modified_upstream:") for r in s5_up_stale.reasons)
            )

            # 2. Delete source file -> missing_input detected
            csv_file.unlink()
            s4_missing = check_artifact_staleness(p4_path, project_root=root)
            self.assertTrue(s4_missing.is_stale)
            self.assertTrue(
                any(r.startswith("missing_input:") for r in s4_missing.reasons)
            )


@unittest.skipUnless(
    (_PROJECT_ROOT_FOR_CORPUS / _PAPERS_DIR_FOR_CORPUS).is_dir(),
    "CORPUS: requires the hackathon starter papers in Data/AI_Robotix_Hackathon_Papers "
    "(not distributed with the repository)",
)
class TestArtifactStoreRealStarterPaperIntegration(unittest.TestCase):
    """Tests persistence, upstream verification, and freshness against a real starter paper."""

    def test_real_starter_paper_01_meigs_persistence_round_trip(self) -> None:
        from src.claim_extractor import extract_claims_for_paper
        from src.document_inventory import DEFAULT_PROJECT_ROOT, build_document_inventory
        from src.evidence_verifier import verify_paper

        inv = build_document_inventory(project_root=DEFAULT_PROJECT_ROOT)
        meigs_entry = next(
            p
            for p in inv["papers"]
            if p["paper_id"] == "01_Meigs_2008_Type_2_Diabetes"
        )
        p4_meigs = extract_claims_for_paper(meigs_entry)
        p5_meigs = verify_paper(p4_meigs)

        with tempfile.TemporaryDirectory() as tmp_dir:
            out_root = Path(tmp_dir)
            p4_target = (
                out_root
                / "outputs"
                / "phase4_claims"
                / "01_Meigs_2008_Type_2_Diabetes.claims.json"
            )
            p5_target = (
                out_root
                / "outputs"
                / "phase5_verification"
                / "01_Meigs_2008_Type_2_Diabetes.verification.json"
            )

            # Save Phase 4 & Phase 5 inside temporary outputs/ while resolving real inputs from DEFAULT_PROJECT_ROOT
            # Copy relative input pointers by saving into out_root after symlinking/referencing or checking envelope
            written_p4, env_p4 = save_phase4_paper_claims(
                p4_meigs,
                output_path=p4_target,
                project_root=out_root,
            )
            written_p5, env_p5 = save_phase5_paper_verification(
                p5_meigs,
                upstream_phase4_path=written_p4,
                upstream_phase4_envelope=env_p4,
                output_path=p5_target,
                project_root=out_root,
            )

            loaded_p4 = load_artifact(written_p4, project_root=out_root)
            loaded_p5 = load_artifact(
                written_p5, project_root=out_root, verify_upstream=True
            )
            self.assertEqual(loaded_p4["payload"]["summary"]["claim_count"], 42)
            self.assertEqual(loaded_p5["payload"]["summary"]["total_claims"], 42)
            self.assertEqual(
                loaded_p5["payload"]["summary"]["by_verdict"]["Verified"], 2
            )
            self.assertEqual(
                loaded_p5["payload"]["summary"][
                    "independently_verified_atomic_units"
                ],
                4,
            )
            self.assertEqual(
                loaded_p5["payload"]["summary"][
                    "internal_consistency_atomic_units"
                ],
                6,
            )


if __name__ == "__main__":
    unittest.main()
