import copy
import json
from pathlib import Path

from textual.binding import Binding

from ecosystem.studio.rooms.composer import ACTIONS, FIELDS, NEW_RULE, TRIGGERS, checks, describe, reason
from ecosystem.workflows import composer

from .kit import Ask, Find, StudioApp, Viewer, plain
from .prefs import ON_OFF, Option
from .sheet import cut, wrap

TEMPLATES = (
    (
        "Welcome new members",
        {"trigger": "join", "action": "send", "match": "", "text": "Welcome {user} to {server}!", "channel": 100000000000000000},
    ),
    (
        "Tell staff about new accounts",
        {
            "trigger": "join",
            "action": "alert",
            "match": "",
            "text": "A new account joined: {user}",
            "channel": 100000000000000000,
        },
    ),
    (
        "Answer a common question",
        {"trigger": "keyword", "action": "reply", "match": "how do i verify", "text": "Head to #verify and press the button."},
    ),
    (
        "A rules command",
        {"trigger": "command", "action": "reply", "match": "rules", "text": "Be kind, keep it safe, and no adverts."},
    ),
    (
        "Flag a word for staff",
        {
            "trigger": "keyword",
            "action": "alert",
            "match": "scam",
            "text": "Someone mentioned a scam.",
            "channel": 100000000000000000,
        },
    ),
)
FIELD_WORDS = {
    "trigger": ("When", "What starts this rule"),
    "match": ("Matches", "The command's name, or the words to look for"),
    "text": ("Says", "The message. {user} and {server} are filled in"),
    "action": ("Then", "What Actualic does"),
    "channel": ("Channel", "The channel ID it goes to"),
    "min_days": ("Account age", "Only for accounts at least this many days old"),
    "cooldown": ("Wait", "Seconds before the rule can run again"),
}
UNDO = 100
CHANNEL = 100000000000000000


def number(value):
    value = str(value).strip()
    return int(value) if value.isascii() and value.isdecimal() and len(value) <= 20 else value


