// DOMINGRIX AI — single-page frontend over the Phase 7 read-only API.
// All figures shown are read from the API; nothing is computed except sums of API counts.
// Interface text is translated (i18n.js); article text, evidence, citations, artifact
// notes and dossiers are always shown exactly as the API returns them.
import {
  esc, fmt, pct, shortHash, basename, humanize, label, locale,
  STATUS, VERDICT, VERDICT_ORDER, STATUS_ORDER, SCOPES, SCOPE_LABEL, SCOPE_HINT,
  statusChip, verdictChip, tag, stackBar, legend, hbars, scopeLadder,
  verdictSegments, statusSegments, sumObjects, icons,
} from "./ui.js";
import { t, applyStaticI18n } from "./i18n.js";
import { getLang, getTheme, setLang, setTheme, onPrefsChange } from "./prefs.js";
import { uploadAnalysis } from "./analyses.js";

const params = new URLSearchParams(location.search);
const API_BASE = (params.get("api") || "/api").replace(/\/$/, "");
const main = document.getElementById("main");
const cache = new Map();
let renderToken = 0;
let pollTimer = null;
const state = { meta: null, health: null, papers: [] };

class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

function api(path, { fresh = false } = {}) {
  if (!fresh && cache.has(path)) return cache.get(path);
  const request = fetch(API_BASE + path, { headers: { Accept: "application/json" } }).then(async (res) => {
    const body = await res.json().catch(() => null);
    if (!res.ok) throw new ApiError(body?.error?.message || `HTTP ${res.status}`, res.status);
    return body;
  });
  if (fresh) return request;
  cache.set(path, request);
  request.catch(() => cache.delete(path));
  return request;
}

const enc = encodeURIComponent;
const ORIGINAL = `lang="en" translate="no"`; // marks API/artifact text that is never translated

// A view context: the official corpus, or one uploaded analysis served under /analyses/{id}.
const OFFICIAL = { api: "", hash: "#", job: null, get papers() { return state.papers; } };

function jobContext(job, papers) {
  return { api: `/analyses/${enc(job.job_id)}`, hash: `#/analyses/${enc(job.job_id)}`, job, papers };
}

async function loadJobContext(jobId) {
  const job = await api(`/analyses/${enc(jobId)}`, { fresh: true });
  if (job.status !== "done") return jobContext(job, []);
  const papers = (await api(`/analyses/${enc(jobId)}/papers`)).papers;
  // Show the title the user typed (with accents), not the ASCII folder id it was stored under.
  const typed = Object.fromEntries((job.papers || []).map((p) => [p.paper_id, p.title]));
  return jobContext(job, papers.map((p) => (typed[p.paper_id] ? { ...p, title: typed[p.paper_id] } : p)));
}

const rootCrumbs = (ctx) => (ctx.job
  ? [{ label: t("nav.analyses"), href: "#/analyses" }, { label: ctx.job.job_id, href: ctx.hash }]
  : [{ label: t("nav.articles"), href: "#/papers" }]);

// ---------------------------------------------------------------------------
// Router
// ---------------------------------------------------------------------------

