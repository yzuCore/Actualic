"use strict";
let staffRequest = 0;

const staffPages = {
  scam: ["Scam links", "Watches for known phishing links, and links made to look like another site."],
  verification: ["Verification", "New members prove they're real before they see the rest of your server."],
  staff: ["Staff notes", "Private notes and infractions your staff keep about members."],
  appeals: ["Appeals", "Lets banned members ask for another chance."],
  incidents: ["Incidents", "Keeps a record of raids and other emergencies."],
  automation: ["Auto replies", "Your own commands, keyword replies and join messages."],
  delegation: ["Staff access", "Choose what each staff role can see and do. Administrators can always do everything here."],
};
const staffScopes = {
  mod_roles: "Give and remove roles", mod_nickname: "Change nicknames", mod_ban: "Ban and unban", mod_kick: "Kick",
  mod_timeout: "Time out", mod_warn: "Warn", mod_purge: "Delete messages in bulk", mod_cases: "See moderation cases",
  mod_stats: "See moderation stats", scam: "Change scam link settings", verification: "Change verification and review members",
  automation: "Change auto replies", staff_read: "Read staff notes", staff_write: "Write staff notes",
  incidents: "See incidents", audit: "See setting changes",
};
const staffHistory = {
  staff: "Staff notes and infractions", appeals: "Appeals", incidents: "Incidents", audit: "Setting changes", verification: "Verification",
};
const staffTimeouts = [[60, "1 minute"], [300, "5 minutes"], [600, "10 minutes"], [3600, "1 hour"], [21600, "6 hours"],
  [86400, "1 day"], [259200, "3 days"], [604800, "1 week"], [2419200, "4 weeks"]];
const plainName = (text) => String(text).replaceAll("_", " ").replace(/^./, (letter) => letter.toUpperCase());
let staffIds = 0;

