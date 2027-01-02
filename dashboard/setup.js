import { Eye } from "/setup-eye.js";

const $ = (id) => document.getElementById(id);
const eye = new Eye($("eye"));
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props)) {
    if (name === "class") node.className = value;
    else if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name in node) node[name] = value;
    else node.setAttribute(name, value);
  }
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

const DISCORD = new Set(["https://discord.com", "https://ptb.discord.com", "https://canary.discord.com", "https://discordapp.com", location.origin]);
const HANDSHAKE = 0, FRAME = 1, CLOSE = 2;

class Discord {
  constructor(client, query) {
    this.asked = new Map();
    this.home = window.parent.opener ?? window.parent;
    this.origin = document.referrer ? new URL(document.referrer).origin : "*";
    this.ready = new Promise((resolve) => { this.greeted = resolve; });
    addEventListener("message", (event) => this.hear(event));
    this.home.postMessage([HANDSHAKE, { v: 1, encoding: "json", client_id: client, frame_id: query.get("frame_id") }], this.origin);
  }

  hear(event) {
    if (!DISCORD.has(event.origin) || event.source !== this.home || !Array.isArray(event.data)) return;
    const [kind, message] = event.data;
    if (kind !== FRAME || !message) return;
    if (message.cmd === "DISPATCH") { if (message.evt === "READY") this.greeted(); return; }
    const waiting = this.asked.get(message.nonce);
    if (!waiting) return;
    this.asked.delete(message.nonce);
    if (message.evt === "ERROR") waiting.reject(new Error("refused")); else waiting.resolve(message.data);
  }

  ask(cmd, args) {
    const nonce = crypto.randomUUID();
    const answer = new Promise((resolve, reject) => this.asked.set(nonce, { resolve, reject }));
    this.home.postMessage([FRAME, { cmd, args, nonce }], this.origin);
    return answer;
  }

  close() { this.home.postMessage([CLOSE, { code: 1000, message: "Finished", nonce: crypto.randomUUID() }], this.origin); }
}

let token = "", discord = null;

async function call(name, data) {
  let response;
  try {
    response = await fetch(`/setup/${name}`, {
      method: data ? "POST" : "GET",
      headers: { ...(data && { "Content-Type": "application/json" }), ...(token && { Authorization: `Bearer ${token}` }) },
      body: data && JSON.stringify(data),
    });
  } catch { throw new Error("I lost the connection. Check yours, then try again."); }
  if (response.ok) return response.json();
  const text = await response.text();
  throw new Error(text && text.length < 200 && !text.startsWith("<") ? text : "Something went wrong on my side. Try again in a moment.");
}

let server = null, shown = null, at = 0, speech = 0;
const picked = { kind: null, features: new Set(), skip: new Set(), trust: new Set(), staff: "", level: "", logs: "", ownLogs: new Set(), places: {}, agreed: false };
const everything = () => picked.kind === "literally";
const wantsTickets = () => everything() || picked.features.has("tickets");
const wantsLogs = () => everything() || picked.features.has("logging");
const wantsLevel = () => everything() || server.protection.some((item) => item.key === "antinuke" && item.change && !blocked(item) && !picked.skip.has("antinuke"));
const logChoice = () => (!wantsLogs() || !picked.logs ? [] : picked.logs === "pick" ? [...picked.ownLogs] : [picked.logs]);
function logRooms() {
  if (!wantsLogs()) return [];
  if (picked.logs === "one") return ["server-log"];
  if (picked.logs === "two") return ["member-log", "server-log"];
  return server.logs.kinds.filter(({ key }) => picked.logs === "each" || (picked.logs === "pick" && picked.ownLogs.has(key))).map(({ name }) => name);
}
const places = () => server.places.filter((item) => (item.needs === "logging" ? logRooms().includes(item.key)
  : item.key === "alerts" ? everything() || !picked.skip.has("alerts") : item.more ? everything() : everything() || picked.features.has(item.needs)));
const placeOf = (key) => picked.places[key] ?? server.places.find((item) => item.key === key)?.found ?? "new";
const roomName = (id) => server.rooms.find((room) => room.id === id)?.name;
const many = (count, word) => `${count.toLocaleString("en-GB")} ${word}${count === 1 ? "" : "s"}`;

