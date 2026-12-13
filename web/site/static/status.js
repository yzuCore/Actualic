// Status page: reads the Pulse status feed named in data-feed, when the site has one.
// With no feed, the page keeps its "not connected" message and nothing is requested.
(() => {
  "use strict";

  const page = document.querySelector("[data-status]");
  const feed = page?.dataset.feed;
  if (!page || !feed) return;

  const card = page.querySelector("[data-status-card]");
  const title = page.querySelector("[data-status-title]");
  const detail = page.querySelector("[data-status-detail]");
  const updated = page.querySelector("[data-status-updated]");
  const history = page.querySelector("[data-status-history]");
  const windows = page.querySelector("[data-status-windows]");
  const noticesSection = page.querySelector("[data-status-notices-section]");
  const notices = page.querySelector("[data-status-notices]");
  const time = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const STATES = ["up", "down", "unknown"];
  const LABELS = ["24 hours", "7 days", "30 days"];
  const SPANS = [86400, 604800, 2592000];
  const STALE_MINUTES = 15;
  let pending = false;
  let snapshot = null;
  let failed = false;

  // Accept only the shape Pulse publishes; anything else counts as unavailable.
  const valid = (data) =>
    data &&
    Number.isInteger(data.updated) &&
    STATES.includes(data.current) &&
    (data.latency === null || (Number.isInteger(data.latency) && data.latency >= 0)) &&
    Array.isArray(data.windows) &&
    data.windows.length === 3 &&
    data.windows.every(
      (row, index) =>
        row &&
        row.label === LABELS[index] &&
        Number.isInteger(row.up) &&
        Number.isInteger(row.total) &&
        row.up >= 0 &&
        row.up <= row.total &&
        Array.isArray(row.buckets) &&
        row.buckets.length === 12 &&
        row.buckets.every((bucket) => STATES.includes(bucket)),
    ) &&
    Array.isArray(data.notices) &&
    data.notices.every((notice) => typeof notice === "string");

  const setCard = (state, heading, text) => {
    card.dataset.state = state;
    title.textContent = heading;
    detail.textContent = text;
  };

  const draw = () => {
    if (!snapshot) {
      setCard(
        "unknown",
        failed ? "Status is unavailable right now" : "Checking status…",
        failed ? "The status feed couldn't be reached. This doesn't necessarily mean Actualic is down." : "",
      );
      updated.hidden = true;
      return;
    }
    const age = Math.max(0, Math.floor((Date.now() / 1000 - snapshot.updated) / 60));
    if (age >= STALE_MINUTES) {
      setCard("unknown", "Status is out of date", `The last check was ${age} minutes ago, so the current state isn't known.`);
    } else if (snapshot.current === "up") {
      setCard(
        "up",
        "Actualic is online",
        snapshot.latency == null ? "Connected to Discord." : `Connected to Discord · ${snapshot.latency} ms latency.`,
      );
    } else if (snapshot.current === "down") {
      setCard("down", "Actualic is offline", "The latest check couldn't reach the bot. Announcements are posted in the support server.");
    } else {
      setCard("unknown", "Waiting for a fresh check", "The bot hasn't reported in since it last started.");
    }
    updated.hidden = false;
    updated.textContent =
      `Last checked ${age ? `${age} min ago` : "just now"} · ${time.format(snapshot.updated * 1000)}` +
      (failed ? " · Refresh failed, retrying." : "");
  };

  const render = (data) => {
    windows.replaceChildren(
      ...data.windows.map((row, index) => {
        const item = document.createElement("article");
        item.className = "status-window";
        const heading = document.createElement("h3");
        heading.textContent = row.label;
        const summary = document.createElement("p");
        summary.className = "status-window__summary";
        summary.textContent = row.total
          ? `${((100 * row.up) / row.total).toFixed(1)}% of ${row.total.toLocaleString()} checks online`
          : "No checks yet";
        const bars = document.createElement("ol");
        bars.className = "status-window__bars";
        const step = SPANS[index] / row.buckets.length;
        const end = Math.floor(data.updated / 300) * 300 + 300;
        row.buckets.forEach((state, position) => {
          const bar = document.createElement("li");
          bar.dataset.state = state;
          const start = (end - SPANS[index] + step * position) * 1000;
          const label = { up: "Online", down: "Offline", unknown: "No checks" }[state];
          bar.title = `${label} · ${time.formatRange(start, start + step * 1000)}`;
          const text = document.createElement("span");
          text.className = "ac-visually-hidden";
          text.textContent = bar.title;
          bar.append(text);
          bars.append(bar);
        });
        item.append(heading, bars, summary);
        return item;
      }),
    );
    history.hidden = false;
    noticesSection.hidden = data.notices.length === 0;
    notices.replaceChildren(
      ...data.notices.map((notice) => {
        const item = document.createElement("li");
        item.textContent = notice;
        return item;
      }),
    );
  };

  const refresh = async () => {
    if (pending || document.hidden) return;
    pending = true;
    try {
      const response = await fetch(feed, { cache: "no-cache", credentials: "omit", signal: AbortSignal.timeout(10000) });
      if (!response.ok) throw new Error(String(response.status));
      const data = await response.json();
      if (!valid(data)) throw new Error("Unexpected status format");
      if (!snapshot || snapshot.updated !== data.updated) render(data);
      snapshot = data;
      failed = false;
    } catch {
      failed = true;
    } finally {
      pending = false;
      draw();
    }
  };

  draw();
  refresh();
  setInterval(refresh, 60000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
})();
