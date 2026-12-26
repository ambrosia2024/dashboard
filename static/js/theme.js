// Light/dark switch. Loaded first in <head>, without defer, so the saved choice
// is in place before anything is painted. Colours: css/theme.css.
(function () {
  const KEY = "lx_theme";
  const root = document.documentElement;

  function savedDark() {
    try { return localStorage.getItem(KEY) === "dark"; } catch (_e) { return false; }
  }

  function apply(dark) {
    root.dataset.theme = dark ? "dark" : "light";
    // The admin theme's own dark rules (app.min.css, bootstrap.min.css) hang on these.
    if (document.body) ["layoutMode", "topbar", "sidebar"].forEach((key) => { document.body.dataset[key] = dark ? "dark" : "light"; });
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => btn.setAttribute("aria-pressed", String(dark)));
  }

  function change(dark) {
    // Charts are painted on a canvas with the colours of that moment, so a page with charts is
    // loaded again. Only when the choice was really stored, else the reload would undo it.
    if (document.querySelector("[_echarts_instance_]") && savedDark() === dark) location.reload();
    else apply(dark);
  }

  apply(savedDark());
  // <body> does not exist yet: finish the job the moment the browser adds it.
  new MutationObserver((_changes, observer) => {
    if (!document.body) return;
    observer.disconnect();
    apply(savedDark());
  }).observe(root, { childList: true });
  document.addEventListener("DOMContentLoaded", () => apply(savedDark()));  // the button

  document.addEventListener("click", (event) => {
    if (!event.target.closest("[data-theme-toggle]")) return;
    const dark = root.dataset.theme !== "dark";
    try { localStorage.setItem(KEY, dark ? "dark" : "light"); } catch (_e) { /* works for this page only */ }
    change(dark);
  });

  // The Back button can bring back a page from before the switch.
  window.addEventListener("pageshow", (event) => {
    if (event.persisted && savedDark() !== (root.dataset.theme === "dark")) change(savedDark());
  });

  // Paper is white: print in light colours.
  window.addEventListener("beforeprint", () => apply(false));
  window.addEventListener("afterprint", () => apply(savedDark()));
})();
