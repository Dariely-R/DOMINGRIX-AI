// DOMINGRIX AI — UI primitives: escaping, labels, chips, bars, scope ladder.
// Every number rendered by these helpers is passed in from the Phase 7 API.
// Labels resolve through i18n at render time; API values themselves are never altered.
import { t, tMaybe } from "./i18n.js";
import { getLang } from "./prefs.js";

export const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

export const locale = () => (getLang() === "es" ? "es-ES" : "en-US");
export const fmt = (n) => (n == null || Number.isNaN(Number(n)) ? "—" : Number(n).toLocaleString(locale()));
export const pct = (v, total) => (total ? `${((100 * v) / total).toFixed(v / total < 0.1 ? 1 : 0)}%` : "0%");
export const shortHash = (h, n = 12) => (h ? String(h).slice(0, n) : "—");
export const basename = (p) => (p ? String(p).split("/").pop() : "—");
export const humanize = (s) =>
  s == null || s === "" ? "—" : String(s).replace(/_/g, " ").replace(/\s+/g, " ").trim().replace(/^\w/, (c) => c.toUpperCase());
/** Interface label for an enumerated API value (category, role, reason…); falls back to humanize. */
export const label = (s) => (s == null || s === "" ? "—" : tMaybe(`enum.${s}`) || humanize(s));

const entry = (prefix, key, cls) => ({ cls, get label() { return t(`${prefix}.${key}`); } });
const lookup = (prefix) => new Proxy({}, { get: (_, key) => (typeof key === "string" ? tMaybe(`${prefix}.${key}`) : undefined) });

export const STATUS = {
  REPRODUCED: entry("status", "REPRODUCED", "st-ok"),
  PARTIALLY_REPRODUCED: entry("status", "PARTIALLY_REPRODUCED", "st-partial"),
  NOT_REPRODUCED: entry("status", "NOT_REPRODUCED", "st-bad"),
  NOT_ASSESSABLE: entry("status", "NOT_ASSESSABLE", "st-na"),
  INVALID_INPUT: entry("status", "INVALID_INPUT", "st-invalid"),
  STALE_INPUT: entry("status", "STALE_INPUT", "st-stale"),
};
export const STATUS_ORDER = ["REPRODUCED", "PARTIALLY_REPRODUCED", "NOT_REPRODUCED", "NOT_ASSESSABLE", "INVALID_INPUT", "STALE_INPUT"];

export const VERDICT = {
  Verified: entry("verdict", "Verified", "v-ok"),
  Contradicted: entry("verdict", "Contradicted", "v-bad"),
  "Cannot be assessed": entry("verdict", "Cannot be assessed", "v-na"),
};
export const VERDICT_ORDER = ["Verified", "Contradicted", "Cannot be assessed"];

export const SCOPES = ["transcription", "internal_consistency", "recomputation_from_counts", "original_analysis_reproduction"];
export const SCOPE_LABEL = lookup("scope");
export const SCOPE_HINT = lookup("hint");

export function statusChip(status, { size = "" } = {}) {
  const s = STATUS[status] || { label: humanize(status), cls: "st-na" };
  const title = status === "PARTIALLY_REPRODUCED" ? t("status.partialTitle") : s.label;
  return `<span class="chip ${s.cls} ${size}" title="${esc(title)}"><i class="dot"></i>${esc(s.label)}</span>`;
}

export function verdictChip(verdict, { size = "" } = {}) {
  const v = VERDICT[verdict] || { label: humanize(verdict), cls: "v-na" };
  return `<span class="chip verdict ${v.cls} ${size}"><i class="diamond"></i>${esc(v.label)}</span>`;
}

export function tag(text, cls = "") {
  return `<span class="tag ${cls}">${esc(text)}</span>`;
}

/** Proportional stacked bar. segments: [{label, value, cls}] */
export function stackBar(segments, { tall = false } = {}) {
  const total = segments.reduce((a, s) => a + (s.value || 0), 0);
  if (!total) return `<div class="bar empty"></div>`;
  const aria = segments.map((s) => `${s.label}: ${s.value}`).join(", ");
  return `<div class="bar ${tall ? "tall" : ""}" role="img" aria-label="${esc(aria)}">${segments
    .filter((s) => s.value > 0)
    .map((s) => `<span class="seg ${s.cls}" style="flex-grow:${s.value}" title="${esc(`${s.label}: ${fmt(s.value)} (${pct(s.value, total)})`)}"></span>`)
    .join("")}</div>`;
}

