// Actualic signature logo helper. Load with <script src="…/logo.js" defer>.
//
// - Pauses animated logos while they are off-screen or the tab is hidden, so a
//   looping logo never runs where nobody can see it.
// - A button with data-ac-logo-replay and aria-controls="<logo id>" replays a
//   one-shot (.ac-logo--once) logo.
//
// The logo itself is pure CSS (logo.css) and works without this script.
(() => {
  "use strict";

  const offscreen = new WeakSet();
  const observed = new Set();

  const sync = (logo) => {
    logo.classList.toggle("is-paused", document.hidden || offscreen.has(logo));
  };

  const observer =
    "IntersectionObserver" in window
      ? new IntersectionObserver((entries) => {
          for (const entry of entries) {
            if (entry.isIntersecting) offscreen.delete(entry.target);
            else offscreen.add(entry.target);
            sync(entry.target);
          }
        })
      : null;

  const watch = (root = document) => {
    for (const logo of root.querySelectorAll(".ac-logo--loop, .ac-logo--once")) {
      if (observed.has(logo)) continue;
      observed.add(logo);
      if (observer) observer.observe(logo);
    }
  };

  const replay = (logo) => {
    logo.classList.remove("ac-logo--once");
    void logo.offsetWidth; // restart the CSS animations
    logo.classList.add("ac-logo--once");
  };

  document.addEventListener("visibilitychange", () => observed.forEach(sync));
  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-ac-logo-replay]");
    if (!button) return;
    const logo = document.getElementById(button.getAttribute("aria-controls") || "");
    if (logo && logo.classList.contains("ac-logo")) replay(logo);
  });

  watch();
  window.ActualicLogo = Object.freeze({ watch, replay });
})();
