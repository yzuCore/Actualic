"""Composer: build automation rules with a form and rehearse them against a made-up event."""

from functools import partial
import asyncio

import json

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Label, OptionList, Select, Static, TabbedContent, TabPane, TextArea
from textual.widgets.option_list import Option

from ecosystem.workflows import composer

from ..parts import Box, ChoiceScreen, PathScreen
from ..style import AMBER_HEX, DIM, FAINT, GREEN, RED, TEXT, chip, plural
from .base import DatabaseRoom

BLUE = "#6aa9f0"
TRIGGERS = (("Command", "command"), ("Keyword", "keyword"), ("Member joins", "join"))
ACTIONS = (("Reply", "reply"), ("Send to a channel", "send"), ("Alert staff", "alert"))
FIELDS = ("trigger", "match", "action", "text", "channel", "min_days", "cooldown")
NEW_RULE = {"trigger": "keyword", "match": "hello", "action": "reply", "text": "Hello!", "channel": None,
            "min_days": 0, "cooldown": 30}
SAVED = ("rules", "trigger", "content", "accountDays")


def describe(rule):
    match = {"command": f"?{rule['match']}", "keyword": f"“{rule['match']}”", "join": "a member joins"}
    return f"{match[rule['trigger']]} → {rule['action']}"


def checks(rule, trigger, content, days):
    """Each check a rule makes, in order, as (label, passed). Checks after a failure aren't reached."""
    names = dict((v, k.lower()) for k, v in TRIGGERS)
    steps = [(names[rule["trigger"]], rule["trigger"] == trigger),
             (f"account {rule['min_days']}+ days" if rule["min_days"] else "any account", days >= rule["min_days"])]
    if rule["trigger"] == "command":
        steps.append((f"says ?{rule['match']}", content == rule["match"]))
    elif rule["trigger"] == "keyword":
        steps.append((f"has “{rule['match']}”", rule["match"] in content.casefold()))
    return steps


def reason(rule, trigger, content, days):
    """Why a rule fires or doesn't, in words, mirroring the shared matcher."""
    if rule["trigger"] != trigger:
        return f"waits for {dict((v, k.lower()) for k, v in TRIGGERS)[rule['trigger']]} events"
    if days < rule["min_days"]:
        return f"account must be {rule['min_days']}+ days old"
    if trigger == "command" and rule["match"] != content:
        return f"needs ?{rule['match']}"
    if trigger == "keyword" and rule["match"] not in content.casefold():
        return f"needs “{rule['match']}” in the message"
    return None


def number(value):
    value = value.strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 6 else value


