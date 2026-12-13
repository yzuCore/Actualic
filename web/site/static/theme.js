// Runs in <head> before first paint: marks scripting as available and applies a saved light theme.
(() => {
  "use strict";
  const root = document.documentElement;
  root.classList.add("js");
  try {
    if (localStorage.getItem("ac-theme") === "light") root.dataset.theme = "light";
  } catch {
    // Storage can be blocked; the dark default applies.
  }
})();
