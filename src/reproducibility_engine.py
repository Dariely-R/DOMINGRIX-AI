"""Phase 6 Reproducibility Engine for DOMINGRIX AI.

Pipeline per paper:
1. Load Phase 4 + Phase 5 artifacts through ``artifact_store`` (hash, schema and
   staleness checks) and join them on ``claim_uid``; refuse stale/invalid inputs.
2. For each declarative recipe: verify the source file against the recipe hash and
   ``sources.csv``, stream it with ``document_reader.iter_csv_rows``, and run the
   recipe's kernel.
3. Compare numbers quoted in Phase 4 claim text with recomputed / transcribed values.
4. Link every check to the claims it informs and classify each claim along the
   computational, statistical, data and methodological dimensions.

Phase 5 outcomes (verdicts, ``passed`` flags) are copied as context only and are
never used as reproducibility evidence: every result here is recomputed.

Determinism: ``run_collection`` builds every report twice and refuses to persist
unless both runs produce identical content hashes. Phase 4/5 are never re-run.
"""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, replace
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from src.artifact_store import _sha256_file
from src.document_inventory import DEFAULT_PAPERS_REL_DIR, DEFAULT_PROJECT_ROOT
from src.document_reader import iter_csv_rows
from src.reproducibility_classifier import (
    assessment_scope,
    classify_claim,
    is_transcription_only,
    scope_notice,
)
from src.reproducibility_loader import (
    InvalidInputError,
    LoadedPaper,
    ReproducibilityInputError,
    StaleInputError,
    discover_paper_ids,
    load_paper,
)
from src.reproducibility_store import (
    ARTIFACT_TYPE_PHASE6_PAPER,
    ARTIFACT_TYPE_PHASE6_RUN_INDEX,
    PHASE6_SCHEMA_VERSION,
    save_phase6_artifact,
    seal_envelope,
)
from src.reproducibility_types import (
    ReproducibilityDimension as Dim,
    ReproducibilityResult,
    ReproducibilityStatus as Status,
)
from src.reproduction_kernels import (
    CATEGORY_INTERNAL_CONSISTENCY,
    CATEGORY_ORIGINAL_ANALYSIS,
    CATEGORY_PROVENANCE,
    TABLE_KERNELS,
    DerivedValue,
    KernelCheck,
    MalformedInputError,
    check_z_two_sided_p,
    compare_text_literal,
    locate_literals,
)
from src.reproduction_recipes import (
    DEFAULT_RECIPES,
    SOURCE_KIND_CSV,
    ReproductionRecipe,
    recipes_for_paper,
)

PHASE6_MODULES: tuple[str, ...] = (
    "src/reproducibility_types.py",
    "src/tolerance_policy.py",
    "src/reproduction_kernels.py",
    "src/reproduction_recipes.py",
    "src/reproducibility_loader.py",
    "src/reproducibility_classifier.py",
    "src/reproducibility_store.py",
    "src/reproducibility_engine.py",
)

NO_RECIPE_EXPLANATION = (
    "No Phase 6 reproduction recipe covers this claim, so no independent recomputation was "
    "attempted. This is not evidence against the claim."
)
INPUT_STATUS_VALID = "VALID"
PHASE5_CONTEXT_NOTE = "Context only: Phase 5 outcomes are not used as reproducibility evidence."


class DeterminismError(RuntimeError):
    """Two independent runs produced different content."""


# ---------------------------------------------------------------------------
# Provenance helpers
# ---------------------------------------------------------------------------


def generator_record() -> dict[str, Any]:
    code_root = DEFAULT_PROJECT_ROOT.resolve()
    return {
        "engine": "deterministic_phase6_v1",
        "modules": {rel: _sha256_file(code_root / rel) for rel in PHASE6_MODULES},
    }