async function say(text) {
  const mine = ++speech, line = $("says");
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { line.textContent = text; return; }
  line.setAttribute("aria-label", text);
  const began = performance.now();
  for (let end = 1; end <= text.length && mine === speech; end = 1 + Math.floor((performance.now() - began) / 9)) { line.textContent = text.slice(0, end); await wait(18); }
  if (mine === speech) line.textContent = text;
}

function segments() {
  if (everything()) return eye.ring(24);
  const protection = server.protection.filter((item) => item.change && !blocked(item) && !picked.skip.has(item.key)).length;
  eye.ring(Math.max(protection + picked.features.size, 1));
}

function choice({ type, name, title, about, checked, disabled, danger, change }) {
  return el("label", { class: danger ? "choice danger" : "choice" },
    el("span", {}, el("strong", {}, title), about ? el("small", {}, about) : null),
    el("input", { type, name, checked, disabled: !!disabled, onchange: (event) => change(event.target.checked) }));
}

const blocked = (item) => item.key !== "alerts" && item.key !== "music" && picked.skip.has("alerts")
  && server.protection.some((other) => other.key === "alerts" && other.change);

function listed(steps, mark) {
  return el("ul", { class: "list" }, ...steps.map((step) => el("li", { "data-key": step.key, class: mark ? "" : "waiting" },
    el("span", { class: "mark", "aria-hidden": "true" }, mark || "·"), el("strong", {}, step.label), el("span", { class: "soft" }, step.change || step.note || step.status))));
}

function channelList() {
  const rooms = [...new Set(logRooms().map((name) => roomName(placeOf(name)) ?? name))];
  const mine = logRooms().filter((name) => roomName(placeOf(name))).length;
  if (!rooms.length) return el("div", { class: "rooms soft small" }, picked.logs === "pick" ? "Tick the logs you want." : "No new channels.");
  return el("div", { class: "rooms" }, rooms.length > 1 ? el("strong", {}, "Logs") : null,
    el("ul", {}, ...rooms.map((name) => el("li", {}, name))), el("span", { class: "soft small" }, mine ? "I found some of these here already. You can change them next." : "Only you and admins can see these."));
}

