// Brand kit preview page only: theme toggle, live contrast readouts and the loading-screen demo.
// Loaded in <head> without defer so a saved light theme applies before first paint.
(() => {
  "use strict";

  const root = document.documentElement;
  const KEY = "ac-theme";
  try {
    if (localStorage.getItem(KEY) === "light") root.dataset.theme = "light";
  } catch {
    // Storage can be unavailable; the dark default still applies.
  }

  const channel = (value) => {
    const c = value / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };

  const rgb = (hex) => {
    const match = /^#([0-9a-f]{6})$/i.exec(hex.trim());
    if (!match) return null;
    const n = parseInt(match[1], 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  };

  const luminance = ([r, g, b]) => 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b);

  const contrast = (a, b) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };

  const token = (name) => getComputedStyle(root).getPropertyValue(name).trim();

  const paintSwatches = () => {
    for (const swatch of document.querySelectorAll("[data-token]")) {
      const name = swatch.dataset.token;
      const against = swatch.dataset.against || "--ac-bg";
      const value = token(name);
      const chip = swatch.querySelector(".pv-swatch__chip");
      chip.style.setProperty("--pv-chip", `var(${name})`);

      let label = swatch.querySelector(".pv-swatch__value");
      if (!label) {
        label = document.createElement("span");
        label.className = "pv-swatch__value";
        swatch.append(label);
      }
      label.textContent = value.toUpperCase();

      let note = swatch.querySelector(".pv-swatch__contrast");
      if (!note) {
        note = document.createElement("span");
        note.className = "pv-swatch__contrast";
        swatch.append(note);
      }
      const a = rgb(value);
      const b = rgb(token(against));
      if (!a || !b) {
        note.textContent = "";
        continue;
      }
      const ratio = contrast(a, b);
      const rating = ratio >= 7 ? "AAA" : ratio >= 4.5 ? "AA" : ratio >= 3 ? "large text" : "decorative";
      const subject = against === "--ac-bg" ? "" : " with text";
      note.textContent = `${ratio.toFixed(1)}:1${subject} · ${rating}`;
    }
  };

  const setUpTheme = () => {
    const toggle = document.querySelector("[data-theme-toggle]");
    const render = () => {
      toggle.setAttribute("aria-pressed", String(root.dataset.theme === "light"));
      paintSwatches();
    };
    toggle.addEventListener("click", () => {
      if (root.dataset.theme === "light") delete root.dataset.theme;
      else root.dataset.theme = "light";
      try {
        localStorage.setItem(KEY, root.dataset.theme || "dark");
      } catch {
        // Not saved; the choice still applies to this visit.
      }
      render();
    });
    render();
  };

  const setUpSplash = () => {
    const splash = document.querySelector("[data-splash]");
    const status = document.querySelector("[data-splash-status]");
    const open = document.querySelector("[data-splash-open]");
    const logo = splash.querySelector(".ac-logo");
    let timer = 0;

    const close = () => {
      if (splash.classList.contains("is-done")) return;
      clearTimeout(timer);
      splash.classList.add("is-done");
      status.textContent = "";
      document.removeEventListener("keydown", onKey);
      open.focus();
    };
    const onKey = (event) => {
      if (event.key === "Escape") close();
    };

    open.addEventListener("click", () => {
      logo.classList.remove("ac-logo--loop");
      void logo.offsetWidth; // start from the icon entrance
      logo.classList.add("ac-logo--loop");
      splash.classList.remove("is-done");
      status.textContent = "Loading Actualic…";
      document.addEventListener("keydown", onKey);
      timer = setTimeout(close, 5200); // one full extend-and-retract cycle
    });
    splash.addEventListener("click", close);
  };

  document.addEventListener("DOMContentLoaded", () => {
    setUpTheme();
    setUpSplash();
  });
})();
