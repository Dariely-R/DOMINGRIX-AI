"""Synthetic fixtures for the P3/P4 dossier tests.

Builds a tiny, self-contained project in a temporary folder (one PDF written byte by
byte, one CSV) plus Phase 4/5/6 envelopes that reference it. Nothing here touches the
real ``Data/`` or ``outputs/`` folders.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

from src.artifact_store import compute_claim_uid
from src.dossier_builder import CollectionInputs, PaperInputs
from src.dossier_citations import SourceReader

PAPERS_ROOT = "Data/Papers"

PAGE1 = [
    "Results",
    "The treatment reduced the marker by 12% in the APOE cohort.",
    "Patients with the variant showed higher risk",
    "of the outcome than controls.",
    "This suggests a causal mechanism involving APOE.",
    "Source code is available at github.com/example/repo",
]
PAGE2 = [
    "Discussion",
    "The marker reduction was consistent across all sites.",
]
CSV_TEXT = "group,people,events\nTreated,100,12\nControl,100,20\n"


def _pdf_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path: Path, pages: list[list[str]]) -> None:
    """Writes a minimal valid PDF (Helvetica, one text line per entry)."""
    objects: list[bytes] = []
    n_pages = len(pages)
    page_ids = [3 + 2 * i for i in range(n_pages)]
    font_id = 3 + 2 * n_pages
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode())
    for i, lines in enumerate(pages):
        content_id = page_ids[i] + 1
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content_id} 0 R "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> >>".encode()
        )
        ops = ["BT", "/F1 11 Tf", "14 TL", "72 740 Td"]
        for j, line in enumerate(lines):
            ops.append(f"({_pdf_escape(line)}) Tj" if j == 0 else f"T* ({_pdf_escape(line)}) Tj")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for idx, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{idx} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(out))


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


H64 = "ab" * 32


def _p5_result(claim: dict, *, verdict="Cannot be assessed", gap=None, evidence=(), unavailable=(),
               independence="none", internal=(), indep_ids=(), flags=(), level="moderate") -> dict:
    return {
        "claim_id": claim["claim_id"], "claim_uid": claim["claim_uid"], "verdict": verdict,
        "verification_scope": "unverified" if verdict != "Verified" else "published_report_consistency_verification",
        "evidence_strength": "no_evidence_found" if not evidence else "indirect_evidence",
        "independence": independence, "confidence": {"level": level},
        "assessment_gap_reason": gap, "reasoning_summary": f"Synthetic reasoning for {claim['claim_id']}.",
        "matched_evidence": list(evidence), "unavailable_data": list(unavailable),
        "limitations_and_assumptions": ["Synthetic limitation."], "uncertainty_flags": list(flags),
        "discrepancy_categories": [], "internal_consistency_subclaim_ids": list(internal),
        "independently_verified_subclaim_ids": list(indep_ids), "unassessed_subclaim_ids": [],
        "checks": [],
    }


def build_synthetic(root: Path, *, paper_id: str = "01_Synth_2020_Example", folder: str | None = None,
                    with_claims: bool = True) -> PaperInputs:
    folder = folder or paper_id
    base = root / PAPERS_ROOT / folder
    pdf = base / "paper.pdf"
    csv_path = base / "data" / "table.csv"
    if not pdf.exists():
        write_pdf(pdf, [PAGE1, PAGE2])
        csv_path.parent.mkdir(parents=True, exist_ok=True)
        csv_path.write_bytes(CSV_TEXT.encode("utf-8"))
    reader = SourceReader(root)
    rel_pdf = pdf.relative_to(root).as_posix()
    rel_csv = csv_path.relative_to(root).as_posix()
    page1 = reader.page_text(rel_pdf, 1)
    page2 = reader.page_text(rel_pdf, 2)

    def pdf_claim(n, text, page_text, page, category, section, uncertainty=()):
        start = page_text.index(text)
        prov = {"paper_id": paper_id, "source_file": rel_pdf, "source_sha256": sha(pdf), "page_number": page,
                "char_start": start, "char_end": start + len(text), "row_number": None, "row_range": None,
                "section": section, "table_or_figure_id": None, "worksheet_name": None,
                "document_role": "main_document", "dataset_reference_id": None, "raw_section_heading": section}
        return {"claim_id": f"{paper_id}::CLM-{n:04d}", "claim_uid": compute_claim_uid(prov, text),
                "category": category, "verbatim_text": text, "provenance": prov, "is_ambiguous": False,
                "uncertainty_reasons": list(uncertainty)}

    claims, results, claim_results, checks = [], [], [], []
    if with_claims:
        c1 = pdf_claim(1, PAGE1[1], page1, 1, "primary_finding", "results")
        c3 = pdf_claim(3, PAGE1[4], page1, 1, "interpretation", "discussion")
        c4 = pdf_claim(4, PAGE2[1], page2, 2, "secondary_finding", "discussion")
        row_text = "group=Treated; people=100; events=12"
        prov2 = {"paper_id": paper_id, "source_file": rel_csv, "source_sha256": sha(csv_path), "page_number": None,
                 "char_start": None, "char_end": None, "row_number": 2, "row_range": [2, 2],
                 "section": "tabular_data", "table_or_figure_id": "table 1", "worksheet_name": None,
                 "document_role": "data", "dataset_reference_id": f"{paper_id}::DS-0001",
                 "raw_section_heading": "table.csv"}
        c2 = {"claim_id": f"{paper_id}::CLM-0002", "claim_uid": compute_claim_uid(prov2, row_text),
              "category": "secondary_finding", "verbatim_text": row_text, "provenance": prov2, "is_ambiguous": True,
              "uncertainty_reasons": ["tabular_row_without_prose_context"]}
        claims = [c1, c2, c3, c4]
        normalized_excerpt = "Patients with the variant showed higher risk of the outcome than controls."
        ev_page = {"source_file": rel_pdf, "source_sha256": sha(pdf), "page_number": 1, "row_numbers": [],
                   "row_range": None, "worksheet_or_object": None, "section": "results", "table_or_figure_id": None,
                   "excerpt_or_row_snapshot": normalized_excerpt, "source_type": "manuscript_narrative"}
        ev_row = {"source_file": rel_csv, "source_sha256": sha(csv_path), "page_number": None, "row_numbers": [2],
                  "row_range": None, "worksheet_or_object": None, "section": "tabular_data",
                  "table_or_figure_id": "table 1", "excerpt_or_row_snapshot": row_text,
                  "source_type": "structured_evidence"}
        ev_desc = {**ev_row, "row_numbers": [2, 3],
                   "excerpt_or_row_snapshot": f"Matched 2 row(s) in {rel_csv}"}
        ev_file = {**ev_row, "row_numbers": [], "excerpt_or_row_snapshot": "Columns available: group, people"}
        results = [
            _p5_result(c1, gap="missing_underlying_data", evidence=[ev_page, ev_desc, ev_file],
                       unavailable=["Individual-level data are not provided."]),
            _p5_result(c2, gap="compound_claim_partially_unverifiable", evidence=[ev_row],
                       internal=[f"{c2['claim_id']}::U01"], flags=["tabular_row_without_prose_context"],
                       unavailable=["Raw observations are not provided."]),
            _p5_result(c3, gap="non_empirical_interpretation_or_hypothesis"),
            _p5_result(c4, gap="missing_underlying_data", independence="independent_source",
                       unavailable=["Site-level data are not provided."]),
        ]
        checks = [
            {"check_id": "synth/consistency:row2", "category": "internal_consistency", "dimension": "data",
             "status": "REPRODUCED", "description": "Events within people", "explanation": "12 <= 100 holds.",
             "reported": {"events": 12}, "reproduced": None, "limitations": [], "claim_uids": [c2["claim_uid"]]},
            {"check_id": "synth/method_reexecution", "category": "original_analysis_reproduction",
             "dimension": "methodological", "status": "NOT_ASSESSABLE", "description": "Re-execution",
             "explanation": "The test that produced the effect is not described.", "reported": None,
             "reproduced": None, "limitations": ["Only summary counts available."], "claim_uids": [c2["claim_uid"]]},
            {"check_id": "synth/source_hash_matches_manifest", "category": "provenance", "dimension": "data",
             "status": "REPRODUCED", "description": "Hash", "explanation": "Hash matches.", "reported": None,
             "reproduced": None, "limitations": [], "claim_uids": [c2["claim_uid"]]},
        ]
        na_dims = [{"dimension": d, "status": "NOT_ASSESSABLE", "checks_performed": 0, "checks_passed": 0,
                    "explanation": "No recipe covers this claim. This is not evidence against the claim."}
                   for d in ("computational", "statistical", "data", "methodological")]
        na_scope = {"executed_scopes": [], "highest_executed_scope": None, "not_assessable_scopes": [],
                    "original_analysis_reproduced": False, "provenance_checks": {"verified": 0},
                    "notice": "No independent scientific check could be executed for this claim."}
        for chk in checks:  # c4 (a principal prose claim) shares the partial recipe with c2
            chk["claim_uids"] = [c2["claim_uid"], c4["claim_uid"]]
        for c in claims:
            if c is c2 or c is c4:
                claim_results.append({
                    "claim_uid": c["claim_uid"], "claim_id": c["claim_id"], "status": "PARTIALLY_REPRODUCED",
                    "check_ids": [x["check_id"] for x in checks],
                    "assessment_scope": {"executed_scopes": ["internal_consistency"],
                                         "highest_executed_scope": "internal_consistency",
                                         "not_assessable_scopes": ["original_analysis_reproduction"],
                                         "original_analysis_reproduced": False,
                                         "provenance_checks": {"verified": 1},
                                         "notice": "PARTIALLY_REPRODUCED does NOT mean the scientific claim was "
                                                   "reproduced. Only these scopes were checked: internal_consistency."},
                    "dimensions": [
                        {"dimension": "data", "status": "REPRODUCED", "checks_performed": 1, "checks_passed": 1,
                         "explanation": "1/1 executed check(s) within tolerance."},
                        {"dimension": "methodological", "status": "NOT_ASSESSABLE", "checks_performed": 0,
                         "checks_passed": 0, "explanation": "The test that produced the effect is not described."},
                    ],
                })
            else:
                claim_results.append({"claim_uid": c["claim_uid"], "claim_id": c["claim_id"],
                                      "status": "NOT_ASSESSABLE", "check_ids": [],
                                      "assessment_scope": copy.deepcopy(na_scope), "dimensions": copy.deepcopy(na_dims)})

    def cat_counts():
        out: dict[str, dict[str, int]] = {}
        for c in checks:
            out.setdefault(c["category"], {})
            out[c["category"]][c["status"]] = out[c["category"]].get(c["status"], 0) + 1
        return out

    phase4 = {"content_hash": "11" * 32, "payload": {"documents": [{"claims": claims}]}}
    phase5 = {"content_hash": "22" * 32, "payload": {"results": results, "summary": {
        "dataset_origins": {rel_csv: "published_table_or_figure_extract"}}}}
    phase6 = {"content_hash": "33" * 32, "payload": {"claim_results": claim_results, "checks": checks,
                                                     "summary": {"checks_by_category": cat_counts()}}}
    inventory_entry = {"paper_id": paper_id, "files": [
        {"relative_path": rel_pdf, "file_format": "PDF", "document_role": "main_document",
         "size_bytes": pdf.stat().st_size},
        {"relative_path": rel_csv, "file_format": "CSV", "document_role": "data",
         "size_bytes": csv_path.stat().st_size},
    ]}
    return PaperInputs(
        paper_id=paper_id, phase4=phase4, phase5=phase5, phase6=phase6,
        phase4_path=f"outputs/phase4_claims/{paper_id}.claims.json",
        phase5_path=f"outputs/phase5_verification/{paper_id}.verification.json",
        phase6_path=f"outputs/phase6_reproducibility/{paper_id}.reproducibility.json",
        inventory_entry=inventory_entry, papers_root=PAPERS_ROOT,
        sources_rows={f"{folder}/data/table.csv": {"material_type": "Extract from publication"}},
        run_index={"path": "outputs/phase6_reproducibility/run_index.json", "content_hash": "cd" * 32},
        document_inventory_sha256="44" * 32, sources_csv_sha256="55" * 32,
    )


def synthetic_collection(root: Path, papers: list[PaperInputs]) -> CollectionInputs:
    return CollectionInputs(project_root=root, run_index=papers[0].run_index, papers=papers, repository=None)