const STEPS = {
  look: {
    mood: "awake",
    says: () => `This is ${server.name}. ${server.protection.some((item) => item.change) ? "Some of it isn't protected yet, so let's fix that." : "It's already well protected. Let's see what else it needs."}`,
    draw() {
      const on = server.protection.filter((item) => !item.change && !item.note).map((item) => item.label);
      return [
        el("dl", { class: "found" }, ...[["Members", server.members], ["Channels", server.channels], ["Other bots", server.bots.length]].map(([name, count]) =>
          el("div", {}, el("dt", {}, name), el("dd", {}, (count ?? 0).toLocaleString("en-GB"))))),
        el("p", { class: "already" }, on.length ? `Already on: ${on.join(", ")}. ` : "", "Nothing changes until you've seen the whole list and pressed the last button."),
      ];
    },
  },
  kind: {
    mood: "awake",
    says: () => "What kind of server is it?",
    ready: () => picked.kind !== null,
    draw: () => [el("div", { class: "choices", role: "radiogroup", "aria-label": "Kind of server" }, ...server.kinds.map((kind) => choice({
      type: "radio", name: "kind", title: kind.label, about: kind.about, checked: picked.kind === kind.key, danger: kind.key === "literally",
      change() {
        picked.kind = kind.key; picked.features = new Set(kind.features); picked.agreed = false;
        eye.feel(everything() ? "careful" : "awake");
        say(everything() ? "Everything, then. I'll act on people by myself, staff and bots too." : `${kind.label}. You can change any of it next.`);
        segments(); foot();
      },
    })))],
  },
  watch: {
    mood: "awake",
    when: () => !everything(),
    says: () => "What should I keep an eye on? None of this kicks or bans anyone.",
    draw: () => [el("div", { class: "choices" }, ...server.protection.map((item) => choice({
      type: "checkbox", title: item.label, about: item.change ? item.why : item.note || (item.key === "alerts" ? item.status : "Already on"), disabled: !item.change || blocked(item),
      checked: item.change ? !picked.skip.has(item.key) && !blocked(item) : !item.note,
      change(on) { if (on) picked.skip.delete(item.key); else picked.skip.add(item.key); segments(); if (item.key === "alerts") draw(false); },
    })))],
  },
  level: {
    mood: "looking",
    when: wantsLevel,
    says: () => "How quickly should anti-nuke react?",
    draw() {
      const about = { harsh: "The first deleted channel, ban or rename counts", medium: "Allows for a bit of tidying up", light: "Only big sweeps" };
      const rows = server.levels.choices.toReversed().map(({ key, count, seconds }) => choice({
        type: "radio", name: "level", checked: picked.level === key,
        title: `${key[0].toUpperCase()}${key.slice(1)}${key === server.levels.recommended ? " · recommended" : ""}`,
        about: `${about[key]}.${count === 1 ? "" : ` ${count} times in ${seconds} seconds.`}`,
        change() { picked.level = key; draw(false); },
      }));
      if (server.levels.own) rows.unshift(choice({ type: "radio", name: "level", title: "Keep my own limits", about: "The ones you set before", checked: !picked.level,
        change() { picked.level = ""; draw(false); } }));
      const careful = everything() && picked.level === "harsh";
      return [el("div", { class: "choices one", role: "radiogroup", "aria-label": "How quickly anti-nuke reacts" }, ...rows),
        el("p", { class: careful ? "note careful" : "note" }, careful
          ? "You also chose Literally Everything, so one ban or channel rename in Discord's own menus gets a staff member quarantined. Bans through my commands are fine."
          : everything() ? "Whoever does it is quarantined until you look." : "It only tells your staff. Nobody is punished.")];
    },
  },
  run: {
    mood: "awake",
    when: () => !everything(),
    says: () => "And what would you like me to run for your members?",
    draw: () => [el("div", { class: "choices" }, ...server.features.map((item) => choice({
      type: "checkbox", title: item.label, about: item.about, checked: picked.features.has(item.key),
      change(on) { if (on) picked.features.add(item.key); else picked.features.delete(item.key); segments(); },
    })))],
  },
  logs: {
    mood: "awake",
    when: wantsLogs,
    says: () => "How many log channels would you like?",
    ready: () => picked.logs !== "pick" || picked.ownLogs.size > 0,
    draw() {
      const layouts = [...server.logs.layouts, { key: "pick", label: "Let me pick", about: "Only the logs you want, a channel each" }];
      if (server.logs.on) layouts.unshift({ key: "", label: "Keep my log as it is", about: "You already have one" });
      const rows = layouts.map(({ key, label, about }) => choice({ type: "radio", name: "logs", title: label, about, checked: picked.logs === key,
        change() { picked.logs = key; draw(false); } }));
      const kinds = picked.logs !== "pick" ? [] : [el("h2", {}, "Which ones?"), el("div", { class: "choices" }, ...server.logs.kinds.map(({ key, name, about }) => choice({
        type: "checkbox", title: `#${name}`, about, checked: picked.ownLogs.has(key),
        change(on) { if (on) picked.ownLogs.add(key); else picked.ownLogs.delete(key); draw(false); } })))];
      return [el("div", { class: "beside" }, el("div", { class: "choices one", role: "radiogroup", "aria-label": "Log channels" }, ...rows), channelList()), ...kinds];
    },
  },
  places: {
    mood: "looking",
    when: () => places().length > 0,
    says() {
      const found = places().filter((item) => item.found).length;
      return found ? `I found ${found === 1 ? "a channel" : `${found} channels`} you already have for this. Change any of them.` : "Where should it all go? Pick your own channels, or let me make them.";
    },
    draw: () => [el("div", { class: "choices" }, ...places().map((item) => el("label", { class: "pick" },
      el("strong", {}, item.label), item.staff ? el("span", { class: "soft small" }, " · staff only") : null,
      el("select", { onchange: (event) => { picked.places[item.key] = event.target.value; } },
        el("option", { value: "new", selected: placeOf(item.key) === "new" }, item.fresh),
        ...server.rooms.filter((room) => !item.staff || !room.open).map((room) => el("option", { value: room.id, selected: placeOf(item.key) === room.id },
          `#${room.name}${room.category ? ` · ${room.category}` : ""}`)))))),
      places().some((item) => item.staff) ? el("p", { class: "note" }, "Logs and alerts can only go where everyone can't read them, so public channels aren't listed for those.") : null].filter(Boolean),
  },
  trust: {
    mood: "looking",
    when: () => wantsTickets() || server.bots.length > 0,
    says: () => (server.bots.length ? "Who do you trust? I'll leave the bots you pick alone completely." : "Who answers your members?"),
    draw() {
      const parts = [];
      if (wantsTickets()) {
        parts.push(el("label", { class: "pick" }, el("strong", {}, "Your staff role"), el("span", { class: "soft small" }, " · they'll answer support tickets"),
          el("select", { onchange: (event) => { picked.staff = event.target.value; } }, el("option", { value: "" }, "Choose later"),
            ...server.roles.map((role) => el("option", { value: role.id, selected: role.id === picked.staff }, role.name)))));
      }
      if (server.bots.length) {
        parts.push(el("h2", {}, "Bots"), el("div", { class: "choices" }, ...server.bots.map((bot) => choice({
          type: "checkbox", title: bot.name, about: bot.can.length ? `Can use ${bot.can.join(", ")}` : "No powerful permissions", checked: picked.trust.has(bot.id),
          change(on) { if (on) picked.trust.add(bot.id); else picked.trust.delete(bot.id); },
        }))));
      }
      return parts;
    },
  },
  review: {
    mood: "looking",
    async before() {
      shown = await call("preview", { everything: everything(), features: [...picked.features], skip: [...picked.skip], trust: [...picked.trust], staff: picked.staff || null,
        logs: logChoice(), places: Object.fromEntries(places().map((item) => [item.key, placeOf(item.key)])), level: wantsLevel() ? picked.level || null : null });
      picked.agreed = false;
    },
    says() {
      const count = shown.steps.filter((step) => step.change).length;
      if (!count) return "Everything you picked is already on. Nothing to change.";
      return everything() ? `${many(count, "change")}. Read the red part first.` : `${many(count, "change")}. This is all of it.`;
    },
    next: () => (everything() ? "Turn everything on" : "Turn it on"),
    ready: () => shown?.steps.some((step) => step.change) && (!everything() || picked.agreed),
    draw() {
      const changes = shown.steps.filter((step) => step.change), kept = shown.steps.filter((step) => !step.change);
      eye.ring(Math.max(changes.length, 1)); eye.feel(everything() ? "careful" : "awake");
      return [
        everything() ? choice({ type: "checkbox", danger: true, title: "I understand it acts by itself", checked: picked.agreed,
          about: "Full protection can quarantine people and bots without asking, including staff. Anyone who posts in the honeypot is softbanned.",
          change(on) { picked.agreed = on; foot(); } }) : null,
        changes.length ? listed(changes, "+") : null,
        kept.length ? el("details", {}, el("summary", {}, `Staying as it is · ${kept.length}`), listed(kept, "·")) : null,
      ].filter(Boolean);
    },
  },
};

