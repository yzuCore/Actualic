// actualic.net: theme toggle, mobile menu, scroll reveals and tabs. Everything works without it.
(() => {
  "use strict";

  const root = document.documentElement;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  const setUpTheme = () => {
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
  };

  const setUpMenu = () => {
    const nav = document.querySelector("[data-nav]");
    const toggle = document.querySelector("[data-menu-toggle]");
    const menu = document.querySelector("[data-menu]");
    if (!nav || !toggle || !menu) return;
    const compact = window.matchMedia("(max-width: 1079px)");

    const close = (returnFocus) => {
      if (!nav.hasAttribute("data-open")) return;
      nav.removeAttribute("data-open");
      toggle.setAttribute("aria-expanded", "false");
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("click", onOutside);
      if (returnFocus) toggle.focus();
    };
    const onKey = (event) => {
      if (event.key === "Escape") close(true);
    };
    const onOutside = (event) => {
      if (!nav.contains(event.target)) close(false);
    };

    toggle.addEventListener("click", () => {
      if (nav.hasAttribute("data-open")) {
        close(false);
        return;
      }
      nav.setAttribute("data-open", "");
      toggle.setAttribute("aria-expanded", "true");
      document.addEventListener("keydown", onKey);
      document.addEventListener("click", onOutside);
      menu.querySelector("a, button")?.focus();
    });
    menu.addEventListener("click", (event) => {
      if (event.target.closest("a")) close(false);
    });
    compact.addEventListener("change", () => close(false));

    const onScroll = () => nav.toggleAttribute("data-scrolled", window.scrollY > 8);
    window.addEventListener("scroll", onScroll, { passive: true });
    onScroll();
  };

  const setUpReveal = () => {
    const items = document.querySelectorAll("[data-reveal]");
    if (!items.length) return;
    if (reducedMotion.matches || !("IntersectionObserver" in window)) {
      for (const item of items) item.classList.add("is-visible");
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          entry.target.classList.add("is-visible");
          observer.unobserve(entry.target);
        }
      },
      { rootMargin: "0px 0px -8% 0px", threshold: 0.08 },
    );
    for (const item of items) observer.observe(item);
  };

  // WAI-ARIA tabs with automatic activation and arrow-key navigation.
  const setUpTabs = () => {
    for (const group of document.querySelectorAll("[data-tabs]")) {
      const tabs = [...group.querySelectorAll("[data-tab]")];
      const select = (tab, focus) => {
        for (const other of tabs) {
          const selected = other === tab;
          other.setAttribute("aria-selected", String(selected));
          other.tabIndex = selected ? 0 : -1;
          document.getElementById(other.getAttribute("aria-controls")).hidden = !selected;
        }
        if (focus) tab.focus();
      };
      group.addEventListener("click", (event) => {
        const tab = event.target.closest("[data-tab]");
        if (tab) select(tab, false);
      });
      group.addEventListener("keydown", (event) => {
        const index = tabs.indexOf(document.activeElement);
        if (index < 0) return;
        const moves = { ArrowRight: 1, ArrowLeft: -1, Home: -index, End: tabs.length - 1 - index };
        if (!(event.key in moves)) return;
        event.preventDefault();
        select(tabs[(index + moves[event.key] + tabs.length) % tabs.length], true);
      });
    }
  };

  setUpTheme();
  setUpMenu();
  setUpReveal();
  setUpTabs();
})();
