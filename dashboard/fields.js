"use strict";

const drafts = new Map();
let drawn = [];

function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function choicesFor(field) {
  if (field.options) return field.options;
  const [rows, sign] = {channel: [data.channels, "#"], channels: [data.channels, "#"], category: [data.categories, ""],
    role: [data.roles, "@"], roles: [data.roles, "@"]}[field.kind];
  return rows.map((row) => [row.id, sign + row.name]);
}
const missing = {channel: "A channel Actualic can't use", channels: "A channel Actualic can't use",
  category: "A deleted category", role: "A deleted role", roles: "A deleted role"};

function drawField(field, id) {
  const label = (control) => {
    const wrap = make("div", undefined, "field"), name = make("label", field.label);
    if (field.kind === "number") wrap.className += " field--short";
    control.id = id;
    name.htmlFor = id;
    wrap.append(name, control);
    return hint(wrap, control);
  };
  const hint = (wrap, control) => {
    if (field.help) {
      const help = make("p", field.help, "field-help");
      help.id = id + "-help";
      control.setAttribute("aria-describedby", help.id);
      wrap.append(help);
    }
    return wrap;
  };
  if (field.kind === "switch") {
    const wrap = make("div", undefined, "field"), row = make("label", undefined, "switch"), box = make("input");
    box.type = "checkbox";
    box.setAttribute("role", "switch");
    const name = make("span", field.label);
    row.append(box, name);
    wrap.append(row);
    const main = field.key === "on", show = () => { if (main) name.textContent = box.checked ? "On" : "Off"; };
    if (main) box.setAttribute("aria-label", field.label);
    box.addEventListener("input", show);
    return {node: hint(wrap, box), read: () => box.checked, write: (value) => { box.checked = Boolean(value); show(); }};
  }
  if (["roles", "channels", "checks"].includes(field.kind) || (field.kind === "choice" && field.options.length < 5)) {
    const one = field.kind === "choice";
    const wrap = make("fieldset", undefined, "field"), list = make("div", undefined, "check-list");
    wrap.append(make("legend", field.label));
    const add = ([value, name]) => {
      const row = make("label", undefined, "check"), box = make("input");
      box.type = one ? "radio" : "checkbox";
      box.name = id;
      box.value = value;
      row.append(box, make("span", name));
      list.append(row);
      return box;
    };
    const rows = choicesFor(field);
    rows.forEach(add);
    if (!one && rows.length > 10) {
      const filter = make("input");
      filter.type = "search";
      filter.placeholder = "Filter";
      filter.setAttribute("aria-label", "Filter " + field.label.toLowerCase());
      filter.dataset.filter = "yes";
      filter.oninput = () => {
        const wanted = filter.value.trim().toLowerCase();
        for (const row of list.children) row.hidden = !row.textContent.toLowerCase().includes(wanted);
      };
      wrap.append(filter);
    }
    if (!one) list.classList.add("check-list--many");
    if (!rows.length) list.append(make("p", "There's nothing to choose from yet.", "field-help"));
    wrap.append(list);
    const boxes = () => [...list.querySelectorAll("input")];
    return {
      node: hint(wrap, wrap),
      read: () => one ? boxes().find((box) => box.checked)?.value ?? "" : boxes().filter((box) => box.checked).map((box) => box.value).sort(),
      write: (value) => {
        const wanted = one ? [value] : value || [];
        if (!one) for (const item of wanted) if (!boxes().some((box) => box.value === item)) add([item, missing[field.kind] || item]);
        for (const box of boxes()) box.checked = wanted.includes(box.value);
      },
    };
  }
  if (["choice", "channel", "category", "role"].includes(field.kind)) {
    const select = make("select");
    if (field.kind !== "choice") select.add(new Option(field.optional ? "None" : "Choose one…", ""));
    for (const [value, name] of choicesFor(field)) select.add(new Option(name, value));
    return {node: label(select), read: () => select.value, write: (value) => {
      if (value && ![...select.options].some((option) => option.value === value)) select.add(new Option(missing[field.kind] || value, value));
      select.value = value ?? "";
    }};
  }
  const input = make(field.kind === "long" ? "textarea" : "input");
  if (field.kind === "number") {
    input.type = "number";
    input.inputMode = "numeric";
    input.min = field.low ?? 0;
    input.max = field.high;
    input.step = 1;
    if (!field.help) field = {...field, help: "From " + (field.low ?? 0).toLocaleString() + " to " + field.high.toLocaleString() + "."};
    return {node: label(input), read: () => input.value === "" ? null : Number(input.value), write: (value) => { input.value = value ?? ""; }};
  }
  if (field.kind === "text") input.type = "text";
  else input.rows = 3;
  input.autocomplete = "off";
  input.maxLength = field.longest;
  return {node: label(input), read: () => input.value, write: (value) => { input.value = value ?? ""; }};
}

function questionFor(warn, values) {
  if (warn.length < 3) return warn[0] || "";
  const value = values[warn[0]];
  return warn[1].includes(typeof value === "string" ? value.trim().toLowerCase() : value) ? warn[2] : "";
}

