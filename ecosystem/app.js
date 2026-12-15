"use strict";

const workspace = document.querySelector("#workspace");
const data = JSON.parse(document.querySelector("#app-data").textContent);
const formatter = new Intl.NumberFormat("en-GB");

function el(tag, text = "", cls = "") {
  const node = document.createElement(tag);
  if (text !== "") node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

function button(text, action) {
  const node = el("button", text);
  node.type = "button";
  node.addEventListener("click", action);
  return node;
}

function labelled(caption, control) {
  const label = el("label", caption);
  label.append(control);
  return label;
}

function choices(values) {
  const select = el("select");
  for (const [value, label] of values) select.add(new Option(label, value));
  return select;
}

function section(title, cls = "panel") {
  const panel = el("section", "", cls);
  if (title) panel.append(el("h2", title));
  return panel;
}

function readings(target, rows) {
  for (const [term, value] of rows) {
    const row = el("div", "", "reading");
    row.append(el("span", term, "subtle"), el("strong", value));
    target.append(row);
  }
}

function status() {
  const node = el("p", "", "subtle");
  node.setAttribute("role", "status");
  return node;
}

function picklist(target, options, selected, choose) {
  target.replaceChildren();
  for (const value of options) {
    const item = button(value, () => choose(value));
    item.setAttribute("aria-pressed", String(value === selected));
    target.append(item);
  }
  if (!options.length) target.append(el("p", "No matches.", "subtle"));
}

function laboratory() {
  const scenarios = Object.keys(data);
  const controls = el("div", "", "controls");
  const select = choices(scenarios.map(name => [name, name]));
  const panel = section("");
  const hint = status();
  let step = 0;
  const advance = button("Next step", () => {
    step++;
    render();
  });
  const restart = button("Restart", reset);
  controls.append(labelled("Scenario", select), advance, restart);
  workspace.append(controls, panel, hint);

  function reset() {
    step = 0;
    render();
  }
  function render() {
    const readings = data[select.value];
    panel.replaceChildren(el("h2", select.value));
    const list = el("ol", "", "steps");
    for (const [label, value] of readings.slice(0, step + 1)) {
      const entry = el("li");
      entry.append(el("span", label + " · ", "subtle"), el("strong", value));
      list.append(entry);
    }
    panel.append(list);
    advance.disabled = step >= readings.length - 1;
    restart.disabled = step === 0;
    hint.textContent = "Recorded rehearsal · Step " + (step + 1) + " of " + readings.length;
  }
  select.addEventListener("change", reset);
  render();
}

function atlas() {
  const controls = el("div", "", "controls");
  const versions = data.map((snapshot, index) => [String(index), snapshot.name]);
  const version = choices(versions);
  version.value = String(data.length - 1);
  const compare = choices([["", "No comparison"], ...versions]);
  const roles = choices([]);
  const grid = el("div", "", "atlas-grid");
  const summary = status();
  controls.append(labelled("Snapshot", version), labelled("Compare with", compare), labelled("Role", roles));
  workspace.append(controls, summary, grid);

  function changeVersion() {
    const previous = roles.value;
    const known = new Set(data[version.value].roles);
    if (compare.value !== "") for (const name of data[compare.value].roles) known.add(name);
    roles.replaceChildren(...Array.from(known, name => new Option(name, name)));
    if (known.has(previous)) roles.value = previous;
    render();
  }

  function render() {
    const current = data[version.value];
    const earlier = compare.value === "" ? undefined : data[compare.value];
    const identity = channel => JSON.stringify([channel.category, channel.name, channel.kind]);
    const items = new Map(current.channels.map(channel => [identity(channel), channel]));
    const old = new Map((earlier?.channels || []).map(channel => [identity(channel), channel]));
    const categories = new Map();
    let changed = 0;
    grid.replaceChildren();
    for (const key of new Set([...items.keys(), ...old.keys()])) {
      const next = items.get(key);
      const prev = old.get(key);
      const room = next || prev;
      if (!categories.has(room.category)) {
        const group = section(room.category);
        categories.set(room.category, group);
        grid.append(group);
      }
      const entry = el("article", "", "room");
      entry.append(el("h3", (room.kind === "voice" ? "Voice · " : "# ") + room.name));
      const allowed = next?.roles[roles.value] || [];
      const before = prev?.roles[roles.value] || [];
      entry.append(el("p", next ? allowed.join(", ").replaceAll("_", " ") || "No permissions in this view" : "Removed"));
      if (earlier && (!prev || !next || JSON.stringify(allowed) !== JSON.stringify(before))) {
        changed++;
        entry.dataset.change = next ? "changed" : "removed";
        const previous = before.join(", ").replaceAll("_", " ") || "no permissions in this view";
        entry.append(el("p", prev ? "Previously: " + previous : "Added", "subtle"));
      }
      categories.get(room.category).append(entry);
    }
    const channelCount = current.channels.length;
    const channels = channelCount + (channelCount === 1 ? " channel" : " channels");
    const difference = changed + (changed === 1 ? " difference" : " differences");
    summary.textContent = channels + (earlier ? " · " + difference : "");
    if (!categories.size) grid.append(el("p", "This snapshot has no channels."));
  }
  version.addEventListener("change", changeVersion);
  compare.addEventListener("change", changeVersion);
  roles.addEventListener("change", render);
  changeVersion();
}

function blueprint() {
  const modules = data.modules;
  const names = Object.keys(modules);
  const search = el("input");
  search.type = "search";
  search.placeholder = "Try music, cases or ops_records";
  const list = el("div", "", "picklist");
  const detail = section("");
  const side = section("Source index");
  const layout = el("div", "", "split");
  side.append(labelled("Find a module, command or table", search), list);
  layout.append(side, detail);
  workspace.append(layout);
  let active = "bot";

  function links(title, values) {
    if (!values.length) return;
    const row = el("div", "", "linkset");
    for (const name of values) row.append(button(name, () => {
      search.value = "";
      choose(name);
      detail.querySelector("h2").focus();
    }));
    detail.append(el("h3", title), row);
  }

  function choose(name, keepList = false) {
    active = name;
    const module = modules[name];
    const title = el("h2", name, "mono");
    title.tabIndex = -1;
    detail.replaceChildren(title, el("p", module.path, "subtle mono"));
    links("Imports", module.imports);
    links("Imported by", module.usedBy);
    links("Related tests", module.tests);
    if (module.tables.length || module.tablesUsed.length || module.references.length) {
      detail.append(el("h3", "Database"));
      readings(detail, [
        ["Declares", module.tables.join(", ") || "—"],
        ["Uses", module.tablesUsed.join(", ") || "—"],
        ["Foreign key targets", module.references.join(", ") || "—"],
      ]);
    }
    if (Object.keys(module.commands).length) {
      detail.append(el("h3", "Command implementations"));
      readings(detail, Object.entries(module.commands).sort().map(([command, line]) => [command, module.path + ":" + line]));
    }
    if (!keepList) {
      picklist(list, filtered(), active, picked => {
        choose(picked);
        Array.from(list.children).find(item => item.textContent === picked)?.focus();
      });
    }
  }
  function filtered() {
    const query = search.value.trim().toLowerCase();
    return names.filter(name => {
      const module = modules[name];
      return [name, ...Object.keys(module.commands), ...module.tables].some(value => value.toLowerCase().includes(query));
    });
  }
  search.addEventListener("input", () => choose(filtered()[0] || active));
  choose(active);
  if (data.changes.length) {
    const changes = section("Changes from the selected Git revision");
    const paths = el("ul", "", "tracks mono");
    for (const path of data.changes) paths.append(el("li", path.replace("\t", " · ")));
    changes.append(paths);
    workspace.append(changes);
  }
}

function localFile(label, render) {
  const input = el("input");
  input.type = "file";
  input.accept = ".json,application/json";
  const feedback = status();
  input.addEventListener("change", async () => {
    const file = input.files[0];
    if (!file) return;
    try {
      if (file.size > 2 * 1024 * 1024) throw Error("Choose a JSON file under 2 MiB.");
      render(JSON.parse(await file.text()));
      feedback.textContent = "File loaded locally.";
    } catch (error) {
      feedback.textContent = error instanceof SyntaxError ? "This file could not be read as JSON." : error.message;
    }
  });
  return [labelled(label, input), feedback];
}

function histogram(target, ordered) {
  if (!ordered.length) {
    target.append(el("p", "Nothing to show for this selection.", "subtle"));
    return;
  }
  const max = Math.max(...ordered.map(([, value]) => value));
  const bars = el("div", "", "bars");
  for (const [label, count] of ordered) {
    const row = el("div", "", "bar");
    const progress = el("progress");
    progress.max = max || 1;
    progress.value = count;
    progress.setAttribute("aria-label", label);
    row.append(el("span", label), progress, el("span", formatter.format(count)));
    bars.append(row);
  }
  target.append(bars);
}

function archive() {
  const demo = [
    ["Arc Station", "Night Signal", "Carrier", 1796990400],
    ["Arc Station", "Sleep Mode", "Carrier", 1796990800],
    ["Vale North", "Abacus", "Hourmark", 1797080400],
    ["April Field", "Salt", "Salt", 1797166800],
  ].map(([artist, name, album, uts]) => ({artist: {"#text": artist}, name, album: {"#text": album}, date: {uts}}));
  const layout = el("div", "", "split");
  const period = choices([["30", "Last 30 days in file"], ["90", "Last 90 days in file"], ["all", "All dates"]]);
  const mode = choices([["artists", "Artists"], ["albums", "Albums"], ["discoveries", "First heard in this file"]]);
  let plays = [];
  const controls = el("div", "", "controls");
  controls.append(labelled("Period", period), labelled("Collection", mode),
                  ...localFile("Last.fm recent tracks JSON", load));
  workspace.append(controls, layout);
  period.addEventListener("change", render);
  mode.addEventListener("change", render);

  function load(payload) {
    const input = payload?.recenttracks?.track;
    const tracks = Array.isArray(input) ? input : input && typeof input === "object" ? [input] : null;
    if (!tracks || tracks.length > 20000) throw Error("Choose a Last.fm recent tracks export of up to 20,000 tracks.");
    plays = tracks.flatMap(track => {
      const time = Number(track?.date?.uts) * 1000;
      if (!Number.isFinite(time) || time <= 0 || time >= 8640000000000000) return [];
      const artist = track?.artist?.["#text"] ?? track?.artist?.name ?? track?.artist;
      const album = track?.album?.["#text"] ?? track?.album;
      return [{time, artist: typeof artist === "string" ? artist.slice(0, 160) : "Unknown artist",
               album: typeof album === "string" ? album.slice(0, 160) : ""}];
    }).sort((a, b) => a.time - b.time);
    render();
  }

  function render() {
    const end = plays.at(-1)?.time || 0;
    const start = period.value === "all" ? 0 : end - Number(period.value) * 86400000;
    const first = new Map();
    for (const item of plays) if (!first.has(item.artist)) first.set(item.artist, item.time);
    const counts = new Map();
    const days = new Map();
    let total = 0;
    for (const item of plays) {
      if (item.time < start) continue;
      total++;
      const day = new Date(item.time).toISOString().slice(0, 10);
      days.set(day, (days.get(day) || 0) + 1);
      if (mode.value === "discoveries" && first.get(item.artist) !== item.time) continue;
      const key = mode.value === "albums" ? item.album && item.album + " · " + item.artist : item.artist;
      if (key) counts.set(key, (counts.get(key) || 0) + 1);
    }
    const timeline = section("Listening by day");
    timeline.append(el("p", formatter.format(total) + " dated plays in this period.", "subtle"));
    if (days.size > 60) timeline.append(el("p", "Showing the latest 60 active days.", "subtle"));
    histogram(timeline, Array.from(days).slice(-60));
    const collection = section(mode.selectedOptions[0].text);
    if (mode.value === "discoveries") {
      const ranked = Array.from(counts.keys(), artist => [artist, new Date(first.get(artist)).toISOString().slice(0, 10)]);
      if (ranked.length) readings(collection, ranked.reverse().slice(0, 24));
      else collection.append(el("p", "No first listens in this period.", "subtle"));
    } else histogram(collection, Array.from(counts).sort((a, b) => b[1] - a[1]).slice(0, 24));
    layout.replaceChildren(timeline, collection);
  }
  load({recenttracks: {track: demo}});
}

function frequencies() {
  const layout = el("div", "", "split");
  const health = section("Node health");
  readings(health, [["Lavalink", data.version], ["Lavaplayer", data.player],
                    ["Players", data.stats.players ?? "Unknown"],
                    ["Playing", data.stats.playingPlayers ?? "Unknown"],
                    ["Uptime", Number.isFinite(data.stats.uptime) ? Math.floor(data.stats.uptime / 1000) + " seconds" : "Unknown"],
                    ["Sources", data.sources.join(", ") || "None reported"]]);
  if (data.warning) health.append(el("p", data.warning, "subtle"));
  if (data.plugins.length) {
    health.append(el("h3", "Plugins"));
    readings(health, data.plugins.map(plugin => [plugin.name || "Unknown", plugin.version || "Unknown"]));
  }
  const queue = section("Saved queue");
  const list = el("ol", "", "tracks");
  const search = el("input");
  search.type = "search";
  queue.append(labelled("Find a track", search), list);
  function render() {
    const tracks = data.queue.filter(track => (track.title + " " + track.author).toLowerCase().includes(search.value.trim().toLowerCase()));
    list.replaceChildren(...tracks.map(track => {
      const duration = track.durationMs === null ? "" : " · " + Math.floor(track.durationMs / 60000) + ":" +
        String(Math.floor(track.durationMs / 1000) % 60).padStart(2, "0");
      return el("li", (track.title || "Untitled") + (track.author ? " · " + track.author : "") + duration);
    }));
    if (!tracks.length) list.append(el("li", search.value ? "No matching tracks." : "No saved tracks."));
  }
  search.addEventListener("input", render);
  render();
  layout.append(health, queue);
  workspace.append(layout);
}

function composer() {
  const controls = el("div", "", "controls");
  const triggerChoices = [["command", "Command"], ["keyword", "Keyword"], ["join", "Join"]];
  const actionChoices = [["reply", "Reply"], ["send", "Send"], ["alert", "Alert"]];
  const trigger = choices(triggerChoices);
  trigger.value = data.trigger;
  const content = el("input");
  content.maxLength = 2000;
  content.value = data.content;
  const days = el("input");
  days.type = "number";
  days.min = 0;
  days.max = 36500;
  days.value = data.accountDays;
  const grid = el("div", "", "flow");
  const info = status();
  const rules = data.rules.map((rule, i) => ({...rule, result: data.matches[i]}));
  let dirty = false;
  function changed() {
    if (!dirty) {
      dirty = true;
      info.textContent = "Download these edits and rebuild Composer with the JSON to rehearse them.";
      for (const result of grid.querySelectorAll(".rule-result")) result.textContent = "Pending rehearsal";
    }
  }

  function download() {
    const saved = {
      trigger: trigger.value, content: content.value, accountDays: days.value,
      rules: rules.map(({result, ...rule}) => rule),
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(saved, null, 2)], {type: "application/json"}));
    const anchor = el("a");
    anchor.href = url;
    anchor.download = "actualic-automation.json";
    document.body.append(anchor);
    anchor.click();
    anchor.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  const add = button("Add rule", () => {
    rules.push({trigger: "command", match: "", action: "reply", text: "", channel: null, min_days: 0, cooldown: 30});
    changed();
    render();
    grid.lastElementChild?.querySelector("select").focus();
  });
  controls.append(labelled("Event", trigger), labelled("Event content", content),
                  labelled("Account age in days", days), add, button("Download workflow", download));
  workspace.append(controls, info, grid);
  controls.addEventListener("input", changed);

  function editor(rule, key, control, caption, max) {
    control.value = rule[key] ?? "";
    if (max) control.maxLength = max;
    control.addEventListener("input", () => {
      rule[key] = control.value;
      changed();
    });
    return labelled(caption, control);
  }

  function render() {
    grid.replaceChildren();
    add.disabled = rules.length >= 12;
    for (const [i, rule] of rules.entries()) {
      const node = el("article", "", "panel");
      const fields = el("fieldset");
      fields.append(el("legend", "Rule " + (i + 1)),
                    editor(rule, "trigger", choices(triggerChoices), "When"),
                    editor(rule, "match", el("input"), "Match", 500),
                    editor(rule, "action", choices(actionChoices), "Then"),
                    editor(rule, "channel", el("input"), "Destination channel ID", 19),
                    editor(rule, "text", el("textarea"), "Message", 500),
                    editor(rule, "min_days", el("input"), "Minimum account age", 4),
                    editor(rule, "cooldown", el("input"), "Cooldown in seconds", 4));
      node.append(fields, el("p", dirty ? "Pending rehearsal" : rule.result, "rule-result subtle"));
      const actions = el("div", "", "linkset");
      const up = button("Move up", () => {
        [rules[i - 1], rules[i]] = [rules[i], rules[i - 1]];
        changed();
        render();
        grid.children[i - 1].querySelector("select").focus();
      });
      up.disabled = i === 0;
      actions.append(up, button("Remove", () => {
        rules.splice(i, 1);
        changed();
        render();
        add.focus();
      }));
      node.append(actions);
      grid.append(node);
    }
    if (!rules.length) grid.append(el("p", "Add a rule to start the workflow.", "subtle"));
  }
  render();
}