def load_sources_manifest(project_root: Path) -> dict[str, str]:
    """Maps project-relative source paths to the SHA-256 published in ``sources.csv``."""
    manifest = project_root / DEFAULT_PAPERS_REL_DIR / "sources.csv"
    if not manifest.is_file():
        return {}
    prefix = DEFAULT_PAPERS_REL_DIR.as_posix()
    out: dict[str, str] = {}
    for row in iter_csv_rows(manifest):
        rel, sha = row.values.get("file"), row.values.get("sha256")
        if isinstance(rel, str) and isinstance(sha, str) and rel.strip():
            out[f"{prefix}/{rel.strip()}"] = sha.strip().lower()
    return out


# ---------------------------------------------------------------------------
# Recipe execution
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RecipeExecution:
    recipe: ReproductionRecipe
    checks: tuple[KernelCheck, ...]
    derived: Mapping[str, DerivedValue]
    input_record: Mapping[str, Any] | None


def _data_check(
    check_id: str, status: Status, description: str, explanation: str,
    *, category: str = CATEGORY_INTERNAL_CONSISTENCY, **kw: Any,
) -> KernelCheck:
    return KernelCheck(
        check_id=check_id, dimension=Dim.DATA, status=status,
        description=description, explanation=explanation, category=category, **kw,
    )


def _source_checks(
    recipe: ReproductionRecipe, root: Path, sources: Mapping[str, str]
) -> tuple[list[KernelCheck], Mapping[str, Any] | None, bool]:
    """Verifies the recipe's source file. Returns (checks, input_record, usable)."""
    path = root / recipe.source_file
    if not path.is_file():
        return [
            _data_check(
                "source_available", Status.NOT_ASSESSABLE, "Source file is available",
                f"Source file {recipe.source_file} is not available; nothing could be recomputed.",
                category=CATEGORY_PROVENANCE,
            )
        ], None, False
    sha = _sha256_file(path)
    record = {"relative_path": recipe.source_file, "sha256": sha}
    if sha != recipe.source_sha256:
        return [
            _data_check(
                "source_hash_matches_recipe", Status.STALE_INPUT, "Source file matches the recipe's SHA-256",
                f"Source SHA-256 {sha} differs from recipe {recipe.source_sha256}; the recipe no longer applies.",
                category=CATEGORY_PROVENANCE,
            )
        ], record, False
    checks = [
        _data_check(
            "source_hash_matches_recipe", Status.REPRODUCED, "Source file matches the recipe's SHA-256",
            f"Source file SHA-256 {sha} matches the recipe.",
                category=CATEGORY_PROVENANCE,
        )
    ]
    published = sources.get(recipe.source_file)
    if published is None:
        checks.append(_data_check(
            "source_hash_matches_manifest", Status.NOT_ASSESSABLE, "Source file matches sources.csv",
            f"{recipe.source_file} is not listed in sources.csv; provenance could not be cross-checked.",
                category=CATEGORY_PROVENANCE,
        ))
    else:
        ok = published == sha
        checks.append(_data_check(
            "source_hash_matches_manifest", Status.REPRODUCED if ok else Status.NOT_REPRODUCED,
            "Source file matches sources.csv",
            f"sources.csv SHA-256 {published} {'matches' if ok else 'DIFFERS FROM'} the file on disk.",
                category=CATEGORY_PROVENANCE,
        ))
    return checks, record, True