function drawCard(card) {
  const node = make("section", undefined, "panel setting"), about = make("div", undefined, "setting-about");
  node.id = "setting-" + card.key;
  const title = make("h3", card.title);
  title.id = node.id + "-title";
  node.setAttribute("aria-labelledby", title.id);
  const state = make("ul", undefined, "setting-state");
  about.append(title, make("p", card.text, "muted"), state);
  node.append(about);
  const showState = () => {
    state.hidden = !card.state.length;
    state.replaceChildren(...card.state.map((line) => make("li", line)));
  };
  showState();
  if (!card.button) return {card, node, busy: () => false, update(next) { card = next; showState(); }};

  const form = make("form", undefined, "setting-form"), result = make("p", undefined, "setting-result");
  form.noValidate = true;
  result.setAttribute("role", "status");
  const controls = new Map((card.fields || []).map((field) => [field.key, drawField(field, node.id + "-" + field.key)]));
  for (const {node: field} of controls.values()) form.append(field);
  const instant = card.values && card.fields.length === 1 && card.fields[0].kind === "switch";
  const starting = () => Object.fromEntries((card.fields || []).map((field) =>
    [field.key, card.values ? card.values[field.key] : field.kind === "choice" ? field.options[0][0] : undefined]));
  const read = () => Object.fromEntries([...controls].map(([key, control]) => [key, control.read()]));
  const write = (values) => { for (const [key, control] of controls) control.write(values[key]); };
  const place = make("div", undefined, "field"), save = make("button", card.button, "primary"), undo = make("button", "Undo", "quiet");
  const channel = make("select");
  channel.id = node.id + "-post-in";
  channel.add(new Option("Choose a channel", ""));
  for (const row of data.channels) channel.add(new Option("#" + row.name, row.id));
  const chosen = remember("channel");
  if (data.channels.some((row) => row.id === chosen)) channel.value = chosen;
  channel.onchange = () => remember("channel", channel.value);
  const placeName = make("label", card.fields?.length && card.values ? "Confirm it in" : "Post it in");
  placeName.htmlFor = channel.id;
  place.append(placeName, channel);
  if (card.discord) form.append(place);
  save.type = "submit";
  undo.type = "button";
  const foot = make("div", undefined, "actions setting-foot");
  foot.append(save, undo, result);
  form.append(foot);
  node.append(form);

  let baseline, saving = false;
  const dirty = () => !same(read(), baseline);
  function refresh() {
    const values = read();
    for (const field of card.fields || [])
      controls.get(field.key).node.hidden = Boolean(field.when) && !field.when[1].includes(values[field.when[0]]);
    place.hidden = !(card.discord === true || (card.discord && card.discord[1].includes(values[card.discord[0]])));
    save.disabled = undo.disabled = saving;
    save.hidden = instant || Boolean(card.values && !dirty());
    undo.hidden = instant || !dirty();
    foot.hidden = save.hidden && !result.textContent;
    if (dirty() && !instant) drafts.set(card.key, values);
    else drafts.delete(card.key);
  }
  function settle(values) {
    write(starting());
    baseline = read();
    if (values) write(values);
    refresh();
  }
  function say(text, kind = "") {
    result.textContent = text;
    result.dataset.kind = kind;
    foot.hidden = save.hidden && !text;
  }
  settle(drafts.get(card.key));
  undo.onclick = () => { settle(); say(""); };
  form.oninput = (event) => {
    if (event.target.dataset.filter || event.target === channel) return;
    say("");
    refresh();
  };
  if (instant) form.onchange = () => form.requestSubmit();
  form.onsubmit = async (event) => {
    event.preventDefault();
    const gid = el("workspace").dataset.guild, version = generation;
    if (!gid || saving) return;
    const values = read(), question = questionFor(card.warn, values);
    if (question && !window.confirm(question)) {
      if (instant) settle();
      return;
    }
    if (!place.hidden && card.discord && !channel.value) {
      say("Choose a channel first.", "problem");
      channel.focus();
      return;
    }
    saving = true;
    form.setAttribute("aria-busy", "true");
    say("Saving…", "busy");
    refresh();
    try {
      const reply = await api("/api/guild/" + gid, {setting: card.key, values, channel: channel.value});
      if (version !== generation) return;
      saving = false;
      if (reply.saved) drafts.delete(card.key);
      data.cards = reply.cards;
      if (reply.saved) settleSaved(values);
      updateCards();
      renderGlance();
      say(reply.message, reply.saved ? "done" : "problem");
    } catch (error) {
      if (version !== generation) return;
      saving = false;
      if (instant) settle();
      say(error.message, "problem");
    } finally {
      saving = false;
      form.removeAttribute("aria-busy");
      if (version === generation) refresh();
    }
  };
  function settleSaved(sent) {
    card = data.cards.find((item) => item.key === card.key) || card;
    settle(same(read(), sent) ? undefined : read());
  }
  return {
    card, node,
    busy: () => saving || dirty() || form.contains(document.activeElement),
    update(next) {
      if (same(next, card)) return;
      const typed = dirty() ? read() : undefined;
      card = next;
      showState();
      settle(typed);
    },
  };
}

function drawCards(cards) {
  drawn = cards.map(drawCard);
  el("cards").replaceChildren(...drawn.map((item) => item.node));
}
function updateCards() {
  for (const item of drawn) {
    const next = data.cards.find((card) => card.key === item.card.key);
    if (next) item.update(next);
  }
}
addEventListener("beforeunload", (event) => { if (drafts.size) event.preventDefault(); });