function timeline() {
  const categories = ["configuration", "recovery", "moderation", "availability"];
  const demo = [
    {date: "2026-12-11", kind: "configuration", count: 3},
    {date: "2026-12-12", kind: "recovery", count: 2},
    {date: "2026-12-12", kind: "moderation", count: 1},
    {date: "2026-12-13", kind: "availability", count: 4},
  ];
  let events = [];
  const controls = el("div", "", "controls");
  const kind = choices([["", "All events"], ...categories.map(name => [name, name])]);
  const from = el("input");
  from.type = "date";
  const panel = section("Activity by day");
  controls.append(labelled("Event type", kind), labelled("From date", from), ...localFile("Aggregated events JSON", load));
  workspace.append(controls, panel);
  controls.addEventListener("input", render);

  function load(payload) {
    if (!Array.isArray(payload) || payload.length > 10000) throw Error("Choose an array of up to 10,000 event counts.");
    events = payload.map(row => {
      if (typeof row?.date !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(row.date) ||
          !Number.isFinite(Date.parse(row.date)) || new Date(row.date).toISOString().slice(0, 10) !== row.date ||
          !categories.includes(row?.kind) || !Number.isInteger(row?.count) || row.count < 0 || row.count > 1000000) {
        throw Error("Use a valid ISO date, a supported event type and a non-negative count on every row.");
      }
      return {date: row.date, kind: row.kind, count: row.count};
    });
    render();
  }

  function render() {
    const totals = new Map();
    for (const event of events) {
      if ((kind.value && kind.value !== event.kind) || event.date < from.value) continue;
      totals.set(event.date, (totals.get(event.date) || 0) + event.count);
    }
    panel.replaceChildren(el("h2", "Activity by day"));
    const rows = Array.from(totals).sort((a, b) => a[0].localeCompare(b[0]));
    if (rows.length > 60) panel.append(el("p", "Showing the latest 60 matching dates.", "subtle"));
    histogram(panel, rows.slice(-60));
  }
  load(demo);
}

({
  laboratory, atlas, blueprint, archive, frequencies, composer, timeline,
})[document.body.dataset.app]();