async function openStaff(guild, api, note) {
  const sequence = ++staffRequest;
  const root = document.getElementById("staff-panel");
  const selected = () => document.getElementById("server").value === guild && sequence === staffRequest && !root.hidden;
  const route = "/api/staff/" + guild;
  root.hidden = false;
  root.replaceChildren(make("p", "Loading…"));
  let data;
  try {
    data = await api(route);
  } catch (error) {
    if (!selected()) return;
    const again = make("button", "Try again");
    again.type = "button";
    again.onclick = () => openStaff(guild, api, note);
    return root.replaceChildren(make("p", error.message), again);
  }
  if (!selected()) return;

  const choices = (items, mark = "") => items.map((item) => [item.id, mark + item.name]);

  function wrapped(parent, label, control, hint) {
    const wrap = make("div", undefined, "field"), name = make("label", label);
    control.id = name.htmlFor = "staff-field-" + ++staffIds;
    wrap.append(name, control);
    if (hint) {
      const help = make("p", hint, "field-help");
      help.id = control.id + "-hint";
      control.setAttribute("aria-describedby", help.id);
      wrap.append(help);
    }
    parent.append(wrap);
    return control;
  }

  function typed(parent, label, { type = "text", value = "", hint, min, max } = {}) {
    const input = make(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") input.type = type;
    if (type === "textarea") input.rows = 4;
    if (min !== undefined) input.min = min;
    if (max !== undefined) input.max = max;
    input.value = value;
    return wrapped(parent, label, input, hint);
  }

  function toggle(parent, label, on, hint) {
    const wrap = make("div", undefined, "field"), row = make("label", undefined, "switch"), box = make("input");
    box.type = "checkbox";
    box.setAttribute("role", "switch");
    box.checked = Boolean(on);
    const name = make("span", label), main = label === "Turned on";
    const show = () => { if (main) name.textContent = box.checked ? "On" : "Off"; };
    if (main) box.setAttribute("aria-label", label);
    box.addEventListener("change", show);
    show();
    row.append(box, name);
    wrap.append(row);
    if (hint) wrap.append(make("p", hint, "field-help"));
    parent.append(wrap);
    return () => box.checked;
  }

  function picker(parent, label, options, value = "", hint, empty = "Choose one…") {
    const select = make("select");
    if (empty) select.add(new Option(empty, ""));
    for (const [id, name] of options) select.add(new Option(name, id));
    if (value && ![...select.options].some((option) => option.value === String(value)))
      select.add(new Option("Deleted or hidden from you", value));
    select.value = value ?? "";
    return wrapped(parent, label, select, hint);
  }

  function ticks(parent, label, options, chosen, hint) {
    const group = make("fieldset", undefined, "field"), list = make("div", undefined, "check-list check-list--many");
    group.append(make("legend", label), list);
    if (hint) group.append(make("p", hint, "field-help"));
    const known = new Set(options.map(([id]) => id));
    const gone = chosen.filter((id) => !known.has(id)).map((id) => [id, "Deleted or hidden from you"]);
    const boxes = [...options, ...gone].map(([id, name]) => {
      const row = make("label", undefined, "check"), box = make("input");
      box.type = "checkbox";
      box.checked = chosen.includes(id);
      row.append(box, make("span", name));
      list.append(row);
      return [id, box];
    });
    if (!boxes.length) list.append(make("p", "Nothing to choose from yet.", "field-help"));
    parent.append(group);
    return () => boxes.filter(([, box]) => box.checked).map(([id]) => id).sort();
  }

  function formFor(parent, body, { button: words = "Save", saved = () => {} } = {}) {
    const form = make("form", undefined, "staff-form"), foot = make("div", undefined, "setting-foot");
    const button = make("button", words, "primary"), result = make("p", undefined, "setting-result");
    button.type = "submit";
    result.setAttribute("role", "status");
    foot.append(button, result);
    parent.append(form);
    const say = (text, kind) => {
      result.textContent = text;
      result.dataset.kind = kind;
    };
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (!selected() || button.disabled) return;
      button.disabled = true;
      say("Saving…", "");
      try {
        const request = body(), reply = await api(route, request);
        saved(request, reply);
        say(reply.message, "done");
      } catch (error) {
        say(error.message, "problem");
      } finally {
        button.disabled = false;
      }
    };
    return { form, end: () => form.append(foot) };
  }

  const pickPage = make("select"), chooser = make("div", undefined, "staff-chooser"), chooserName = make("label", "Show");
  const panel = make("div");
  pickPage.id = chooserName.htmlFor = "staff-page";
  chooser.append(chooserName, pickPage);
  const groups = { settings: make("optgroup"), records: make("optgroup") };
  groups.settings.label = "Settings";
  groups.records.label = "Records";
  const pages = new Map();
  let closePage;
  function addPage(group, title, about, draw) {
    pages.set(title, () => {
      panel.append(make("h2", title), make("p", about, "muted"));
      return draw(panel);
    });
    groups[group].append(new Option(title, title));
  }
  function showPage() {
    closePage?.();
    panel.replaceChildren();
    closePage = pages.get(pickPage.value)?.();
  }
  pickPage.onchange = showPage;

  function collection(parent, label, values, draw, limit) {
    const items = make("div", undefined, "staff-items"), add = make("button", "Add " + label, "quiet");
    add.type = "button";
    parent.append(items, add);
    const rows = new Map();
    const full = () => { add.disabled = rows.size >= limit; };
    function insert(value) {
      if (rows.size >= limit) return;
      const row = make("fieldset", undefined, "staff-item"), remove = make("button", "Remove", "quiet");
      row.append(make("legend", plainName(label)));
      items.append(row);
      rows.set(row, draw(row, value));
      remove.type = "button";
      remove.onclick = () => {
        rows.delete(row);
        row.remove();
        full();
        add.focus();
      };
      row.append(remove);
      full();
      return row;
    }
    for (const value of values) insert(value);
    add.onclick = () => insert({})?.querySelector("input, select, textarea")?.focus();
    return () => Array.from(rows.values(), (read) => read());
  }

  function automationBuilder(form, values) {
    const template = picker(form, "Start new ones from", Object.keys(data.templates).map((name) => [name, "The " + name + " example"]), "",
      undefined, "Blank");
    return collection(form, "auto reply", values, (row, value) => {
      const rule = Object.keys(value).length ? value : data.templates[template.value] || {};
      const trigger = picker(row, "When", [["command", "Someone uses this command"], ["keyword", "Someone says this word"],
        ["join", "Someone joins"]], rule.trigger || "command", undefined, "");
      const match = typed(row, "Command or word", { value: rule.match || "" });
      const action = picker(row, "Actualic should", [["reply", "Reply in the same channel"], ["send", "Post in a channel you choose"],
        ["alert", "Alert staff in a channel you choose"]], rule.action || "reply", undefined, "");
      const destination = picker(row, "Channel", choices(data.channels, "#"), rule.channel);
      const text = typed(row, "Message", { type: "textarea", value: rule.text || "" });
      const age = typed(row, "Only for accounts at least this many days old", { type: "number", value: rule.min_days ?? 0, min: 0 });
      const cooldown = typed(row, "Seconds before it can be used again", { type: "number", value: rule.cooldown ?? 30, min: 0 });
      const id = rule.id || Array.from(crypto.getRandomValues(new Uint8Array(6)), (n) => n.toString(16).padStart(2, "0")).join("");
      const relevant = () => {
        match.parentNode.hidden = trigger.value === "join";
        destination.parentNode.hidden = action.value === "reply";
      };
      trigger.onchange = action.onchange = relevant;
      relevant();
      return () => ({
        id,
        trigger: trigger.value,
        match: trigger.value === "join" ? "" : match.value,
        action: action.value,
        channel: action.value === "reply" ? null : destination.value || null,
        text: text.value,
        min_days: Number(age.value),
        cooldown: Number(cooldown.value),
      });
    }, 12);
  }

  function grantsBuilder(form, grants) {
    const rows = collection(form, "staff role", Object.entries(grants).map(([id, scopes]) => ({ id, scopes })), (row, value) => {
      const role = picker(row, "Role", choices(data.roles, "@"), value.id);
      const scopes = ticks(row, "They can", data.scopes.map((scope) => [scope, staffScopes[scope] || plainName(scope)]), value.scopes || [],
        "They still need the matching Discord permission.");
      return () => [role.value, scopes()];
    }, 50);
    return () => {
      const entries = rows();
      if (entries.some(([role]) => !role)) throw Error("Choose a role for each one, or remove it.");
      if (new Set(entries.map(([role]) => role)).size !== entries.length) throw Error("The same role is listed twice. Remove one.");
      return Object.fromEntries(entries);
    };
  }

  const channel = (label, hint) => (form, value) => {
    const select = picker(form, label, choices(data.channels, "#"), value, hint);
    return () => select.value || null;
  };
  const role = (label, hint) => (form, value) => {
    const select = picker(form, label, choices(data.roles, "@"), value, hint);
    return () => select.value || null;
  };
  const number = (label, hint, max) => (form, value) => {
    const input = typed(form, label, { type: "number", value: value ?? 0, hint, min: 0, max });
    return () => Number(input.value);
  };
  const pick = (label, options, fallback, hint) => (form, value) => {
    const select = picker(form, label, options, value ?? fallback, hint, "");
    return () => select.value;
  };
  const onOff = (form, value) => toggle(form, "Turned on", value);
  const controls = {
    scam: {
      enabled: onOff,
      channel: channel("Alert channel", "A channel only your staff can see."),
      mode: pick("When a scam link is posted", [["alert", "Tell staff"], ["delete", "Delete it if it's confirmed, and tell staff"]], "alert"),
      punish: pick("If it's a confirmed scam, also do this to whoever posted it", [["alert", "Nothing"], ["timeout", "Time them out"], ["kick", "Kick them"],
        ["ban", "Ban them"], ["quarantine", "Quarantine them"]], "alert"),
      punish_seconds: (form, value) => {
        const now = Number(value ?? 86400);
        const options = staffTimeouts.some(([length]) => length === now) ? staffTimeouts : [...staffTimeouts, [now, now + " seconds"]];
        const select = picker(form, "Time them out for", options, now, "Only used if you chose to time them out.", "");
        return () => Number(select.value);
      },
      trusted: (form, value) => {
        const input = typed(form, "Websites to always allow", { type: "textarea", value: (value || []).join("\n"), hint: "One per line, such as example.com." });
        return () => input.value.split(/\s+/).filter(Boolean);
      },
    },
    verification: {
      enabled: onOff,
      method: pick("How members verify", [["web", "On Actualic's website"], ["command", "With a command, which only checks account age"]],
        data.website ? "web" : "command"),
      role: role("Role they get", "This is what lets them see your server."),
      unverified: role("Role to take away", "If new members get an Unverified role, choose it here."),
      extra: (form, value) => ticks(form, "Extra roles they get", choices(data.roles, "@"), value ?? [], "Up to 5."),
      channel: channel("Staff channel", "Where staff hear about members who need a look."),
      lobby: channel("Verify channel", "New members start here. It's hidden once they've verified."),
      gates: (form, value) => ticks(form, "Channels only verified members see", choices(data.channels, "#"), value ?? []),
      min_days: number("Youngest account allowed, in days", "0 allows any age.", 3650),
      review: (form, value) => ticks(form, "Ask staff first when someone", [["young", "Has an account younger than that"],
        ["spammer", "Is marked by Discord as a likely spammer"], ["rejoin", "Left and came back"],
        ["default_avatar", "Has no profile picture"], ["raid", "Joined at the same time as many others"]], value ?? ["young", "spammer", "raid"]),
      panel: (form, value) => {
        const group = make("fieldset", undefined, "staff-item");
        group.append(make("legend", "Verify message"),
          make("p", "Leave a box empty to keep Actualic's wording. {server} becomes your server's name.", "field-help"));
        form.append(group);
        const boxes = [["title", "Title"], ["text", "Message", "textarea"], ["colour", "Colour, such as #57F287"],
          ["image", "Picture link, for one that's on Discord"], ["button", "Button"]]
          .map(([name, label, type]) => [name, typed(group, label, { type, value: value?.[name] || "" })]);
        return () => Object.fromEntries(boxes.map(([name, input]) => [name, input.value.trim()]));
      },
    },
    staff: { enabled: onOff, channel: channel("Infraction log", "Where infractions are posted. Pick a channel only your staff can see."), infraction_days: number("Forget infractions after this many days", "0 keeps them.", 365) },
    appeals: { enabled: onOff, channel: channel("Appeals channel", "A channel only your staff can see.") },
    incidents: { enabled: onOff },
    automation: { enabled: onOff, rules: (form, value) => automationBuilder(form, value || []) },
    delegation: {
      enabled: onOff,
      restrict_moderation: (form, value) => toggle(form, "Only these roles can use moderation commands", value,
        "Off, anyone with the right Discord permission can use them."),
      grants: (form, value) => grantsBuilder(form, value || {}),
    },
  };
  const setInDiscord = ["posted", "server"];

  for (const [section, settings] of Object.entries(data.modules)) {
    const [title, about] = staffPages[section] || [plainName(section), ""];
    addPage("settings", title, about, (parent) => {
      if (section === "scam" && data.feed && settings.enabled) {
        const feed = data.feed, checked = feed.last_success && new Date(feed.last_success);
        const state = { disabled: "The shared list of known scam sites isn't switched on for this bot, so only links your staff have blocked are caught. Add one with .scam block.",
          ready: "The list of known scam sites is up to date.",
          stale: "The list of known scam sites is out of date, so it's paused until it updates.",
          unavailable: "Waiting for the list of known scam sites to download." }[feed.status];
        parent.append(make("p", [state,
          checked && !Number.isNaN(checked.getTime()) ? "Last updated " + checked.toLocaleString() + "." : "",
          feed.last_attempt_failed ? "The latest update didn't work, so the last good list is still in use." : ""].filter(Boolean).join(" "), "field-help"));
      }
      const readers = {}, initial = {};
      const { form, end } = formFor(parent, () => {
        const value = Object.fromEntries(Object.entries(readers).map(([key, read]) => [key, read()])
          .filter(([key, now]) => JSON.stringify(now) !== initial[key]));
        if (!Object.keys(value).length) throw Error("Nothing has changed yet.");
        return { action: "configure", section, value, revision: data.revisions[section] };
      }, {
        saved(request, reply) {
          if (reply.revision) data.revisions[section] = reply.revision;
          Object.assign(settings, request.value);
          for (const [key, value] of Object.entries(request.value)) initial[key] = JSON.stringify(value);
        },
      });
      const known = controls[section] || {}, sent = data.fields[section].filter((key) => !setInDiscord.includes(key));
      for (const key of [...Object.keys(known).filter((key) => sent.includes(key)), ...sent.filter((key) => !known[key])]) {
        const draw = known[key] || ((into, value) => {
          const input = typed(into, plainName(key), { value: value ?? "" });
          return () => input.value || null;
        });
        readers[key] = draw(form, settings[key]);
        initial[key] = JSON.stringify(readers[key]());
      }
      end();
    });
  }

  if (data.owner)
    addPage("settings", "Stored records", "How long staff records are kept, and how to erase someone's.", (parent) => {
      const keep = formFor(parent, () => ({ action: "configure", section: "retention", value: Number(days.value) }));
      const days = typed(keep.form, "Keep new records for this many days", { type: "number", value: data.retention, hint: "From 7 to 365.", min: 7, max: 365 });
      keep.end();
      const erase = formFor(parent, () => {
        if (confirmation.value.trim().toUpperCase() !== "DELETE") throw Error("Type DELETE to confirm.");
        return { action: "purge", subject: member.value.trim(), confirmation: "DELETE" };
      }, { button: "Delete their records" });
      erase.form.append(make("h3", "Delete a member's staff records"));
      const member = typed(erase.form, "Member ID", { hint: "In Discord, right-click them and choose Copy User ID." });
      const confirmation = typed(erase.form, "Type DELETE to confirm", { hint: "This can't be undone." });
      erase.end();
    });

  if (data.can_verify)
    addPage("records", "Waiting to be verified", "Members the website check held back. Approving someone gives them the verified role.", (parent) => {
      const list = make("div"), refresh = make("button", "Refresh", "quiet");
      refresh.type = "button";
      parent.append(refresh, list);
      const load = async () => {
        list.replaceChildren(make("p", "Loading…"));
        try {
          const result = await api(route + "?history=verification_reviews");
          if (!result.reviews.length) return list.replaceChildren(make("p", "Nobody's waiting."));
          list.replaceChildren(...result.reviews.map((review) => {
            const row = make("div", undefined, "staff-item"), problem = make("p", undefined, "setting-result");
            problem.dataset.kind = "problem";
            row.append(make("strong", review.name), make("p", review.reasons.join(". "), "field-help"));
            const buttons = [["approve", "Approve"], ["deny", "Deny"]].map(([decision, label]) => {
              const choice = make("button", label, "quiet");
              choice.type = "button";
              choice.onclick = async () => {
                buttons.forEach((button) => { button.disabled = true; });
                try {
                  const reply = await api(route, { action: "verification_review", member: review.member, created: review.created, decision });
                  row.replaceChildren(make("p", review.name + ": " + reply.message));
                } catch (error) {
                  problem.textContent = error.message;
                  buttons.forEach((button) => { button.disabled = false; });
                }
              };
              return choice;
            });
            const foot = make("div", undefined, "setting-foot");
            foot.append(...buttons, problem);
            row.append(foot);
            return row;
          }));
        } catch (error) {
          list.replaceChildren(make("p", error.message));
        }
      };
      refresh.onclick = load;
      load();
    });

  if (data.can_staff)
    addPage("records", "Write a note", "Only staff can see these.", (parent) => {
      const { form, end } = formFor(parent, () => ({ action: kind.value, subject: subject.value.trim(), reason: reason.value }), { button: "Add it" });
      const kind = picker(form, "Kind", [["note", "Note"], ["infraction", "Infraction"]], "note", undefined, "");
      const subject = typed(form, "Member ID", { hint: "In Discord, right-click them and choose Copy User ID." });
      const reason = typed(form, "Details", { type: "textarea" });
      end();
    });

  if (data.can_review)
    addPage("records", "Answer an appeal", "This records your decision. To let them back in, use .unban in Discord.", (parent) => {
      const { form, end } = formFor(parent, () => ({ action: "review", id: id.value.trim(), decision: decision.value, reason: reason.value }),
        { button: "Record decision" });
      const id = typed(form, "Appeal number");
      const decision = picker(form, "Decision", [["approve", "Approve"], ["deny", "Deny"]]);
      const reason = typed(form, "Reason", { type: "textarea" });
      end();
    });

  const facts = (entries) => entries.filter(([, value]) => value != null && value !== "" && !(Array.isArray(value) && !value.length))
    .map(([name, value]) => {
      const shown = name === "setting" ? staffPages[value]?.[0] || plainName(value)
        : Array.isArray(value) ? value.map(plainName).join(", ") : typeof value === "object" ? JSON.stringify(value) : value;
      return make("p", (name === "fields" ? "Changed" : plainName(name)) + ": " + shown);
    });

  if (data.history.length)
    addPage("records", "Past records", "What's been recorded lately.", (parent) => {
      const select = picker(parent, "Show", data.history.map((value) => [value, staffHistory[value] || plainName(value)]), data.history[0], undefined, "");
      const results = make("div");
      parent.append(results);
      const load = async () => {
        const view = select.value;
        results.replaceChildren(make("p", "Loading…"));
        try {
          const response = await api(route + "?history=" + encodeURIComponent(view));
          if (!selected() || view !== select.value) return;
          results.replaceChildren(...response.records.map((record) => {
            const row = make("details", undefined, "inline");
            row.append(make("summary", "#" + record.id + " · " + (record.kind === "audit" ? "Setting changed" : plainName(record.kind)) + " · " + new Date(record.created * 1000).toLocaleString()),
              ...facts([["by", record.actor_name || record.actor || "Actualic"], ["member", record.subject_name || record.subject],
                ...Object.entries(record.details || {})]));
            return row;
          }));
          if (!response.records.length) results.replaceChildren(make("p", "Nothing recorded yet."));
        } catch (error) {
          if (selected()) results.replaceChildren(make("p", error.message));
        }
      };
      select.onchange = load;
      load();
    });

  if (data.leaderboard)
    addPage("records", "Staff activity", "Who's done the most, from recorded actions.", (parent) => {
      const list = make("ol");
      list.append(make("li", "Loading…"));
      parent.append(list);
      api(route + "?history=leaderboard").then((response) => {
        if (!selected()) return;
        list.replaceChildren(...response.leaderboard.map((row) => make("li", (row.display_name || "Former or unavailable member") + " · "
          + row.actions + (row.actions === 1 ? " action" : " actions") + ", " + row.cases + (row.cases === 1 ? " case" : " cases"))));
        if (!response.leaderboard.length) list.replaceWith(make("p", "Nothing recorded yet."));
      }).catch((error) => { if (selected()) list.replaceWith(make("p", error.message)); });
    });

  if (data.timeline)
    addPage("records", "Live timeline", "Everything as it happens. It refreshes itself.", (parent) => {
      const search = typed(parent, "Find an event", { type: "search" });
      const results = make("div");
      results.append(make("p", "Loading…"));
      parent.append(results);
      let records = [], pending = false, snapshot = "", timer;
      const active = () => selected() && results.isConnected;
      const key = (row) => [row.kind, row.created, row.actor, row.subject, row.details.action, row.details.setting].join("|");
      function render() {
        const query = search.value.trim().toLowerCase();
        const opened = new Set([...results.querySelectorAll("details[open]")].map((item) => item.dataset.event));
        const scroll = results.scrollTop;
        results.replaceChildren(...records.filter((row) => !query ||
          [row.kind, row.actor_name, row.subject_name, JSON.stringify(row.details)].join(" ").toLowerCase().includes(query)
        ).map((row) => {
          const details = make("details", undefined, "inline");
          details.dataset.event = key(row);
          details.open = opened.has(details.dataset.event);
          details.append(make("summary", plainName(row.details.action || row.details.setting || row.kind) + " · " + new Date(row.created * 1000).toLocaleString()),
            ...facts([["moderator", row.actor_name], ["member", row.subject_name], ...Object.entries(row.details)]));
          return details;
        }));
        if (!results.children.length) results.append(make("p", query ? "Nothing matches that." : "Nothing recorded yet."));
        results.scrollTop = scroll;
      }
      async function refresh() {
        if (!active()) return clearInterval(timer);
        if (pending || document.hidden) return;
        pending = true;
        try {
          const response = await api(route + "?history=timeline");
          if (!active()) return;
          const next = JSON.stringify(response.records);
          if (next !== snapshot) {
            snapshot = next;
            records = response.records;
            render();
          }
        } catch (error) {
          if (!active()) return;
          if (error.status === 403 || !snapshot) {
            records = [];
            snapshot = "";
            results.replaceChildren(make("p", error.message));
          } else note(error.message);
        } finally {
          pending = false;
        }
      }
      search.oninput = render;
      refresh();
      timer = setInterval(refresh, 25000);
      return () => clearInterval(timer);
    });

  for (const group of Object.values(groups)) if (group.children.length) pickPage.append(group);
  if (!pages.size) return root.replaceChildren(make("p", "There's nothing here you can change. Ask the server owner for access."));
  root.replaceChildren(chooser, panel);
  pickPage.selectedIndex = 0;
  showPage();
}
