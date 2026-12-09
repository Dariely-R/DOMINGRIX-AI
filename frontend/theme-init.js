// Applies the saved theme and language before first paint (CSP forbids inline scripts).
(function () {
  var theme = "dark", lang = "en";
  try {
    var t = window.localStorage.getItem("domingrix.theme");
    var l = window.localStorage.getItem("domingrix.lang");
    if (t === "light" || t === "dark") theme = t;
    if (l === "es" || l === "en") lang = l;
  } catch (e) { /* storage unavailable: defaults */ }
  var root = document.documentElement;
  root.setAttribute("data-theme", theme);
  root.setAttribute("lang", lang);
  var meta = document.querySelector('meta[name="color-scheme"]');
  if (meta) meta.setAttribute("content", theme);
})();