function parseHash() {
  const raw = location.hash.replace(/^#\/?/, "");
  const [path, query = ""] = raw.split("?");
  return { parts: path.split("/").filter(Boolean).map(decodeURIComponent), query: new URLSearchParams(query) };
}

async function render() {
  const token = ++renderToken;
  clearTimeout(pollTimer);
  const { parts, query } = parseHash();
  const [section, id, ref] = parts;
  setActiveNav(section || "dashboard");
  main.innerHTML = loadingView();
  try {
    let html;
    let ctx = OFFICIAL;
    if (!section || section === "dashboard") html = dashboardView();
    else if (section === "papers" && !id) html = papersView(OFFICIAL);
    else if (section === "papers") html = await paperView(OFFICIAL, id);
    else if (section === "claims" && !id && !state.papers.length) html = noResultsView(t("nav.claims"));
    else if (section === "claims" && !id) {
      location.replace(`#/claims/${enc(state.papers[0].paper_id)}`);
      return;
    } else if (section === "claims" && !ref) html = await claimsView(OFFICIAL, id, query);
    else if (section === "claims") html = await claimView(OFFICIAL, id, ref);
    else if (section === "dossiers") html = await dossiersView(OFFICIAL, query);
    else if (section === "review" && id) html = await reviewView(OFFICIAL, id);
    else if (section === "analyses" && !id) html = await analysesView();
    else if (section === "analyses") {
      const [, jobId, sub, pid, cref] = parts;
      ctx = await loadJobContext(jobId);
      if (!sub) html = jobView(ctx);
      else if (sub === "papers" && pid) html = await paperView(ctx, pid);
      else if (sub === "claims" && pid && !cref) html = await claimsView(ctx, pid, query);
      else if (sub === "claims" && pid) html = await claimView(ctx, pid, cref);
      else if (sub === "dossiers") html = await dossiersView(ctx, query);
      else if (sub === "review" && pid) html = await reviewView(ctx, pid);
      else throw new ApiError(t("err.notFound"), 404);
    } else throw new ApiError(t("err.notFound"), 404);
    if (token !== renderToken) return;
    main.innerHTML = html;
    afterRender(parts, query, ctx);
    main.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  } catch (err) {
    if (token !== renderToken) return;
    main.innerHTML = errorView(err);
    document.title = "DOMINGRIX AI";
  }
}

function setActiveNav(section) {
  document.querySelectorAll("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === section));
}

function afterRender(parts, query, ctx) {
  const [section, id, ref] = parts;
  if (section === "claims" && id && !ref) bindClaimFilters(OFFICIAL, id, query);
  if (section === "analyses" && !id) bindAnalysisForm();
  if (section === "analyses" && id) {
    const [, , sub, pid, cref] = parts;
    if (!sub) bindJobPolling(ctx.job);
    if (sub === "claims" && pid && !cref) bindClaimFilters(ctx, pid, query);
  }
  bindPdfViewer();
  bindJumps();
  const names = { papers: t("nav.articles"), claims: ref || t("nav.claims"), analyses: t("nav.analyses"), dossiers: t("nav.dossiers"), review: t("rv.crumb") };
  document.title = `DOMINGRIX AI · ${names[section] || t("nav.dashboard")}`;
}

// ---------------------------------------------------------------------------
// Shared fragments
// ---------------------------------------------------------------------------

const loadingView = () => `<div class="loading"><span class="spinner"></span>${esc(t("common.loading"))}</div>`;

function errorView(err) {
  const offline = !(err instanceof ApiError);
  return `<section class="panel error-panel">
    <div class="error-icon">${icons.alert}</div>
    <h2>${offline ? esc(t("err.offlineTitle")) : esc(err.message)}</h2>
    <p>${offline ? t("err.offlineHint") : t("err.http", { status: esc(err.status), base: esc(API_BASE) })}</p>
    <a class="btn" href="#/">${esc(t("err.back"))}</a></section>`;
}

function pageHeader({ eyebrow, title, subtitle = "", actions = "", crumbs = [] }) {
  const trail = crumbs.length
    ? `<nav class="crumbs">${crumbs.map((c) => (c.href ? `<a href="${c.href}">${esc(c.label)}</a>` : `<span>${esc(c.label)}</span>`)).join("<i>/</i>")}</nav>`
    : "";
  return `<header class="page-head">${trail}
    <div class="page-head-row"><div>
      <p class="eyebrow">${esc(eyebrow)}</p><h1>${title}</h1>${subtitle ? `<p class="subtitle">${subtitle}</p>` : ""}
    </div><div class="actions">${actions}</div></div></header>`;
}

// Notices built from API/artifact text keep their original language.
const notice = (text, cls = "") => `<div class="notice ${cls}">${icons.alert}<p ${ORIGINAL}>${esc(text)}</p></div>`;
const uiNotice = (text, cls = "") => `<div class="notice ${cls}">${icons.alert}<p>${esc(text)}</p></div>`;

function kpi(labelText, value, sub = "", cls = "") {
  return `<div class="kpi ${cls}"><span class="kpi-label">${esc(labelText)}</span><b class="kpi-value">${value}</b>${sub ? `<span class="kpi-sub">${sub}</span>` : ""}</div>`;
}

function panel(title, body, { icon = "", note = "", cls = "", id = "" } = {}) {
  return `<section class="panel ${cls}"${id ? ` id="${id}"` : ""}><header class="panel-head">${icon ? `<span class="panel-icon">${icon}</span>` : ""}<h2>${esc(title)}</h2>${note ? `<span class="panel-note">${note}</span>` : ""}</header>${body}</section>`;
}

const emptyList = (text = t("common.none")) => `<p class="muted small">${esc(text)}</p>`;

function list(items) {
  const clean = (items || []).filter((x) => x != null && x !== "");
  return clean.length ? `<ul class="plain" ${ORIGINAL}>${clean.map((x) => `<li>${esc(typeof x === "string" ? x : JSON.stringify(x))}</li>`).join("")}</ul>` : emptyList();
}

function kv(rows) {
  return `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v ?? "—"}</dd>`).join("")}</dl>`;
}

const phaseNote = (n) => esc(t("common.phase", { n }));
const scopeOf = (r) => SCOPE_LABEL[String(r)] || humanize(r);
const mb = (bytes) => (bytes / 1048576).toLocaleString(locale(), { maximumFractionDigits: 1 });

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

function dashboardView() {
  const P = state.papers;
  const totals = sumObjects(P.map((p) => p.counts));
  const verdicts = sumObjects(P.map((p) => p.verification.by_verdict));
  const statuses = sumObjects(P.map((p) => p.reproducibility.claims_by_status));
  const scopes = sumObjects(P.map((p) => p.reproducibility.claims_by_highest_executed_scope));
  const gaps = sumObjects(P.map((p) => p.verification.by_assessment_gap_reason));
  const categories = {};
  for (const p of P) for (const [cat, byStatus] of Object.entries(p.reproducibility.checks_by_category || {}))
    categories[cat] = sumObjects([categories[cat], byStatus]);
  const withScope = SCOPES.reduce((a, s) => a + (scopes[s] || 0), 0);

  const perPaper = (segmentsFor) => `<div class="paper-bars">${P.map((p) => `
    <a class="paper-bar-row" href="#/papers/${enc(p.paper_id)}">
      <span class="pb-name">${esc(p.title)}</span>${stackBar(segmentsFor(p))}<span class="pb-n">${fmt(p.counts.claims)}</span></a>`).join("")}</div>`;

  const categoryRows = (cats) => cats.filter((c) => categories[c]).map((c) => {
    const segs = statusSegments(categories[c]);
    const n = segs.reduce((a, s) => a + s.value, 0);
    return `<div class="cat-row"><span class="cat-name">${esc(SCOPE_LABEL[c] || humanize(c))}</span>${stackBar(segs)}<b>${fmt(n)}</b></div>`;
  }).join("");

  return `${pageHeader({
    eyebrow: t("dash.eyebrow"),
    title: esc(t("dash.title")),
    subtitle: esc(t("dash.subtitle", { n: fmt(P.length) })),
    actions: `<a class="btn" href="#/analyses">${icons.upload} ${esc(t("dash.newAnalysis"))}</a>`,
  })}
  ${P.length ? "" : uiNotice(t("empty.noResults"), "warn")}
  <div class="kpis">
    ${kpi(t("dash.kArticles"), fmt(P.length), esc(t("dash.kArticlesSub", { n: fmt(totals.documents) })))}
    ${kpi(t("dash.kClaims"), fmt(totals.claims), esc(t("dash.kClaimsSub", { n: fmt(totals.datasets) })))}
    ${kpi(t("dash.kVerified"), fmt(verdicts.Verified), esc(t("dash.kVerifiedSub", { p: pct(verdicts.Verified || 0, totals.claims) })), "k-verify")}
    ${kpi(t("dash.kContradicted"), fmt(verdicts.Contradicted), esc(t("dash.kContradictedSub")), "k-verify")}
    ${kpi(t("dash.kPartial"), fmt(statuses.PARTIALLY_REPRODUCED), esc(t("dash.kPartialSub")), "k-partial")}
    ${kpi(t("dash.kRepro"), fmt(statuses.REPRODUCED), esc(t("dash.kReproSub")), "k-repro")}
  </div>
  ${notice(state.meta.notes.reproducibility, "warn")}
  <div class="grid two">
    ${panel(t("dash.verdicts"), `${stackBar(verdictSegments(verdicts), { tall: true })}${legend(verdictSegments(verdicts))}
      <h3 class="sub">${esc(t("common.byArticle"))}</h3>${perPaper((p) => verdictSegments(p.verification.by_verdict))}`,
      { icon: icons.scale, note: phaseNote(5) })}
    ${panel(t("dash.statuses"), `${stackBar(statusSegments(statuses), { tall: true })}${legend(statusSegments(statuses))}
      <h3 class="sub">${esc(t("common.byArticle"))}</h3>${perPaper((p) => statusSegments(p.reproducibility.claims_by_status))}`,
      { icon: icons.flask, note: phaseNote(6) })}
  </div>
  <div class="grid three">
    ${panel(t("dash.highestScope"), `${hbars(["None", ...SCOPES].map((s) => ({
      label: scopeOf(s), value: scopes[s] || 0, cls: s === "None" ? "f-none" : `f-${s}`, hint: SCOPE_HINT[s] || t("dash.noCheckHint"),
    })))}
      <p class="foot">${esc(t("dash.scopeFoot", { n: fmt(withScope), total: fmt(totals.claims), orig: fmt(scopes.original_analysis_reproduction || 0) }))}</p>`,
      { note: esc(t("common.perClaim")) })}
    ${panel(t("dash.byCategory"), `<h3 class="sub">${esc(t("dash.scientific"))}</h3>${categoryRows(SCOPES)}
      <h3 class="sub prov-sub">${icons.shield}${esc(t("dash.provenance"))}</h3>${categoryRows(["provenance"]) || emptyList()}
      <p class="foot" ${ORIGINAL}>${esc(state.meta.notes.provenance)}</p>`, { note: esc(t("dash.atomic")) })}
    ${panel(t("dash.gaps"), hbars(Object.entries(gaps).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({
      label: label(k), value: v, cls: "f-gap",
    }))), { note: esc(t("dash.gapsNote")) })}
  </div>`;
}

// ---------------------------------------------------------------------------
// Articles
// ---------------------------------------------------------------------------

function paperCard(ctx, p) {
  const st = p.reproducibility.claims_by_status;
  const href = `${ctx.hash}/papers/${enc(p.paper_id)}`;
  return `<article class="paper-card">
      <header><span class="mono faint">${esc(p.paper_id.split("_")[0])}</span><h2><a href="${href}">${esc(p.title)}</a></h2></header>
      <div class="mini-stats"><div><b>${fmt(p.counts.claims)}</b><span>${esc(t("papers.claims"))}</span></div><div><b>${fmt(p.counts.documents)}</b><span>${esc(t("papers.documents"))}</span></div><div><b>${fmt(p.counts.datasets)}</b><span>${esc(t("papers.datasets"))}</span></div></div>
      <div class="card-bar"><span class="card-bar-label">${esc(t("papers.verification"))}</span>${stackBar(verdictSegments(p.verification.by_verdict))}
        <span class="card-bar-cap">${esc(t("papers.verifiedCap", { v: fmt(p.verification.by_verdict.Verified || 0), c: fmt(p.verification.by_verdict.Contradicted || 0) }))}</span></div>
      <div class="card-bar"><span class="card-bar-label">${esc(t("papers.reproducibility"))}</span>${stackBar(statusSegments(st))}
        <span class="card-bar-cap">${esc(t("papers.reproCap", { p: fmt(st.PARTIALLY_REPRODUCED || 0), r: fmt(st.REPRODUCED || 0) }))}</span></div>
      <footer><span class="faint small">${esc(t("papers.recipes", { n: fmt(p.reproducibility.recipes.length) }))}</span>
        <span class="card-links"><a class="btn ghost" href="${href}">${esc(t("common.details"))}</a><a class="btn ghost" href="${ctx.hash}/review/${enc(p.paper_id)}">${esc(t("rv.open"))}</a><a class="btn" href="${ctx.hash}/claims/${enc(p.paper_id)}">${esc(t("papers.claimsBtn"))} ${icons.arrow}</a></span></footer>
    </article>`;
}

function noResultsView(title) {
  return `${pageHeader({ eyebrow: "DOMINGRIX AI", title: esc(title) })}${uiNotice(t("empty.noResults"), "warn")}`;
}

function papersView(ctx) {
  return `${pageHeader({ eyebrow: t("papers.eyebrow"), title: esc(t("papers.title")), subtitle: esc(t("papers.subtitle", { n: fmt(ctx.papers.length) })) })}
  ${ctx.papers.length || ctx.job ? "" : uiNotice(t("empty.noResults"), "warn")}
  <div class="paper-grid">${ctx.papers.map((p) => paperCard(ctx, p)).join("")}</div>`;
}

async function paperView(ctx, id) {
  const p = { ...(await api(`${ctx.api}/papers/${enc(id)}`)) };
  p.title = ctx.papers.find((x) => x.paper_id === id)?.title || p.title;
  const datasets = (await api(`${ctx.api}/papers/${enc(id)}/datasets`)).datasets;
  const st = p.reproducibility.claims_by_status;
  const scopes = p.reproducibility.claims_by_highest_executed_scope || {};
  const art = p.artifacts;
  return `${pageHeader({
    crumbs: [...rootCrumbs(ctx), { label: p.title }],
    eyebrow: p.paper_id, title: esc(p.title),
    subtitle: esc(t("paper.subtitle", { c: fmt(p.counts.claims), d: fmt(p.counts.documents), s: fmt(p.counts.datasets) })),
    actions: `<a class="btn ghost" href="${ctx.hash}/review/${enc(p.paper_id)}">${esc(t("rv.open"))}</a><a class="btn" href="${ctx.hash}/claims/${enc(p.paper_id)}">${esc(t("paper.explore"))} ${icons.arrow}</a>`,
  })}
  <div class="grid three">
    ${panel(t("paper.verification"), `${stackBar(verdictSegments(p.verification.by_verdict), { tall: true })}${legend(verdictSegments(p.verification.by_verdict))}`, { icon: icons.scale, note: phaseNote(5) })}
    ${panel(t("paper.reproducibility"), `${stackBar(statusSegments(st), { tall: true })}${legend(statusSegments(st))}`, { icon: icons.flask, note: phaseNote(6) })}
    ${panel(t("paper.highestScope"), hbars(["None", ...SCOPES].map((s) => ({ label: scopeOf(s), value: scopes[s] || 0, cls: s === "None" ? "f-none" : `f-${s}` }))), { note: esc(t("common.perClaim")) })}
  </div>
  ${notice(p.reproducibility.interpretation_notice, "warn")}
  <div class="grid two">
    ${panel(t("paper.gaps"), hbars(Object.entries(p.verification.by_assessment_gap_reason || {}).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: label(k), value: v, cls: "f-gap" }))), { note: phaseNote(5) })}
    ${panel(t("paper.recipes"), `${p.reproducibility.recipes.length ? `<ul class="recipes">${p.reproducibility.recipes.map((r) => `<li class="mono">${esc(r)}</li>`).join("")}</ul>` : emptyList(t("paper.noRecipe"))}
      <h3 class="sub prov-sub">${icons.shield}${esc(t("paper.artifactProv"))}</h3>
      ${kv([[t("paper.p4"), `<span class="mono">${esc(shortHash(art.phase4.content_hash, 16))}</span>`],
            [t("paper.p5"), `<span class="mono">${esc(shortHash(art.phase5.content_hash, 16))}</span>`],
            [t("paper.p6"), `<span class="mono">${esc(shortHash(art.phase6.content_hash, 16))}</span> ${tag(`schema ${art.phase6.schema_version}`)}`],
            [t("paper.provChecks"), Object.entries(p.provenance.checks_by_status).map(([k, v]) => `${fmt(v)} ${esc(k === "REPRODUCED" ? t("paper.provVerified") : (STATUS[k]?.label || humanize(k)).toLowerCase())}`).join(", ") || esc(t("common.noneShort"))]])}
      <p class="foot" ${ORIGINAL}>${esc(p.provenance.note)}</p>`, { note: esc(t("paper.input", { s: p.reproducibility.input_status })) })}
  </div>
  ${panel(t("paper.sources"), `<div class="table-wrap"><table class="table"><thead><tr><th>${esc(t("paper.thFile"))}</th><th>${esc(t("paper.thFormat"))}</th><th>${esc(t("paper.thRole"))}</th><th class="num">${esc(t("paper.thSize"))}</th></tr></thead><tbody>
    ${p.documents.map((d) => `<tr><td class="mono" title="${esc(d.relative_path)}">${esc(basename(d.relative_path))}${d.is_supplementary ? ` ${tag(t("paper.supplement"))}` : ""}</td><td>${esc(d.file_format)}</td><td>${esc(label(d.document_role))}</td><td class="num">${fmt(d.size_bytes)} B</td></tr>`).join("")}
  </tbody></table></div>`, { note: esc(t("common.files", { n: fmt(p.documents.length) })) })}
  ${panel(t("paper.datasets"), datasets.length ? `<div class="table-wrap"><table class="table"><thead><tr><th>${esc(t("paper.thRef"))}</th><th>${esc(t("paper.thSource"))}</th><th>${esc(t("paper.thArtifact"))}</th><th class="num">${esc(t("paper.thRows"))}</th><th>${esc(t("paper.thColumns"))}</th></tr></thead><tbody>
    ${datasets.map((d) => `<tr><td class="mono">${esc(String(d.reference_id).split("::").pop())}</td><td class="mono" title="${esc(d.source_file)}">${esc(basename(d.source_file))}${d.worksheet_or_object ? ` <span class="faint">· ${esc(d.worksheet_or_object)}</span>` : ""}</td><td>${esc(d.inferred_artifact_id || "—")}</td><td class="num">${fmt(d.total_row_count)}</td><td class="cols">${esc((d.columns || []).slice(0, 6).join(", "))}${(d.columns || []).length > 6 ? ` <span class="faint">+${fmt(d.columns.length - 6)}</span>` : ""}</td></tr>`).join("")}
  </tbody></table></div>` : emptyList(t("paper.noDatasets")), { note: esc(t("common.references", { n: fmt(datasets.length) })) })}`;
}

// ---------------------------------------------------------------------------
// Claims list
// ---------------------------------------------------------------------------

const FILTER_KEYS = ["verdict", "category", "status", "scope"];

async function claimsView(ctx, id, query) {
  const paper = ctx.papers.find((p) => p.paper_id === id);
  if (!paper) throw new ApiError(t("err.unknownArticle", { id }), 404);
  const all = (await api(`${ctx.api}/papers/${enc(id)}/claims`)).claims;
  const filters = Object.fromEntries(FILTER_KEYS.filter((k) => query.get(k)).map((k) => [k, query.get(k)]));
  const qs = new URLSearchParams(filters).toString();
  const filtered = qs ? (await api(`${ctx.api}/papers/${enc(id)}/claims?${qs}`)).claims : all;
  const categories = [...new Set(all.map((c) => c.category).filter(Boolean))].sort();
  const select = (key, labelText, options) => `<label class="field"><span>${esc(labelText)}</span><select data-filter="${key}">
      <option value="">${esc(t("common.all"))}</option>${options.map(([v, l]) => `<option value="${esc(v)}" ${filters[key] === v ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;
  const search = query.get("q") || "";

  return `${pageHeader({
    crumbs: [...rootCrumbs(ctx), { label: paper.title, href: `${ctx.hash}/papers/${enc(id)}` }, { label: t("nav.claims") }],
    eyebrow: t("claims.eyebrow"), title: esc(paper.title),
    subtitle: esc(t("claims.subtitle")),
    actions: `<label class="field paper-select"><span>${esc(t("claims.article"))}</span><select id="paper-select">${ctx.papers.map((p) => `<option value="${esc(p.paper_id)}" ${p.paper_id === id ? "selected" : ""}>${esc(p.title)}</option>`).join("")}</select></label>`,
  })}
  <section class="panel filters">
    <label class="field search"><span>${esc(t("common.search"))}</span><span class="search-box">${icons.search}<input id="claim-search" type="search" value="${esc(search)}" placeholder="${esc(t("claims.searchPh"))}" autocomplete="off"></span></label>
    ${select("verdict", t("claims.fVerdict"), VERDICT_ORDER.map((v) => [v, VERDICT[v].label]))}
    ${select("category", t("claims.fCategory"), categories.map((c) => [c, label(c)]))}
    ${select("status", t("claims.fStatus"), STATUS_ORDER.map((s) => [s, STATUS[s].label]))}
    ${select("scope", t("claims.fScope"), SCOPES.map((s) => [s, SCOPE_LABEL[s]]))}
    <button class="btn ghost" id="clear-filters" ${qs || search ? "" : "disabled"}>${esc(t("common.clear"))}</button>
  </section>
  <p class="result-count" id="result-count" aria-live="polite"></p>
  <div class="table-wrap panel flush"><table class="table claims-table">
    <thead><tr><th>${esc(t("claims.thClaim"))}</th><th>${esc(t("claims.thStatement"))}</th><th>${esc(t("claims.thVerdict"))}</th><th>${esc(t("claims.thRepro"))}</th><th>${esc(t("claims.thSource"))}</th></tr></thead>
    <tbody id="claims-body">${filtered.map(claimRow(ctx, id)).join("")}</tbody></table>
    <p class="empty-state" id="empty-state" hidden>${esc(t("claims.empty"))}</p></div>
  <p class="foot">${esc(t("claims.rungs", { list: SCOPES.map((s, i) => `${i + 1} ${SCOPE_LABEL[s]}`).join(" · ") }))}</p>
  <template id="claims-total">${fmt(all.length)}</template>`;
}

const claimRow = (ctx, paperId) => (c) => {
  const rep = c.reproducibility;
  const haystack = [c.claim_ref, c.claim_uid, c.excerpt, c.source_file, c.category].join(" ").toLowerCase();
  const href = `${ctx.hash}/claims/${enc(paperId)}/${enc(c.claim_ref)}`;
  return `<tr class="claim-row" data-href="${href}" data-search="${esc(haystack)}" tabindex="0">
    <td class="mono nowrap"><a href="${href}">${esc(c.claim_ref)}</a><span class="cat">${esc(label(c.category))}</span></td>
    <td class="excerpt" ${ORIGINAL}><div class="clamp">${esc(c.excerpt)}</div></td>
    <td>${verdictChip(c.verification.verdict, { size: "sm" })}</td>
    <td class="repro-cell">${statusChip(rep.status, { size: "sm" })}${scopeLadder(rep.executed_scopes, [], { compact: true })}
      <span class="scope-cap">${esc(rep.highest_executed_scope ? SCOPE_LABEL[rep.highest_executed_scope] : t("claims.noCheck"))}</span></td>
    <td class="src faint small" title="${esc(c.source_file)}">${esc(basename(c.source_file))}${c.page_number ? ` · ${esc(t("claims.page", { n: c.page_number }))}` : ""}</td></tr>`;
};

function bindClaimFilters(ctx, id, query) {
  const base = `${ctx.hash}/claims/${enc(id)}`;
  const go = (next) => {
    const qs = new URLSearchParams(next).toString();
    location.hash = `${base}${qs ? `?${qs}` : ""}`;
  };
  const current = () => {
    const next = {};
    document.querySelectorAll("[data-filter]").forEach((s) => { if (s.value) next[s.dataset.filter] = s.value; });
    const q = document.getElementById("claim-search").value.trim();
    if (q) next.q = q;
    return next;
  };
  document.querySelectorAll("[data-filter]").forEach((s) => s.addEventListener("change", () => go(current())));
  document.getElementById("paper-select").addEventListener("change", (e) => { location.hash = `${ctx.hash}/claims/${enc(e.target.value)}`; });
  document.getElementById("clear-filters").addEventListener("click", () => go({}));
  const input = document.getElementById("claim-search");
  const applySearch = () => {
    const q = input.value.trim().toLowerCase();
    let shown = 0;
    document.querySelectorAll("#claims-body tr").forEach((tr) => {
      const hit = !q || tr.dataset.search.includes(q);
      tr.hidden = !hit;
      if (hit) shown += 1;
    });
    const total = document.getElementById("claims-total").innerHTML;
    document.getElementById("result-count").textContent = t("claims.count", { shown: fmt(shown), total });
    document.getElementById("empty-state").hidden = shown > 0;
    const next = current();
    history.replaceState(null, "", `${base}${Object.keys(next).length ? `?${new URLSearchParams(next)}` : ""}`);
    document.getElementById("clear-filters").disabled = !Object.keys(next).length;
  };
  input.addEventListener("input", applySearch);
  applySearch();
  document.getElementById("claims-body").addEventListener("click", (e) => {
    const tr = e.target.closest("tr[data-href]");
    if (tr && !e.target.closest("a")) location.hash = tr.dataset.href;
  });
  document.getElementById("claims-body").addEventListener("keydown", (e) => {
    const tr = e.target.closest("tr[data-href]");
    if (tr && e.key === "Enter") location.hash = tr.dataset.href;
  });
}

// ---------------------------------------------------------------------------
// Claim detail
// ---------------------------------------------------------------------------

const valueText = (v) => (v == null ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v));
const shortCheckId = (id) => String(id).split("/").pop();

function checkItem(c, { provenance = false } = {}) {
  const tol = c.tolerance;
  return `<details class="check ${provenance ? "prov" : ""}">
    <summary>${statusChip(c.status, { size: "sm" })}<span class="check-title" ${ORIGINAL}>${esc(c.description || shortCheckId(c.check_id))}</span>
      <span class="check-tags">${tag(label(c.dimension))}${provenance ? "" : tag(SCOPE_LABEL[c.category] || humanize(c.category), `t-${c.category}`)}</span></summary>
    <div class="check-body">
      <p ${ORIGINAL}>${esc(c.explanation)}</p>
      ${kv([
        [t("check.check"), `<span class="mono">${esc(c.check_id)}</span>`],
        ...(c.reported != null ? [[t("check.reported"), `<span class="mono">${esc(valueText(c.reported))}</span>`]] : []),
        ...(c.reproduced != null ? [[t("check.recomputed"), `<span class="mono">${esc(valueText(c.reproduced))}</span>`]] : []),
        ...(tol ? [[t("check.tolerance"), `${esc(tol.policy_name)}${tol.allowed_error != null ? ` · ${esc(t("check.allowed", { v: Number(tol.allowed_error).toPrecision(3) }))}` : ""}<br><span class="faint" ${ORIGINAL}>${esc(tol.rationale)}</span>`]] : []),
        ...(c.rows?.length ? [[t("check.rows"), esc(c.rows.join(", "))]] : []),
      ])}
      ${c.assumptions?.length ? `<h4>${esc(t("check.assumptions"))}</h4>${list(c.assumptions)}` : ""}
      ${c.limitations?.length ? `<h4>${esc(t("check.limitations"))}</h4>${list(c.limitations)}` : ""}
    </div></details>`;
}

// A dimension marked REPRODUCED inside a claim whose overall status is NOT_ASSESSABLE
// only passed scope-limited checks (e.g. transcription fidelity). Show it neutrally so it
// is not read as a scientific reproduction; the persisted status stays visible as a note.
function limitedDimensionLabel(r, d) {
  if (r.status !== "NOT_ASSESSABLE" || d.status !== "REPRODUCED") return null;
  const executed = (r.scientific_checks || []).filter((c) => c.dimension === d.dimension && c.status === "REPRODUCED");
  return executed.length && executed.every((c) => c.category === "transcription") ? t("claim.transcriptionVerified") : t("claim.limitedPassed");
}

function evidenceItem(e) {
  return `<article class="evidence">
    <header><span class="mono">${esc(basename(e.source_file))}</span>${e.table_or_figure_id ? tag(e.table_or_figure_id) : ""}${e.evidence_origin ? tag(label(e.evidence_origin), "t-origin") : tag(label(e.source_type))}</header>
    ${e.excerpt_or_row_snapshot ? `<pre class="snapshot" ${ORIGINAL}>${esc(e.excerpt_or_row_snapshot)}</pre>` : ""}
    ${kv([
      [t("ev.location"), esc([e.page_number ? t("ev.page", { n: e.page_number }) : null, e.worksheet_or_object, e.row_numbers?.length ? t("ev.rows", { r: e.row_numbers.join(", ") }) : null, e.section].filter(Boolean).join(" · ") || "—")],
      [t("ev.columns"), esc((e.columns_used || []).join(", ") || "—")],
      [t("ev.basis"), `<span ${ORIGINAL}>${esc(e.origin_classification_basis || "—")}</span>`],
    ])}</article>`;
}

function phase5CheckItem(c) {
  const passed = c.passed === true ? "v-ok" : c.passed === false ? "v-bad" : "v-na";
  const text = c.passed === true ? t("check.passed") : c.passed === false ? t("check.failed") : t("check.notExecuted");
  return `<details class="check"><summary><span class="chip verdict sm ${passed}"><i class="diamond"></i>${esc(text)}</span>
    <span class="check-title">${esc(label(c.check_type))}</span><span class="check-tags">${tag(label(c.independence))}</span></summary>
    <div class="check-body"><p ${ORIGINAL}>${esc(c.explanation)}</p>${kv([
      [t("check.claimed"), `<span class="mono">${esc(c.claimed_expression)}</span>`],
      [t("check.observed"), `<span class="mono">${esc(valueText(c.observed_or_computed_value))}</span>`],
      [t("check.rule"), `<span class="mono">${esc(c.formula_or_rule)}</span>`],
      [t("check.discrepancy"), esc(label(c.discrepancy_category))],
    ])}</div></details>`;
}

async function claimView(ctx, id, ref) {
  const paper = ctx.papers.find((p) => p.paper_id === id);
  const c = await api(`${ctx.api}/papers/${enc(id)}/claims/${enc(ref)}`);
  const v = c.verification;
  const r = c.reproducibility;
  const scope = r.assessment_scope || {};
  const loc = c.provenance_location || {};
  const prov = c.provenance || {};
  const conf = v.confidence || {};
  const assumptions = [...new Set(r.scientific_checks.flatMap((x) => x.assumptions || []))];

  const locationRows = [
    [t("claim.document"), `<span class="mono" title="${esc(loc.source_file)}">${esc(basename(loc.source_file))}</span>`],
    [t("claim.page"), esc(loc.page_number ?? "—")],
    [t("claim.section"), esc(label(loc.section))],
    [t("claim.heading"), `<span ${ORIGINAL}>${esc([loc.raw_section_heading, loc.table_or_figure_id].filter(Boolean).join(" · ") || "—")}</span>`],
    ...(loc.row_number != null ? [[t("claim.row"), esc(loc.row_number)]] : []),
    ...(loc.char_start != null ? [[t("claim.chars"), esc(`${loc.char_start}–${loc.char_end}`)]] : []),
    [t("claim.sha"), `<span class="mono">${esc(shortHash(loc.source_sha256, 20))}</span>`],
  ];

  return `${pageHeader({
    crumbs: [...rootCrumbs(ctx), { label: paper?.title || id, href: `${ctx.hash}/papers/${enc(id)}` }, { label: t("nav.claims"), href: `${ctx.hash}/claims/${enc(id)}` }, { label: c.claim_ref }],
    eyebrow: `${label(c.category)}${c.is_ambiguous ? ` · ${t("claim.flagged")}` : ""}`,
    title: `<span class="mono">${esc(c.claim_ref)}</span>`,
    subtitle: `<span class="mono faint uid">uid ${esc(c.claim_uid)}</span>`,
    actions: `<a class="btn ghost" href="${ctx.hash}/claims/${enc(id)}">${icons.back} ${esc(t("claim.allClaims"))}</a>`,
  })}
  <section class="panel quote-panel">
    <blockquote ${ORIGINAL}>${esc(c.verbatim_text)}</blockquote>
    ${kv(locationRows)}
    ${c.stated_metrics?.length ? `<div class="metrics"><span class="faint small">${esc(t("claim.metrics"))}</span>${c.stated_metrics.map((m) => tag(m, "t-metric")).join("")}</div>` : ""}
  </section>

  <div class="grid two status-grid">
    <section class="panel status-card">
      <header class="panel-head"><span class="panel-icon">${icons.scale}</span><h2>${esc(t("claim.verification"))}</h2><span class="panel-note">${phaseNote(5)}</span></header>
      <div class="big-status">${verdictChip(v.verdict, { size: "lg" })}</div>
      ${kv([
        [t("claim.vScope"), esc(label(v.verification_scope))],
        [t("claim.strength"), esc(label(v.evidence_strength))],
        [t("claim.independence"), esc(label(v.independence))],
        [t("claim.confidence"), esc(label(v.confidence_level))],
        ...(v.assessment_gap_reason ? [[t("claim.gap"), esc(label(v.assessment_gap_reason))]] : []),
      ])}
      ${v.reasoning_summary ? `<p class="reasoning" ${ORIGINAL}>${esc(v.reasoning_summary)}</p>` : ""}
      ${conf.rationale_factors?.length || conf.limiting_factors?.length ? `<h4>${esc(t("claim.confFactors"))}</h4>${list([...(conf.rationale_factors || []), ...(conf.limiting_factors || [])])}` : ""}
    </section>
    <section class="panel status-card repro-card">
      <header class="panel-head"><span class="panel-icon">${icons.flask}</span><h2>${esc(t("claim.reproducibility"))}</h2><span class="panel-note">${phaseNote(6)}</span></header>
      <div class="scope-block">
        <div class="big-status">${statusChip(r.status, { size: "lg" })}</div>
        <p class="scope-notice" ${ORIGINAL}>${esc(scope.notice || r.notice)}</p>
        ${scopeLadder(scope.executed_scopes || [], scope.not_assessable_scopes || [])}
      </div>
      ${kv([
        [t("claim.highestExec"), esc(scope.highest_executed_scope ? SCOPE_LABEL[scope.highest_executed_scope] : t("common.noneShort"))],
        [t("claim.origReproduced"), esc(scope.original_analysis_reproduced ? t("common.yes") : t("common.no"))],
        [t("claim.recipes"), r.recipe_ids?.length ? r.recipe_ids.map((x) => `<span class="mono">${esc(x)}</span>`).join("<br>") : esc(t("common.noneShort"))],
        ...(r.reasons?.length ? [[t("claim.reasons"), r.reasons.map((x) => `<span class="mono">${esc(shortCheckId(x))}</span>`).join("<br>")]] : []),
      ])}
    </section>
  </div>

  ${panel(t("claim.dimensions"), `<div class="dims">${r.dimensions.map((d) => {
    const limited = limitedDimensionLabel(r, d);
    return `
    <div class="dim"><header><span>${esc(label(d.dimension))}</span>${limited
      ? `<span class="chip st-limited sm" title="${esc(t("claim.limitedTitle", { d: d.status, s: r.status }))}"><i class="dot"></i>${esc(limited)}</span>`
      : statusChip(d.status, { size: "sm" })}</header>
      <b class="dim-count">${d.checks_performed ? `${fmt(d.checks_passed)}<span>/${fmt(d.checks_performed)}</span>` : "—"}</b>
      <p ${ORIGINAL}>${esc(d.explanation)}</p>${limited
      ? `<p class="dim-raw">${t("claim.limitedRaw", { d: esc(d.status), s: esc(r.status) })}</p>`
      : ""}</div>`;
  }).join("")}</div>`, { icon: icons.flask, note: phaseNote(6) })}

  <div class="grid two">
    ${panel(t("claim.sciChecks", { n: r.scientific_checks.length }), r.scientific_checks.length
      ? `<div class="checks">${r.scientific_checks.map((x) => checkItem(x)).join("")}</div>`
      : emptyList(t("claim.noSci")), { icon: icons.flask, note: esc(t("claim.indepRecomp")) })}
    ${panel(t("claim.provChecks", { n: (prov.checks || []).length }), `<p class="prov-note">${icons.shield}<span ${ORIGINAL}>${esc(prov.note || state.meta.notes.provenance)}</span></p>
      ${(prov.checks || []).length ? `<div class="checks">${prov.checks.map((x) => checkItem(x, { provenance: true })).join("")}</div>` : emptyList(t("claim.noProv"))}`,
      { icon: icons.shield, note: esc(t("claim.dataOrigin")), cls: "prov-panel" })}
  </div>

  ${panel(t("claim.evidence", { n: (v.evidence || []).length }), (v.evidence || []).length ? `<div class="evidence-grid">${v.evidence.map(evidenceItem).join("")}</div>` : emptyList(t("claim.noEvidence")), { icon: icons.scale, note: phaseNote(5) })}

  <div class="grid two">
    ${panel(t("claim.vChecks", { n: (v.checks || []).length }), (v.checks || []).length ? `<div class="checks">${v.checks.map(phase5CheckItem).join("")}</div>` : emptyList(t("claim.noVChecks")), { icon: icons.scale, note: phaseNote(5) })}
    ${panel(t("claim.atoms", { n: (v.atomic_results || []).length }), (v.atomic_results || []).length ? `<div class="atoms">${v.atomic_results.map((a) => `
      <div class="atom"><header>${verdictChip(a.verdict, { size: "sm" })}<span class="mono faint">${esc(String(a.unit?.unit_id || "").split("::").pop())}</span></header>
        <p class="mono clause" ${ORIGINAL}>${esc(a.unit?.verbatim_clause)}</p><p class="small muted" ${ORIGINAL}>${esc(a.reasoning || "")}</p></div>`).join("")}</div>` : emptyList(), { note: phaseNote(5) })}
  </div>

  ${panel(t("claim.limits"), `<div class="grid three tight">
    <div><h4>${esc(t("claim.limitsAssump"))}</h4>${list([...(v.limitations_and_assumptions || []), ...assumptions])}</div>
    <div><h4>${esc(t("claim.uncertainty"))}</h4>${list([...new Set([...(v.uncertainty_flags || []), ...(c.uncertainty_reasons || []), ...(v.discrepancy_categories || []).map(humanize)])])}</div>
    <div><h4>${esc(t("claim.unavailable"))}</h4>${list(v.unavailable_data)}</div></div>
    ${r.phase5_context?.note ? `<p class="foot" ${ORIGINAL}>${esc(r.phase5_context.note)}</p>` : ""}`, { icon: icons.alert })}`;
}

// ---------------------------------------------------------------------------
// Scientific review: original PDF viewer, extraction diagnostics, verdict panel
// ---------------------------------------------------------------------------

// PDF URLs come from the server already authorized (listed files only); they start with /api.
const pdfSrc = (url) => (url.startsWith("/api/") ? API_BASE + url.slice(4) : url);
const pageSuffix = (page) => (Number.isInteger(page) && page >= 1 ? `#page=${page}` : "");

function pdfViewer(pdfs) {
  if (!pdfs.length) return panel(t("rv.viewer"), emptyList(t("rv.noPdf")), { cls: "pdf-panel" });
  const first = pdfs[0];
  const picker = pdfs.length > 1
    ? `<select id="pdf-select" class="pdf-select" aria-label="${esc(t("rv.choosePdf"))}">${pdfs.map((p, i) => `<option value="${i}">${esc(p.label)}</option>`).join("")}</select>`
    : `<span class="mono small" title="${esc(first.label)}">${esc(first.label)}</span>`;
  return `<section class="panel pdf-panel" id="pdf-panel" data-pdfs="${esc(JSON.stringify(pdfs))}">
    <header class="pdf-bar">${picker}<span class="pdf-page faint small" id="pdf-page" aria-live="polite"></span>
      <a class="btn ghost sm" id="pdf-open" href="${esc(pdfSrc(first.url))}" target="_blank" rel="noopener">${esc(t("rv.openTab"))}</a></header>
    <div class="pdf-frame-wrap" id="pdf-frame-wrap"><iframe id="pdf-frame" class="pdf-frame" title="${esc(t("rv.viewerTitle"))}" src="${esc(pdfSrc(first.url))}"></iframe></div>
    <p class="faint small pdf-foot">${esc(t("rv.readOnly"))}</p>
  </section>`;
}

// Recreating the iframe guarantees the browser's viewer actually moves to #page=N.
function showPdf(url, page) {
  const wrap = document.getElementById("pdf-frame-wrap");
  if (!wrap) return false;
  const src = pdfSrc(url) + pageSuffix(page);
  const frame = document.createElement("iframe");
  frame.id = "pdf-frame";
  frame.className = "pdf-frame";
  frame.title = t("rv.viewerTitle");
  frame.src = src;
  wrap.replaceChildren(frame);
  const open = document.getElementById("pdf-open");
  if (open) open.href = src;
  const pageLabel = document.getElementById("pdf-page");
  if (pageLabel) pageLabel.textContent = Number.isInteger(page) ? t("rv.pageN", { n: page }) : "";
  const select = document.getElementById("pdf-select");
  const pdfs = JSON.parse(document.getElementById("pdf-panel")?.dataset.pdfs || "[]");
  const idx = pdfs.findIndex((p) => p.url === url);
  if (select && idx >= 0) select.value = String(idx);
  return true;
}

function bindPdfViewer() {
  const panelEl = document.getElementById("pdf-panel");
  if (!panelEl) return;
  const pdfs = JSON.parse(panelEl.dataset.pdfs || "[]");
  document.getElementById("pdf-select")?.addEventListener("change", (e) => showPdf(pdfs[Number(e.target.value)].url, null));
}

// One delegated handler (installed once at boot): selecting a claim or a "go to page"
// button moves the viewer to the page recorded in the claim's existing provenance.
function onPdfNavigate(e) {
  if (e.type === "keydown" && e.key !== "Enter") return;
  if (e.target.closest("a, summary, select, input")) return;
  const target = e.target.closest("[data-pdf-url]");
  if (!target || !main.contains(target)) return;
  const page = target.dataset.page ? Number(target.dataset.page) : null;
  if (!showPdf(target.dataset.pdfUrl, page)) return;
  if (target.dataset.pageOor) {
    // The recorded page exceeds the document's verified page count: open the document, never a guessed page.
    const pageLabel = document.getElementById("pdf-page");
    if (pageLabel) pageLabel.textContent = t("rv.pageOutOfRange", { n: target.dataset.pageOor, m: target.dataset.pageCount });
  }
  main.querySelectorAll(".rv-claim.selected").forEach((el) => el.classList.remove("selected"));
  target.closest(".rv-claim")?.classList.add("selected");
  const panelEl = document.getElementById("pdf-panel");
  if (panelEl && window.matchMedia("(max-width: 1100px)").matches) panelEl.scrollIntoView({ behavior: "smooth", block: "start" });
}

// Navigation attributes: a page outside the verified page count is never used as a jump target.
const outOfRange = (pdf) => pdf && pdf.page && pdf.page_in_range === false;
const navAttrs = (pdf) => (pdf
  ? ` data-pdf-url="${esc(pdf.url)}"${outOfRange(pdf)
    ? ` data-page-oor="${pdf.page}" data-page-count="${esc(pdf.page_count)}"`
    : pdf.page ? ` data-page="${pdf.page}"` : ""}`
  : "");
const gotoButton = (pdf, text) => {
  if (!pdf) return "";
  const caption = text || (outOfRange(pdf) ? t("rv.pageOutOfRangeBtn", { n: pdf.page })
    : pdf.page ? t("rv.gotoPage", { n: pdf.page }) : t("rv.openDoc"));
  return `<button type="button" class="btn ghost sm goto${outOfRange(pdf) ? " oor" : ""}"${navAttrs(pdf)}>${esc(caption)}</button>`;
};

const naText = () => `<span class="faint">${esc(t("rv.na"))}</span>`;
const orNa = (v, show = fmt) => (v == null ? naText() : show(v));
const metricsCell = (m) => {
  if (!m || m.status === "not_pdf") { const x = `<span class="faint">${esc(t("rv.notApplicable"))}</span>`; return { pages: x, chars: x, note: "" }; }
  if (m.status !== "ok") return { pages: naText(), chars: naText(), note: t(`rv.metrics.${m.status}`) };
  return { pages: orNa(m.page_count), chars: orNa(m.total_extracted_chars), note: "" };
};

function reasonsText(obj) {
  const entries = Object.entries(obj || {});
  return entries.length ? `<span ${ORIGINAL}>${entries.map(([k, v]) => `${esc(k)} (${fmt(v)})`).join(", ")}</span>` : "";
}

function diagnosticsPanel(d) {
  if (!d.available) return panel(t("rv.diag"), uiNotice(t("rv.diagUnavailable")), { icon: icons.search, note: phaseNote(4) });
  const zero = uiNotice(t("rv.zeroClaims"), "warn zero-claims");
  const docs = d.documents.map((doc) => {
    const m = metricsCell(doc.read_metrics);
    const pdfZero = !d.zero_claims && doc.claims_extracted === 0 && doc.read_metrics?.status !== "not_pdf";
    return `<article class="diag-doc">
      <header><span class="mono" title="${esc(doc.source_file)}">${esc(doc.file || basename(doc.source_file))}</span>
        ${tag(label(doc.document_role))}${tag(`${t("rv.reader")}: ${doc.reader_status ?? t("rv.na")}`, doc.reader_status === "ok" ? "" : "t-warn")}
        ${gotoButton(doc.pdf, t("rv.view"))}</header>
      <dl class="diag-stats">
        <div><dt>${esc(t("rv.pages"))}</dt><dd>${m.pages}</dd></div>
        <div><dt>${esc(t("rv.chars"))}</dt><dd>${m.chars}</dd></div>
        <div><dt>${esc(t("rv.claimsN"))}</dt><dd>${orNa(doc.claims_extracted)}</dd></div>
        <div><dt>${esc(t("rv.rejected"))}</dt><dd>${orNa(doc.rejected_candidates)}</dd></div>
        <div><dt>${esc(t("rv.unreliable"))}</dt><dd>${orNa(doc.unreliable_spans)}</dd></div>
      </dl>
      ${m.note ? `<p class="faint small">${esc(m.note)}</p>` : ""}
      <p class="small"><span class="faint">${esc(t("rv.sections"))}:</span> ${doc.detected_sections == null ? naText() : doc.detected_sections.length ? doc.detected_sections.map((s) => tag(label(s))).join(" ") : `<span class="faint">${esc(t("common.noneShort"))}</span>`}</p>
      ${doc.rejected_reasons && Object.keys(doc.rejected_reasons).length ? `<p class="small"><span class="faint">${esc(t("rv.rejectedReasons"))}:</span> ${reasonsText(doc.rejected_reasons)}</p>` : ""}
      ${doc.unreliable_spans ? `<p class="small"><span class="faint">${esc(t("rv.unreliableReasons"))}:</span> ${reasonsText(doc.unreliable_reasons)}</p>` : ""}
      ${doc.warnings == null ? `<p class="small"><span class="faint">${esc(t("rv.warningsLabel"))}:</span> ${naText()}</p>` : ""}
      ${doc.warnings?.length ? `<details class="diag-warn"><summary>${esc(t("rv.warnings", { n: fmt(doc.warnings.length) }))}</summary><ul class="plain" ${ORIGINAL}>${doc.warnings.map((w) => `<li>${esc(w.length > 400 ? `${w.slice(0, 400)}…` : w)}</li>`).join("")}</ul></details>` : ""}
      ${pdfZero ? zero : ""}
    </article>`;
  }).join("");
  return panel(t("rv.diag"), `${d.zero_claims ? zero : ""}
    ${d.claims_count_complete === false ? uiNotice(t("rv.countIncomplete")) : ""}
    <p class="small muted">${esc(t("rv.diagIntro", { x: d.extractor || "—" }))}</p>
    <div class="diag-docs">${docs || emptyList()}</div>
    <p class="foot">${esc(t("rv.diagFoot"))}</p>`, { icon: icons.search, note: phaseNote(4), id: "diagnostics" });
}

const scopeText = (c) => tMaybeScope(c.scope) || c.scope_description || t("rv.scopeUnknown", { s: c.scope ?? "—" });
const tMaybeScope = (s) => (s ? (SCOPE5[s] ? t(`rv.scope.${s}`) : "") : "");
const SCOPE5 = {
  published_report_consistency_verification: 1, author_processed_data_verification: 1,
  independent_raw_data_verification: 1, internal_arithmetic_consistency: 1, unverified: 1,
};

function locationText(loc) {
  // Heading / table id are shown only when they add information (not a repeat of the section).
  const seen = new Set([String(label(loc.section)).toLowerCase(), String(loc.section || "").toLowerCase()]);
  const fresh = (v) => { const k = String(v || "").toLowerCase(); if (!k || seen.has(k)) return false; seen.add(k); return true; };
  const parts = [
    `<span class="mono" title="${esc(loc.source_file)}">${esc(basename(loc.source_file))}</span>`,
    loc.page_number != null ? esc(t("rv.pageN", { n: loc.page_number })) : "",
    loc.section ? esc(label(loc.section)) : "",
    fresh(loc.raw_section_heading) ? `<span ${ORIGINAL}>${esc(loc.raw_section_heading)}</span>` : "",
    fresh(loc.table_or_figure_id) ? `<span ${ORIGINAL}>${esc(loc.table_or_figure_id)}</span>` : "",
    loc.worksheet_name ? `<span ${ORIGINAL}>${esc(loc.worksheet_name)}</span>` : "",
    loc.row_number != null ? esc(t("rv.rowN", { n: loc.row_number })) : "",
    loc.char_start != null ? esc(t("rv.charsRange", { a: loc.char_start, b: loc.char_end })) : "",
  ];
  return parts.filter(Boolean).join(" · ");
}

function reviewEvidence(e) {
  return `<li class="rv-ev">${locationText({ ...e, row_number: e.row_numbers?.length ? e.row_numbers.join(", ") : null, worksheet_name: e.worksheet_or_object })}
    ${e.evidence_origin ? tag(label(e.evidence_origin)) : ""} ${gotoButton(e.pdf?.page ? e.pdf : null)}
    ${e.excerpt_or_row_snapshot ? `<p class="mono small snapshot-line" ${ORIGINAL}>${esc(e.excerpt_or_row_snapshot)}</p>` : ""}</li>`;
}

function reviewCheck(c) {
  return `<li class="rv-check"><span class="chip sm ${c.passed ? "st-ok" : "st-bad"}"><i class="dot"></i>${esc(c.passed ? t("rv.passed") : t("rv.failed"))}</span>
    <span class="mono small">${esc(c.check_type || "")}</span>
    <p class="small" ${ORIGINAL}>${esc(c.explanation || "")}</p>${c.formula_or_rule ? `<p class="mono small faint" ${ORIGINAL}>${esc(c.formula_or_rule)}</p>` : ""}</li>`;
}

function reviewClaim(ctx, paperId, c) {
  const verified = c.verdict === "Verified";
  const rep = c.reproducibility || {};
  const attrs = c.pdf ? `${navAttrs(c.pdf)} tabindex="0"` : "";
  return `<article class="rv-claim${c.pdf ? " has-pdf" : ""}"${attrs} id="rv-${esc(c.claim_ref)}">
    <header>${verdictChip(c.verdict, { size: "sm" })}<span class="mono">${esc(c.claim_ref)}</span>${tag(label(c.category))}
      <a class="small" href="${ctx.hash}/claims/${enc(paperId)}/${enc(c.claim_ref)}">${esc(t("rv.fullRecord"))}</a></header>
    <blockquote ${ORIGINAL}>${esc(c.text)}</blockquote>
    <p class="small rv-ref"><span class="faint">${esc(t("rv.reference"))}:</span> ${locationText(c.location)} ${gotoButton(c.pdf)}</p>
    <div class="rv-scope${verified ? " verified" : ""}"><b>${esc(t("rv.scopeLabel"))}:</b> ${esc(label(c.scope))}
      <p class="small">${esc(scopeText(c))}</p>
      ${verified && c.scope_status === "missing" ? `<p class="small rv-not-full">${icons.alert}<span>${esc(t("rv.scopeMissingVerified"))}</span></p>` : ""}
      ${verified ? `<p class="small rv-not-full">${icons.alert}<span>${esc(t("rv.notFull"))}</span></p>` : ""}</div>
    ${c.reasoning ? `<p class="reasoning small"><span class="faint">${esc(t("rv.reasoning"))}:</span> <span ${ORIGINAL}>${esc(c.reasoning)}</span></p>` : ""}
    ${c.assessment_gap_reason ? `<p class="small"><span class="faint">${esc(t("claim.gap"))}:</span> ${esc(label(c.assessment_gap_reason))}</p>` : ""}
    ${c.discrepancy_categories.length ? `<p class="small"><span class="faint">${esc(t("rv.discrepancies"))}:</span> <span ${ORIGINAL}>${esc(c.discrepancy_categories.join(", "))}</span></p>` : ""}
    <details><summary>${esc(t("rv.evidenceN", { n: fmt(c.evidence.length) }))}</summary>${c.evidence.length ? `<ul class="plain rv-list">${c.evidence.map(reviewEvidence).join("")}</ul>` : emptyList(t("claim.noEvidence"))}</details>
    <details><summary>${esc(t("rv.checksN", { n: fmt(c.checks.length) }))}</summary>${c.checks.length ? `<ul class="plain rv-list">${c.checks.map(reviewCheck).join("")}</ul>` : emptyList(t("claim.noVChecks"))}</details>
    ${c.limitations.length || c.unavailable_data.length ? `<details><summary>${esc(t("rv.limits"))}</summary>${list([...c.limitations, ...c.unavailable_data])}</details>` : ""}
    <p class="small rv-p6"><span class="faint">${esc(t("rv.p6"))}:</span> ${rep.status ? statusChip(rep.status, { size: "sm" }) : "—"}
      ${rep.notice ? `<span class="faint" ${ORIGINAL}>${esc(rep.notice)}</span>` : ""}</p>
    ${rep.status === "PARTIALLY_REPRODUCED" ? `<p class="small rv-not-full">${icons.alert}<span>${esc(t("rv.partialNote"))}</span></p>` : ""}
  </article>`;
}

const GROUP_HELP = { Verified: "rv.helpVerified", Contradicted: "rv.helpContradicted", "Cannot be assessed": "rv.helpCannot" };

function verdictPanel(ctx, r) {
  const groups = [...VERDICT_ORDER.map((v) => [v, r.groups[v] || []]), ...(r.other.length ? [["other", r.other]] : [])];
  return `<section class="rv-verdicts" id="verdicts">
    <h2 class="section-title">${esc(t("rv.verdicts"))} <span class="panel-note">${phaseNote(5)}</span></h2>
    ${uiNotice(t("rv.verdictNotice"))}
    <nav class="rv-tabs">${groups.map(([v, items]) => `<a href="#" data-jump="rv-group-${esc(v.replace(/\s+/g, "-"))}">${v === "other" ? esc(t("rv.other")) : verdictChip(v, { size: "sm" })} <b>${fmt(items.length)}</b></a>`).join("")}</nav>
    ${groups.map(([v, items]) => `<details class="rv-group" id="rv-group-${esc(v.replace(/\s+/g, "-"))}" ${v === "Cannot be assessed" && items.length > 25 ? "" : "open"}>
      <summary><h3>${v === "other" ? esc(t("rv.other")) : esc(VERDICT[v]?.label || v)} <span class="faint">(${fmt(items.length)})</span></h3></summary>
      <p class="small muted">${esc(t(GROUP_HELP[v] || "rv.helpOther"))}</p>
      ${items.length ? items.map((c) => reviewClaim(ctx, r.paper_id, c)).join("") : emptyList(t("rv.groupEmpty"))}
    </details>`).join("")}
  </section>`;
}

function jobPdfs(job, paperId) {
  return (job.papers || []).filter((p) => !paperId || p.paper_id === paperId).flatMap((p) => (p.files || [])
    .filter((f) => /\.pdf$/i.test(f.stored_as || ""))
    .map((f) => ({ url: `/api/analyses/${enc(job.job_id)}/pdf/${enc(p.paper_id)}/${String(f.stored_as).split("/").map(enc).join("/")}`, label: `${p.paper_id} · ${f.original_name}` })));
}

async function reviewView(ctx, id) {
  const title = ctx.papers.find((p) => p.paper_id === id)?.title || id;
  const head = pageHeader({
    crumbs: [...rootCrumbs(ctx), { label: title, href: ctx.job && ctx.job.status !== "done" ? undefined : `${ctx.hash}/papers/${enc(id)}` }, { label: t("rv.crumb") }],
    eyebrow: t("rv.eyebrow"), title: esc(title), subtitle: `<span class="mono">${esc(id)}</span>`,
    actions: `<a class="btn ghost" href="#diagnostics" data-jump="diagnostics">${esc(t("rv.diag"))}</a><a class="btn ghost" href="#verdicts" data-jump="verdicts">${esc(t("rv.verdicts"))}</a>`,
  });
  if (ctx.job && ctx.job.status !== "done") {
    return `${head}<div class="review-layout"><div class="review-left">${pdfViewer(jobPdfs(ctx.job, id))}</div>
      <div class="review-right">${uiNotice(t("rv.pending"))}</div></div>`;
  }
  const [r, d] = await Promise.all([api(`${ctx.api}/review/${enc(id)}`), api(`${ctx.api}/diagnostics/${enc(id)}`)]);
  const pdfs = r.pdfs.map((p) => ({ url: p.url, label: p.file }));
  return `${head}<div class="review-layout"><div class="review-left">${pdfViewer(pdfs)}</div>
    <div class="review-right">${diagnosticsPanel(d)}${verdictPanel(ctx, r)}</div></div>`;
}

function bindJumps() {
  main.querySelectorAll("[data-jump]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    const el = document.getElementById(a.dataset.jump);
    if (!el) return;
    if (el.tagName === "DETAILS") el.open = true;
    el.scrollIntoView({ behavior: "smooth", block: "start" });
  }));
}

