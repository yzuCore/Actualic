(() => {
  "use strict";
  const root = document.documentElement;
  root.classList.add("js");
  try {
    if (localStorage.getItem("ac-theme") === "light") root.dataset.theme = "light";
  } catch {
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
        }
        sync();
      });
    }
    sync();
  });
})();