const path = () => Object.keys(STEPS).filter((name) => !STEPS[name].when || STEPS[name].when());

function foot() {
  const steps = path(), step = STEPS[steps[at]];
  $("foot").hidden = false;
  $("back").classList.toggle("unseen", at === 0);
  $("where").textContent = `${at + 1} of ${steps.length}`;
  $("next").textContent = step.next ? step.next() : at === 0 ? "Start" : "Continue";
  $("next").classList.toggle("danger", everything() && steps[at] === "review");
  $("next").disabled = !!step.ready && !step.ready();
}

function draw(moved = true) {
  const kept = moved ? -1 : [...$("step").querySelectorAll("input")].indexOf(document.activeElement);
  const name = path()[at], step = STEPS[name];
  document.body.classList.toggle("busy", name !== "look");
  $("step").classList.toggle("still", !moved);
  $("step").replaceChildren(...step.draw());
  if (kept >= 0) $("step").querySelectorAll("input")[kept]?.focus({ preventScroll: true });
  if (moved) {
    if (name !== "review") { eye.feel(everything() ? "careful" : step.mood); segments(); }
    if (name === "look") eye.ring(0);
    eye.look(0, 0.7, 1.4);
    say(step.says());
    document.querySelector("main").scrollTop = 0;
    $("step").focus({ preventScroll: true });
  }
  foot();
}