// ---------------------------------------------------------------------------
// New analysis: upload form, history, job status
// ---------------------------------------------------------------------------

const JOB_STEPS = ["queued", "inventory", "phase4", "phase5", "persist", "phase6", "dossiers", "done"];
const JOB_STATUS_CLS = { queued: "st-na", running: "st-partial", done: "st-ok", failed: "st-bad" };
let uploadLimits = null;

function jobChip(status) {
  return `<span class="chip sm job-chip ${JOB_STATUS_CLS[status] || "st-na"}"><i class="dot"></i>${esc(t(`an.statusLabel.${status}`))}</span>`;
}

const when = (iso) => {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? esc(iso || "—") : esc(d.toLocaleString(locale()));
};

function articleBlock(n, limits) {
  const accept = (field) => limits.extensions[field].join(",");
  const file = (field, multiple, required = false) => `<label class="field file-field"><span data-i18n="an.${field}">${esc(t(`an.${field}`))}</span>
      <input type="file" data-field="${field}" accept="${esc(accept(field))}" ${multiple ? "multiple" : ""} ${required ? "required" : ""}></label>`;
  return `<fieldset class="an-article" data-article>
    <legend><span data-i18n="an.article" data-i18n-vars='{"n":${n}}'>${esc(t("an.article", { n }))}</span>
      <button type="button" class="btn ghost sm an-remove" data-i18n="an.remove" ${n === 1 ? "hidden" : ""}>${esc(t("an.remove"))}</button></legend>
    <label class="field"><span data-i18n="an.titleField">${esc(t("an.titleField"))}</span>
      <input type="text" data-field="title" maxlength="80" autocomplete="off" placeholder="${esc(t("an.titlePh"))}" data-i18n-attr="placeholder:an.titlePh"></label>
    ${file("pdf", false, true)}
    <div class="an-grid">${file("supplements", true)}${file("data", true)}${file("code", true)}</div>
  </fieldset>`;
}

