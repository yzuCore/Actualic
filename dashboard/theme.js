// Loaded in <head> before first paint: marks scripting as available, applies a saved
// light theme, and wires the theme toggle once the page has loaded.
(() => {
  "use strict";
  const root = document.documentElement;
  root.classList.add("js");
  try {
    if (localStorage.getItem("ac-theme") === "light") root.dataset.theme = "light";
  } catch {
    // Storage can be blocked; the dark default applies.
  }

  document.addEventListener("DOMContentLoaded", () => {
    const toggles = document.querySelectorAll("[data-theme-toggle]");
    const sync = () => {
      const light = root.dataset.theme === "light";
      for (const toggle of toggles) toggle.setAttribute("aria-pressed", String(light));
    };
    for (const toggle of toggles) {
      toggle.addEventListener("click", () => {
        if (root.dataset.theme === "light") delete root.dataset.theme;
        else root.dataset.theme = "light";
        try {
          localStorage.setItem("ac-theme", root.dataset.theme || "dark");
        } catch {
          // Not saved; the choice still applies to this page.
        }
        sync();
      });
    }
    sync();
  });
})();