async function go(by) {
  const target = STEPS[path()[at + by]];
  if (target?.before) {
    $("next").disabled = $("back").disabled = true;
    try { await target.before(); } catch (error) { $("back").disabled = false; foot(); say(error.message); return; }
    $("back").disabled = false;
  }
  at += by;
  draw();
}

async function turnOn() {
  const changes = shown.steps.filter((step) => step.change);
  $("next").disabled = $("back").disabled = true;
  let job;
  try { job = await call("apply", { id: shown.id, agreed: picked.agreed }); } catch (error) {
    $("back").disabled = false; say(error.message); return;
  }
  $("foot").hidden = true;
  $("step").replaceChildren(listed(changes, ""));
  eye.feel("working"); eye.ring(changes.length, 0);
  say("Doing it now. You can watch.");
  let misses = 0;
  while (true) {
    await tick(job, changes);
    if (job.state !== "working") break;
    await wait(700);
    try { job = await call("status"); misses = 0; } catch (error) {
      if (++misses > 8) { job = { ...job, state: "stopped", error: "I lost the connection, but I may still be working. Check with .setup in a minute." }; }
    }
  }
  finish(job, changes);
}

async function tick(job, changes) {
  for (const row of document.querySelectorAll(".list li.waiting")) {
    const key = row.dataset.key, bad = job.failed[key];
    if (!(key in job.done) && !bad) continue;
    row.className = bad ? "bad" : "on";
    row.children[0].textContent = bad ? "!" : "✓";
    row.children[2].textContent = bad || job.done[key];
    row.scrollIntoView({ block: "nearest" });
    eye.ring(changes.length, document.querySelectorAll(".list li.on").length);
    await wait(130);
  }
}

function finish(job, changes) {
  const on = document.querySelectorAll(".list li.on").length;
  for (const row of document.querySelectorAll(".list li.waiting")) row.children[2].textContent = "Not changed";
  if (job.state === "stopped") { eye.feel("lost"); say(job.error); return; }
  eye.feel("pleased");
  say(on === changes.length ? `All on. I'm watching ${server.name} now.` : `${many(on, "part")} on. The rest is marked below.`);
  $("step").prepend(el("h2", {}, "Worth doing next"), el("ul", { class: "next" }, ...job.next.map((text) => el("li", {}, text))), el("h2", {}, "What changed"));
  $("foot").hidden = false;
  $("back").classList.add("unseen"); $("where").textContent = "";
  $("next").textContent = "Close"; $("next").className = "main"; $("next").disabled = false;
  $("next").onclick = () => discord.close();
  document.querySelector("main").scrollTop = 0;
}

async function begin() {
  const query = new URLSearchParams(location.search);
  if (!query.get("frame_id") || window.parent === window) { say("Open this from Discord: run .autosetup in your server, then press Open the setup screen."); return; }
  say("One second. Seeing who's there.");
  try {
    const { client } = await call("app");
    discord = new Discord(client, query);
    await Promise.race([discord.ready, wait(15000).then(() => { throw new Error("Discord didn't answer. Close this and open it again."); })]);
    let answer;
    try { answer = await discord.ask("AUTHORIZE", { client_id: client, response_type: "code", state: "", prompt: "none", scope: ["identify"] }); }
    catch { throw new Error("I need to know who you are before I change anything. Close this and open it again if you change your mind."); }
    ({ token, server } = await call("open", { code: answer.code, guild: query.get("guild_id") }));
  } catch (error) { eye.feel("lost"); say(error.message); return; }
  picked.trust = new Set(server.bots.filter((bot) => bot.trusted).map((bot) => bot.id));
  picked.level = server.levels.own ? "" : server.levels.recommended;
  picked.logs = server.logs.on ? "" : "each";
  $("back").onclick = () => go(-1);
  $("next").onclick = () => (path()[at] === "review" ? turnOn() : go(1));
  draw();
}

begin();