function historyRows(jobs) {
  if (!jobs.length) return emptyList(t("an.noHistory"));
  return `<div class="table-wrap"><table class="table"><thead><tr><th>${esc(t("an.thId"))}</th><th>${esc(t("an.thCreated"))}</th><th>${esc(t("an.thArticles"))}</th><th>${esc(t("an.thStatus"))}</th><th class="num">${esc(t("an.thClaims"))}</th><th></th></tr></thead><tbody>
    ${jobs.map((j) => `<tr><td class="mono"><a href="#/analyses/${enc(j.job_id)}">${esc(j.job_id)}</a></td><td class="nowrap">${when(j.created_at)}</td>
      <td>${j.papers.map((p) => `<span class="an-paper" ${ORIGINAL}>${esc(p.title)}</span>`).join("")}</td><td>${jobChip(j.status)}</td>
      <td class="num">${j.summary ? fmt(j.summary.claims) : "—"}</td><td><a class="btn ghost sm" href="#/analyses/${enc(j.job_id)}">${esc(t("an.open"))}</a></td></tr>`).join("")}
  </tbody></table></div>`;
}

async function analysesView() {
  let listing;
  try {
    listing = await api("/analyses", { fresh: true });
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) {
      return `${pageHeader({ eyebrow: t("an.eyebrow"), title: esc(t("an.title")) })}${uiNotice(t("an.disabled"), "warn")}`;
    }
    throw err;
  }
  uploadLimits = listing.limits;
  const L = uploadLimits;
  return `${pageHeader({ eyebrow: t("an.eyebrow"), title: esc(t("an.title")), subtitle: esc(t("an.subtitle")) })}
  <div class="an-layout">
    ${panel(t("an.formTitle"), `<form id="an-form" class="an-form" data-keep-on-lang novalidate>
      <div id="an-articles">${articleBlock(1, L)}</div>
      <p class="foot" data-i18n="an.limits" data-i18n-vars='${esc(JSON.stringify({ a: L.max_articles, f: L.max_files, mb: Math.round(L.max_upload_bytes / 1048576) }))}'>${esc(t("an.limits", { a: L.max_articles, f: L.max_files, mb: Math.round(L.max_upload_bytes / 1048576) }))}</p>
      <div id="an-error" class="form-error" role="alert" hidden></div>
      <div id="an-progress" class="an-progress" hidden><span class="progress"><span id="an-progress-bar"></span></span><span id="an-progress-text" class="small muted"></span></div>
      <div class="an-actions">
        <button type="button" class="btn ghost" id="an-add">+ <span data-i18n="an.addArticle">${esc(t("an.addArticle"))}</span></button>
        <button type="submit" class="btn" id="an-submit">${icons.upload} <span data-i18n="an.start">${esc(t("an.start"))}</span></button>
      </div>
      <p class="foot an-scope" data-i18n="an.scopeNote">${esc(t("an.scopeNote"))}</p>
    </form>`, { icon: icons.upload, cls: "an-form-panel" })}
    ${panel(t("an.history"), `<div id="an-history">${historyRows(listing.analyses)}</div>`, { icon: icons.papers, id: "an-history-panel" })}
  </div>`;
}

