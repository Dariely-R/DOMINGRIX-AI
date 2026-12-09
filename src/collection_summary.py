"""P4: collection summary and deliverable generation (DOSSIER_SPEC.md §6, §12).

The collection summary derives only from the paper dossiers (plus Phase 5's declared
dataset origins for material counts). It never attributes semantic analysis the system
does not perform: concordance and cross-paper contradictions are always ``NOT_ASSESSED``;
``shared_terms`` are exact literal tokens found in verified principal-claim quotes of ≥ 2
papers, each re-checked against its quote (T-CIT-10).

``generate_deliverables`` builds and validates every dossier, publishes each paper as an
all-or-nothing bundle, and writes the summary only if every dossier succeeded.

Usage (isolated output directory; nothing under Data/ or outputs/ is ever written):
    python -m src.collection_summary --output-root <dir> [--language en]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from src import dossier_rules as rules
from src.deliverables_io import resolve_output_dir, write_bundle
from src.dossier_builder import (
    COLLECTION_SCHEMA,
    CollectionInputs,
    DossierBuildError,
    build_dossier,
    compute_content_hash,
    generator_record,
    load_collection_inputs,
    schema_registry,
    serialize,
    validate_dossier,
    verify_content_hash,
)
from src.dossier_citations import SourceReader
from src.dossier_render import render_collection_markdown, render_dossier_markdown
from src.json_schema_subset import SchemaRegistry, SchemaValidationError

PHASE5_VERDICTS = ("Verified", "Contradicted", "Cannot be assessed")


class CollectionSummaryError(Exception):
    pass


def canonical(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """The exact JSON that will be written (canonical key order). The Markdown is always rendered
    from this form, so the written Markdown equals render(written JSON) byte for byte."""
    return json.loads(serialize(envelope).decode("utf-8"))


def dossier_relpath(paper_id: str, ext: str) -> str:
    return f"dossiers/{paper_id}.dossier.{ext}"


def shared_terms(dossiers: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    occurrences: dict[str, list[dict[str, str]]] = defaultdict(list)
    for d in dossiers:
        p = d["payload"]
        cits = {c["citation_id"]: c for c in p["citations"]}
        for pc in p["principal_claims"]:
            cit = cits[pc["citation_id"]]
            if cit["verification"]["status"] != "verified_exact":
                continue
            for term in sorted(rules.shared_term_candidates(cit["quote"])):
                occurrences[term].append({"paper_id": p["paper"]["paper_id"], "principal_number": pc["number"],
                                          "citation_id": pc["citation_id"]})
    out = []
    for term in sorted(occurrences):
        occ = occurrences[term]
        if len({o["paper_id"] for o in occ}) >= 2:
            out.append({"term": term, "match_type": "exact_token_in_verified_quote", "occurrences": occ})
    return out


def check_shared_terms(summary: Mapping[str, Any], dossiers: Mapping[str, Mapping[str, Any]]) -> None:
    """T-CIT-10: every shared term appears literally in each referenced verified quote."""
    for t in summary["payload"]["concordant_findings"]["shared_terms"]:
        for o in t["occurrences"]:
            cits = {c["citation_id"]: c for c in dossiers[o["paper_id"]]["payload"]["citations"]}
            cit = cits.get(o["citation_id"])
            if cit is None or t["term"] not in rules.SHARED_TERM_PATTERN.findall(cit["quote"]):
                raise CollectionSummaryError(f"Shared term {t['term']!r} not literally in {o['citation_id']}.")


def build_collection_summary(*, dossiers: list[Mapping[str, Any]], run_index: Mapping[str, str],
                             dataset_origins: Mapping[str, Mapping[str, str]], language: str,
                             project_root: Path, api_papers: Mapping[str, Mapping[str, Any]] | None = None,
                             ) -> dict[str, Any]:
    rules.catalogue(language)
    for d in dossiers:
        verify_content_hash(d)
        if d["language"] != language:
            raise CollectionSummaryError("Dossiers of a different language cannot be summarised together.")
    dossiers = sorted(dossiers, key=lambda d: d["payload"]["paper"]["paper_id"])
    papers, needed, within = [], [], {}
    by_sha: dict[str, set[tuple[str, str]]] = defaultdict(set)
    materials: dict[str, dict[str, int]] = {}
    for d in dossiers:
        p = d["payload"]
        pid = p["paper"]["paper_id"]
        claims = p["all_claims"]
        verdicts = Counter(c["phase5_verdict"] for c in claims)
        statuses = Counter(c["phase6_status"] for c in claims)
        row = {
            "paper_id": pid, "dossier_path": dossier_relpath(pid, "json"), "dossier_content_hash": d["content_hash"],
            "n_claims": len(claims), "n_principal": len(p["principal_claims"]),
            "verdicts": {v: verdicts.get(v, 0) for v in PHASE5_VERDICTS},
            "statuses": dict(sorted(statuses.items())),
            "recommendation_category": p["editorial_recommendation"]["category"],
            "support_basis": p["editorial_recommendation"]["support_basis"],
            "claims_with_executed_scientific_check": sum(1 for c in claims if c["highest_executed_scope"]),
        }
        if api_papers is not None:
            _cross_check_api(row, api_papers.get(pid))
        papers.append(row)
        within[pid] = len(p["reporting_problems"])
        for f in p["paper"]["documents"] + p["paper"]["datasets"]:
            if f.get("sha256"):
                by_sha[f["sha256"]].add((pid, f["path"]))
        counts: Counter = Counter()
        for m in p["data_check"]["data_materials"]:
            counts[f"material_type:{m['material_type']}"] += 1
            origin = (dataset_origins.get(pid) or {}).get(m["file"]["path"])
            if origin:
                counts[f"evidence_origin:{origin}"] += 1
        materials[pid] = dict(sorted(counts.items()))
        by_code: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for g in p["information_gaps"]:
            by_code[g["source_code"]].append(g)
        for code in sorted(by_code):
            items = by_code[code]
            ids = {g["issue_id"] for g in items}
            needed.append({
                "paper_id": pid, "source_code": code, "n_issues": len(items),
                "n_claims": len({u for g in items for u in g["claim_uids"]}),
                "question_ids": [q["question_id"] for q in p["author_questions"] if ids & set(q["issue_ids"])],
            })
    identical = []
    for sha in sorted(by_sha):
        entries = by_sha[sha]
        if len({pid for pid, _ in entries}) >= 2:
            identical.append({"sha256": sha, "files": sorted(path for _, path in entries)})
    payload = {
        "papers": papers,
        "concordant_findings": {"status": "NOT_ASSESSED", "statement": rules.render_template(language, "COLL-01"),
                                "shared_terms": shared_terms(dossiers)},
        "cross_paper_contradictions": {
            "status": "NOT_ASSESSED",
            "statement": rules.render_template(language, "COLL-02", n=sum(within.values())),
            "within_paper_reporting_problems": dict(sorted(within.items())),
        },
        "shared_data": {"identical_files_across_papers": identical, "data_materials_by_paper": materials},
        "additional_evidence_needed": needed,
        "general_limitations": [rules.render_template(language, f"LIM-0{n}") for n in range(1, 9)],
    }
    envelope = {
        "artifact_type": rules.ARTIFACT_TYPE_COLLECTION, "schema_version": rules.SCHEMA_VERSION,
        "rules_version": rules.RULES_VERSION, "language": language,
        "generator": generator_record(project_root),
        "inputs": {"run_index": dict(run_index),
                   "dossiers": [{"path": r["dossier_path"], "content_hash": r["dossier_content_hash"]} for r in papers]},
        "payload": payload,
    }
    envelope["content_hash"] = compute_content_hash(envelope)
    return envelope


def _cross_check_api(row: Mapping[str, Any], api: Mapping[str, Any] | None) -> None:
    """§6: figures come from the dossiers; any disagreement with the Phase 7 API fails."""
    if api is None:
        raise CollectionSummaryError(f"{row['paper_id']}: paper missing from the results API.")
    problems = []
    if api["counts"]["claims"] != row["n_claims"]:
        problems.append("claim count")
    api_verdicts = {k: v for k, v in (api["verification"]["by_verdict"] or {}).items() if v}
    if api_verdicts != {k: v for k, v in row["verdicts"].items() if v}:
        problems.append("Phase 5 verdicts")
    api_status = {k: v for k, v in (api["reproducibility"]["claims_by_status"] or {}).items() if v}
    if api_status != {k: v for k, v in row["statuses"].items() if v}:
        problems.append("Phase 6 statuses")
    if problems:
        raise CollectionSummaryError(f"{row['paper_id']}: dossier disagrees with the API on {', '.join(problems)}.")


def validate_collection_summary(summary: Mapping[str, Any], registry: SchemaRegistry,
                                dossiers: Mapping[str, Mapping[str, Any]], markdown: str | None = None) -> None:
    try:
        registry.validate(summary, COLLECTION_SCHEMA)
    except SchemaValidationError as exc:
        raise CollectionSummaryError(f"Schema validation failed: {exc}") from exc
    verify_content_hash(summary)
    for r in summary["payload"]["papers"]:
        if dossiers[r["paper_id"]]["content_hash"] != r["dossier_content_hash"]:
            raise CollectionSummaryError(f"{r['paper_id']}: dossier content_hash mismatch (T-HASH-05).")
    check_shared_terms(summary, dossiers)
    if markdown is not None and summary["content_hash"] not in markdown:
        raise CollectionSummaryError("Markdown does not carry the summary content_hash.")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


@dataclass
class GenerationReport:
    output_dir: Path
    written: dict[str, str] = field(default_factory=dict)
    failures: dict[str, str] = field(default_factory=dict)
    dossiers: dict[str, dict[str, Any]] = field(default_factory=dict)
    summary: dict[str, Any] | None = None

    @property
    def exit_code(self) -> int:
        return 1 if self.failures else 0


def generate_deliverables(*, project_root: Path, output_root: Path, language: str = rules.DEFAULT_LANGUAGE,
                          inputs: CollectionInputs | None = None, reader: SourceReader | None = None
                          ) -> GenerationReport:
    root = Path(project_root).resolve()
    rules.catalogue(language)  # D1: refuse before doing any work if the catalogue is not approved
    inputs = inputs or load_collection_inputs(root)
    out_dir = resolve_output_dir(output_root, run_index_hash=inputs.run_index["content_hash"], language=language,
                                 project_root=root)
    reader = reader or SourceReader(root)
    registry = schema_registry(root)
    report = GenerationReport(output_dir=out_dir)
    for paper in inputs.papers:
        pid = paper.paper_id
        try:
            dossier = canonical(build_dossier(paper, reader=reader, language=language, project_root=root))
            markdown = render_dossier_markdown(dossier)
            validate_dossier(dossier, reader=reader, registry=registry, markdown=markdown)
            if render_dossier_markdown(dossier) != markdown:
                raise DossierBuildError("Markdown rendering is not deterministic.")
            report.written.update(write_bundle({
                out_dir / dossier_relpath(pid, "json"): serialize(dossier),
                out_dir / dossier_relpath(pid, "md"): markdown.encode("utf-8"),
            }, base_dir=out_dir))
            report.dossiers[pid] = dossier
        except Exception as exc:  # one paper failing never stops the others (T-CIT-09)
            report.failures[pid] = f"{type(exc).__name__}: {exc}"
    if report.failures:
        report.failures["collection_summary"] = "not generated: at least one dossier failed"
        return report
    try:
        origins = {p.paper_id: ((p.phase5.get("payload") or {}).get("summary") or {}).get("dataset_origins") or {}
                   for p in inputs.papers}
        api = ({p["paper_id"]: p for p in inputs.repository.list_papers()} if inputs.repository else None)
        summary = canonical(build_collection_summary(
            dossiers=list(report.dossiers.values()), run_index=inputs.run_index, dataset_origins=origins,
            language=language, project_root=root, api_papers=api))
        md = render_collection_markdown(summary)
        validate_collection_summary(summary, registry, report.dossiers, md)
        report.written.update(write_bundle({out_dir / "collection_summary.json": serialize(summary),
                                            out_dir / "collection_summary.md": md.encode("utf-8")},
                                           base_dir=out_dir))
        report.summary = summary
    except Exception as exc:
        report.failures["collection_summary"] = f"{type(exc).__name__}: {exc}"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate DOMINGRIX AI dossiers and collection summary.")
    parser.add_argument("--output-root", required=True, help="Root folder for deliverables (never Data/ or outputs/).")
    parser.add_argument("--language", default=rules.DEFAULT_LANGUAGE, choices=rules.SUPPORTED_LANGUAGES)
    parser.add_argument("--project-root", default=str(Path(__file__).resolve().parent.parent))
    args = parser.parse_args(argv)
    try:
        report = generate_deliverables(project_root=Path(args.project_root), output_root=Path(args.output_root),
                                       language=args.language)
    except Exception as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(f"Output folder: {report.output_dir}")
    for path, status in sorted(report.written.items()):
        print(f"  {status:16s} {path}")
    for name, reason in sorted(report.failures.items()):
        print(f"  FAILED {name}: {reason}", file=sys.stderr)
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