def execute_recipe(
    recipe: ReproductionRecipe,
    loaded: LoadedPaper,
    *,
    project_root: Path,
    sources: Mapping[str, str],
) -> RecipeExecution:
    claims = {c.claim_uid: c for c in loaded.claims}
    checks, input_record, usable = _source_checks(recipe, project_root, sources)
    derived: dict[str, DerivedValue] = {}

    if usable and recipe.source_kind == SOURCE_KIND_CSV:
        try:
            rows = [(r.row_number, r.values) for r in iter_csv_rows(project_root / recipe.source_file)]
            output = TABLE_KERNELS[recipe.kernel](rows, recipe.params)
            checks.extend(output.checks)
            derived.update(output.derived)
        except (MalformedInputError, OSError, UnicodeDecodeError) as exc:
            checks.append(_data_check(
                "kernel_input", Status.INVALID_INPUT, "Source table parses as the recipe requires",
                f"Malformed source table: {exc}",
            ))
            usable = False
    elif usable:
        uid = recipe.params["claim_uid"]
        claim = claims.get(uid)
        if claim is None:
            checks.append(_data_check(
                "text_claim_present", Status.INVALID_INPUT, "Referenced claim exists",
                f"Recipe references claim_uid {uid} which is not in the Phase 4/5 artifacts.",
            ))
        else:
            prov_sha = (claim.phase4_claim.get("provenance") or {}).get("source_sha256")
            if prov_sha != recipe.source_sha256:
                checks.append(_data_check(
                    "claim_source_hash", Status.STALE_INPUT, "Claim text comes from the recipe's source",
                    f"Claim {claim.claim_id} provenance SHA-256 {prov_sha} differs from the recipe source.",
                category=CATEGORY_PROVENANCE,
                    claim_uids=(uid,),
                ))
            else:
                try:
                    _, (z, p) = locate_literals(
                        str(claim.phase4_claim.get("verbatim_text", "")),
                        recipe.params["anchor"],
                        (recipe.params["z_literal"], recipe.params["p_literal"]),
                    )
                    checks.append(replace(check_z_two_sided_p("z_to_p", z=z, p=p), claim_uids=(uid,)))
                    checks.append(KernelCheck(
                        check_id="z_statistic_recomputation",
                        dimension=Dim.STATISTICAL,
                        status=Status.NOT_ASSESSABLE,
                        description="Recomputation of the published Z statistic",
                        explanation=recipe.params["z_recomputation_gap"],
                        claim_uids=(uid,),
                        category=CATEGORY_ORIGINAL_ANALYSIS,
                    ))
                except MalformedInputError as exc:
                    checks.append(_data_check(
                        "text_literals", Status.INVALID_INPUT, "Quoted numbers located in claim text",
                        str(exc), claim_uids=(uid,),
                    ))

    if usable:
        for tc in recipe.text_comparisons:
            claim = claims.get(tc.claim_uid)
            rows = tuple(sorted({r for k in tc.derived_keys if k in derived for r in derived[k].rows}))
            if claim is None:
                checks.append(_data_check(
                    f"text:{tc.claim_uid[:12]}", Status.INVALID_INPUT, tc.description,
                    f"Recipe references claim_uid {tc.claim_uid} which is not in the Phase 4/5 artifacts.",
                    rows=rows,
                ))
                continue
            short = claim.claim_id.rsplit("::", 1)[-1]
            try:
                _, numbers = locate_literals(str(claim.phase4_claim.get("verbatim_text", "")), tc.anchor, tc.literals)
            except MalformedInputError as exc:
                checks.append(_data_check(
                    f"text:{short}:{tc.anchor[:24]}", Status.INVALID_INPUT, tc.description, str(exc),
                    rows=rows, claim_uids=(tc.claim_uid,),
                ))
                continue
            for number, key in zip(numbers, tc.derived_keys, strict=True):
                if key not in derived:
                    checks.append(_data_check(
                        f"text:{short}:{key}", Status.NOT_ASSESSABLE, tc.description,
                        f"Derived value {key!r} could not be computed from the source table.",
                        claim_uids=(tc.claim_uid,),
                    ))
                    continue
                checks.append(compare_text_literal(
                    f"text:{short}:{key}",
                    reported=number,
                    derived=derived[key],
                    claim_uid=tc.claim_uid,
                    description=f"{tc.description} [{key}]",
                    assumptions=tc.assumptions,
                ))

    checks.append(KernelCheck(
        check_id="method_reexecution",
        dimension=Dim.METHODOLOGICAL,
        status=Status.NOT_ASSESSABLE,
        description="Re-execution of the original analysis method",
        explanation=recipe.methodological_gap,
        limitations=recipe.limitations,
        category=CATEGORY_ORIGINAL_ANALYSIS,
    ))
    prefixed = tuple(
        replace(c, check_id=f"{recipe.recipe_id}/{c.check_id}",
                assumptions=tuple(dict.fromkeys(c.assumptions + recipe.assumptions)))
        for c in checks
    )
    return RecipeExecution(recipe, prefixed, derived, input_record)