function renumberArticles() {
  document.querySelectorAll("#an-articles [data-article]").forEach((fs, i) => {
    const legend = fs.querySelector("legend [data-i18n='an.article']");
    legend.dataset.i18nVars = JSON.stringify({ n: i + 1 });
    legend.textContent = t("an.article", { n: i + 1 });
    fs.querySelector(".an-remove").hidden = i === 0;
  });
  const count = document.querySelectorAll("#an-articles [data-article]").length;
  document.getElementById("an-add").disabled = count >= uploadLimits.max_articles;
}

function showFormError(message) {
  const box = document.getElementById("an-error");
  box.textContent = message;
  box.hidden = !message;
}

function buildUpload() {
  const L = uploadLimits;
  const fd = new FormData();
  let total = 0;
  let count = 0;
  const blocks = [...document.querySelectorAll("#an-articles [data-article]")];
  for (const [i, fs] of blocks.entries()) {
    const n = i + 1;
    const pdf = fs.querySelector('[data-field="pdf"]').files;
    if (!pdf.length) return { error: t("an.errPdf", { n }) };
    const title = fs.querySelector('[data-field="title"]').value.trim();
    if (title) fd.append(`article-${n}-title`, title);
    for (const input of fs.querySelectorAll('input[type="file"]')) {
      const field = input.dataset.field;
      for (const file of input.files) {
        const ext = `.${file.name.split(".").pop().toLowerCase()}`;
        if (!file.name.includes(".") || !L.extensions[field].includes(ext)) return { error: t("an.errExt", { file: file.name }) };
        total += file.size;
        count += 1;
        fd.append(`article-${n}-${field}`, file, file.name);
      }
    }
  }
  if (count > L.max_files) return { error: t("an.errFiles", { n: count, max: L.max_files }) };
  // Leave headroom for multipart overhead.
  if (total > L.max_upload_bytes - 1048576) return { error: t("an.errSize", { mb: mb(total), max: mb(L.max_upload_bytes) }) };
  return { fd };
}

