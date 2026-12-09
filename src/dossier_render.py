"""Markdown rendering for dossiers and the collection summary.

The Markdown is a pure function of the JSON artifact plus the fixed label catalogue of
its ``language`` (DOSSIER_SPEC §1.2): nothing else is read. Re-rendering the same JSON
always yields identical bytes (T-MD-01). Verbatim artifact texts and quotes are placed
in fenced blocks or escaped table cells and are never rewritten or translated.
"""

from __future__ import annotations

from typing import Any, Mapping

from src import dossier_rules as rules


def _fence(text: str) -> list[str]:
    fence = "```"
    while fence in text:
        fence += "`"
    return [f"{fence}text", text, fence]


def _cell(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def _code(value: Any) -> str:
    text = "null" if value is None else str(value)
    return f"`{text}`" if "`" not in text else f"``{text}``"


def _refs(ids: list[str]) -> str:
    return ", ".join(f"[{i}]" for i in ids)


def _lines_of(text: str) -> list[str]:
    return text.splitlines() or [""]


class _Doc:
    def __init__(self, language: str):
        cat = rules.catalogue(language)
        self.L = cat["labels"]
        self.T = cat["templates"]
        self.S = cat["source_codes"]
        self.out: list[str] = []

    def h(self, level: int, text: str) -> None:
        self.blank()
        self.out += [f"{'#' * level} {text}", ""]

    def p(self, text: str) -> None:
        self.out += [text, ""]

    def li(self, text: str, indent: int = 0) -> None:
        self.out.append(f"{'  ' * indent}- {text}")

    def blank(self) -> None:
        # Never called between verbatim lines (only after a closing fence), so verbatim blank
        # lines are never merged.
        if not self.out or self.out[-1] != "":
            self.out.append("")

    def fenced(self, text: str, indent: int = 0) -> None:
        # Indentation only places the block inside its list item; Markdown strips it, so the
        # verbatim content is displayed unchanged.
        pad = "  " * indent
        self.out += [pad + line for block in _fence(text) for line in block.split("\n")]

    def table(self, header: list[str], rows: list[list[Any]]) -> None:
        self.out.append("| " + " | ".join(header) + " |")
        self.out.append("|" + "---|" * len(header))
        for r in rows:
            self.out.append("| " + " | ".join(_cell(c) for c in r) + " |")
        self.blank()

    def code_label(self, code: str) -> str:
        base = code.split(":", 1)[0]
        label = self.S.get(base) or self.S.get("discrepancy_category")
        return f"{label} ({_code(code)})"

    def text(self) -> str:
        lines = list(self.out)
        while lines and lines[0] == "":
            lines.pop(0)
        while lines and lines[-1] == "":
            lines.pop()
        return "\n".join(lines) + "\n"


def render_dossier_markdown(dossier: Mapping[str, Any]) -> str:
    p = dossier["payload"]
    d = _Doc(dossier["language"])
    L, T = d.L, d.T
    ref = {c["claim_uid"]: c["claim_ref"] for c in p["all_claims"]}
    num = {c["claim_uid"]: c["principal_number"] for c in p["all_claims"]}
    cits = {c["citation_id"]: c for c in p["citations"]}

    def claim_list(uids: list[str]) -> str:
        return ", ".join(f"{num[u]} ({ref[u]})" if num.get(u) else ref[u] for u in uids)

    d.out.append(f"# {L['H-DOSSIER']}: {p['paper']['paper_label']}")
    d.blank()
    d.li(f"{L['L-CONTENT-HASH']}: {_code(dossier['content_hash'])}")
    d.li(f"{L['L-RULES']}: {_code(dossier['rules_version'])} · schema {_code(dossier['schema_version'])} · "
         f"{L['L-LANGUAGE']}: {_code(dossier['language'])}")
    d.li(f"paper_id: {_code(p['paper']['paper_id'])}")
    ri = dossier["inputs"]["run_index"]
    d.li(f"{L['L-RUN-INDEX']}: {_code(ri['path'])} ({_code(ri['content_hash'])})")
    for key in ("phase4", "phase5", "phase6"):
        a = dossier["inputs"][key]
        d.li(f"{key}: {_code(a['path'])} ({_code(a['content_hash'])})")
    d.blank()

    # 1. Summary
    d.h(2, L["H-SUMMARY"])
    d.p(" ".join(s["text"] for s in p["summary"]["sentences"]))
    d.p(f"({p['summary']['word_count']} words)")

    # 2. Principal claims
    d.h(2, L["H-PRINCIPAL"])
    if not p["principal_claims"]:
        d.p(T["EMPTY-01"])
    for pc in p["principal_claims"]:
        extra = ""
        if pc["is_ambiguous"]:
            extra = f" · is_ambiguous {_code(True)}"
        if pc["uncertainty_reasons"]:
            extra += " · uncertainty_reasons " + ", ".join(_code(r) for r in pc["uncertainty_reasons"])
        d.li(f"**{pc['number']}** · {_code(pc['claim_ref'])} · {_code(pc['category'])} · "
             f"{_code(pc['selection_rule'])}{extra} [{pc['citation_id']}]")
        d.fenced(cits[pc["citation_id"]]["quote"], indent=1)
    d.blank()

    # 3. Assessments
    d.h(2, L["H-ASSESSMENTS"])
    if not p["claim_assessments"]:
        d.p(T["EMPTY-01"])
    for a in p["claim_assessments"]:
        v, r = a["verification"], a["reproducibility"]
        d.h(3, f"{a['number']} · {ref[a['claim_uid']]}")
        d.p(f"**{L['H-VERIFICATION']}**")
        if v["verdict"] == "Verified":
            d.li(f"Verdict: {_code(v['verdict'])}, {L['L-VERIFIED-AGAINST']} {_code(v['verification_scope'])}")
        else:
            d.li(f"Verdict: {_code(v['verdict'])} · verification_scope {_code(v['verification_scope'])}")
        d.li(f"evidence_strength {_code(v['evidence_strength'])} · independence {_code(v['independence'])} · "
             f"{L['L-VERDICT-CONFIDENCE']}: {_code(v['verdict_confidence_level'])}")
        d.li("reasoning_summary (verbatim):")
        d.fenced(v["reasoning_summary"]["text"], indent=1)
        if v["evidence_citation_ids"]:
            d.li(f"Evidence: {_refs(v['evidence_citation_ids'])}")
        d.blank()
        d.p(f"**{L['H-REPRODUCIBILITY']}**")
        s = r["assessment_scope"]
        d.li(f"{L['L-STATUS']}: {r['status_label']} ({_code(r['status'])})")
        d.li(f"{L['L-ASSESSMENT-SCOPE']}: executed_scopes {_code(', '.join(s['executed_scopes']) or '[]')} · "
             f"highest_executed_scope {_code(s['highest_executed_scope'])} · not_assessable_scopes "
             f"{_code(', '.join(s['not_assessable_scopes']) or '[]')} · original_analysis_reproduced "
             f"{_code(str(s['original_analysis_reproduced']).lower())}")
        d.li(f"{L['L-NOTICE']}:")
        d.fenced(s["notice"], indent=1)
        d.blank()
        d.table(["dimension", "label", "status", "performed", "passed", "explanation (verbatim)"],
                [[x["dimension"], x["display_label"], x["status"], x["checks_performed"], x["checks_passed"],
                  x["explanation"]] for x in r["dimensions"]])
        if r["scientific_checks"]:
            d.p(f"*{L['H-SCI-CHECKS']}*")
            d.table(["check_id", "category", "dimension", "status", "explanation (verbatim)"],
                    [[c["check_id"], c["category"], c["dimension"], c["status"], c["explanation"]]
                     for c in r["scientific_checks"]])
        if r["provenance_checks"]:
            d.p(f"*{L['H-PROV-CHECKS']}* — {T['PROV-01']}")
            d.table(["check_id", "status", "explanation (verbatim)"],
                    [[c["check_id"], c["status"], c["explanation"]] for c in r["provenance_checks"]])
        if a["limitations"]:
            d.p(f"**{L['H-CLAIM-LIMITATIONS']}**")
            for b in a["limitations"]:
                d.li(b["text"])
            d.blank()

    # 4. Data check
    dc = p["data_check"]
    d.h(2, L["H-DATA"])
    d.h(3, L["H-DATA-MATERIALS"])
    d.table(["file", "format", "material_type", "sha256", "used as evidence by"],
            [[m["file"]["path"], m["file"]["format"], m["material_type"], m["file"]["sha256"],
              ", ".join(m["used_as_evidence_by"]) or "—"] for m in dc["data_materials"]])
    d.h(3, L["H-DATA-SCIENTIFIC"])
    statuses = sorted({st for counts in dc["scientific_checks_summary"].values() for st in counts})
    d.table(["category", *statuses], [[cat, *[counts.get(st, 0) for st in statuses]]
                                      for cat, counts in dc["scientific_checks_summary"].items()])
    d.h(3, L["H-PROVENANCE"])
    d.p(dc["provenance"]["notice"]["text"])
    d.p(", ".join(f"{_code(k)}: {n}" for k, n in dc["provenance"]["checks_by_status"].items()) or "—")

    # 5. Code check
    cc = p["code_check"]
    d.h(2, L["H-CODE"])
    d.li(f"{L['L-CODE-STATE']}: {_code(cc['state'])}")
    d.li(cc["statement"]["text"])
    if cc["package_materials"]:
        d.li(f"{L['L-PACKAGE-MATERIALS']}: " + ", ".join(_code(f["path"]) for f in cc["package_materials"]))
    if cc["availability_mentions"]:
        d.li(f"{L['L-AVAILABILITY']} ({T['CODE-03']}): " + _refs([m["citation_id"] for m in cc["availability_mentions"]]))
    d.blank()

    # 6-8. Issues
    def issues(items: list[Mapping[str, Any]], empty_template: str) -> None:
        if not items:
            d.p(T[empty_template])
        for i in items:
            ds = f" · dataset/check {_code(i['dataset_or_check'])}" if i.get("dataset_or_check") else ""
            principal = f" · principal: {', '.join(i['affects_principal'])}" if i["affects_principal"] else ""
            d.li(f"**{i['issue_id']}** · {d.code_label(i['source_code'])} · {len(i['claim_uids'])} claims"
                 f"{principal}{ds} · source {_code(i['source_field'])}")
            d.li(f"claims: {claim_list(i['claim_uids'])}", indent=1)
            for vtext in i["verbatim"]:
                d.li("verbatim:", indent=1)
                d.fenced(vtext, indent=2)
        d.blank()

    d.h(2, L["H-GAPS"])
    issues(p["information_gaps"], "EMPTY-03")
    d.h(2, L["H-REPORTING"])
    issues(p["reporting_problems"], "EMPTY-02")
    d.h(2, L["H-SCOPE"])
    issues(p["scope_and_pipeline_notes"], "EMPTY-04")

    d.h(2, L["H-P6N"])
    if not p["unclassified_phase6_notes"]:
        d.p(T["EMPTY-05"])
    for n in p["unclassified_phase6_notes"]:
        d.li(f"**{n['note_id']}** · {T['P6N-01']} · {_code(n['check_id'])} · {_code(n['category'])} / "
             f"{_code(n['dimension'])} · {_code(n['status'])} · {_code(n['classification'])}")
        d.li(f"claims: {claim_list(n['claim_uids'])}", indent=1)
        d.fenced(n["verbatim_explanation"], indent=1)
    d.blank()

    # 9. Questions
    d.h(2, L["H-QUESTIONS"])
    if not p["author_questions"]:
        d.p(T["EMPTY-06"])
    for q in p["author_questions"]:
        d.li(f"**{q['question_id']}** ({_code(q['template_id'])}; {', '.join(q['issue_ids'])}): {q['text']}")
    ov = p["author_questions_overflow"]
    if ov["count"]:
        d.blank()
        d.p(f"{L['L-OVERFLOW']}: " + T["AQ-OVERFLOW-01"].format(n=ov["count"]) + f" ({', '.join(ov['issue_ids'])})")
    d.blank()

    # 10. Recommendation
    rec = p["editorial_recommendation"]
    d.h(2, L["H-RECOMMENDATION"])
    d.li(f"{L['L-CATEGORY']}: {_code(rec['category'])} ({_code(rec['rule_id'])})")
    d.li(rec["statement"]["text"])
    d.li(f"{L['L-JUSTIFICATION']}: {', '.join(rec['justification_issue_ids']) or L['L-NONE']}")
    d.li(f"{L['L-SUPPORT-BASIS']}: {_code(rec['support_basis'])}")
    if rec["per_item_verdict_confidence"]:
        d.li(L["L-VERDICT-CONFIDENCE"] + ": " + ", ".join(
            f"{c['issue_id']} {_code(c['level'])}" for c in rec["per_item_verdict_confidence"]))
    d.li(rec["note"]["text"])
    for b in p["limitations"]:
        if b.get("template_id") == "REC-NOTE-2":
            d.li(b["text"])
    d.blank()

    # 11. All claims
    d.h(2, L["H-ALLCLAIMS"])
    d.table(["claim", "category", "Phase 5 verdict", "verification_scope", "Phase 6 status", "highest_executed_scope",
             "principal", "citation"],
            [[c["claim_ref"], c["category"], c["phase5_verdict"], c["verification_scope"],
              c["phase6_status_label"], c["highest_executed_scope"], c["principal_number"], f"[{c['citation_id']}]"]
             for c in p["all_claims"]])

    # 12. Citations
    d.h(2, L["H-CITATIONS"])
    for c in p["citations"]:
        loc = [_code(c["source_file"])]
        if c["kind"] == "pdf_text":
            loc.append(f"p. {c['page']}, chars {c['char_start']}–{c['char_end']}, lines {c['line_start']}–{c['line_end']}")
        elif c["kind"] == "tabular_row":
            if c.get("worksheet"):
                loc.append(f"worksheet {_code(c['worksheet'])}")
            loc.append("rows " + ", ".join(str(x) for x in c["rows"]))
        else:
            if c.get("worksheet"):
                loc.append(f"worksheet {_code(c['worksheet'])}")
            loc.append(L["L-FILE-LEVEL"])
        section = _code(c["section"]) if c.get("section") else L["L-SECTION-UNDETERMINED"]
        tf = f" · {_code(c['table_or_figure_id'])}" if c.get("table_or_figure_id") else ""
        d.li(f"[{c['citation_id']}] {_code(c['kind'])} · {' · '.join(loc)} · {section}{tf} · "
             f"{_code(c['verification']['status'])} ({c['verification']['method']}) · sha256 {_code(c['source_sha256'])}")
        if c["quote"]:
            d.fenced(c["quote"], indent=1)
    d.blank()

    # 13. Limitations
    d.h(2, L["H-LIMITATIONS"])
    for b in p["limitations"]:
        if b.get("template_id") != "REC-NOTE-2":
            d.li(b["text"])
    return d.text()


def render_collection_markdown(summary: Mapping[str, Any]) -> str:
    p = summary["payload"]
    d = _Doc(summary["language"])
    L = d.L
    d.out.append(f"# {L['H-COLLECTION']}")
    d.blank()
    d.li(f"{L['L-CONTENT-HASH']}: {_code(summary['content_hash'])}")
    d.li(f"{L['L-RULES']}: {_code(summary['rules_version'])} · schema {_code(summary['schema_version'])} · "
         f"{L['L-LANGUAGE']}: {_code(summary['language'])}")
    ri = summary["inputs"]["run_index"]
    d.li(f"{L['L-RUN-INDEX']}: {_code(ri['path'])} ({_code(ri['content_hash'])})")
    d.blank()

    d.h(2, L["H-COLL-PAPERS"])
    d.table(["paper", "dossier", "dossier content_hash", "claims", "principal", "Phase 5 verdicts", "Phase 6 statuses",
             "technical recommendation", "support_basis", "claims with executed scientific check"],
            [[r["paper_id"], r["dossier_path"], r["dossier_content_hash"], r["n_claims"], r["n_principal"],
              ", ".join(f"{k} {v}" for k, v in r["verdicts"].items()),
              ", ".join(f"{k} {v}" for k, v in r["statuses"].items()),
              r["recommendation_category"], r["support_basis"], r["claims_with_executed_scientific_check"]]
             for r in p["papers"]])
    d.p(d.T["REC-NOTE-2"])

    cf = p["concordant_findings"]
    d.h(2, L["H-COLL-CONCORDANT"])
    d.li(f"{L['L-STATUS']}: {_code(cf['status'])}")
    d.li(cf["statement"]["text"])
    d.blank()
    d.p(f"**{L['L-SHARED-TERMS']}**")
    if not cf["shared_terms"]:
        d.p("—")
    for t in cf["shared_terms"]:
        d.li(f"{_code(t['term'])} ({_code(t['match_type'])}): " + "; ".join(
            f"{o['paper_id']} {o['principal_number']} {o['citation_id']}" for o in t["occurrences"]))
    d.blank()

    cx = p["cross_paper_contradictions"]
    d.h(2, L["H-COLL-CONTRADICTIONS"])
    d.li(f"{L['L-STATUS']}: {_code(cx['status'])}")
    d.li(cx["statement"]["text"])
    for pid, n in cx["within_paper_reporting_problems"].items():
        d.li(f"{pid}: {n}", indent=1)
    d.blank()

    sd = p["shared_data"]
    d.h(2, L["H-COLL-SHARED"])
    d.p(f"**{L['L-IDENTICAL-FILES']}**")
    if not sd["identical_files_across_papers"]:
        d.p("—")
    for g in sd["identical_files_across_papers"]:
        d.li(f"{_code(g['sha256'])}: " + ", ".join(_code(f) for f in g["files"]))
    d.blank()
    d.p(f"**{L['L-MATERIALS-BY-PAPER']}**")
    for pid, counts in sd["data_materials_by_paper"].items():
        d.li(f"{pid}: " + (", ".join(f"{k} {v}" for k, v in counts.items()) or "—"))
    d.blank()

    d.h(2, L["H-COLL-NEEDED"])
    d.table(["paper", "source_code", "issues", "claims", "questions"],
            [[r["paper_id"], r["source_code"], r["n_issues"], r["n_claims"], ", ".join(r["question_ids"]) or "—"]
             for r in p["additional_evidence_needed"]])

    d.h(2, L["H-COLL-LIMITATIONS"])
    for b in p["general_limitations"]:
        d.li(b["text"])
    return d.text()