# ---------------------------------------------------------------------------
# Claim linkage & classification
# ---------------------------------------------------------------------------


def _link_checks(execution: RecipeExecution, loaded: LoadedPaper) -> list[KernelCheck]:
    """Assigns each check the claim_uids it informs."""
    recipe = execution.recipe
    if recipe.source_kind == SOURCE_KIND_CSV:
        by_row: dict[int, list[str]] = {}
        for c in loaded.claims:
            prov = c.phase4_claim.get("provenance") or {}
            if prov.get("source_file") == recipe.source_file and isinstance(prov.get("row_number"), int):
                by_row.setdefault(prov["row_number"], []).append(c.claim_uid)
        table_uids = sorted(u for uids in by_row.values() for u in uids)
    else:
        by_row, table_uids = {}, [recipe.params["claim_uid"]]
    known = {c.claim_uid for c in loaded.claims}
    recipe_level_uids = set(table_uids) | {tc.claim_uid for tc in recipe.text_comparisons if tc.claim_uid in known}

    linked = []
    for check in execution.checks:
        uids = set(check.claim_uids)
        if check.rows:
            uids.update(u for r in check.rows for u in by_row.get(r, ()))
        if not check.rows and not check.claim_uids:
            uids.update(recipe_level_uids)
        linked.append(replace(check, claim_uids=tuple(sorted(uids))))
    return linked


def _phase5_verdict(result: Mapping[str, Any]) -> Any:
    return result.get("final_verdict", result.get("verdict"))


def _result_to_dict(result: ReproducibilityResult) -> dict[str, Any]:
    return {
        "paper_id": result.paper_id,
        "claim_uid": result.claim_uid,
        "status": result.status.value,
        "recipe_id": result.recipe_id,
        "source_sha256": result.source_sha256,
        "reasons": list(result.reasons),
        "dimensions": [
            {
                "dimension": d.dimension.value,
                "status": d.status.value,
                "explanation": d.explanation,
                "checks_performed": d.checks_performed,
                "checks_passed": d.checks_passed,
            }
            for d in result.dimensions
        ],
    }


def assess_loaded_paper(
    loaded: LoadedPaper,
    recipes: Sequence[ReproductionRecipe],
    *,
    project_root: Path,
    sources: Mapping[str, str],
) -> tuple[list[dict[str, Any]], list[KernelCheck], list[dict[str, Any]], list[RecipeExecution]]:
    executions = [execute_recipe(r, loaded, project_root=project_root, sources=sources) for r in recipes]
    all_checks: list[KernelCheck] = []
    recipe_by_check: dict[str, ReproductionRecipe] = {}
    for ex in executions:
        for check in _link_checks(ex, loaded):
            all_checks.append(check)
            recipe_by_check[check.check_id] = ex.recipe
    all_checks.sort(key=lambda c: c.check_id)

    claim_results = []
    for claim in sorted(loaded.claims, key=lambda c: (c.claim_id, c.claim_uid)):
        mine = [c for c in all_checks if claim.claim_uid in c.claim_uids]
        recipes_used = sorted({recipe_by_check[c.check_id].recipe_id for c in mine})
        status, dims = classify_claim(mine, unassessed_explanation=NO_RECIPE_EXPLANATION)
        reasons = sorted(
            c.check_id for c in mine
            if c.status in (Status.NOT_REPRODUCED, Status.INVALID_INPUT, Status.STALE_INPUT)
        )
        if not mine:
            reasons.append("no_reproduction_recipe")
        scope = assessment_scope(mine)
        if mine and status is Status.NOT_ASSESSABLE and is_transcription_only(scope):
            reasons.append("transcription_only")
        source_shas = {recipe_by_check[c.check_id].source_sha256 for c in mine}
        result = ReproducibilityResult(
            paper_id=loaded.paper_id,
            claim_uid=claim.claim_uid,
            status=status,
            dimensions=dims,
            recipe_id=",".join(recipes_used) or None,
            source_sha256=next(iter(source_shas)) if len(source_shas) == 1 else None,
            reasons=tuple(reasons),
        )
        record = _result_to_dict(result)
        prov = claim.phase4_claim.get("provenance") or {}
        record.update({
            "claim_id": claim.claim_id,
            "claim_category": claim.phase4_claim.get("category"),
            "claim_source_file": prov.get("source_file"),
            "recipe_ids": recipes_used,
            "check_ids": [c.check_id for c in mine],
            "phase5_context": {"final_verdict": _phase5_verdict(claim.phase5_result), "note": PHASE5_CONTEXT_NOTE},
            "assessment_scope": {**scope, "notice": scope_notice(status, scope)},
        })
        claim_results.append(record)

    inputs = {ex.input_record["relative_path"]: dict(ex.input_record) for ex in executions if ex.input_record}
    return claim_results, all_checks, [inputs[k] for k in sorted(inputs)], executions