function serverErrorMessage(err) {
  if (err.network) return t("an.errNetwork");
  const known = err.code && t(`an.code.${err.code}`) !== `an.code.${err.code}` ? t(`an.code.${err.code}`) : null;
  return known ? `${known} (${err.message})` : t("an.errServer", { msg: err.message });
}

function bindAnalysisForm() {
  const form = document.getElementById("an-form");
  if (!form) return;
  const container = document.getElementById("an-articles");
  document.getElementById("an-add").addEventListener("click", () => {
    container.insertAdjacentHTML("beforeend", articleBlock(container.children.length + 1, uploadLimits));
    renumberArticles();
  });
  container.addEventListener("click", (e) => {
    const btn = e.target.closest(".an-remove");
    if (!btn) return;
    btn.closest("[data-article]").remove();
    renumberArticles();
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    showFormError("");
    const { fd, error } = buildUpload();
    if (error) return showFormError(error);
    const submit = document.getElementById("an-submit");
    const progress = document.getElementById("an-progress");
    const setProgress = (p) => {
      document.getElementById("an-progress-bar").style.width = `${p}%`;
      document.getElementById("an-progress-text").textContent = t("an.uploading", { p });
    };
    submit.disabled = true;
    progress.hidden = false;
    setProgress(0);
    try {
      const job = await uploadAnalysis(API_BASE, fd, setProgress);
      location.hash = `#/analyses/${enc(job.job_id)}`;
    } catch (err) {
      showFormError(serverErrorMessage(err));
      progress.hidden = true;
      submit.disabled = false;
    }
  });
  renumberArticles();
}