export function legend(segments) {
  const total = segments.reduce((a, s) => a + (s.value || 0), 0);
  return `<ul class="legend">${segments
    .map(
      (s) => `<li class="${s.value ? "" : "zero"}"><i class="swatch ${s.cls}"></i><span>${esc(s.label)}</span>
      <b>${fmt(s.value)}</b><em>${pct(s.value, total)}</em></li>`
    )
    .join("")}</ul>`;
}

/** Horizontal bar list. rows: [{label, value, cls, hint}] */
export function hbars(rows) {
  const max = Math.max(1, ...rows.map((r) => r.value || 0));
  return `<div class="hbars">${rows
    .map(
      (r) => `<div class="hbar ${r.value ? "" : "zero"}" title="${esc(r.hint || r.label)}">
        <span class="hbar-label">${esc(r.label)}</span>
        <span class="hbar-track"><span class="hbar-fill ${r.cls || ""}" style="width:${((100 * (r.value || 0)) / max).toFixed(2)}%"></span></span>
        <b class="hbar-value">${fmt(r.value)}</b></div>`
    )
    .join("")}</div>`;
}

/** Four-step ladder of scientific scope: executed / not assessable / not attempted. */
export function scopeLadder(executed = [], notAssessable = [], { compact = false } = {}) {
  const steps = SCOPES.map((s) => {
    const state = executed.includes(s) ? "done" : notAssessable.includes(s) ? "na" : "off";
    const stateLabel = t(`rung.${state}`);
    return { s, state, stateLabel };
  });
  if (compact) {
    return `<span class="ladder compact" aria-label="${esc(steps.map((x) => `${SCOPE_LABEL[x.s]}: ${x.stateLabel}`).join("; "))}">${steps
      .map((x) => `<i class="rung ${x.state}" title="${esc(`${SCOPE_LABEL[x.s]} — ${x.stateLabel}`)}"></i>`)
      .join("")}</span>`;
  }
  return `<ol class="ladder">${steps
    .map(
      (x, i) => `<li class="rung-step ${x.state}" title="${esc(SCOPE_HINT[x.s])}">
        <span class="rung-index">${i + 1}</span>
        <span class="rung-name">${esc(SCOPE_LABEL[x.s])}</span>
        <span class="rung-state">${esc(x.stateLabel)}</span></li>`
    )
    .join("")}</ol>`;
}

export const verdictSegments = (byVerdict = {}) =>
  VERDICT_ORDER.map((v) => ({ label: VERDICT[v].label, value: byVerdict[v] || 0, cls: VERDICT[v].cls }));

export const statusSegments = (byStatus = {}, { hideZeroBlocking = true } = {}) =>
  STATUS_ORDER.filter((s) => !(hideZeroBlocking && ["INVALID_INPUT", "STALE_INPUT"].includes(s) && !byStatus[s])).map((s) => ({
    label: STATUS[s].label,
    value: byStatus[s] || 0,
    cls: STATUS[s].cls,
  }));

export function sumObjects(objects) {
  return objects.reduce((acc, o) => {
    for (const [k, v] of Object.entries(o || {})) acc[k] = (acc[k] || 0) + (Number(v) || 0);
    return acc;
  }, {});
}

export const icons = {
  dashboard: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 13h6V4H4zM14 20h6V11h-6zM4 20h6v-4H4zM14 4v4h6V4z"/></svg>`,
  papers: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3h7l5 5v13H7z"/><path d="M14 3v5h5M10 13h6M10 17h6"/></svg>`,
  claims: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5h14M5 10h14M5 15h9M5 20h6"/><circle cx="18.5" cy="18" r="2.5"/></svg>`,
  shield: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l7 3v6c0 4.5-3 7.5-7 9-4-1.5-7-4.5-7-9V6z"/><path d="M9 12l2 2 4-4"/></svg>`,
  flask: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3h6M10 3v6L4.5 19a1.5 1.5 0 0 0 1.3 2h12.4a1.5 1.5 0 0 0 1.3-2L14 9V3"/><path d="M7.5 15h9"/></svg>`,
  scale: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v16M5 20h14M6 8h12M6 8l-3 6a3 3 0 0 0 6 0zM18 8l-3 6a3 3 0 0 0 6 0z"/></svg>`,
  arrow: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>`,
  back: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 12H5M11 6l-6 6 6 6"/></svg>`,
  search: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="6"/><path d="M20 20l-4.5-4.5"/></svg>`,
  upload: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 16V4M7 9l5-5 5 5"/><path d="M4 15v4a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-4"/></svg>`,
  alert: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4l9 16H3z"/><path d="M12 10v4M12 17v.5"/></svg>`,
};