class Composer(StudioApp):
    key = "composer"
    USES = ("bot", "database", "guild")
    READS = "A workflow file: JSON with rules and an event to test."
    moving = True
    ABOUT = (
        "Design automatic replies and see what they'd do. Each rule is a lane: what happens on the left, the checks in the "
        "middle, and what Actualic does on the right. Nothing is sent and your bot isn't changed."
    )
    OWN = (
        Option("lanes", "Lanes", (("roomy", "roomy"), ("tight", "tight")), "How much room each rule gets."),
        Option("wires", "Wires", (("curved", "stepped"), ("straight", "straight")), "How the wires run between the boxes."),
        Option("ask", "Ask before deleting", ON_OFF, "Undo works either way."),
        Option(
            "pulse",
            "Pulse speed",
            (("steady", "steady"), ("slow", "slow"), ("quick", "quick")),
            "How fast a test runs along the wires.",
        ),
    )
    GUIDE = (
        (
            "Rules",
            (
                ("↑ ↓", "Choose a rule"),
                ("Tab", "Move along its parts"),
                ("Enter", "Change that part"),
                ("n", "A new rule, blank or from a template"),
                ("d", "Duplicate"),
                ("x", "Delete"),
                ("[ ]", "Move the rule up or down"),
                ("u  r", "Undo, and do it again"),
            ),
        ),
        (
            "Testing",
            (
                ("e", "What someone said"),
                ("g", "What sort of event it is"),
                ("a", "How old their account is"),
                ("Space", "Run the test"),
            ),
        ),
        ("Files", (("l", "Load the bot's own rules, to copy"), ("j", "See the rules as JSON"), ("w", "Save them as a file"))),
    )
    BINDINGS = [
        Binding("up", "row(-1)", show=False),
        Binding("down", "row(1)", show=False),
        Binding("tab,right", "part(1)", show=False, priority=True),
        Binding("shift+tab,left", "part(-1)", show=False, priority=True),
        Binding("enter", "change", show=False),
        Binding("n", "new", show=False),
        Binding("d", "copy", show=False),
        Binding("x,delete", "delete", show=False),
        Binding("left_square_bracket", "shift(-1)", show=False),
        Binding("right_square_bracket", "shift(1)", show=False),
        Binding("u,ctrl+z", "undo", show=False),
        Binding("r,ctrl+y", "redo", show=False),
        Binding("e", "say_what", show=False),
        Binding("g", "event", show=False),
        Binding("a", "age", show=False),
        Binding("space", "run", show=False),
        Binding("l", "bot_rules", show=False),
        Binding("j", "json", show=False),
        Binding("w", "save", show=False),
    ]

    def __init__(self, workflow=None, export=None, **kwargs):
        super().__init__(**kwargs)
        self.export = export
        if workflow is None:
            self.state, self.source = "file", "a new page"
        self.at, self.part, self.top, self.ran, self.fired = 0, 0, 0, -99.0, set()
        self.back, self.ahead = [], []
        self.load(workflow or {"rules": [], "trigger": "keyword", "content": "", "accountDays": 365})

    def load(self, workflow):
        checked = composer(workflow)
        self.rules = [{key: rule.get(key) for key in FIELDS} for rule in checked["rules"]]
        self.event = {key: checked[key] for key in ("trigger", "content", "accountDays")}
        self.test()

    def opened(self, path):
        self.keep()
        self.load(json.loads(Path(path).read_text(encoding="utf-8")))

    def facts(self):
        return [
            ("ok", f"{len(self.rules)} rule{'s' * (len(self.rules) != 1)} on the bench"),
            ("ok", "checked with the bot's own rules"),
        ]

    def clean(self, rules):
        rows = [{key: rule[key] for key in FIELDS if rule.get(key) is not None} for rule in rules]
        composer({"rules": rows, **self.event})
        return rows

    def steps(self, rule):
        steps = checks(rule, self.event["trigger"], self.event["content"].casefold(), self.event["accountDays"])
        return [(words.replace("says ?", "says ."), good) for words, good in steps]

    def reason(self, rule):
        return reason(rule, self.event["trigger"], self.event["content"].casefold(), self.event["accountDays"]).replace(
            "needs ?", "needs ."
        )

    def keep(self):
        self.back = [*self.back[-UNDO:], (copy.deepcopy(self.rules), self.at)]
        self.ahead = []

    def put(self, rules, at=None):
        try:
            self.clean(rules)
        except ValueError as error:
            self.say(str(error), "bad", 7)
            return False
        self.keep()
        self.rules = rules
        self.at = max(0, min(len(rules) - 1, self.at if at is None else at))
        self.test()
        self.changed()
        return True

    def restore(self, source, other):
        if not source:
            return self.say("Nothing to go back to." if source is self.back else "Nothing to redo.", "warn", 2)
        other.append((copy.deepcopy(self.rules), self.at))
        self.rules, self.at = source.pop()
        self.test()
        self.changed()

    def action_undo(self):
        self.restore(self.back, self.ahead)

    def action_redo(self):
        self.restore(self.ahead, self.back)

    def test(self):
        try:
            self.clean(self.rules)
            self.fired = {i for i, rule in enumerate(self.rules) if all(good for _, good in self.steps(rule))}
        except ValueError:
            self.fired = set()

    def action_run(self):
        self.test()
        self.ran = self.clock_run
        count = len(self.fired)
        self.say(
            f"{count} of {len(self.rules)} rules would run." if self.rules else "Add a rule with n first.",
            "ok" if count else "warn",
        )

    def parts(self, rule):
        return [
            name
            for name in FIELDS
            if name in FIELD_WORDS
            and not (name == "match" and rule["trigger"] == "join")
            and not (name == "channel" and rule["action"] == "reply")
        ]

    def action_row(self, by):
        if self.rules:
            self.at = (self.at + by) % len(self.rules)
            self.part = min(self.part, len(self.parts(self.rules[self.at])) - 1)
        self.changed()

    def action_part(self, by):
        if self.rules:
            self.part = (self.part + by) % len(self.parts(self.rules[self.at]))
        self.changed()

    def action_shift(self, by):
        to = self.at + by
        if self.rules and 0 <= to < len(self.rules):
            rules = list(self.rules)
            rules.insert(to, rules.pop(self.at))
            self.put(rules, to)

    def action_new(self):
        rows = [
            ("Blank rule", "start from nothing", NEW_RULE),
            *((name, describe({**NEW_RULE, **rule}), rule) for name, rule in TEMPLATES),
        ]

        def chosen(rule):
            if rule is not None:
                fresh = {**NEW_RULE, **rule}
                if fresh["trigger"] == "command":
                    used, name, n = {r["match"] for r in self.rules if r["trigger"] == "command"}, fresh["match"], 2
                    while fresh["match"] in used:
                        fresh["match"], n = f"{name}{n}", n + 1
                self.put([*self.rules, fresh], len(self.rules))

        self.push_screen(Find("New rule", rows, "Pick a starting point. You can change every part."), chosen)

    def action_copy(self):
        if self.rules:
            fresh = {key: value for key, value in self.rules[self.at].items() if key != "id"}
            if fresh["trigger"] == "command":
                fresh["match"] = fresh["match"][:21] + "-2"
            self.put([*self.rules[: self.at + 1], fresh, *self.rules[self.at + 1 :]], self.at + 1)

    def action_delete(self):
        if not self.rules:
            return

        def gone(yes):
            if yes is not None:
                self.put(self.rules[: self.at] + self.rules[self.at + 1 :])
                self.say("Deleted. u brings it back.")

        if self.pref("ask"):
            rows = [("Delete it", "u undoes this", True)]
            self.push_screen(Find("Delete this rule?", rows, describe(self.rules[self.at])), gone)
        else:
            gone(True)

    def action_change(self):
        if not self.rules:
            return self.action_new()
        rule, at = self.rules[self.at], self.at
        name = self.parts(rule)[min(self.part, len(self.parts(rule)) - 1)]
        label, about = FIELD_WORDS[name]

        def set_to(value):
            if value is None:
                return
            fresh = {**rule, name: value}
            if name in ("cooldown", "min_days", "channel"):
                fresh[name] = number(value) if str(value).strip() else NEW_RULE[name]
            if name == "trigger" and value == "join":
                fresh["match"] = ""
                if fresh["action"] == "reply":
                    fresh["action"] = "send"
            if name == "trigger" and value != "join" and not fresh["match"]:
                fresh["match"] = "hello"
            if fresh["action"] == "reply":
                fresh["channel"] = None
            elif not fresh.get("channel"):
                fresh["channel"] = CHANNEL
            self.put([*self.rules[:at], fresh, *self.rules[at + 1 :]])

        if name in ("trigger", "action"):
            pairs = [
                row for row in (TRIGGERS if name == "trigger" else ACTIONS) if rule["trigger"] != "join" or row[1] != "reply"
            ]
            self.push_screen(Find(label, [(words, "", key) for words, key in pairs], about), set_to)
        else:
            self.push_screen(Ask(label, about, "" if rule.get(name) is None else str(rule[name])), set_to)

    def action_say_what(self):
        def done(text):
            if text is not None:
                self.event["content"] = text
                self.action_run()

        self.push_screen(Ask("Someone says", "The message, or the command's name, to test with.", self.event["content"]), done)

    def action_event(self):
        kinds = ("keyword", "command", "join")
        self.event["trigger"] = kinds[(kinds.index(self.event["trigger"]) + 1) % 3]
        self.action_run()

    def action_age(self):
        def done(text):
            if text:
                self.event["accountDays"] = int(text)
                self.action_run()

        check = lambda text: None if text.isdecimal() and int(text) <= 10_000 else "A number of days, up to 10,000."
        self.push_screen(Ask("Account age", "How many days old their account is.", str(self.event["accountDays"]), check), done)

    def action_bot_rules(self):
        if self.sources is None:
            return self.say("Start without --sample to read the bot's rules.", "warn")

        def failed(error):
            self.say(plain(error), "bad", 8)

        def arrived(found):
            rows = [(f"Server {guild}", f"{len(rules)} rules", rules) for guild, rules in found if rules]
            if not rows:
                return self.say("The bot has no automatic replies saved.", "warn")
            self.push_screen(Find("Copy the rules from", rows, "This is a copy. The bot's own rules don't change."), chosen)

        def chosen(rules):
            if rules is not None:
                self.keep()
                try:
                    self.load(
                        {
                            "rules": [{key: rule[key] for key in FIELDS if rule.get(key) is not None} for rule in rules],
                            **self.event,
                        }
                    )
                except ValueError as error:
                    return self.say(str(error), "bad")
                self.at, self.state, self.source = 0, "live", "a copy of the bot's rules"

        self.fetch("reading the bot's rules", self.from_bot(self.sources.rules), arrived, failed)

    def text(self):
        return json.dumps({"rules": self.clean(self.rules), **self.event}, ensure_ascii=False, indent=2) + "\n"

    def action_json(self):
        self.push_screen(Viewer("workflow.json", self.text(), "workflow.json"))

    def action_save(self):
        self.save_text(str(self.export or "workflow.json"), self.text(), "The workflow")

    def things(self):
        return [(describe(rule), rule["text"], lambda i=i: setattr(self, "at", i)) for i, rule in enumerate(self.rules)]

    def draw(self, sheet):
        if self.too_small(sheet, 64, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        sheet.fill(0, 0, w, 3, ink.panel, " ")
        sheet.put(2, 1, "COMPOSER", ink.accent, bold=True)
        running = self.clock_run - self.ran < self.length()
        sheet.put(13, 1, "▶" if running else "■", ink.ok if running else ink.dim)
        sheet.hit(13, 1, 2, 1, self.action_run)
        kind = {"keyword": "a message", "command": "a command", "join": "someone joins"}[self.event["trigger"]]
        x = sheet.put(16, 1, f"Test: {kind}", ink.text)
        sheet.hit(16, 1, x - 16, 1, self.action_event)
        if self.event["trigger"] != "join":
            start = x + 1
            x = sheet.put(start, 1, f"“{self.event['content'] or 'e to type something'}”", ink.second, limit=max(10, w // 3))
            sheet.hit(start, 1, x - start, 1, self.action_say_what)
        start = x + 2
        x = sheet.put(start, 1, f"account {self.event['accountDays']:,} days", ink.dim)
        sheet.hit(start, 1, x - start, 1, self.action_age)
        words, tone = self.badge() if self.state != "file" or self.source != "a new page" else ("", ink.dim)
        sheet.right(w - 2, 1, cut("   ".join(part for part in (words, self.time_now()) if part), max(0, w - x - 4)), tone)
        tray = 7 if h >= 26 else 4
        self.lanes(sheet, 0, 3, w, h - 4 - tray)
        self.tray(sheet, 0, h - 1 - tray, w, tray)
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("n", "new rule", "new"),
                ("Enter", "change", "change"),
                ("Tab", "next part", "part(1)"),
                ("e", "test words", "say_what"),
                ("Space", "run", "run"),
                ("u", "undo", "undo"),
                ("l", "bot's rules", "bot_rules"),
                ("w", "save", "save"),
                ("?", "help", "help"),
            ),
        )

    def length(self):
        return {"slow": 3.0, "steady": 1.6, "quick": 0.8}[self.pref("pulse")]

    def lanes(self, sheet, x, y, width, height):
        ink = sheet.ink
        for row in range(y, y + height):
            for column in range(0, width, 16):
                sheet.put(column, row, "┊", ink.raised)
        if not self.rules:
            sheet.middle(x, width, y + height // 2 - 1, "Nothing on the bench yet.", ink.text, bold=True)
            sheet.middle(x, width, y + height // 2 + 1, "n adds a rule, l copies the bot's own, o opens a file", ink.dim)
            return
        tall = 6 if self.pref("lanes") == "roomy" else 5
        room = max(1, height // tall)
        self.top = max(0, min(max(self.top, self.at - room + 1), self.at, max(0, len(self.rules) - room)))
        size = min(34, (width - 24) // 3)
        gap = (width - 6 - size * 3) // 2
        through = min(1.0, (self.clock_run - self.ran) / self.length())
        for n, rule in enumerate(self.rules[self.top : self.top + room]):
            i, top = self.top + n, y + n * tall
            chosen, fired = i == self.at, i in self.fired
            good = self.steps(rule)
            passed = next((k for k, (_, ok) in enumerate(good) if not ok), len(good))
            reach = through * 2 if fired else min(through * 2, 0.0 if passed == 0 else 1.0)
            sheet.right(4, top + 2, i + 1, ink.accent if chosen else ink.faint, bold=chosen)
            sheet.hit(x, top, width, tall, lambda i=i: self.pick(i))
            left = [x + 5, x + 5 + size + gap, x + 5 + 2 * (size + gap)]
            when = {"join": "Someone joins", "command": "Command", "keyword": "Message has"}[rule["trigger"]]
            asks = []
            if rule["min_days"]:
                asks.append(("min_days", f"account {rule['min_days']}+ days"))
            asks.append(("cooldown", f"once every {rule['cooldown']} s"))
            does = {"reply": "Reply", "send": "Send to a channel", "alert": "Alert staff"}[rule["action"]]
            cells = (
                (
                    "trigger",
                    when,
                    [
                        (
                            "match",
                            ""
                            if rule["trigger"] == "join"
                            else (f".{rule['match']}" if rule["trigger"] == "command" else f"“{rule['match']}”"),
                        )
                    ],
                ),
                ("min_days", "Only if", asks),
                ("action", does, [("text", rule["text"]), ("channel", f"to {rule['channel']}" if rule.get("channel") else "")]),
            )
            fields = self.parts(rule)
            active = fields[min(self.part, len(fields) - 1)] if chosen else None
            for c in range(2):
                a, b = left[c] + size, left[c + 1] - 1
                lit = reach > c
                tone = ink.ok if fired and lit else ink.edge
                sheet.across(a, top + 2, b - a + 1, tone)
                sheet.put(b, top + 2, "▶", tone)
                spot = reach - c
                if 0 < spot < 1 and through < 1:
                    sheet.put(a + int(spot * (b - a)), top + 2, "●", ink.second, bold=True)
            for c, (name, title, lines) in enumerate(cells):
                hue = (ink.accent, ink.warn, ink.second)[c]
                on = fired and (reach >= c or through >= 1)
                sheet.box(
                    left[c],
                    top,
                    size,
                    5,
                    fore=ink.ok if on else hue if chosen else ink.line,
                    back=ink.tint(hue, 0.14 if chosen else 0.06),
                )
                sheet.put(left[c] + 2, top + 1, title, hue, bold=True, limit=size - 4)
                if active == name:
                    sheet.fill(left[c] + 1, top + 1, size - 2, 1, ink.tint(hue, 0.45))
                for r, (field, words) in enumerate(lines[:2]):
                    if active == field:
                        sheet.fill(left[c] + 1, top + 2 + r, size - 2, 1, ink.tint(hue, 0.45))
                    sheet.put(left[c] + 2, top + 2 + r, words, ink.text if r == 0 else ink.dim, limit=size - 4)
                sheet.hit(left[c], top, size, 5, lambda i=i, name=name: self.pick(i, name))
        if len(self.rules) > room:
            sheet.right(
                x + width - 1,
                y + height - 1,
                f"{self.top + 1}–{min(len(self.rules), self.top + room)} of {len(self.rules)}",
                ink.faint,
            )

    def pick(self, i, name=None):
        fields = self.parts(self.rules[i])
        part = fields.index(name) if name in fields else self.part
        if i == self.at and part == self.part and name:
            return self.action_change()
        self.at, self.part = i, min(part, len(fields) - 1)
        self.changed()

    def tray(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.across(x, y, width, ink.edge)
        if not self.rules:
            return
        rule = self.rules[self.at]
        half = width // 2
        sheet.put(2, y, f" Rule {self.at + 1} ", ink.accent, bold=True)
        lines = wrap(f"{describe(rule)}: {rule['text']}", half - 4)
        for i, line in enumerate(lines[: height - 1]):
            sheet.put(2, y + 1 + i, line, ink.text)
        sheet.put(half, y, " This test ", ink.accent, bold=True)
        fired = self.at in self.fired
        sheet.put(
            half + 1,
            y + 1,
            "It would run" if fired else f"It wouldn't run: {self.reason(rule)}",
            ink.ok if fired else ink.warn,
            bold=True,
            limit=half - 3,
        )
        for i, (label, ok) in enumerate(self.steps(rule)[: height - 2]):
            sheet.put(half + 1, y + 2 + i, "✓" if ok else "✕", ink.ok if ok else ink.bad)
            sheet.put(half + 3, y + 2 + i, label, ink.text if ok else ink.dim, limit=half - 5)

    def scrolled(self, by, event):
        self.action_row(by)