function jobStatusHtml(job) {
  const idx = JOB_STEPS.indexOf(job.step);
  const steps = JOB_STEPS.slice(1).map((s, i) => {
    const pos = i + 1;
    let cls = "pending";
    if (job.status === "done" || pos < idx) cls = "done";
    else if (pos === idx) cls = job.status === "failed" ? "failed" : "current";
    return `<li class="step ${cls}"><span class="step-dot"></span><span>${esc(t(`an.step.${s}`))}</span></li>`;
  }).join("");
  const s = job.summary;
  return `<div class="job-head">${jobChip(job.status)}
      ${job.status === "done" && s ? `<span class="muted small">${esc(t("an.summary", { p: fmt(s.papers), c: fmt(s.claims), d: fmt(s.dossier_files) }))}</span>` : ""}
      ${job.duration_seconds != null && job.status === "done" ? `<span class="faint small">${esc(t("an.duration", { s: job.duration_seconds.toLocaleString(locale()) }))}</span>` : ""}
      ${job.status === "queued" || job.status === "running" ? `<span class="faint small"><span class="spinner inline"></span>${esc(t("an.polling"))}</span>` : ""}</div>
    <ol class="steps">${steps}</ol>
    ${job.status === "failed" ? `${uiNotice(t("an.failed"), "bad")}<pre class="snapshot" ${ORIGINAL}>${esc(job.error || "")}</pre>` : ""}
    ${s && s.dossier_failures ? `${uiNotice(t("an.dossierFailures"), "warn")}<pre class="snapshot" ${ORIGINAL}>${esc(Object.entries(s.dossier_failures).map(([k, v]) => `${k}: ${v}`).join("\n"))}</pre>` : ""}`;
}

