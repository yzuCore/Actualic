// Command directory: search, category filters and prefix rewriting. The full list is in the page without it.
(() => {
  "use strict";

  const directory = document.querySelector("[data-commands]");
  if (!directory) return;

  const search = directory.querySelector("[data-command-search]");
  const prefixInput = directory.querySelector("[data-command-prefix]");
  const status = directory.querySelector("[data-command-status]");
  const empty = directory.querySelector("[data-command-empty]");
  const filters = [...directory.querySelectorAll("[data-category-filter]")];
  const groups = [...directory.querySelectorAll("[data-command-group]")];
  const commands = [...directory.querySelectorAll("[data-command]")];
  const prefixed = [...directory.querySelectorAll("[data-prefix-text]")];
  const total = commands.length;
  let category = "all";

  // Matches the bot's own help rewriting (core/command_ui.py, with_prefix).
  const PREFIX_EXAMPLE = /(?<![\w?/:=&])\?(?=[a-z][a-z0-9_-]*(?:[\s`.,;:!()[\]|/]|$))/g;
  for (const element of prefixed) element.dataset.original = element.textContent;

  const applyPrefix = () => {
    const value = prefixInput.value.trim();
    const prefix = value && !/\s/.test(value) ? value : "?";
    for (const element of prefixed) {
      element.textContent = element.dataset.original.replace(PREFIX_EXAMPLE, () => prefix);
    }
  };

  const words = () => search.value.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);

  const apply = () => {
    const terms = words();
    let shown = 0;
    for (const command of commands) {
      const group = command.closest("[data-command-group]").dataset.commandGroup;
      const inCategory = category === "all" || group === category;
      const matches = terms.every((term) => command.dataset.search.includes(term));
      const visible = inCategory && matches;
      command.hidden = !visible;
      if (visible) shown += 1;
      const subs = command.querySelector("[data-command-subs]");
      if (subs && terms.length) {
        const ownText = command.querySelector(".cmd__name").textContent + " " + command.querySelector(".cmd__desc").textContent;
        const ownMatch = terms.every((term) => ownText.toLocaleLowerCase().includes(term));
        subs.open = visible && !ownMatch;
      }
    }
    for (const group of groups) {
      group.hidden = !group.querySelector("[data-command]:not([hidden])");
    }
    empty.hidden = shown > 0;
    status.textContent =
      terms.length || category !== "all"
        ? `${shown} of ${total} commands shown`
        : `${total} commands`;
  };

  const syncUrl = () => {
    const url = new URL(window.location.href);
    const query = search.value.trim();
    if (query) url.searchParams.set("q", query);
    else url.searchParams.delete("q");
    if (category !== "all") url.searchParams.set("category", category);
    else url.searchParams.delete("category");
    history.replaceState(null, "", url);
  };

  const choose = (value) => {
    category = filters.some((button) => button.dataset.categoryFilter === value) ? value : "all";
    for (const button of filters) {
      button.setAttribute("aria-pressed", String(button.dataset.categoryFilter === category));
    }
  };

  let timer = 0;
  search.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      apply();
      syncUrl();
    }, 120);
  });
  prefixInput.addEventListener("input", applyPrefix);
  for (const button of filters) {
    button.addEventListener("click", () => {
      choose(button.dataset.categoryFilter);
      apply();
      syncUrl();
    });
  }

  const params = new URLSearchParams(window.location.search);
  search.value = params.get("q") || "";
  choose(params.get("category") || "all");
  apply();

  // Open the subcommand list that holds a linked command, then bring it into view.
  const reveal = () => {
    const target = window.location.hash && document.getElementById(decodeURIComponent(window.location.hash.slice(1)));
    if (!target || !target.matches(".cmd")) return;
    const holder = target.closest("[data-command-subs]");
    if (holder) holder.open = true;
    target.scrollIntoView({ block: "start" });
  };
  window.addEventListener("hashchange", reveal);
  reveal();
})();
