// DOMINGRIX AI — interface preferences (language, theme) persisted in localStorage.
// Stores only these two UI settings; no research data is kept in the browser.
const KEYS = { lang: "domingrix.lang", theme: "domingrix.theme" };
const ALLOWED = { lang: ["en", "es"], theme: ["dark", "light"] };
const DEFAULTS = { lang: "en", theme: "dark" };
const listeners = new Set();

function read(name) {
  try {
    const value = window.localStorage.getItem(KEYS[name]);
    return ALLOWED[name].includes(value) ? value : DEFAULTS[name];
  } catch {
    return DEFAULTS[name];
  }
}

function write(name, value) {
  try { window.localStorage.setItem(KEYS[name], value); } catch { /* private mode: keep in memory only */ }
}

const current = { lang: read("lang"), theme: read("theme") };

export const getLang = () => current.lang;
export const getTheme = () => current.theme;

export function applyTheme(theme = current.theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="color-scheme"]')?.setAttribute("content", theme);
}

function set(name, value) {
  if (!ALLOWED[name].includes(value) || current[name] === value) return;
  current[name] = value;
  write(name, value);
  if (name === "theme") applyTheme(value);
  if (name === "lang") document.documentElement.lang = value;
  listeners.forEach((fn) => fn(name, value));
}

export const setLang = (lang) => set("lang", lang);
export const setTheme = (theme) => set("theme", theme);
export const onPrefsChange = (fn) => listeners.add(fn);