def _summary(claim_results: Sequence[Mapping[str, Any]], checks: Sequence[KernelCheck]) -> dict[str, Any]:
    claim_counts = Counter(r["status"] for r in claim_results)
    check_counts = Counter(c.status.value for c in checks)
    return {
        "claims_total": len(claim_results),
        "claims_with_recipe": sum(1 for r in claim_results if r["recipe_ids"]),
        "claims_by_status": {s.value: claim_counts.get(s.value, 0) for s in Status},
        "checks_total": len(checks),
        "checks_by_status": {s.value: check_counts.get(s.value, 0) for s in Status},
        "checks_by_category": {
            cat: {s.value: sum(1 for c in checks if c.category == cat and c.status is s) for s in Status}
            for cat in sorted({c.category for c in checks})
        },
        "claims_by_highest_executed_scope": dict(sorted(Counter(
            str(r["assessment_scope"]["highest_executed_scope"]) for r in claim_results
        ).items())),
        "checks_by_dimension": {
            d.value: {s.value: sum(1 for c in checks if c.dimension is d and c.status is s) for s in Status}
            for d in Dim
        },
        "interpretation_notice": (
            "Counts describe individual atomic checks and claims. They are not a global "
            "reproducibility verdict for the paper. PARTIALLY_REPRODUCED never means the "
            "scientific claim was reproduced; see each claim's assessment_scope. Provenance "
            "(hash) checks verify data origin, not scientific reproducibility."
        ),
    }


def build_paper_report(
    paper_id: str,
    *,
    project_root: Path | None = None,
    recipes: Sequence[ReproductionRecipe] | None = None,
) -> dict[str, Any]:
    """Builds the sealed (but unsaved) Phase 6 envelope for one paper. Writes nothing."""
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    paper_recipes = recipes_for_paper(paper_id, DEFAULT_RECIPES if recipes is None else recipes)
    envelope: dict[str, Any] = {
        "artifact_type": ARTIFACT_TYPE_PHASE6_PAPER,
        "schema_version": PHASE6_SCHEMA_VERSION,
        "paper_id": paper_id,
        "generator": generator_record(),
    }
    try:
        loaded = load_paper(paper_id, project_root=root)
    except ReproducibilityInputError as exc:
        status = Status.STALE_INPUT if isinstance(exc, StaleInputError) else Status.INVALID_INPUT
        envelope.update({
            "upstream": {},
            "inputs": [],
            "payload": {
                "paper_id": paper_id,
                "input_status": status.value,
                "input_reasons": [str(exc)],
                "recipes": [r.to_dict() for r in paper_recipes],
                "checks": [],
                "derived_values": {},
                "claim_results": [],
                "summary": _summary([], []),
            },
        })
        return seal_envelope(envelope)

    sources = load_sources_manifest(root)
    claim_results, checks, inputs, executions = assess_loaded_paper(
        loaded, paper_recipes, project_root=root, sources=sources
    )
    envelope.update({
        "upstream": {
            "phase4": {"artifact_path": loaded.phase4_path, "content_hash": loaded.phase4_content_hash},
            "phase5": {"artifact_path": loaded.phase5_path, "content_hash": loaded.phase5_content_hash},
        },
        "inputs": inputs,
        "payload": {
            "paper_id": paper_id,
            "input_status": INPUT_STATUS_VALID,
            "input_reasons": [],
            "recipes": [r.to_dict() for r in paper_recipes],
            "checks": [c.to_dict() for c in checks],
            "derived_values": {
                ex.recipe.recipe_id: {k: v.to_dict() for k, v in sorted(ex.derived.items())}
                for ex in executions
            },
            "claim_results": claim_results,
            "summary": _summary(claim_results, checks),
        },
    })
    return seal_envelope(envelope)