class Composer(DatabaseRoom):
    key = "composer"
    title = "Composer"
    accent = BLUE
    summary = "Build automation rules"
    audience = "for server admins"
    about = ("Build automation rules with a form and see straight away which rules would fire for a made-up "
             "event, and why the others wouldn't. It uses the bot's real rule checks, and opens the rules "
             "saved in the bot's database (read-only) when it can find them. Composer never writes to a server "
             "or the database: export the rules to a file and import them yourself.")
    accepts = "an automation workflow (.json) with rules, trigger, content and accountDays"
    HINTS = (("a", "add rule"), ("x", "delete"), ("[ ]", "reorder"), ("e", "export"), ("g", "server"))
    BINDINGS = [Binding("a", "add", "Add rule"), Binding("x", "delete", "Delete rule"), Binding("g", "server", "Server"),
                Binding("left_square_bracket", "move(-1)", "Move up"),
                Binding("right_square_bracket", "move(1)", "Move down"), Binding("e", "export", "Export")]

    DEFAULT_CSS = """
    Composer TabbedContent { height: 1fr; }
    Composer TabPane { padding: 0; }
    Composer #compose { height: 1fr; margin-top: 1; }
    Composer #top { height: 18; }
    Composer #rule-box { width: 34; }
    Composer #rules { border: none; background: transparent; height: 1fr; padding: 0; }
    Composer #form-box { width: 1fr; margin-left: 1; }
    Composer #rehearsal-box { height: 1fr; margin-top: 1; }
    Composer .field { height: 1; margin-bottom: 1; }
    Composer .field Label { color: $text-muted; }
    Composer .field Input, Composer .field Select { width: 1fr; }
    Composer #event { height: 1; }
    Composer #event Label { width: auto; padding: 0 1 0 0; color: $text-muted; }
    Composer #event Label.gap { padding-left: 2; }
    Composer #event Input, Composer #event Select { margin-left: 1; }
    Composer #e-trigger { width: 20; }
    Composer #e-content { width: 1fr; max-width: 40; }
    Composer #e-days { width: 6; }
    Composer #flow { height: auto; padding-top: 1; }
    Composer #workflow { height: 1fr; margin-top: 1; }
    Composer #composer-status { height: 1; padding: 0 1; }
    Composer.narrow TabbedContent { height: auto; }
    Composer.narrow #compose { height: auto; }
    Composer.narrow #top { layout: vertical; height: auto; }
    Composer.narrow #rehearsal-box { height: auto; min-height: 10; }
    Composer.narrow #workflow { height: 24; }
    Composer.narrow #rule-box { width: 1fr; height: 8; }
    Composer.narrow #form-box { margin: 1 0 0 0; height: auto; }
    """

    def __init__(self, payload, export=None):
        super().__init__()
        self.payload = self.clean(composer(payload))
        self.matches = composer(self.payload)["matches"]
        self.export_path = export
        self.selected = 0
        self.written = None  # the JSON text Composer last put in the editor itself
        self.problem = None
        self.servers = []  # (server id, rules) found in the bot's database

    @staticmethod
    def clean(data):
        return {key: data[key] for key in SAVED}

    def compose(self):
        with TabbedContent(id="composer-tabs"):
            with TabPane("Rules", id="tab-rules"):
                with Vertical(id="compose"):
                    with Horizontal(id="top"):
                        with Box("Rules", id="rule-box"):
                            yield OptionList(id="rules")
                        with Box("Edit rule", id="form-box"):
                            yield self.field("When", Select(TRIGGERS, allow_blank=False, compact=True, id="f-trigger"))
                            yield self.field("Matching", Input(compact=True, id="f-match"))
                            yield self.field("Do", Select(ACTIONS, allow_blank=False, compact=True, id="f-action"))
                            yield self.field("Message", Input(compact=True, id="f-text"))
                            yield self.field("Channel ID", Input(placeholder="the current channel", compact=True,
                                                                 id="f-channel"))
                            yield self.field("Min account", Input(placeholder="days", compact=True, id="f-min_days"))
                            yield self.field("Cooldown", Input(placeholder="seconds", compact=True, id="f-cooldown"))
                    with Box("Rehearsal", id="rehearsal-box"):
                        with Horizontal(id="event"):
                            yield Label("Event")
                            yield Select(TRIGGERS, allow_blank=False, compact=True, id="e-trigger")
                            yield Label("saying", classes="gap")
                            yield Input(compact=True, id="e-content")
                            yield Label("account", classes="gap")
                            yield Input(compact=True, id="e-days")
                            yield Label("days old", classes="gap")
                        with VerticalScroll():
                            yield Static(id="flow")
            with TabPane("JSON", id="tab-json"):
                yield TextArea(id="workflow", show_line_numbers=True, language="json")
        yield Static(id="composer-status")

    @staticmethod
    def field(label, widget, width=13):
        caption = Label(label)
        caption.styles.width = width
        return Horizontal(caption, widget, classes="field")

    def on_mount(self):
        self.query_one("#rule-box").border_subtitle = "a add · x delete · [ ] move"
        self.redraw(form=True, event=True, json_text=True)

    def load(self, payload, source):
        self.payload = self.clean(composer(payload))
        self.selected = 0
        self.live = False
        self.redraw(form=True, event=True, json_text=True)

    # Live ----------------------------------------------------------------------------------------

    async def read_database(self, database):
        from ecosystem.studio.sources import bot_rules

        try:
            self.servers = await asyncio.to_thread(bot_rules, database)
        except Exception as error:  # a locked or unexpected database leaves the samples in place
            self.notify(f"Couldn't read the bot's database: {error}", title="Composer", severity="error")
            return
        if not self.servers:
            self.hint = "no automation rules saved in the bot's database yet"
            self.announce()
            return
        self.open_server(self.servers[0][0])

    def open_server(self, guild):
        rules = dict(self.servers)[guild]
        try:
            self.payload = self.clean(composer({**self.payload, "rules": rules}))
        except ValueError as error:
            self.notify(f"The rules saved for server {guild} don't pass the checks: {error}", severity="error")
            return
        self.matches = composer(self.payload)["matches"]
        self.selected, self.problem = 0, None
        self.redraw(form=True, json_text=True)
        self.went_live(f"bot database · server …{guild[-4:]}")

    def action_server(self):
        if len(self.servers) < 2:
            self.notify("Only one server has automation rules saved." if self.servers else
                        "No server has automation rules saved in the bot's database.", timeout=3)
            return
        self.app.push_screen(ChoiceScreen("Choose a server", "Servers with automation rules in the bot's database.",
                                          [(guild, f"server {guild} · {plural(len(rules), 'rule')}")
                                           for guild, rules in self.servers]),
                             lambda guild: guild and self.open_server(guild))

    def status(self):
        if self.problem:
            return Text("not valid", style=RED)
        return Text(f"{len(self.payload['rules'])} rules", style=DIM)

    def glance(self):
        if self.problem:
            return Text("A rule needs fixing", style=RED)
        return Text(f"{plural(len(self.payload['rules']), 'automation rule')}, all valid", style=DIM)

    def find(self):
        def show(index):
            listing = self.query_one("#rules", OptionList)
            listing.highlighted = index
            listing.focus()
        return [(describe(rule), f"automation rule {i + 1}", partial(show, i))
                for i, rule in enumerate(self.payload["rules"])]

    # Drawing -------------------------------------------------------------------------------------

    def redraw(self, form=False, event=False, json_text=False):
        # Widgets changed here report back through the same events as typing does. The handlers
        # below ignore any change that only repeats what is already stored, so nothing echoes.
        rules = self.payload["rules"]
        self.selected = max(0, min(self.selected, len(rules) - 1))
        listing = self.query_one("#rules", OptionList)
        listing.clear_options()
        for i, rule in enumerate(rules):
            fired = i < len(self.matches) and self.matches[i] != "No match"
            prompt = Text(f"{i + 1:>2}  ", style=FAINT)
            prompt.append("● " if fired else "○ ", style=GREEN if fired else FAINT)
            prompt.append(describe(rule), style=TEXT)
            listing.add_option(Option(prompt, id=str(i)))
        if rules:
            listing.highlighted = self.selected
        else:
            listing.add_option(Option(Text("No rules yet. Press a to add one.", style=DIM), disabled=True))
        if form:
            self.fill_form()
        if event:
            self.query_one("#e-trigger", Select).value = self.payload["trigger"]
            self.query_one("#e-content", Input).value = self.payload["content"]
            self.query_one("#e-days", Input).value = str(self.payload["accountDays"])
        if json_text:
            self.written = json.dumps(self.payload, ensure_ascii=False, indent=2)
            self.query_one("#workflow", TextArea).text = self.written
        self.show_flow()
        self.show_status()

    def fill_form(self):
        rules = self.payload["rules"]
        disabled = not rules
        for name in FIELDS:
            widget = self.query_one(f"#f-{name}")
            widget.disabled = disabled
            if disabled:
                continue
            widget.value = self.as_shown(rules[self.selected], name)
        if rules:
            self.query_one("#form-box").border_title = f"Edit rule {self.selected + 1}"

    @staticmethod
    def as_shown(rule, name):
        """A rule field as its form control shows it."""
        value = rule.get(name)
        if name in ("trigger", "action"):
            return value
        return "" if value is None else str(value)

    def show_flow(self):
        data = self.payload
        text = Text()
        fired = False
        width = max((len(describe(rule)) for rule in data["rules"]), default=10) + 2
        for i, rule in enumerate(data["rules"]):
            content = data["content"].casefold() if data["trigger"] == "keyword" else data["content"]
            why = reason(rule, data["trigger"], content, data["accountDays"])
            text.append(f"{i + 1:>2}  " if i == 0 else f"\n{i + 1:>2}  ", style=FAINT)
            text.append(f"{describe(rule):<{width}}", style=TEXT if why is None else DIM)
            failed = False
            for label, passed in checks(rule, data["trigger"], content, data["accountDays"]):
                if failed:
                    text.append(f"·  {label}   ", style=FAINT)
                    continue
                text.append("✓ " if passed else "✗ ", style=GREEN if passed else RED)
                text.append(f"{label}   ", style=TEXT if passed else DIM)
                failed = not passed
            if why is None:
                text.append("→ fires ", style=f"bold {GREEN}")
                text.append(f"{rule['action']}", style=TEXT)
                if rule.get("text"):
                    text.append(f"  “{rule['text'][:60]}”", style=DIM)
                fired = True
            else:
                text.append(f"→ skips: {why}", style=FAINT)
        if not data["rules"]:
            text.append("Add a rule to rehearse it.", style=DIM)
        elif not fired:
            text.append("\n\nNothing fires for this event.", style=AMBER_HEX)
        self.query_one("#flow", Static).update(text)

    def show_status(self):
        status = Text()
        if self.problem:
            status.append_text(chip("NOT VALID", RED))
            status.append(f"  {self.problem}", style=DIM)
        else:
            count = len(self.payload["rules"])
            status.append_text(chip("VALID", GREEN))
            status.append(f"  {count} of 12 rules · rehearsal only, nothing is sent", style=DIM)
        self.query_one("#composer-status", Static).update(status)

    # Editing -------------------------------------------------------------------------------------

    def apply(self, candidate, json_text=True, form=False):
        """Validate a whole workflow with the shared checks. Keep the last valid one if it fails."""
        try:
            checked = composer(candidate)
        except (ValueError, RecursionError) as error:
            self.problem = str(error) if isinstance(error, ValueError) else "The JSON is nested too deeply."
            self.show_status()
            return False
        self.problem = None
        self.payload, self.matches = self.clean(checked), checked["matches"]
        self.redraw(form=form, json_text=json_text)
        return True

    @on(OptionList.OptionHighlighted, "#rules")
    def pick_rule(self, event):
        if event.option.id is not None and int(event.option.id) != self.selected:
            self.selected = int(event.option.id)
            self.fill_form()

    @on(Input.Changed, "#form-box Input")
    @on(Select.Changed, "#form-box Select")
    def form_changed(self):
        if not self.payload["rules"]:
            return
        stored = self.payload["rules"][self.selected]
        if all(self.query_one(f"#f-{name}").value == self.as_shown(stored, name) for name in FIELDS):
            return
        rule = dict(stored)
        for name in FIELDS:
            widget = self.query_one(f"#f-{name}")
            value = widget.value
            if name in ("min_days", "cooldown"):
                value = number(value) if value.strip() else (30 if name == "cooldown" else 0)
            elif name == "channel":
                value = value.strip() or None
            rule[name] = value
        rules = list(self.payload["rules"])
        rules[self.selected] = rule
        self.apply({**self.payload, "rules": rules})

    @on(Input.Changed, "#rehearsal-box Input")
    @on(Select.Changed, "#rehearsal-box Select")
    def event_changed(self):
        data = self.payload
        if (self.query_one("#e-trigger", Select).value == data["trigger"]
                and self.query_one("#e-content", Input).value == data["content"]
                and self.query_one("#e-days", Input).value == str(data["accountDays"])):
            return
        days = number(self.query_one("#e-days", Input).value or "0")
        self.apply({**self.payload, "trigger": self.query_one("#e-trigger", Select).value,
                    "content": self.query_one("#e-content", Input).value, "accountDays": days})

    @on(TextArea.Changed, "#workflow")
    def json_changed(self):
        text = self.query_one("#workflow", TextArea).text
        if text == self.written:
            if self.problem:
                self.problem = None
                self.show_status()
            return
        if len(text) > 65_536:
            self.problem = "Use a workflow of up to 65,536 characters."
            self.show_status()
            return
        try:
            candidate = json.loads(text)
        except ValueError as error:
            self.problem = f"JSON: {error.msg} (line {error.lineno})"
            self.show_status()
            return
        self.apply(candidate, json_text=False, form=True)

    def action_add(self):
        rules = self.payload["rules"]
        if len(rules) >= 12:
            self.notify("Automation allows up to 12 rules.", severity="warning")
            return
        if self.apply({**self.payload, "rules": [*rules, dict(NEW_RULE)]}, form=True):
            self.selected = len(self.payload["rules"]) - 1
            self.redraw(form=True)

    def action_delete(self):
        rules = list(self.payload["rules"])
        if rules:
            del rules[self.selected]
            self.apply({**self.payload, "rules": rules}, form=True)

    def action_move(self, step):
        rules = list(self.payload["rules"])
        target = self.selected + step
        if rules and 0 <= target < len(rules):
            rules[self.selected], rules[target] = rules[target], rules[self.selected]
            self.selected = target
            self.apply({**self.payload, "rules": rules}, form=True)

    def action_export(self):
        if self.problem:
            self.notify("Fix the workflow before exporting it.", severity="error")
            return
        if self.export_path is not None:
            self.export(self.export_path)
            return

        def chosen(answer):
            if answer:
                from pathlib import Path

                self.export(Path(answer).expanduser())

        self.app.push_screen(PathScreen("Export the workflow", "Choose a new file. Existing files are never "
                                        "overwritten.", "workflow.json"), chosen)

    def export(self, path):
        try:
            with path.open("x", encoding="utf-8") as stream:
                json.dump(self.payload, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
        except FileExistsError:
            self.notify(f"{path.name} already exists. Choose a new file.", severity="error")
            return False
        except OSError:
            self.notify("Couldn't write the export. Check the folder.", severity="error")
            return False
        self.notify(f"Exported {len(self.payload['rules'])} rules to {path.name}.", title="Composer")
        return True
