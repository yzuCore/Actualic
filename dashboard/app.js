"use strict";
const el = (id) => document.getElementById(id);
const memberSummary = (count) => (Number.isFinite(count) ? count.toLocaleString() + " members" : "Member count unavailable");
let serverDirectory = [];
let csrf,
  data,
  page = "Overview",
  generation = 0;
let sessionExpired = false;
let refreshing = false, overviewFailed = false;
const tools = ["Studio", "Timeline", "Insights", "Music", "Mixtapes", "Personas", "Chat backup", "Permission doctor", "Passport", "Sandbox", "Staff and safety"];
const navigation = [
  ["", ["Overview"]],
  ["Safety", ["Protection", "Moderation", "Permission doctor", "Honeypot", "Recovery", "Chat backup", "Sandbox", "Staff and safety"]],
  ["Members", ["Greetings", "Levels", "Reaction roles", "Tickets", "Applications", "Starboard", "Passport"]],
  ["Messages", ["Studio", "Custom responses", "Sticky messages"]],
  ["Music and voice", ["Music", "Mixtapes", "Voice rooms"]],
  ["Server", ["Setup", "Modules", "Logging", "Timeline", "Insights", "Personas", "Privacy"]],
];
const about = {
  "Overview": "How your server is set up, and what's been happening.",
  "Protection": "Stop raids, spam and people wrecking your server.",
  "Moderation": "Block words you don't want in your server.",
  "Permission doctor": "Find risky roles and channel permissions, and fix them.",
  "Honeypot": "Catch spam bots with a channel nobody should post in.",
  "Recovery": "Bring back channels, roles and messages that get deleted.",
  "Chat backup": "Keep a private copy of your channels, so they can be restored.",
  "Sandbox": "Try a message against your filters. Nothing is posted.",
  "Staff and safety": "Staff access, appeals, scam links, verification and automation.",
  "Greetings": "Messages for people joining and leaving.",
  "Levels": "Members earn XP by chatting, and can unlock roles.",
  "Reaction roles": "Let members pick their own roles.",
  "Tickets": "Private channels where members can talk to your staff.",
  "Applications": "Ask people questions before they join your staff.",
  "Starboard": "Save the messages your members react to most.",
  "Passport": "Look up a member's profile, or edit your own.",
  "Studio": "Design a welcome, goodbye or announcement and see how it looks.",
  "Custom responses": "Change what Actualic says.",
  "Sticky messages": "Keep one message at the bottom of a channel.",
  "Music": "See what's playing and control it.",
  "Mixtapes": "Songs your members have saved together.",
  "Voice rooms": "Give members a voice room of their own.",
  "Setup": "Get Actualic to walk you through it in Discord.",
  "Modules": "Every feature you can turn on or off, in one place.",
  "Logging": "Keep a record of what happens in your server.",
  "Timeline": "What staff did, security alerts and setting changes.",
  "Insights": "How busy your server is.",
  "Personas": "Change how Actualic looks in your server.",
  "Privacy": "What Actualic keeps, and for how long.",
};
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
  "Staff and safety": [["circle",{"cx":"9","cy":"8","r":"3.5"}],["path",{"d":"M3 20c.8-3.4 3.2-5 6-5 1.3 0 2.5.3 3.5 1"}],["path",{"d":"m15 18 2 2 4-4"}]],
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
  let response;
  try {
    response = await fetch(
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
  } catch (failure) {
    if (failure.name !== "TimeoutError") throw Error("Can't reach Actualic. Check your internet connection, then try again.");
    throw Error(body === undefined ? "Actualic is taking too long to answer. Try again in a moment."
      : "Actualic is taking too long to answer. Your change may still go through, so reload before trying again.");
  }
  if (response.status === 401) {
    if (requestGeneration === generation) {
      sessionExpired = true;
      el("workspace").hidden = true;
      el("no-servers").hidden = true;
      el("logout").hidden = true;
      el("signin").hidden = false;
      el("retry").hidden = true;
    }
    throw Error("You've been signed out. Sign in with Discord to carry on.");
  }
  if (!response.ok) {
    const said = (await response.text()).trim().slice(0, 300);
    const explained = said && response.status !== 500 && !/^\d{3}\b|^</.test(said);
    const error = Error(explained ? said : {
      403: "You can't do that in this server. Only its owner can, or staff they've given access to.",
      413: "That's too long to save. Try something shorter.",
      429: "That's a lot at once. Wait a minute, then try again.",
      503: "Actualic is offline or restarting. Try again in a minute.",
    }[response.status] || "Something went wrong at Actualic's end, and nothing was changed. Try again in a moment.");
    error.status = response.status;
    throw error;
  }
  return response.json();
}
function note(text, kind = "") {
  el("status").dataset.kind = kind;
  el("status").textContent = text;
}
el("status-close").onclick = () => note("");
function remember(key, value) {
  try {
    if (value === undefined) return sessionStorage.getItem("actualic-" + key);
    sessionStorage.setItem("actualic-" + key, value);
  } catch {
    return null;
  }
}
const slug = (name) => name.toLowerCase().replaceAll(" ", "-");
const songInAddress = () => (location.hash.match(/^#song=(\d{15,20})$/) || [])[1];
if (songInAddress()) {
  remember("song", songInAddress());
  el("login").href = "/login?song=" + songInAddress();
  document.title = "Now playing · Actualic";
  el("signin-title").textContent = "See what's playing.";
  el("signin-text").textContent = "Sign in with Discord to follow the words and the music in your server. You need to be a member of it.";
}
const everyPage = () => [...new Set(["Overview", ...tools, ...(data?.cards || []).map((card) => card.page)])];
const pageInAddress = () => everyPage().find((name) => "#" + slug(name) === location.hash);
function openPage(next, setting) {
  if (location.hash !== "#" + slug(next)) history.pushState(null, "", "#" + slug(next));
  showMenu(false);
  note("");
  selectPage(next);
  const card = setting && el("setting-" + setting);
  if (!card) return focusPage();
  card.scrollIntoView({block: "start"});
  card.querySelector("input, select, textarea, button")?.focus({preventScroll: true});
}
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
  if (!data || el("usual").dataset.delegated) return;
  const next = location.hash ? pageInAddress() : "Overview";
  if (!next || next === page) return;
  selectPage(next);
  focusPage();
});
function options(id, rows) {
  el(id).replaceChildren(...rows.map(([key, label]) => new Option(label, key)));
}
const cardsOn = (name) => data.cards.filter((card) => card.page === name || (name === "Modules" && card.key.startsWith("module-")));
function showHeading(name) {
  el("heading").textContent = name;
  el("about").textContent = about[name] || "";
  el("page-head").hidden = false;
}
function selectPage(next) {
  page = next;
  document.title = next + " · " + data.name + " · Actualic";
  el("nav-current").textContent = next;
  showHeading(next);
  const overview = next === "Overview", staff = next === "Staff and safety", cards = cardsOn(next);
  el("glance").hidden = !overview;
  el("activity-panel").hidden = !overview;
  el("recent-cases").hidden = !overview;
  el("configuration").hidden = !cards.length;
  el("tool-panels").hidden = !tools.includes(next) || staff;
  for (const panel of el("tool-panels").querySelectorAll("[data-page]"))
    panel.hidden = panel.dataset.page !== next;
  el("staff-panel").hidden = !staff;
  drawCards(cards);
  renderNavigation();
  if (staff) openStaff(el("server").value, api, note).catch(staffError);
  document.dispatchEvent(new CustomEvent("actualic:page", {detail: next}));
}
function staffError(error) {
  el("staff-panel").replaceChildren();
  note(error.message);
}
function markCurrent(button) {
  if (button.dataset.page === page) button.setAttribute("aria-current", "page");
  else button.removeAttribute("aria-current");
}
async function selectServer() {
  remember("server", el("server").value);
  drafts.clear();
  el("retry").hidden = true;
  const entry = serverDirectory.find((item) => item.id === el("server").value);
  document.dispatchEvent(new Event("actualic:server-loading"));
  if (!entry?.delegated) {
    delete el("usual").dataset.delegated;
    await load();
    return;
  }
  ++generation;
  data = undefined;
  el("usual").dataset.delegated = "yes";
  el("workspace").dataset.guild = "";
  el("name").textContent = entry.name;
  el("stats").textContent = "You help run this server";
  el("stats").dataset.state = "";
  for (const id of ["skeleton", "glance", "activity-panel", "configuration", "tool-panels", "recent-cases"]) el(id).hidden = true;
  showHeading("Staff and safety");
  note("");
  await openStaff(entry.id, api, note);
}
async function load() {
  const seq = ++generation;
  const guild = el("server").value;
  overviewFailed = false;
  el("workspace").dataset.guild = "";
  el("cases").replaceChildren();
  el("cards").replaceChildren();
  el("nav").replaceChildren();
  el("name").textContent = "";
  el("stats").textContent = "";
  for (const id of ["page-head", "glance", "activity-panel", "configuration", "tool-panels", "recent-cases", "staff-panel"]) el(id).hidden = true;
  el("skeleton").hidden = false;
  note("Loading your server…", "busy");
  let payload;
  try {
    payload = await api("/api/guild/" + guild);
  } catch (error) {
    if (seq !== generation) return;
    el("skeleton").hidden = true;
    throw error;
  }
  if (seq !== generation) return;
  data = payload;
  el("skeleton").hidden = true;
  el("workspace").dataset.guild = guild;
  el("name").textContent = data.name;
  showStats(data);
  el("nav-search").value = "";
  el("case-search").value = "";
  renderNavigation();
  renderCases();
  renderActivity();
  renderGlance();
  page = pageInAddress() || page;
  if (page !== "Overview" && !everyPage().includes(page)) page = "Overview";
  selectPage(page);
  document.dispatchEvent(new Event("actualic:server-loaded"));
  note("");
}
function showStats(payload) {
  el("stats").textContent = memberSummary(payload.members) + " · " +
    (payload.online ? "Bot online" + (Number.isInteger(payload.latency) ? " · " + payload.latency + " ms" : "") : "Bot reconnecting to Discord");
  el("stats").dataset.state = payload.online ? "online" : "connecting";
}
function navButton(name, label, setting, detail) {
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
  const text = make("span", label);
  if (detail) text.append(make("small", " " + detail));
  button.type = "button";
  button.append(icon, text);
  if (!setting) {
    button.dataset.page = name;
    markCurrent(button);
  }
  button.onclick = () => openPage(name, setting);
  return button;
}
const openGroups = new Set();
function renderNavigation() {
  const query = el("nav-search").value.trim().toLowerCase();
  const pages = everyPage(), placed = navigation.flatMap(([, names]) => names);
  if (query) {
    const has = (...words) => words.join(" ").toLowerCase().includes(query);
    const found = [
      ...pages.filter((name) => has(name, about[name] || "")).map((name) => navButton(name, name)),
      ...data.cards.filter((card) => !card.key.startsWith("module-") && has(card.title, card.text, ...(card.fields || []).map((field) => field.label)))
        .map((card) => navButton(card.page, card.title, card.key, "in " + card.page)),
    ].slice(0, 14);
    el("nav").replaceChildren(...(found.length ? found : [make("p", "Nothing matches. Try another word.", "muted")]));
    return;
  }
  const groups = [
    ...navigation.map(([title, names]) => [title, names.filter((name) => pages.includes(name))]),
    ["More", pages.filter((name) => !placed.includes(name))],
  ];
  el("nav").replaceChildren(...groups.filter(([, names]) => names.length).flatMap(([title, names]) => {
    const buttons = names.map((name) => navButton(name, name));
    if (!title) return buttons;
    const group = make("details"), summary = make("summary", title);
    group.open = names.includes(page) || openGroups.has(title);
    summary.onclick = () => group.open ? openGroups.delete(title) : openGroups.add(title);
    group.append(summary, ...buttons);
    return [group];
  }));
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
function renderGlance() {
  const value = (key) => data.cards.find((card) => card.key === key)?.values;
  const steps = [
    ["Protection", "alerts", "Choose where alerts go", "Protection needs a private staff channel", value("alerts")?.channel],
    ["Protection", "antinuke", "Turn on anti-nuke", "Stops someone deleting your server", value("antinuke") && value("antinuke").mode !== "off"],
    ["Protection", "spam", "Turn on the spam filter", "Handles mass mentions and repeats", value("spam") && value("spam").mode !== "off"],
    ["Greetings", "welcome", "Welcome new members", "Say hello when someone joins", value("welcome")?.on],
    ["Logging", "event-log", "Keep a server log", "See what was deleted, and who was banned", value("event-log")?.on],
  ].filter(([, key]) => value(key));
  const left = steps.filter((step) => !step[4]).length;
  el("glance-title").textContent = left ? "Good things to set up" : "The basics are set up";
  el("glance-about").textContent = left ? (steps.length - left) + " of " + steps.length + " done. They're all optional, and nothing turns on until you choose it." : "";
  el("glance-cards").replaceChildren(...steps.map(([target, key, title, detail, done]) => {
    const card = document.createElement("button");
    card.type = "button";
    card.dataset.on = done ? "yes" : "";
    card.append(make("strong", title), make("span", done ? "Done" : detail));
    card.onclick = () => openPage(target, key);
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
  el("activity-status").textContent = data.levels_enabled ? "How much XP members earned each day, in UTC." : "Turn on Levels to see how active your members are.";
  el("activity-point").textContent = "";
  el("activity-chart").hidden = el("activity-days").hidden = !values.some((row) => row.awards);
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
let shownServer = "";
el("server").onfocus = () => { shownServer = el("server").value; };
el("server").onchange = () => {
  if (drafts.size && !window.confirm("You have changes you haven't saved. Switch server without them?")) {
    el("server").value = shownServer;
    return;
  }
  shownServer = el("server").value;
  selectServer().catch(connectError);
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
  const song = songInAddress() || remember("song");
  if (song) document.dispatchEvent(new CustomEvent("actualic:song", {detail: song}));
  if (!result.servers.length) {
    el("workspace").hidden = true;
    el("no-servers").hidden = false;
    note("");
    return;
  }
  options(
    "server",
    result.servers.map((g) => [g.id, g.name]),
  );
  const last = remember("server");
  if (result.servers.some((g) => g.id === last)) el("server").value = last;
  el("no-servers").hidden = true;
  el("workspace").hidden = false;
  await selectServer();
}
function connectError(error) {
  note(error.message);
  if (!sessionExpired) el("retry").hidden = false;
}
el("retry").onclick = el("check-again").onclick = () => {
  note("Connecting…", "busy");
  connect().catch(connectError);
};
connect().catch(connectError);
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
    const lists = (from) => [from.channels, from.categories, from.roles];
    if (same(lists(previous), lists(incoming)) || drawn.some((item) => item.busy())) updateCards();
    else drawCards(cardsOn(page));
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
