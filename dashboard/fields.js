"use strict";

// Each row follows the registered Discord command's argument order. Channel and
// role options use Discord IDs so names containing spaces resolve unambiguously.
const fields = {
  "badwords mode": [["Word filter", ["on", "off"]]],
  "badwords logging": [["Private alert channel", "channel"]],
  prefix: [["Prefix", "text"]],
  antinuke: [["Mode", ["status", "alerts", "light", "medium", "harsh", "quarantine", "off"]]],
  automod: [["Mode", ["status", "alerts", "delete", "timeout", "off"]], ["Timeout length, e.g. 10m (timeout only)", "tail"]],
  "protection recovery": [["Mode", ["status", "approval", "auto", "off"]]],
  "protection threshold": [
    ["Actions", "number"],
    ["Seconds", "number"],
  ],
  "protection spam": [
    ["Mentions", "number"],
    ["Repeated messages", "number"],
    ["Seconds", "number"],
  ],
  "recovermessages server": [["Default retention, e.g. 2h or 7d", "text"]],
  "recovermessages availability": [["Server availability", ["on", "off"]]],
  "recovermessages category": [["Category", "category"], ["Retention, 0 excludes, -1 inherits", "text"]],
  "recovermessages configure": [["Channel", "channel"], ["Retention, 0 excludes, -1 inherits", "text"]],
  "protection integrations": [["Integration", ["status", "webhooks", "bots", "contain"]], ["Mode", ["on", "off"]]],
  "protection alerts": [["Private alerts channel", "channel"]],
  "security raid": [
    ["Mode", ["status", "alerts", "contain", "off"]],
    ["Join count", "number"],
    ["Window in seconds", "number"],
  ],
  activityretention: [["Inactive days", "number"]],
  levelcooldown: [["Seconds between XP awards", "number"]],
  levelmessage: [["Level-up message", "tail"]],
  levelreward: [
    ["Level", "number"],
    ["Reward role", "role"],
  ],
  ticketpanel: [
    ["Ticket category", "category"],
    ["Staff role", "role"],
    ["Panel message", "tail"],
  ],
  greeting: [
    ["Event", ["welcome", "goodbye"]],
    ["Destination", "channel"],
    ["Format", ["text", "embed"]],
    ["Message", "tail"],
  ],
  rolepanel: [
    ["Panel type", ["button", "dropdown", "reaction"]],
    ["Role IDs, or emoji followed by a role ID", "tail"],
  ],
  starboard: [
    ["Destination", "channel"],
    ["Reaction emoji", "text"],
    ["Required reactions", "number"],
  ],
  clownboard: [
    ["Destination", "channel"],
    ["Reaction emoji", "text"],
    ["Required reactions", "number"],
  ],
  snipecapture: [["Capture deleted messages", ["off", "on"]]],
  snipeaccess: [["everyone, mods, or role IDs separated by spaces", "tail"]],
  snipepolicy: [
    ["Retention in seconds", "number"],
    ["Excluded channel IDs separated by spaces", "tail"],
  ],
  eventlog: [
    ["Staff log channel", "channel"],
    ["Events separated by spaces", "tail"],
  ],
  "voice setup": [
    ["Controls channel", "channel"],
    ["Category for rooms (optional)", "category"],
  ],
  "voice template": [["Room name, {user} is the creator", "tail"]],
  modules: [
    ["Module", "module"],
    ["State", ["on", "off"]],
  ],
  response: [
    ["Command", "text"],
    [
      "Change",
      [
        "text",
        "embed",
        "title",
        "colour",
        "reaction",
        "emoji",
        "fields",
        "reset",
      ],
    ],
    ["Value", "tail"],
  ],
};
function buildFields(command, data, page) {
  const parent = document.getElementById("parameters");
  const raw = document.getElementById("raw");
  parent.replaceChildren();
  raw.hidden = Boolean(fields[command]);
  for (const [label, kind] of fields[command] || []) {
    const wrap = document.createElement("label");
    wrap.textContent = label;
    const choices = Array.isArray(kind)
      ? kind.map((x) => [x, x])
      : kind === "module"
        ? Object.keys(data.modules).map((x) => [x, x])
        : ["channel", "category", "role"].includes(kind)
          ? data[
              kind === "channel"
                ? "channels"
                : kind === "role"
                  ? "roles"
                  : "categories"
            ].map((x) => [x.id, x.name])
          : null;
    const field = document.createElement(choices ? "select" : "input");
    if (choices) {
      field.add(new Option("Choose…", ""));
      for (const [v, t] of choices) field.add(new Option(t, v));
    } else {
      field.type = kind === "number" ? "number" : "text";
      field.maxLength = 1600;
    }
    if (command === "modules" && page === "Music" && kind === "module")
      field.value = "music";
    wrap.append(field);
    parent.append(wrap);
  }
}
function argumentsFor(command) {
  if (!fields[command]) return document.getElementById("args").value;
  const values = Array.from(
    document.querySelectorAll("#parameters input,#parameters select"),
    (f) => f.value.trim(),
  );
  while (values.length && !values.at(-1)) values.pop();
  if (values.some((value) => !value))
    throw Error("Fill in the preceding fields before using an optional field.");
  return values.join(" ");
}
