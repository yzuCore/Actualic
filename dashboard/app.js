"use strict";
const el = (id) => document.getElementById(id);
// Discord can omit a guild's member count, which the API sends as null.
const memberSummary = (count) => (Number.isFinite(count) ? count.toLocaleString() + " members" : "Member count unavailable");
let serverDirectory = [];
let csrf,
  data,
  page = "Overview",
  generation = 0;
let sessionExpired = false;
let formRevision = 0;
let refreshing = false, overviewFailed = false;
const tools = ["Studio", "Timeline", "Insights", "Music", "Mixtapes", "Personas", "Chat backup", "Permission doctor", "Passport", "Sandbox"];
// Where each page sits in the menu. A page missing from here still appears, under "More".
const navigation = [
  ["", ["Overview"]],
  ["Safety", ["Protection", "Moderation", "Permission doctor", "Honeypot", "Recovery", "Chat backup", "Sandbox"]],
  ["Members", ["Greetings", "Levels", "Reaction roles", "Tickets", "Applications", "Starboard", "Passport"]],
  ["Messages", ["Studio", "Custom responses", "Sticky messages"]],
  ["Music and voice", ["Music", "Mixtapes", "Voice rooms"]],
  ["Server", ["Setup", "Modules", "Logging", "Timeline", "Insights", "Personas", "Privacy"]],
];
// Navigation icons: the same line icons as actualic.net (web/site/tools/build_site.py ICONS),
// as [element, attributes] pairs so no markup is parsed at runtime.
const icons = {
  "Overview": [["path",{"d":"M3 12h4l3-8 4 16 3-8h4"}]],
  "Studio": [["path",{"d":"M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"}],["path",{"d":"M19 15l.8 2.2L22 18l-2.2.8L19 21l-.8-2.2L16 18l2.2-.8z"}]],
  "Timeline": [["path",{"d":"M3 12a9 9 0 1 0 3-6.7L3 8"}],["path",{"d":"M3 3v5h5M12 7v5l3 2"}]],
  "Insights": [["path",{"d":"M4 20h16M7 16v-5M12 16V7M17 16v-8"}]],
  "Music": [["path",{"d":"M9 18V5l11-2v13"}],["circle",{"cx":"6","cy":"18","r":"3"}],["circle",{"cx":"17","cy":"16","r":"3"}]],
  "Mixtapes": [["circle",{"cx":"12","cy":"12","r":"9"}],["circle",{"cx":"12","cy":"12","r":"2.5"}]],
  "Personas": [["circle",{"cx":"12","cy":"8","r":"4"}],["path",{"d":"M4 21c1-4 4.2-6 8-6s7 2 8 6"}],["path",{"d":"M18 3l.7 1.6L20.3 5l-1.6.7L18 7.3l-.7-1.6L15.7 5l1.6-.4z"}]],
  "Chat backup": [["path",{"d":"M4 5h16v10H8l-4 4z"}],["path",{"d":"M9 9h6"}],["path",{"d":"M9 12h4"}]],
  "Permission doctor": [["path",{"d":"M12 3l8 3v6c0 4.5-3.4 8.3-8 9-4.6-.7-8-4.5-8-9V6z"}],["path",{"d":"M12 9v6"}],["path",{"d":"M9 12h6"}]],
  "Passport": [["rect",{"x":"3","y":"5","width":"18","height":"14","rx":"2"}],["circle",{"cx":"9","cy":"11","r":"2"}],["path",{"d":"M6 16c.6-1.5 1.8-2 3-2s2.4.5 3 2M14 10h4M14 14h3"}]],
  "Sandbox": [["path",{"d":"M9 3h6M10 3v6L4.5 18.5A1.7 1.7 0 0 0 6 21h12a1.7 1.7 0 0 0 1.5-2.5L14 9V3"}],["path",{"d":"M7 15h10"}]],
  "Applications": [["rect",{"x":"3","y":"5","width":"18","height":"14","rx":"2"}],["path",{"d":"m3 7 9 6 9-6"}]],
  "Setup": [["path",{"d":"M4 7h10M18 7h2M4 17h4M12 17h8"}],["circle",{"cx":"16","cy":"7","r":"2"}],["circle",{"cx":"10","cy":"17","r":"2"}]],
  "Protection": [["path",{"d":"M12 3 5 6v5c0 4.5 3 8.2 7 10 4-1.8 7-5.5 7-10V6z"}],["path",{"d":"m9 12 2 2 4-4"}]],
  "Moderation": [["circle",{"cx":"12","cy":"12","r":"9"}],["path",{"d":"m5.6 5.6 12.8 12.8"}]],
  "Recovery": [["rect",{"x":"3","y":"4","width":"18","height":"5","rx":"1"}],["path",{"d":"M5 9v10a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V9"}],["path",{"d":"M12 18v-6M9.5 14.5 12 12l2.5 2.5"}]],
  "Honeypot": [["path",{"d":"M12 3 2 20h20z"}],["path",{"d":"M12 10v4M12 17h.01"}]],
  "Modules": [["rect",{"x":"3","y":"3","width":"7","height":"9","rx":"1.5"}],["rect",{"x":"14","y":"3","width":"7","height":"5","rx":"1.5"}],["rect",{"x":"14","y":"12","width":"7","height":"9","rx":"1.5"}],["rect",{"x":"3","y":"16","width":"7","height":"5","rx":"1.5"}]],
  "Custom responses": [["path",{"d":"M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.6A8 8 0 1 1 21 12z"}]],
  "Sticky messages": [["path",{"d":"M3 11v2a1 1 0 0 0 1 1h3l6 4V6L7 10H4a1 1 0 0 0-1 1z"}],["path",{"d":"M17 8a5 5 0 0 1 0 8"}]],
  "Tickets": [["path",{"d":"M3 7h18v3a2 2 0 0 0 0 4v3H3v-3a2 2 0 0 0 0-4z"}],["path",{"d":"M14 7v2M14 11v2M14 15v2"}]],
  "Reaction roles": [["circle",{"cx":"12","cy":"12","r":"9"}],["path",{"d":"M8.5 14.5a4.5 4.5 0 0 0 7 0M9 9.5h.01M15 9.5h.01"}]],
  "Logging": [["rect",{"x":"3","y":"4","width":"18","height":"16","rx":"2"}],["path",{"d":"m7 9 3 3-3 3M12 15h5"}]],
  "Levels": [["path",{"d":"M13 2 4 14h7l-1 8 9-12h-7z"}]],
  "Greetings": [["circle",{"cx":"9","cy":"8","r":"3.5"}],["path",{"d":"M3 20c.8-3.4 3.2-5 6-5s5.2 1.6 6 5"}],["path",{"d":"M16 4.5a3.5 3.5 0 0 1 0 7M18 15c1.6.6 2.6 2.2 3 5"}]],
  "Starboard": [["path",{"d":"m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1L12 17l-5.4 2.9 1-6.1-4.4-4.3 6.1-.9z"}]],
  "Voice rooms": [["circle",{"cx":"12","cy":"12","r":"2"}],["path",{"d":"M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.6 5.6a9 9 0 0 0 0 12.8M18.4 5.6a9 9 0 0 1 0 12.8"}]],
  "Privacy": [["rect",{"x":"4","y":"11","width":"16","height":"10","rx":"2"}],["path",{"d":"M8 11V7a4 4 0 0 1 8 0v4"}]],
};
async function api(path, body) {
  const requestGeneration = generation;
  const response = await fetch(
    path,
    body === undefined
      ? {signal: AbortSignal.timeout(12000)}
      : {
          method: "POST",
          signal: AbortSignal.timeout(body instanceof Blob ? 60000 : 20000),
          headers: { "Content-Type": body instanceof Blob ? body.type : "application/json", "X-CSRF": csrf },
          body: body instanceof Blob ? body : JSON.stringify(body),
        },
  );
  if (response.status === 401) {
    if (requestGeneration === generation) {
      sessionExpired = true;
      el("workspace").hidden = true;
      el("logout").hidden = true;
      el("signin").hidden = false;
      el("retry").hidden = true;
    }
    throw Error("Sign in with your Discord account.");
  }
  if (!response.ok) {
    const error = Error(
      [400, 409].includes(response.status)
        ? (await response.text()).slice(0, 300)
        : {
            403: "Access denied.",
            429: "Too many requests. Try again in a minute.",
            503: "Bot unavailable. Try again shortly.",
          }[response.status] || "Request failed.",
    );
    error.status = response.status;
    throw error;
  }
  return response.json();
}
// kind is "done" when something worked. Anything else looks like a warning.
function note(text, kind = "") {
  el("status").dataset.kind = kind;
  el("status").textContent = text;
}
el("status-close").onclick = () => note("");
// What to show after a reload, kept only until the tab closes. Storage can be blocked, so nothing depends on it.
function remember(key, value) {
  try {
    if (value === undefined) return sessionStorage.getItem("actualic-" + key);
    sessionStorage.setItem("actualic-" + key, value);
  } catch {
    return null;
  }
}
// Every page has its own address, such as #chat-backup, so Back, reload and links work.
const slug = (name) => name.toLowerCase().replaceAll(" ", "-");
const everyPage = () => [...new Set(["Overview", ...tools, ...Object.keys(data?.actions || {})])];
const pageInAddress = () => everyPage().find((name) => "#" + slug(name) === location.hash);
function openPage(next) {
  if (location.hash !== "#" + slug(next)) history.pushState(null, "", "#" + slug(next));
  showMenu(false);
  note("");
  selectPage(next);
  focusPage();
}
// Moving to the new heading is what tells a screen reader that the page changed.
function focusPage() {
  const heading = document.querySelector(".pages section:not([hidden]) h2, .pages article:not([hidden]) h2");
  const visible = [...document.querySelectorAll(".pages h2")].find((item) => item.offsetParent) || heading;
  if (!visible) return;
  visible.tabIndex = -1;
  visible.focus({preventScroll: true});
  const top = visible.getBoundingClientRect().top;
  if (top < 0 || top > innerHeight * 0.6) visible.scrollIntoView({block: "start"});
}
function showMenu(open) {
  el("nav-body").dataset.open = open ? "yes" : "";
  el("nav-toggle").setAttribute("aria-expanded", String(open));
}
el("nav-toggle").onclick = () => showMenu(!el("nav-body").dataset.open);
document.querySelector(".sidebar").addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !el("nav-body").dataset.open) return;
  showMenu(false);
  el("nav-toggle").focus();
});
addEventListener("popstate", () => {
  if (!data || el("usual").hidden) return;
  const next = location.hash ? pageInAddress() : "Overview";
  if (!next || next === page) return;
  selectPage(next);
  focusPage();
});
function options(id, rows) {
  el(id).replaceChildren(...rows.map(([key, label]) => new Option(label, key)));
}
function selectPage(next) {
  page = next;
  document.title = next + " · " + data.name + " · Actualic";
  el("nav-current").textContent = next;
  el("heading").textContent = next;
  el("glance").hidden = next !== "Overview";
  el("overview").hidden = next !== "Overview";
  el("configuration").hidden = next === "Overview" || tools.includes(next);
  el("recent-cases").hidden = next !== "Overview";
  el("tool-panels").hidden = !tools.includes(next);
  for (const panel of el("tool-panels").querySelectorAll("[data-page]"))
    panel.hidden = panel.dataset.page !== next;
  for (const b of el("nav").querySelectorAll("button[data-page]"))
    markCurrent(b);
  document.dispatchEvent(new CustomEvent("actualic:page", {detail: next}));
  if (next === "Overview" || tools.includes(next)) return;
  options("command", Object.keys(data.actions[page]).map(k => [k, k]));
  renderSettings();
  syntax();
}
function markCurrent(button) {
  if (button.dataset.page === page) button.setAttribute("aria-current", "page");
  else button.removeAttribute("aria-current");
}
const settingNames = {
  eventlog: "Event log", xp_cooldown: "Seconds between XP awards", level_message: "Level-up message",
  rewards: "Roles for levels", snipe_seconds: "Seconds a deleted message can be sniped",
  snipe_exclusions: "Channels without snipe", activity_days: "Days before inactive XP expires", antinuke: "Anti-nuke",
};
function renderSettings() {
  if (!data?.actions[page]) return;
  const keys = {
    Tickets: ["panels"],
    "Reaction roles": ["panels"],
    "Custom responses": ["responses"],
    Logging: ["eventlog"],
    Levels: ["rewards", "level_message", "xp_cooldown"],
    Greetings: ["welcome", "goodbye"],
    Starboard: ["starboard", "clownboard"],
    Privacy: ["snipe_seconds", "snipe_exclusions", "activity_days"],
  };
  const settings =
    page === "Protection"
      ? {...data.protection, panic: data.panic}
      : page === "Modules"
        ? { prefix: data.prefix }
        : Object.fromEntries(
            (keys[page] || [])
              .filter((k) => k in data.settings)
              .map((k) => [k, data.settings[k]]),
          );
  // Only some pages have their settings sent here. The others say nothing rather than claim nothing is set up.
  el("values").closest("section").hidden = !keys[page] && !["Protection", "Modules"].includes(page);
  if (page === "Privacy")
    settings.capture = data.capture ? "Enabled" : "Disabled";
  const describe = (value) =>
    value == null
      ? "Unset"
      : typeof value === "boolean"
        ? value ? "On" : "Off"
        : Array.isArray(value)
        ? value.join(", ") || "None"
        : typeof value === "object"
          ? Object.entries(value)
              .map(([k, v]) => k.replaceAll("_", " ") + ": " + describe(v))
              .join(" · ")
          : String(value);
  const rows = Object.entries(settings)
    .filter(([k]) => page !== "Modules" || k === "prefix")
    .map(([k, v]) => {
      const p = document.createElement("p");
      const title = document.createElement("strong");
      title.textContent = (settingNames[k] || k.replaceAll("_", " ")) + " ";
      p.append(title, document.createTextNode(describe(v)));
      return p;
    });
  el("values").replaceChildren(...rows);
  el("toggles").replaceChildren(
    ...(page === "Modules"
      ? Object.entries(data.modules).map(([key, on]) => {
          const b = document.createElement("button");
          b.textContent = key + " · " + (on ? "On" : "Off");
          b.setAttribute("aria-pressed", String(on));
          b.onclick = async () => {
            const gid = el("workspace").dataset.guild;
            if (!gid) return;
            if (!el("channel").value) {
              note("Choose a Discord channel for the confirmation first.");
              el("channel").focus();
              return;
            }
            const version = generation;
            b.disabled = true;
            try {
              await api("/api/guild/" + gid, {
                command: "modules",
                arguments: key + " " + (on ? "off" : "on"),
                channel: el("channel").value,
              });
              if (version === generation) await refreshOverview();
            } catch (e) {
              if (version === generation) note(e.message);
            } finally {
              b.disabled = false;
            }
          };
          return b;
        })
      : []),
  );
}
function syntax() {
  buildFields(el("command").value, data, page);
  el("guide").textContent = data.guidance[el("command").value] || "";
  el("syntax").textContent =
    data.prefix +
    el("command").value +
    " " +
    data.actions[page][el("command").value];
  el("args").value = "";
  el("form").dataset.edited = "";
  ++formRevision;
}
async function selectServer() {
  remember("server", el("server").value);
  el("staff-open").setAttribute("aria-expanded", "false");
  const entry = serverDirectory.find((item) => item.id === el("server").value);
  document.dispatchEvent(new Event("actualic:server-loading"));
  el("staff-panel").hidden = true;
  el("usual").hidden = Boolean(entry?.delegated);
  if (entry?.delegated) {
    ++generation;
    el("workspace").dataset.guild = "";
    el("name").textContent = entry.name;
    el("stats").textContent = "Delegated staff access";
    el("stats").dataset.state = "";
    await openStaff(entry.id, api, note);
  } else {
    await load();
  }
}
el("staff-open").onclick = () => {
  const panel = el("staff-panel");
  // For delegated staff this panel is the whole dashboard, so it stays open.
  if (!panel.hidden && !el("usual").hidden) {
    panel.hidden = true;
    el("staff-open").setAttribute("aria-expanded", "false");
    return;
  }
  el("staff-open").setAttribute("aria-expanded", "true");
  openStaff(el("server").value, api, note).then(() => panel.focus()).catch((error) => note(error.message));
};
async function load() {
  const seq = ++generation;
  const guild = el("server").value;
  overviewFailed = false;
  el("workspace").dataset.guild = "";
  el("cases").replaceChildren();
  el("toggles").replaceChildren();
  el("values").replaceChildren();
  el("nav").replaceChildren();
  el("name").textContent = "";
  el("stats").textContent = "";
  el("form").hidden = true;
  el("glance").hidden = true;
  el("overview").hidden = true;
  el("configuration").hidden = true;
  note("Loading settings…");
  let payload;
  try {
    payload = await api("/api/guild/" + guild);
  } catch (error) {
    if (seq !== generation) return;
    throw error;
  }
  if (seq !== generation) return;
  data = payload;
  el("workspace").dataset.guild = guild;
  el("name").textContent = data.name;
  showStats(data);
  options("channel", [
    ["", "Choose a channel"],
    ...data.channels.map((c) => [c.id, "#" + c.name]),
  ]);
  const channel = remember("channel");
  if (data.channels.some((item) => item.id === channel)) el("channel").value = channel;
  el("nav-search").value = "";
  el("case-search").value = "";
  renderNavigation();
  renderCases();
  renderActivity();
  renderGlance();
  page = pageInAddress() || page;
  if (page !== "Overview" && !tools.includes(page) && !Object.hasOwn(data.actions, page)) page = "Overview";
  selectPage(page);
  el("form").hidden = false;
  document.dispatchEvent(new Event("actualic:server-loaded"));
  note("");
}
function showStats(payload) {
  el("stats").textContent = memberSummary(payload.members) + " · " +
    (payload.online ? "Bot online" + (Number.isInteger(payload.latency) ? " · " + payload.latency + " ms" : "") : "Bot reconnecting to Discord");
  el("stats").dataset.state = payload.online ? "online" : "connecting";
}
function renderNavigation() {
  const query = el("nav-search").value.trim().toLowerCase();
  const matches = (name) => [name, ...Object.keys(data.actions[name] || {})].join(" ").toLowerCase().includes(query);
  const pages = everyPage(), placed = navigation.flatMap(([, names]) => names);
  const groups = [
    ...navigation.map(([title, names]) => [title, names.filter((name) => pages.includes(name))]),
    ["More", pages.filter((name) => !placed.includes(name))],
  ];
  const items = [];
  for (const [title, names] of groups) {
    const shown = names.filter(matches);
    if (!shown.length) continue;
    if (title) {
      const heading = document.createElement("p");
      heading.className = "nav-group";
      heading.textContent = title;
      items.push(heading);
    }
    for (const name of shown) {
      const button = document.createElement("button");
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.setAttribute("class", "ac-icon nav-icon");
      icon.setAttribute("viewBox", "0 0 24 24");
      icon.setAttribute("aria-hidden", "true");
      for (const [tag, attributes] of icons[name] || [["circle", {cx: "12", cy: "12", r: "3"}]]) {
        const shape = document.createElementNS("http://www.w3.org/2000/svg", tag);
        for (const [key, value] of Object.entries(attributes)) shape.setAttribute(key, value);
        icon.append(shape);
      }
      button.append(icon, document.createTextNode(name));
      button.dataset.page = name;
      markCurrent(button);
      button.onclick = () => openPage(name);
      items.push(button);
    }
  }
  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "nav-group";
    empty.textContent = "No pages match.";
    items.push(empty);
  }
  el("nav").replaceChildren(...items);
}
function renderCases() {
  const query = el("case-search").value.trim().toLowerCase();
  const matches = data.cases.filter((c) => [c.case_id, c.member_name, c.member, c.action, c.timestamp, c.reason]
    .join(" ").toLowerCase().includes(query));
  el("cases").replaceChildren(...matches.map((c) => {
    const row = document.createElement("tr");
    for (const value of ["#" + c.case_id, c.member_name || c.member, c.action || c.severity, c.timestamp, c.reason]) {
      const cell = document.createElement("td");
      cell.textContent = value == null || value === "" ? "—" : String(value);
      row.append(cell);
    }
    return row;
  }));
  el("case-status").textContent = matches.length ? matches.length + " matching records" : "No matching records.";
}
// The settings owners ask about first. Each card opens the page where it's changed.
function renderGlance() {
  const modules = Object.values(data.modules || {}), settings = data.settings || {}, protection = data.protection || {};
  const isSet = (value) => Boolean(value && (typeof value !== "object" || Object.keys(value).length));
  const word = (value) => {
    const text = String(value || "off");
    return text[0].toUpperCase() + text.slice(1);
  };
  const cards = [
    ["Modules", "Modules on", modules.filter(Boolean).length + " of " + modules.length, true],
    ["Protection", "Anti-nuke", word(protection.antinuke), (protection.antinuke || "off") !== "off"],
    ["Protection", "Spam filter", word(protection.automod), (protection.automod || "off") !== "off"],
    ["Logging", "Event log", isSet(settings.eventlog) ? "On" : "Not set up", isSet(settings.eventlog)],
    ["Greetings", "Welcome message", isSet(settings.welcome) ? "On" : "Not set up", isSet(settings.welcome)],
  ];
  el("glance-cards").replaceChildren(...cards.map(([target, label, value, on]) => {
    const card = document.createElement("button");
    card.type = "button";
    card.dataset.on = on ? "yes" : "";
    const name = document.createElement("span"), state = document.createElement("strong");
    name.textContent = label + " ";
    state.textContent = value;
    card.append(name, state);
    card.onclick = () => openPage(target);
    return card;
  }));
}
function renderActivity() {
  const days = Number(el("activity-range").value);
  const activity = data.activity || {periods: [], daily: []};
  const stats = activity.periods.find((row) => row.days === days);
  const values = activity.daily.slice(-days);
  const peak = Math.max(1, ...values.map((row) => row.awards));
  const cards = [[data.members ?? "—", "Server members"], [stats?.members ?? "—", "Active members"], [stats?.awards ?? "—", "XP awards"]];
  el("activity-stats").replaceChildren(...cards.map(([count, label]) => {
    const card = document.createElement("div");
    const headline = document.createElement("strong");
    headline.textContent = Number.isFinite(count) ? count.toLocaleString() : count;
    card.append(headline, document.createTextNode(label));
    return card;
  }));
  el("activity-status").textContent = data.levels_enabled ? "Qualifying XP activity by day in UTC." : "Enable Levels to begin collecting activity.";
  el("activity-point").textContent = "";
  const bars = [], rows = [];
  for (const row of values) {
    const label = new Date(row.day * 86400000).toISOString().slice(0, 10) + " · " + row.awards + " awards";
    const bar = document.createElement("button");
    bar.type = "button";
    bar.tabIndex = -1;
    bar.className = "activity-bar h" + (row.awards ? Math.max(1, Math.ceil(10 * row.awards / peak)) : 0);
    bar.title = label;
    bar.onclick = () => { el("activity-point").textContent = label; };
    bars.push(bar);
    const item = document.createElement("li");
    item.textContent = label;
    rows.push(item);
  }
  el("activity-chart").replaceChildren(...bars);
  el("activity-table").replaceChildren(...rows);
}
el("nav-search").oninput = () => data && renderNavigation();
el("case-search").oninput = () => data && renderCases();
el("activity-range").onchange = () => data && renderActivity();
el("command").onchange = syntax;
el("channel").onchange = () => remember("channel", el("channel").value);
el("server").onchange = () => selectServer().catch((e) => note(e.message));
el("form").onsubmit = async (e) => {
  e.preventDefault();
  const gid = el("workspace").dataset.guild, version = generation;
  if (!gid || gid !== el("server").value) return;
  const revision = formRevision;
  const button = e.submitter || el("form").querySelector("button");
  if (button.disabled) return;
  button.disabled = true;
  try {
    const result = await api("/api/guild/" + gid, {
      command: el("command").value,
      arguments: argumentsFor(el("command").value),
      channel: el("channel").value,
    });
    if (version !== generation || sessionExpired) return;
    if (revision === formRevision) el("form").dataset.edited = "";
    await refreshOverview();
    if (version === generation && !sessionExpired) note(result.message, "done");
  } catch (error) {
    if (version === generation && !sessionExpired) note(error.message);
  } finally {
    button.disabled = false;
  }
};
el("logout").onclick = () =>
  api("/api/logout", {})
    .then(() => location.reload())
    .catch((e) => note(e.message));
