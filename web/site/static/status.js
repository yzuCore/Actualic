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
  const find = (name) => page.querySelector(`[data-status-${name}]`);
  const time = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const clock = new Intl.DateTimeFormat(undefined, { timeStyle: "short" });
  const date = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short", timeZone: "UTC" });
  const STATES = ["up", "down", "unknown"];
  const LABELS = ["24 hours", "7 days", "30 days"];
  const SPANS = [86400, 604800, 2592000];
  const SERVICES = ["dashboard", "verification", "discord"];
  const STATE_TEXT = { up: "Working", degraded: "Some problems", down: "Not responding", unknown: "Not checked" };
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

  // The extra figures are optional: an older or unexpected feed still shows the main status.
  const count = (value, most) => Number.isInteger(value) && value >= 0 && value <= most;
  const detailOf = (data) => {
    const extra = data.detail;
    const good =
      extra &&
      (extra.started === null || count(extra.started, data.updated + 300)) &&
      typeof extra.maintenance === "boolean" &&
      (extra.release === null || /^\d{4}(\.\d{1,3}){3}$/.test(extra.release)) &&
      Array.isArray(extra.days) &&
      extra.days.length === 30 &&
      extra.days.every((day) => Array.isArray(day) && count(day[1], 288) && count(day[0], day[1])) &&
      Array.isArray(extra.speed) &&
      extra.speed.length === 24 &&
      extra.speed.every((value) => value === null || count(value, 10000)) &&
      Array.isArray(extra.interruptions) &&
      extra.interruptions.every(
        (item) => item && Number.isInteger(item.start) && (item.end === null || (Number.isInteger(item.end) && item.end > item.start)),
      ) &&
      Array.isArray(extra.services) &&
      extra.services.length === SERVICES.length &&
      extra.services.every(
        (item, index) => item && item.id === SERVICES[index] && Object.hasOwn(STATE_TEXT, item.state) && count(item.total, 8640) && count(item.up, item.total),
      );
    return good ? extra : null;
  };

  const make = (tag, className, text) => {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };

  // Rounded down, so one failed check never reads as 100%.
  const percent = (up, total) => `${(Math.floor((10000 * up) / total) / 100).toLocaleString(undefined, { maximumFractionDigits: 2 })}%`;

  const duration = (seconds) => {
    const minutes = Math.max(0, Math.round(seconds / 60));
    const parts = [
      [Math.floor(minutes / 1440), "day"],
      [Math.floor(minutes / 60) % 24, "hour"],
      [minutes % 60, "minute"],
    ].filter(([amount]) => amount);
    return parts.length
      ? parts.slice(0, 2).map(([amount, unit]) => `${amount} ${unit}${amount === 1 ? "" : "s"}`).join(" ")
      : "less than a minute";
  };

  // A row of bars. Pointing, tapping or the arrow keys show one bar's figures; the table has them all.
  const chart = (box, { label, hint, heads, points, ends }) => {
    const opened = box.querySelector("details")?.open;
    const readout = make("p", "status-chart__readout", hint);
    readout.setAttribute("role", "status");
    const bars = make("div", "status-chart__bars");
    bars.tabIndex = 0;
    bars.setAttribute("role", "group");
    bars.setAttribute("aria-label", `${label}. Use the left and right arrow keys to read each bar.`);
    let chosen = -1;
    const choose = (index) => {
      if (index === chosen) return;
      bars.children[chosen]?.removeAttribute("data-chosen");
      chosen = index;
      bars.children[index]?.setAttribute("data-chosen", "");
      readout.textContent = index < 0 ? hint : `${points[index].name}: ${points[index].value}`;
    };
    points.forEach((point, index) => {
      const bar = make("span", "status-chart__bar");
      bar.dataset.state = point.state;
      const fill = make("span");
      fill.style.height = `${point.height}%`;
      bar.append(fill);
      bar.addEventListener("pointerenter", () => choose(index));
      bar.addEventListener("pointerdown", () => choose(index));
      bars.append(bar);
    });
    bars.addEventListener("pointerleave", (event) => {
      if (event.pointerType === "mouse") choose(-1);
    });
    bars.addEventListener("focus", () => {
      if (chosen < 0 && bars.matches(":focus-visible")) choose(points.length - 1);
    });
    bars.addEventListener("blur", () => choose(-1));
    bars.addEventListener("keydown", (event) => {
      const next = { ArrowLeft: chosen - 1, ArrowRight: chosen + 1, Home: 0, End: points.length - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      choose(Math.min(points.length - 1, Math.max(0, next)));
    });
    const axis = make("div", "status-chart__axis");
    axis.append(make("span", "", ends[0]), make("span", "", ends[1]));

    const table = make("table");
    const row = (cells, tag) => {
      const line = make("tr");
      line.append(...cells.map((cell) => make(tag, "", cell)));
      return line;
    };
    const head = make("thead");
    head.append(row(heads, "th"));
    const body = make("tbody");
    body.append(...points.map((point) => row([point.name, point.value], "td")).reverse());
    table.append(head, body);
    const details = make("details", "status-chart__table");
    details.open = Boolean(opened);
    details.append(make("summary", "", "Show as a table"), table);
    box.replaceChildren(readout, bars, axis, details);
  };

  const drawFacts = (data, extra) => {
    const month = data.windows[2];
    const values = {
      latency: data.latency === null ? "–" : `${data.latency} ms`,
      running: extra.started === null ? "–" : duration(Date.now() / 1000 - extra.started),
      uptime: month.total ? percent(month.up, month.total) : "–",
    };
    for (const [name, value] of Object.entries(values)) {
      page.querySelector(`[data-status-fact="${name}"]`).textContent = value;
    }
    const release = page.querySelector('[data-status-fact="release"]');
    if (extra.release === null) {
      release.textContent = "–";
    } else {
      const link = make("a", "", extra.release);
      link.href = "/changelog";
      release.replaceChildren(link);
    }
  };

  const drawServices = (data, extra) => {
    const month = data.windows[2];
    const bot = {
      id: "bot",
      state: extra.maintenance && data.current === "up" ? "degraded" : data.current,
      text: data.current === "down" ? "Offline" : extra.maintenance ? "Updating" : undefined,
      up: month.up,
      total: month.total,
    };
    for (const item of [bot, ...extra.services]) {
      const row = page.querySelector(`[data-status-service="${item.id}"]`);
      row.dataset.state = item.state;
      row.querySelector("[data-status-service-state]").textContent = item.text ?? STATE_TEXT[item.state];
      // Discord's row repeats Discord's own report, so it isn't given an uptime figure measured here.
      row.querySelector("[data-status-service-uptime]").textContent =
        item.id === "discord" || !item.total ? "" : `${percent(item.up, item.total)} of ${item.total.toLocaleString()} ${item.total === 1 ? "check" : "checks"}`;
    }
  };

  const drawDays = (data, extra) => {
    const today = Math.floor(data.updated / 86400);
    const heights = { up: 100, some: 70, down: 45, unknown: 12 };
    chart(find("days-chart"), {
      label: "Checks online on each of the last 30 days",
      hint: "Point at or tap a bar to see that day.",
      heads: ["Day (UTC)", "Checks online"],
      ends: ["30 days ago", "Today"],
      points: extra.days.map(([up, total], index) => {
        const state = !total ? "unknown" : up === total ? "up" : up ? "some" : "down";
        return {
          state,
          height: heights[state],
          name: date.format((today - 29 + index) * 86400000),
          value: total ? `${percent(up, total)} (${up} of ${total})` : "No checks",
        };
      }),
    });
  };

  const drawSpeed = (data, extra) => {
    const known = extra.speed.filter((value) => value !== null);
    find("speed").hidden = known.length < 2;
    if (known.length < 2) return;
    const most = Math.max(...known);
    const average = Math.round(known.reduce((sum, value) => sum + value, 0) / known.length);
    const end = Math.floor(data.updated / 300) * 300 + 300;
    chart(find("speed-chart"), {
      label: "Average response time in each of the last 24 hours",
      hint: `Average ${average} ms, highest hour ${most} ms. Lower is faster.`,
      heads: ["Hour", "Average"],
      ends: ["24 hours ago", "Now"],
      points: extra.speed.map((value, index) => {
        const start = (end - 86400 + index * 3600) * 1000;
        return {
          state: value === null ? "unknown" : "speed",
          height: value === null ? 0 : Math.max(4, (100 * value) / Math.max(1, most)),
          name: `${clock.format(start)} to ${clock.format(start + 3600000)}`,
          value: value === null ? "No checks" : `${value} ms`,
        };
      }),
    });
  };

  const drawInterruptions = (extra) => {
    const rows = extra.interruptions.map(({ start, end }) =>
      make(
        "li",
        "",
        end === null
          ? `${time.format(start * 1000)}: still going on.`
          : `${time.format(start * 1000)}: back online within ${duration(end - start)}.`,
      ),
    );
    find("interruptions-list").replaceChildren(...(rows.length ? rows : [make("li", "", "No failed checks in the last 30 days.")]));
  };

  const drawDetail = (data) => {
    const extra = detailOf(data);
    for (const name of ["facts", "services", "days", "interruptions"]) find(name).hidden = !extra;
    if (!extra) {
      find("speed").hidden = true;
      return;
    }
    drawFacts(data, extra);
    drawServices(data, extra);
    drawDays(data, extra);
    drawSpeed(data, extra);
    drawInterruptions(extra);
  };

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
    } else if (snapshot.current === "up" && detailOf(snapshot)?.maintenance) {
      setCard("degraded", "Actualic is updating", "It's connected to Discord, but most commands are paused until the update finishes.");
    } else if (snapshot.current === "up") {
      setCard(
        "up",
        "Actualic is online",
        snapshot.latency == null || detailOf(snapshot) ? "Connected to Discord." : `Connected to Discord · ${snapshot.latency} ms latency.`,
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
    // The 30-day chart replaces the shorter 30-day summary when there's enough detail to draw it.
    const shown = detailOf(data) ? data.windows.slice(0, 2) : data.windows;
    windows.replaceChildren(
      ...shown.map((row, index) => {
        const item = document.createElement("article");
        item.className = "status-window";
        const heading = document.createElement("h3");
        heading.textContent = row.label;
        const summary = document.createElement("p");
        summary.className = "status-window__summary";
        summary.textContent = row.total
          ? `${percent(row.up, row.total)} of ${row.total.toLocaleString()} checks online`
          : "No checks yet";
        const bars = document.createElement("ol");
        bars.className = "status-window__bars";
        const step = SPANS[index] / row.buckets.length;
        const end = Math.floor(data.updated / 300) * 300 + 300;
        row.buckets.forEach((state, position) => {
          const bar = document.createElement("li");
          bar.dataset.state = state;
          const start = (end - SPANS[index] + step * position) * 1000;
          const label = { up: "Online", down: "At least one check failed", unknown: "No checks" }[state];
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
    drawDetail(data);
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