# ---------------------------------------------------------------------------
# Collection run (determinism-gated persistence)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CollectionRun:
    reports: Mapping[str, dict[str, Any]]
    paths: Mapping[str, Path]
    run_index: dict[str, Any]
    run_index_path: Path | None


def run_collection(
    *,
    project_root: Path | None = None,
    paper_ids: Sequence[str] | None = None,
    recipes: Sequence[ReproductionRecipe] | None = None,
    persist: bool = True,
) -> CollectionRun:
    root = (project_root or DEFAULT_PROJECT_ROOT).resolve()
    ids = tuple(sorted(paper_ids)) if paper_ids is not None else discover_paper_ids(project_root=root)

    first = {pid: build_paper_report(pid, project_root=root, recipes=recipes) for pid in ids}
    second = {pid: build_paper_report(pid, project_root=root, recipes=recipes) for pid in ids}
    differing = [pid for pid in ids if first[pid]["content_hash"] != second[pid]["content_hash"]]
    if differing:
        raise DeterminismError(f"Non-deterministic Phase 6 output for: {differing}")

    paths: dict[str, Path] = {}
    if persist:
        for pid in ids:
            paths[pid], _ = save_phase6_artifact(first[pid], stem=f"{pid}.reproducibility", project_root=root)

    index = seal_envelope({
        "artifact_type": ARTIFACT_TYPE_PHASE6_RUN_INDEX,
        "schema_version": PHASE6_SCHEMA_VERSION,
        "generator": generator_record(),
        "recipes": sorted(r.recipe_id for r in (DEFAULT_RECIPES if recipes is None else recipes)),
        "determinism": {
            "independent_runs": 2,
            "identical_content_hashes": True,
            "phase4_phase5_rerun": False,
        },
        "papers": [
            {
                "paper_id": pid,
                "content_hash": first[pid]["content_hash"],
                "artifact_path": (
                    paths[pid].resolve().relative_to(root).as_posix() if pid in paths else None
                ),
                "input_status": first[pid]["payload"]["input_status"],
                "summary": first[pid]["payload"]["summary"],
            }
            for pid in ids
        ],
    })
    index_path = None
    if persist:
        index_path, _ = save_phase6_artifact(index, stem="run_index", project_root=root)
    return CollectionRun(reports=first, paths=paths, run_index=index, run_index_path=index_path)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DOMINGRIX AI Phase 6 reproducibility engine")
    parser.add_argument("--paper", action="append", dest="papers", help="Limit to a paper id (repeatable).")
    parser.add_argument("--dry-run", action="store_true", help="Assess without writing artifacts.")
    args = parser.parse_args(argv)
    run = run_collection(paper_ids=args.papers, persist=not args.dry_run)
    for pid, env in run.reports.items():
        summary = env["payload"]["summary"]
        print(
            f"{pid}: input={env['payload']['input_status']} claims={summary['claims_total']} "
            f"with_recipe={summary['claims_with_recipe']} claims_by_status={summary['claims_by_status']} "
            f"hash={env['content_hash'][:16]} -> {run.paths.get(pid, '(not persisted)')}"
        )
    print(f"run_index -> {run.run_index_path or '(not persisted)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
