"use strict";
let staffRequest = 0;
function staffElement(tag, text) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
}

async function openStaff(guild, api, note) {
  const sequence = ++staffRequest;
  const root = document.getElementById("staff-panel");
  const selected = () =>
    document.getElementById("server").value === guild &&
    sequence === staffRequest &&
    !root.hidden;
  const route = "/api/staff/" + guild;
  root.hidden = false;
  root.replaceChildren(staffElement("p", "Loading staff & safety…"));
  const data = await api(route);
  if (!selected()) return;
  root.replaceChildren(staffElement("h2", "Staff & safety"));

  function field(form, name, type = "text", value = "") {
    const label = staffElement("label", name);
    const input = staffElement(type === "textarea" ? "textarea" : "input");
    if (type !== "textarea") input.type = type;
    if (type === "checkbox") input.checked = value;
    else input.value = value;
    label.append(input);
    form.append(label);
    return input;
  }

  function formFor(parent, label, body, saved = () => {}) {
    const form = staffElement("form");
    form.append(staffElement("h3", label));
    const button = staffElement("button", "Save");
    button.type = "submit";
    parent.append(form);
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (!selected()) return;
      button.disabled = true;
      try {
        const request = body();
        const result = await api(route, request);
        saved(request, result);
        if (selected()) note(result.message, "done");
      } catch (error) {
        if (selected()) note(error.message);
      } finally {
        button.disabled = false;
      }
    };
    return { form, button };
  }

  const tabs = staffElement("nav");
  const panel = staffElement("article");
  root.append(tabs, panel);
  let closeTab;
  function tab(label, draw) {
    const button = staffElement("button", label);
    button.type = "button";
    button.onclick = () => {
      for (const control of tabs.children)
        control.setAttribute("aria-current", String(control === button));
      closeTab?.();
      panel.replaceChildren();
      closeTab = draw(panel);
    };
    tabs.append(button);
  }

  const choices = (items) => items.map((item) => [item.id, item.name]);
  function picker(parent, label, options, value = "", multiple = false) {
    const wrap = staffElement("label", label);
    const select = staffElement("select");
    select.multiple = multiple;
    if (!multiple) select.add(new Option("Choose…", ""));
    for (const [id, name] of options) select.add(new Option(name, id));
    for (const id of multiple ? value : [value]) {
      if (
        id &&
        !Array.from(select.options).some((option) => option.value === id)
      )
        select.add(new Option("Unavailable · " + id, id));
    }
    if (multiple)
      for (const option of select.options)
        option.selected = value.includes(option.value);
    else select.value = value ?? "";
    wrap.append(select);
    parent.append(wrap);
    return select;
  }

  function collection(parent, label, values, draw, limit) {
    const items = staffElement("div");
    const add = staffElement("button", "Add " + label);
    add.type = "button";
    parent.append(items, add);
    const rows = new Map();
    function insert(value) {
      if (rows.size >= limit) return;
      const row = staffElement("fieldset");
      row.append(staffElement("legend", label));
      items.append(row);
      const read = draw(row, value);
      rows.set(row, read);
      const remove = staffElement("button", "Remove");
      remove.type = "button";
      remove.onclick = () => {
        rows.delete(row);
        row.remove();
      };
      row.append(remove);
    }
    for (const value of values) insert(value);
    add.onclick = () => insert({});
    return () => Array.from(rows.values(), (read) => read());
  }

  function automationBuilder(form, values) {
    const templates = picker(
      form,
      "Reusable template",
      Object.keys(data.templates).map((name) => [name, name]),
    );
    return collection(
      form,
      "automation rule",
      values,
      (row, value) => {
        const rule = Object.keys(value).length
          ? value
          : data.templates[templates.value] || {};
        const trigger = picker(
          row,
          "Trigger",
          [
            ["command", "Custom command"],
            ["keyword", "Keyword"],
            ["join", "Member joined"],
          ],
          rule.trigger || "command",
        );
        const match = field(
          row,
          "Command name or keyword",
          "text",
          rule.match || "",
        );
        const action = picker(
          row,
          "Action",
          [
            ["reply", "Reply in channel"],
            ["send", "Send to selected channel"],
            ["alert", "Send private alert"],
          ],
          rule.action || "reply",
        );
        const destination = picker(
          row,
          "Destination channel",
          choices(data.channels),
          rule.channel,
        );
        const text = field(row, "Message", "textarea", rule.text || "");
        const age = field(
          row,
          "Minimum account age in days",
          "number",
          rule.min_days ?? 0,
        );
        const cooldown = field(
          row,
          "Cooldown in seconds",
          "number",
          rule.cooldown ?? 30,
        );
        const id = rule.id || Array.from(crypto.getRandomValues(new Uint8Array(6)), n => n.toString(16).padStart(2, "0")).join("");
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
      },
      12,
    );
  }

  function grantsBuilder(form, grants) {
    const rows = collection(
      form,
      "role grant",
      Object.entries(grants).map(([id, scopes]) => ({ id, scopes })),
      (row, value) => {
        const role = picker(row, "Staff role", choices(data.roles), value.id);
        const scopes = data.scopes.map((scope) => [
          scope,
          field(
            row,
            scope.replaceAll("_", " "),
            "checkbox",
            Boolean(value.scopes?.includes(scope)),
          ),
        ]);
        return () => [
          role.value,
          scopes.filter(([, box]) => box.checked).map(([scope]) => scope),
        ];
      },
      50,
    );
    return () => {
      const entries = rows();
      if (
        entries.some(([role]) => !role) ||
        new Set(entries.map(([role]) => role)).size !== entries.length
      )
        throw Error("Each grant needs a distinct staff role.");
      return Object.fromEntries(entries);
    };
  }
  for (const [module, settings] of Object.entries(data.modules)) {
    tab(module[0].toUpperCase() + module.slice(1), (parent) => {
      if (module === "scam" && data.feed)
        parent.append(
          staffElement(
            "p",
            "Feed: " +
              data.feed.status +
              (data.feed.reason ? " · " + data.feed.reason : "") +
              " · last successful refresh: " +
              (data.feed.last_success || "never") +
              (data.feed.last_attempt_failed ? " · latest refresh failed" : ""),
          ),
        );
      const readers = {};
      let initial = {};
      const { form, button } = formFor(
        parent,
        module,
        () => {
          const value = Object.fromEntries(
            Object.entries(readers)
              .map(([key, read]) => [key, read()])
              .filter(([key, value]) => JSON.stringify(value) !== initial[key]),
          );
          if (!Object.keys(value).length)
            throw Error("Change a setting before saving.");
          return { action: "configure", section: module, value, revision: data.revisions[module] };
        },
        (request, result) => {
          if (result.revision) data.revisions[module] = result.revision;
          Object.assign(settings, request.value);
          for (const [key, value] of Object.entries(request.value))
            initial[key] = JSON.stringify(value);
        },
      );
      for (const key of data.fields[module]) {
        if (key === "posted" || key === "server") continue; // Set in Discord, where the channels change too.
        const value = settings[key];
        const title =
          { extra: "extra roles on verify", lobby: "verify channel (hidden once verified)",
            unverified: "unverified role (taken off once verified)" }[key] ??
          key.replaceAll("_", " ");
        if (key === "enabled" || key === "restrict_moderation") {
          const input = field(form, title, "checkbox", value);
          readers[key] = () => input.checked;
        } else if (key === "panel") {
          form.append(staffElement("h3", "Verify message"),
            staffElement("p", "Leave a box empty to keep Actualic's wording. {server} becomes your server's name."));
          const boxes = [["title", "Title"], ["text", "Message", "textarea"], ["colour", "Colour, such as #57F287"],
            ["image", "Picture (a link to one that's on Discord)"], ["button", "Button"]]
            .map(([name, label, type]) => [name, field(form, label, type, value?.[name] || "")]);
          readers[key] = () => Object.fromEntries(boxes.map(([name, input]) => [name, input.value.trim()]));
        } else if (key === "grants") {
          readers[key] = grantsBuilder(form, value || {});
        } else if (key === "rules") {
          readers[key] = automationBuilder(form, value || []);
        } else if (
          key === "gates" ||
          key === "role" ||
          key === "unverified" ||
          key === "channel" ||
          key === "mode" ||
          key === "punish" ||
          key === "method" ||
          key === "review" ||
          key === "extra" ||
          key === "lobby"
        ) {
          const list =
            key === "method"
              ? [
                  ["web", "Method: website (check, Discord sign-in, reviews)"],
                  ["command", "Method: command (account age only)"],
                ]
              : key === "review"
              ? [
                  ["young", "Review: younger than the minimum age"],
                  ["spammer", "Review: Discord marks it as a likely spammer"],
                  ["rejoin", "Review: left and rejoined"],
                  ["default_avatar", "Review: no profile picture"],
                  ["raid", "Review: joined during a burst of joins"],
                ]
              : key === "role" || key === "extra" || key === "unverified"
              ? choices(data.roles)
              : key === "mode"
                ? [
                    ["alert", "Alert only"],
                    ["delete", "Remove matching messages"],
                  ]
                : key === "punish"
                  ? [
                      ["alert", "Punishment: none (alert staff only)"],
                      ["timeout", "Punishment: time out"],
                      ["kick", "Punishment: kick"],
                      ["ban", "Punishment: ban"],
                      ["quarantine", "Punishment: quarantine"],
                    ]
                  : choices(data.channels);
          const input = picker(
            form,
            title,
            list,
            value ?? (key === "gates" || key === "extra" ? [] : key === "review" ? ["young", "spammer", "raid"]
              : key === "method" ? (data.website ? "web" : "command") : key === "mode" || key === "punish" ? "alert" : ""),
            key === "gates" || key === "review" || key === "extra",
          );
          readers[key] = () =>
            key === "gates" || key === "review" || key === "extra"
              ? Array.from(
                  input.selectedOptions,
                  (option) => option.value,
                ).sort()
              : input.value || null;
        } else if (key === "trusted") {
          const input = field(
            form,
            "Trusted hostnames, one per line",
            "textarea",
            (value || []).join("\n"),
          );
          readers[key] = () => input.value.split(/\s+/).filter(Boolean);
        } else {
          const defaults = { mode: "alert", infraction_days: 0, min_days: 0, punish_seconds: 86400 };
          const numeric = ["infraction_days", "min_days", "punish_seconds"].includes(key);
          const input = field(
            form,
            key === "punish_seconds"
              ? "Timeout length in seconds (60 to 2419200)"
              : key === "infraction_days"
                ? "Keep infractions for this many days (0 for no expiry)"
                : title + (["channel", "role"].includes(key) ? " ID" : ""),
            numeric ? "number" : "text",
            value ?? defaults[key] ?? "",
          );
          readers[key] = () =>
            numeric ? Number(input.value) : input.value || null;
        }
      }
      initial = Object.fromEntries(
        Object.entries(readers).map(([key, read]) => [
          key,
          JSON.stringify(read()),
        ]),
      );
      form.append(button);
    });
  }
  if (data.can_verify)
    tab("Verification reviews", (parent) => {
      const list = staffElement("div");
      const refresh = staffElement("button", "Refresh");
      parent.append(staffElement("p", "Members the website check held back. Approving gives them the verification role."), refresh, list);
      const load = async () => {
        list.replaceChildren(staffElement("p", "Loading…"));
        try {
          const result = await api(route + "?history=verification_reviews");
          if (!result.reviews.length) return list.replaceChildren(staffElement("p", "Nothing waiting."));
          list.replaceChildren(...result.reviews.map((review) => {
            const row = staffElement("div");
            row.className = "record";
            const title = staffElement("strong", review.name + " (" + review.member + ")");
            const why = staffElement("p", review.reasons.join(" · "));
            row.append(title, why);
            for (const [decision, label] of [["approve", "Approve"], ["deny", "Deny"]]) {
              const choice = staffElement("button", label);
              choice.onclick = async () => {
                choice.disabled = true;
                try {
                  const reply = await api(route, { action: "verification_review", member: review.member, created: review.created, decision });
                  row.replaceChildren(staffElement("p", review.name + ": " + reply.message));
                } catch (err) {
                  row.append(staffElement("p", err.message));
                  choice.disabled = false;
                }
              };
              row.append(choice);
            }
            return row;
          }));
        } catch (err) {
          list.replaceChildren(staffElement("p", err.message));
        }
      };
      refresh.onclick = load;
      load();
    });
  if (data.history.length)
    tab("History", (parent) => {
      const select = staffElement("select");
      for (const value of data.history) select.add(new Option(value, value));
      const button = staffElement("button", "Load recent records");
      const results = staffElement("div");
      parent.append(select, button, results);
      button.onclick = async () => {
        const view = select.value;
        results.replaceChildren(staffElement("p", "Loading…"));
        try {
          const response = await api(
            route + "?history=" + encodeURIComponent(view),
          );
          if (!selected() || view !== select.value) return;
          results.replaceChildren(
            ...response.records.map((record) =>
              staffElement(
                "p",
                "#" +
                  record.id +
                  " · " +
                  new Date(record.created * 1000).toLocaleString() +
                  " · " +
                  record.kind +
                  " · actor " +
                  (record.actor ?? "system") +
                  " · member " +
                  (record.subject ?? "—") +
                  " · " +
                  JSON.stringify(record.details),
              ),
            ),
          );
          if (!response.records.length) results.textContent = "No records.";
        } catch (error) {
          if (selected()) results.textContent = error.message;
        }
      };
    });
  if (data.leaderboard)
    tab("Leaderboard", (parent) => {
      const list = staffElement("ol");
      const button = staffElement("button", "Load staff leaderboard");
      parent.append(button, list);
      button.onclick = async () => {
        try {
          const response = await api(route + "?history=leaderboard");
          if (!selected()) return;
          list.replaceChildren(
            ...response.leaderboard.map((row) =>
              staffElement(
                "li",
                (row.display_name || "Former or unavailable member") +
                  " · " +
                  row.actions +
                  " actions (" +
                  row.cases +
                  " moderation cases)",
              ),
            ),
          );
          if (!response.leaderboard.length)
            list.replaceChildren(staffElement("li", "No recorded activity."));
        } catch (error) {
          if (selected()) note(error.message);
        }
      };
    });
  if (data.can_review)
    tab("Review appeals", (parent) => {
      const { form, button } = formFor(
        parent,
        "Record an appeal decision",
        () => ({
          action: "review",
          id: id.value,
          decision: decision.value,
          reason: reason.value,
        }),
      );
      const id = field(form, "Appeal ID"),
        decision = picker(form, "Decision", [["approve", "Approve"], ["deny", "Deny"]]),
        reason = field(form, "Reason", "textarea");
      form.append(button);
    });
  if (data.timeline) {
    tab("Timeline", parent => {
      const search = field(parent, "Find events");
      const results = staffElement("div");
      parent.append(results);
      let records = [], pending = false, snapshot = "", timer;
      const active = () => selected() && results.isConnected;
      async function refresh() {
        if (!active()) {
          clearInterval(timer);
          return;
        }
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
          if (error.status === 403) {
            records = [];
            snapshot = "";
            render();
          }
          note(error.message);
        } finally {
          pending = false;
        }
      }
      const key = row => [row.kind, row.created, row.actor, row.subject, row.details.action, row.details.setting].join("|");
        function render() {
          const query = search.value.trim().toLowerCase();
          const opened = new Set([...results.querySelectorAll("details[open]")].map(item => item.dataset.event));
          const scroll = results.scrollTop;
          results.replaceChildren(...records.filter(row => !query ||
            [row.kind, row.actor_name, row.subject_name, JSON.stringify(row.details)].join(" ").toLowerCase().includes(query)
          ).map(row => {
            const details = staffElement("details");
            details.dataset.event = key(row);
            details.open = opened.has(details.dataset.event);
            details.append(staffElement("summary", (row.details.action || row.details.setting || row.kind)
              + " · " + new Date(row.created * 1000).toLocaleString()));
            for (const [name, value] of Object.entries({moderator: row.actor_name, member: row.subject_name, ...row.details}))
              if (value != null && value !== "") details.append(staffElement("p", name + " · " + (typeof value === "object" ? JSON.stringify(value) : value)));
            return details;
          }));
          if (!results.children.length) results.textContent = "No matching records.";
          results.scrollTop = scroll;
        }
      search.oninput = render;
      refresh();
      timer = setInterval(refresh, 25000);
      return () => clearInterval(timer);
    });
  }
  if (data.can_staff)
    tab("Staff records", (parent) => {
      const { form, button } = formFor(
        parent,
        "Add a private staff record",
        () => ({
          action: kind.value,
          subject: subject.value,
          reason: reason.value,
        }),
      );
      const kind = picker(form, "Record type", [["note", "Note"], ["infraction", "Infraction"]], "note"),
        subject = field(form, "Member ID"),
        reason = field(form, "Details", "textarea");
      form.append(button);
    });
  if (data.owner)
    tab("Retention", (parent) => {
      const { form, button } = formFor(
        parent,
        "Default retention for new records",
        () => ({
          action: "configure",
          section: "retention",
          value: Number(days.value),
        }),
      );
      const days = field(form, "Days", "number", data.retention);
      form.append(button);
      const purge = formFor(parent, "Delete staff data for a member", () => {
        if (confirmation.value.trim().toUpperCase() !== "DELETE")
          throw Error("Type DELETE to confirm.");
        return { action: "purge", subject: member.value, confirmation: confirmation.value.trim().toUpperCase() };
      });
      const member = field(purge.form, "Member ID"),
        confirmation = field(purge.form, "Confirmation");
      purge.button.textContent = "Delete records";
      purge.form.append(purge.button);
    });
  tabs.firstChild?.click();
}