async function connect() {
  const result = await api("/api/servers");
  sessionExpired = false;
  el("signin").hidden = true;
  el("retry").hidden = true;
  csrf = result.csrf;
  serverDirectory = result.servers;
  el("logout").hidden = false;
  if (!result.servers.length) {
    note("No connected servers you can manage.");
    return;
  }
  options(
    "server",
    result.servers.map((g) => [g.id, g.name]),
  );
  const last = remember("server");
  if (result.servers.some((g) => g.id === last)) el("server").value = last;
  el("workspace").hidden = false;
  await selectServer();
}
function connectError(error) {
  note(error.message);
  if (!sessionExpired) el("retry").hidden = false;
}
el("retry").onclick = () => connect().catch(connectError);
connect().catch(connectError);

el("form").addEventListener("input", () => {
  el("form").dataset.edited = "yes";
  ++formRevision;
});
async function refreshOverview() {
  const gid = el("workspace").dataset.guild;
  if (!gid || document.hidden || refreshing || sessionExpired) return;
  const version = generation;
  refreshing = true;
  try {
    const incoming = await api("/api/guild/" + gid);
    if (version !== generation) return;
    const previous = data;
    data = incoming;
    showStats(incoming);
    if (JSON.stringify(previous.cases) !== JSON.stringify(incoming.cases)) renderCases();
    if (JSON.stringify(previous.activity) !== JSON.stringify(incoming.activity) || previous.members !== incoming.members || previous.levels_enabled !== incoming.levels_enabled) renderActivity();
    renderGlance();
    if (!el("form").dataset.edited && !el("form").contains(document.activeElement) &&
        ["settings","protection","modules","panic","capture","prefix"].some(key =>
          JSON.stringify(previous[key]) !== JSON.stringify(incoming[key]))) renderSettings();
    if (overviewFailed) { note("Connection restored.", "done"); overviewFailed = false; }
  } catch (error) {
    if (version !== generation || sessionExpired) return;
    if (error.status === 403) {
      delete el("workspace").dataset.guild;
      el("workspace").hidden = true;
      await connect().catch(connectError);
      return;
    }
    overviewFailed = true;
    el("stats").textContent = "Live updates paused";
    el("stats").dataset.state = "paused";
    note(error.message + " Retrying automatically.");
  } finally {
    refreshing = false;
  }
}
setInterval(refreshOverview, 30000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshOverview(); });