function uploadedFiles(job) {
  return job.papers.map((p) => `<h3 class="sub"><span ${ORIGINAL}>${esc(p.title)}</span> <span class="mono faint">${esc(p.paper_id)}</span></h3>
    <div class="table-wrap"><table class="table"><thead><tr><th>${esc(t("an.thKind"))}</th><th>${esc(t("an.thName"))}</th><th class="num">${esc(t("paper.thSize"))}</th><th>${esc(t("an.thAnalysed"))}</th></tr></thead><tbody>
    ${p.files.map((f) => `<tr><td>${esc(t(`an.kind.${f.kind}`))}</td><td class="mono" title="${esc(f.stored_as)}">${esc(f.original_name)}</td><td class="num">${fmt(f.size_bytes)} B</td><td>${esc(f.analysed ? t("common.yes") : t("common.no"))}</td></tr>`).join("")}
    </tbody></table></div>`).join("");
}

function jobView(ctx) {
  const job = ctx.job;
  const done = job.status === "done";
  return `${pageHeader({
    crumbs: [{ label: t("nav.analyses"), href: "#/analyses" }, { label: job.job_id }],
    eyebrow: t("an.jobEyebrow"), title: `<span class="mono">${esc(job.job_id)}</span>`,
    subtitle: `${when(job.created_at)} · <span class="mono">${esc(job.extractor)}</span>`,
    actions: done ? `<a class="btn" href="${ctx.hash}/dossiers">${icons.papers} ${esc(t("an.dossiers"))}</a>` : "",
  })}
  ${withViewer(jobPdfs(job), `
  ${panel(t("an.status"), `<div id="job-status">${jobStatusHtml(job)}</div>`, { icon: icons.flask })}
  ${!done && jobPdfs(job).length ? `<p class="small muted">${esc(t("rv.readWhileRunning"))}</p>` : ""}
  ${done ? `<h2 class="section-title">${esc(t("an.results"))}</h2>${ctx.papers.length
      ? `<div class="paper-grid single">${ctx.papers.map((p) => paperCard(ctx, p)).join("")}</div>`
      : uiNotice(t("an.noPapers"))}` : ""}
  ${panel(t("an.uploaded"), uploadedFiles(job), { icon: icons.upload, cls: "an-files" })}`)}`;
}

const withViewer = (pdfs, body) => (pdfs.length
  ? `<div class="review-layout"><div class="review-left">${pdfViewer(pdfs)}</div><div class="review-right">${body}</div></div>`
  : body);

function bindJobPolling(job) {
  if (!job || job.status === "done" || job.status === "failed") return;
  const hash = location.hash;
  let last = `${job.status}/${job.step}`;
  const tick = async () => {
    if (location.hash !== hash) return;
    try {
      const next = await api(`/analyses/${enc(job.job_id)}`, { fresh: true });
      if (location.hash !== hash) return;
      if (next.status === "done" || next.status === "failed") return render();
      const key = `${next.status}/${next.step}`;
      if (key !== last) {
        last = key;
        const box = document.getElementById("job-status");
        if (box) box.innerHTML = jobStatusHtml(next);
      }
    } catch { /* transient: retry */ }
    pollTimer = setTimeout(tick, 1500);
  };
  pollTimer = setTimeout(tick, 1000);
}

// ---------------------------------------------------------------------------
// Dossiers (read-only, original language)
// ---------------------------------------------------------------------------

async function dossiersView(ctx, query) {
  const base = ctx.job ? `${ctx.api}/dossiers` : "/dossiers";
  const files = (await api(base, { fresh: !!ctx.job })).files;
  const selected = query.get("file") || (files.find((f) => f.path.endsWith(".md")) || files[0])?.path;
  let doc = null;
  if (selected) doc = await api(`${base}/${selected.split("/").map(enc).join("/")}`);
  let content = doc?.content ?? "";
  if (doc?.format === "json") {
    try { content = JSON.stringify(JSON.parse(content), null, 2); } catch { /* show as is */ }
  }
  const linkBase = `${ctx.job ? ctx.hash : "#"}/dossiers`;
  const crumbs = ctx.job ? [...rootCrumbs(ctx), { label: t("nav.dossiers") }] : [{ label: t("nav.dossiers") }];
  return `${pageHeader({
    crumbs, eyebrow: t("dos.eyebrow"), title: esc(t("dos.title")),
    subtitle: esc(ctx.job ? t("dos.jobSubtitle") : t("dos.officialSubtitle")),
  })}
  ${uiNotice(t("dos.notice"))}
  ${files.length ? `<div class="dossier-layout">
    ${panel(t("dos.files"), `<ul class="dossier-files">${files.map((f) => `<li><a class="${f.path === selected ? "active" : ""}" href="${linkBase}?file=${enc(f.path)}" title="${esc(f.path)}">
        <span class="mono">${esc(basename(f.path))}</span><span class="faint small">${esc(f.path.split("/").slice(0, -1).join("/"))} · ${fmt(f.size_bytes)} B</span></a></li>`).join("")}</ul>`, { note: esc(t("common.files", { n: fmt(files.length) })) })}
    ${panel(selected ? basename(selected) : t("dos.select"), doc ? `<pre class="dossier-text" ${ORIGINAL}>${esc(content)}</pre>` : emptyList(t("dos.select")), { note: doc ? esc(doc.format.toUpperCase()) : "" })}
  </div>` : uiNotice(t("dos.none"))}`;
}

// ---------------------------------------------------------------------------
// Preferences (language, theme) and boot
// ---------------------------------------------------------------------------

function renderRunInfo() {
  if (!state.health) return;
  const run = state.health.run;
  document.getElementById("run-info").innerHTML = `
    <p class="side-label">${icons.shield}${esc(t("run.label"))}</p>
    ${kv([
      [t("run.index"), `<span class="mono">${esc(shortHash(run.run_index_content_hash, 12))}</span>`],
      [t("run.schema"), esc(run.schema_version)],
      [t("run.determinism"), esc(run.determinism?.identical_content_hashes ? t("run.identical", { n: fmt(run.determinism.independent_runs) }) : t("run.unverified"))],
      [t("run.freshness"), esc(run.freshness_verified ? t("run.verified") : t("run.notVerified"))],
    ])}`;
}

function syncPrefControls() {
  document.querySelectorAll("[data-lang]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.lang === getLang())));
  document.querySelectorAll("[data-theme-choice]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeChoice === getTheme())));
}

function bindPrefControls() {
  document.querySelectorAll("[data-lang]").forEach((b) => b.addEventListener("click", () => setLang(b.dataset.lang)));
  document.querySelectorAll("[data-theme-choice]").forEach((b) => b.addEventListener("click", () => setTheme(b.dataset.themeChoice)));
  onPrefsChange((name) => {
    syncPrefControls();
    if (name !== "lang") return;
    applyStaticI18n(document);
    renderRunInfo();
    const history = document.getElementById("an-history");
    if (main.querySelector("[data-keep-on-lang]")) {
      // Keep the files the user already selected: translate the form in place.
      if (history) api("/analyses", { fresh: true }).then((l) => { history.innerHTML = historyRows(l.analyses); }).catch(() => {});
      document.querySelectorAll(".an-form-panel .panel-head h2").forEach((h) => { h.textContent = t("an.formTitle"); });
      document.querySelectorAll("#an-history-panel .panel-head h2").forEach((h) => { h.textContent = t("an.history"); });
      const head = main.querySelector(".page-head");
      if (head) head.outerHTML = pageHeader({ eyebrow: t("an.eyebrow"), title: esc(t("an.title")), subtitle: esc(t("an.subtitle")) });
      document.title = `DOMINGRIX AI · ${t("nav.analyses")}`;
    } else if (state.meta) {
      render();
    }
  });
  syncPrefControls();
}

async function boot() {
  applyStaticI18n(document);
  bindPrefControls();
  try {
    const [meta, health, papers] = await Promise.all([api("/meta"), api("/health"), api("/papers")]);
    Object.assign(state, { meta, health, papers: papers.papers });
    renderRunInfo();
  } catch (err) {
    main.innerHTML = errorView(err);
    return;
  }
  window.addEventListener("hashchange", render);
  main.addEventListener("click", onPdfNavigate);
  main.addEventListener("keydown", onPdfNavigate);
  render();
}

document.getElementById("nav-toggle")?.addEventListener("click", () => document.body.classList.toggle("nav-open"));
document.querySelectorAll("[data-nav]").forEach((a) => a.addEventListener("click", () => document.body.classList.remove("nav-open")));
boot();
