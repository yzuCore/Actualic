from datetime import datetime
import time

from textual.binding import Binding

from ecosystem.simulation import hierarchy, laboratory
from ecosystem.studio.rooms.laboratory import NAMES as KNOWN, SCENARIOS, outcome

from .kit import Card, StudioApp
from .prefs import ON_OFF, Option, numbers
from .sheet import cut, wrap

FLASK = ("  │ │  ", "  │ │  ", " ╱   ╲ ", "╱     ╲", "╰─────╯")
INSIDE = (None, (3, 1), (2, 3), (1, 5), None)
BENCH = (("Moderator", "actor"), ("Target", "target"), ("Actualic", "bot"))


class ResultCard(Card):
    wide, tall = 70, 18

    def __init__(self, name, rows, history):
        super().__init__()
        self.heading, self.name_, self.rows, self.history = name, name, rows, history

    def body(self, sheet):
        ink, (group, about, expected) = sheet.ink, KNOWN[self.name_]
        sheet.put(4, 2, group.upper(), ink.second, bold=True)
        y = 4
        for line in wrap(about, sheet.width - 8):
            sheet.put(4, y, line, ink.text)
            y += 1
        y += 1
        sheet.put(4, y, "Should reach", ink.dim)
        sheet.put(24, y, f"{expected[0]}: {expected[1]}", ink.text)
        y += 2
        for label, value in self.rows or [("Result", "not run yet")]:
            sheet.put(4, y, label, ink.dim)
            good = self.rows and label == expected[0]
            sheet.put(24, y, value, (ink.ok if value == expected[1] else ink.bad) if good else ink.text, bold=bool(good))
            y += 1
        passed = sum(self.history)
        if self.history:
            sheet.put(4, sheet.height - 3, f"{passed} of {len(self.history)} runs this session reached it", ink.dim)


class Laboratory(StudioApp):
    key = "laboratory"
    moving = True
    ABOUT = (
        "Break things on purpose. Each chamber rehearses one failure with Actualic's real code and made-up data, in a "
        "folder that's deleted afterwards. Your bot is never touched."
    )
    OWN = (
        Option(
            "pace",
            "Pace",
            (("steady", "steady"), ("slow", "slow"), ("instant", "instant")),
            "How quickly results come out of the chambers. The checks themselves take the same time.",
        ),
        Option("soak", "Soak length", numbers(25, 100, 500, 10, unit=" runs"), "How many times p repeats every rehearsal."),
        Option("halt", "Stop at a failure", ON_OFF, "End a soak as soon as something goes wrong."),
        Option("paper", "Printer", (("on", "on"), ("off", "off")), "The paper printout down the side."),
        Option("auto", "Run on opening", ON_OFF, "Start the rehearsals as soon as the app opens."),
    )
    GUIDE = (
        (
            "Chambers",
            (
                ("← → ↑ ↓", "Choose a chamber"),
                ("Enter", "What it did, step by step"),
                ("Space", "Run all eight"),
                ("p", "Soak: run them all many times and time each run. Again stops it"),
            ),
        ),
        (
            "Role bench",
            (
                ("Tab", "Move between the chambers and the bench"),
                ("← →", "Choose whose role to move"),
                ("↑ ↓", "Move it. With Shift, ten at a time"),
                ("x", "Make the target the server's owner"),
            ),
        ),
        ("Printer", (("e", "Save the printout"), ("c", "Tear it off and start again"))),
    )
    BINDINGS = [
        Binding("up", "move(0,-1)", show=False),
        Binding("down", "move(0,1)", show=False),
        Binding("left", "move(-1,0)", show=False),
        Binding("right", "move(1,0)", show=False),
        Binding("shift+up", "move(0,-10)", show=False),
        Binding("shift+down", "move(0,10)", show=False),
        Binding("tab", "swap", show=False, priority=True),
        Binding("enter", "look", show=False),
        Binding("space,r", "run", show=False),
        Binding("p", "soak", show=False),
        Binding("x", "owner", show=False),
        Binding("e", "save", show=False),
        Binding("c", "tear", show=False),
    ]

    def __init__(self, **kwargs):
        super().__init__(**{**kwargs, "source": "made up"})
        self.state = "sample"
        self.at, self.where = 0, "chambers"
        self.names = [name for _, name, _, _ in SCENARIOS]
        self.results, self.history = {}, {name: [] for name in self.names}
        self.paper, self.waiting, self.fed = [], [], 0.0
        self.shown = 0
        self.running, self.stopping, self.done, self.times = False, False, 0, []
        self.roles, self.part, self.owner = {"actor": 30, "target": 10, "bot": 60}, 0, False
        self.across = 4

    def start(self):
        self.write(f"ACTUALIC LABORATORY  {datetime.now():%d %b %Y}", "Made-up data. Nothing real was touched.", "")
        if self.pref("auto"):
            self.action_run()

    def facts(self):
        done = sum(outcome(name, rows) for name, rows in self.results.items())
        return [
            ("ok", "eight chambers clean"),
            ("ok", "real permission, status and storage code loaded"),
            ("ok", f"{done} of 8 rehearsals held") if self.results else ("off", "rehearsals starting"),
        ]

    def write(self, *lines):
        self.waiting += lines

    def action_run(self):
        if not self.running:
            self.begin(1)

    def action_soak(self):
        if self.running:
            self.stopping = True
            self.say("Stopping after this run.", "warn")
        else:
            self.begin(self.pref("soak"))

    def begin(self, runs):
        self.running, self.stopping, self.done, self.times, self.shown = True, False, 0, [], 0
        self.goal, halt = runs, self.pref("halt")
        self.results = {}

        def work():
            for _ in range(runs):
                start = time.perf_counter()
                results = laboratory()
                self.times.append((time.perf_counter() - start) * 1000)
                self.results = results
                for name in self.names:
                    self.history[name].append(outcome(name, results[name]))
                self.done += 1
                if self.stopping or halt and not all(outcome(name, results[name]) for name in self.names):
                    break
            return self.done

        self.fetch("" if runs == 1 else "soaking", work, self.finished, self.broke)

    def finished(self, runs):
        self.running = False
        held = [name for name in self.names if outcome(name, self.results[name])]
        self.write(f"{datetime.now():%H:%M:%S}  {'RUN' if runs == 1 else f'SOAK, {runs} runs'}")
        for name in self.names:
            self.write(f" {'pass' if name in held else 'FAIL'}  {name}")
        order = sorted(self.times)
        self.write(f" {len(held)} of 8 held, {order[len(order) // 2]:.0f} ms" + (" in the middle" if runs > 1 else ""))
        if runs > 1:
            self.write(f" fastest {order[0]:.0f} ms, slowest {order[-1]:.0f} ms")
        self.write("")
        self.fed = self.clock_run
        if len(held) < 8:
            self.say(f"{8 - len(held)} of 8 rehearsals didn't reach their outcome.", "bad")
        elif runs > 1:
            self.say(f"{runs} runs, and every rehearsal held.")
        if self.pref("pace") == "instant" or self.still or self.pref("motion") == "still":
            self.shown = 8

    def broke(self, error):
        self.running, self.shown = False, 8
        self.write(f"STOPPED: {error}", "")
        self.say(f"The rehearsal couldn't run: {error}", "bad")

    def step(self):
        pace = {"slow": 0.5, "steady": 0.16, "instant": 0}[self.pref("pace")]
        if self.results and not self.running and self.shown < 8:
            self.shown = min(8, int((self.clock_run - self.fed) / pace) + 1) if pace else 8
        if self.waiting:
            if self.still or self.pref("motion") == "still":
                self.paper, self.waiting = self.paper + self.waiting, []
            else:
                self.paper.append(self.waiting.pop(0))
            self.paper = self.paper[-400:]
        super().step()

    def action_move(self, across, down):
        if self.where == "bench":
            if across:
                self.part = (self.part + across) % 3
            if down:
                name = BENCH[self.part][1]
                self.roles[name] = max(0, min(250, self.roles[name] - down))
        else:
            self.at = (self.at + across + (1 if down > 0 else -1 if down else 0) * self.across) % 8
        self.changed()

    def action_swap(self):
        self.where = "bench" if self.where == "chambers" else "chambers"
        self.changed()

    def action_owner(self):
        self.owner = not self.owner
        self.where = "bench"
        self.changed()

    def pick(self, i):
        if self.at == i and self.where == "chambers":
            self.action_look()
        self.at, self.where = i, "chambers"
        self.changed()

    def action_look(self):
        if self.where == "chambers":
            name = self.names[self.at]
            self.push_screen(ResultCard(name, self.results.get(name), self.history[name]))
        else:
            rows = self.verdict()
            self.write(*(f" {label}: {value}" for label, value in rows), "")
            self.say("Printed.")

    def verdict(self):
        return hierarchy(self.roles["actor"], self.roles["target"], self.roles["bot"], target_owner=self.owner)

    def action_save(self):
        text = "\n".join([*self.paper, *self.waiting]) + "\n"
        self.save_text(f"laboratory-{datetime.now():%Y%m%d-%H%M}.txt", text, "The printout")

    def action_tear(self):
        self.paper, self.waiting = [], []
        self.write(f"ACTUALIC LABORATORY  {datetime.now():%d %b %Y}", "")

    def things(self):
        return [(name, group, lambda i=i: self.pick(i)) for i, (group, name, _, _) in enumerate(SCENARIOS)]

    def draw(self, sheet):
        if self.too_small(sheet, 60, 22):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        paper = 36 if w >= 100 and self.pref("paper") == "on" else 0
        wide = w - paper - (1 if paper else 0)
        shift = int(self.clock_run * 8) if self.running else 0
        for x in range(w):
            sheet.put(x, 0, "▀", ink.accent if (x + shift) // 3 % 2 else ink.raised)
        sheet.put(1, 1, "LABORATORY", ink.accent, bold=True)
        words, tone = ("RUNNING", ink.warn) if self.running else ("READY", ink.ok)
        sheet.put(13, 1, f"● {words}", tone)
        if self.running and self.goal > 1:
            sheet.bar(24, 1, 20, self.done, self.goal, ink.warn)
            sheet.put(45, 1, f"{self.done}/{self.goal}", ink.dim)
        sheet.right(w - 1, 1, self.time_now(), ink.dim)
        bench = 9 if h >= 30 else 7
        self.across = 4 if wide >= 92 else 2
        down = 8 // self.across
        room = h - 3 - bench - 1
        tall, cell = max(4, room // down), wide // self.across
        for i, name in enumerate(self.names):
            self.chamber(
                sheet,
                i,
                name,
                i % self.across * cell,
                2 + i // self.across * tall,
                cell if i % self.across < self.across - 1 else wide - cell * (self.across - 1),
                tall,
            )
        self.bench(sheet, 0, h - bench - 1, wide, bench)
        if paper:
            self.printer(sheet, w - paper, 2, paper, h - 3)
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("Space", "run all", "run"),
                ("p", "stop" if self.running else "soak", "soak"),
                ("Enter", "look closer", "look"),
                ("Tab", "bench", "swap"),
                ("e", "save printout", "save"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def chamber(self, sheet, i, name, x, y, width, height):
        ink = sheet.ink
        rows = self.results.get(name) if i < self.shown or self.running and self.goal > 1 else None
        good = outcome(name, rows) if rows else None
        tone = ink.ok if good else ink.bad if good is False else ink.warn if self.running else ink.line
        chosen = self.where == "chambers" and i == self.at
        sheet.box(
            x,
            y,
            width,
            height,
            f"{i + 1} {name}",
            ink.accent if chosen else ink.line,
            back=ink.tint(ink.accent, 0.10) if chosen else None,
            name=ink.text if chosen else ink.dim,
            bold=chosen,
        )
        sheet.hit(x, y, width, height, lambda: self.pick(i))
        stacked = height >= 12 and width < 34
        drawn = stacked or height >= 7 and width >= 24
        if drawn:
            fx, fy = (x + (width - 7) // 2, y + (height - 9) // 2) if stacked else (x + 3, y + (height - 5) // 2)
            level = 3 if good is not None else 0
            if self.running or self.results and good is None:
                level = 1 + int(self.clock_run * 5 + i) % 3
            for row, line in enumerate(FLASK):
                sheet.put(fx, fy + row, line, ink.dim)
                inside = INSIDE[row]
                if inside and 4 - row <= level:
                    bubble = int(self.clock_run * 6 + i * 3 + row * 2)
                    sheet.put(
                        fx + inside[0],
                        fy + row,
                        "".join("°" if (bubble + column) % 5 == 0 else "▒" for column in range(inside[1])),
                        tone,
                    )
        tx, ty = (x + 2, fy + 6) if stacked else (x + 12, y + (height - 3) // 2) if drawn else (x + 2, y + 1)
        room = x + width - tx - 2
        state = "HELD" if good else "FAILED" if good is False else "…" if self.running or self.results else "waiting"
        sheet.put(tx, ty, state, tone if rows or self.running else ink.faint, bold=True)
        if rows:
            label, value = KNOWN[name][2][0], dict(rows).get(KNOWN[name][2][0], "?")
            sheet.put(tx, ty + 1, value, ink.text, limit=room)
            if height >= 6:
                sheet.put(tx, ty + 2, label.lower(), ink.faint, limit=room)
        elif height >= 5:
            for row, line in enumerate(wrap(KNOWN[name][1], room)[: max(1, y + height - ty - 2)]):
                sheet.put(tx, ty + 1 + row, line, ink.faint)

    def bench(self, sheet, x, y, width, height):
        ink, active = sheet.ink, self.where == "bench"
        rows = self.verdict()
        blocked = rows[-1][1] == "Blocked"
        sheet.box(x, y, width, height, "Role bench", ink.accent if active else ink.line, name=ink.text if active else ink.dim)
        sheet.hit(x, y, width, height, lambda: setattr(self, "where", "bench") or self.changed())
        left, right = x + 14, x + width - 27
        for i, (words, name) in enumerate(BENCH):
            row = y + 2 + i * (2 if height >= 9 else 1)
            chosen = active and i == self.part
            owner = name == "target" and self.owner
            sheet.put(x + 2, row, words, ink.accent if chosen else ink.text, bold=chosen)
            sheet.across(left, row, right - left, ink.line)
            for mark in range(0, 251, 50):
                sheet.put(left + mark * (right - left - 1) // 250, row, sheet.frame[10], ink.line)
            spot = left + self.roles[name] * (right - left - 1) // 250
            tone = {"actor": ink.accent, "target": ink.second, "bot": ink.ok}[name]
            sheet.put(spot, row, "◆", tone, bold=True)
            sheet.put(right + 1, row, "owner" if owner else self.roles[name], tone)
            sheet.hit(left, row, right - left, 1, _Slide(self, name, i, left, right))
        vx = right + 8
        sheet.put(vx, y + 2, "BLOCKED" if blocked else "ALLOWED", ink.bad if blocked else ink.ok, bold=True)
        sheet.put(vx, y + 3, "The bot refuses" if blocked else "Within hierarchy", ink.dim, limit=x + width - vx - 1)
        sheet.put(
            vx,
            y + 5 if height >= 8 else y + 4,
            "x: owner " + ("on" if self.owner else "off"),
            ink.faint,
            limit=x + width - vx - 1,
        )

    def clicked(self, what, event):
        if isinstance(what, _Slide):
            self.part, self.where = what.part, "bench"
            self.roles[what.name] = max(0, min(250, round((event.x - what.left) * 250 / max(1, what.right - what.left - 1))))
            self.changed()

    def scrolled(self, by, event):
        self.action_move(0, by)

    def printer(self, sheet, x, y, width, height):
        ink = sheet.ink
        page, words = (ink.text, ink.bg) if ink.dark else (ink.raised, ink.text)
        sheet.fill(x, y, width, 2, ink.raised, " ")
        sheet.put(x + 2, y, "PRINTER", ink.dim, ink.raised)
        sheet.put(x + width - 3, y, "●", ink.warn if self.running else ink.ok, ink.raised)
        sheet.put(x + 1, y + 1, "▄" * (width - 2), ink.bg, ink.raised)
        room = height - 4
        lines = self.paper[-room:]
        sheet.fill(x + 2, y + 2, width - 4, len(lines) + 1, page, " ")
        for i, line in enumerate(reversed(lines)):
            row = y + 2 + i
            bad = "FAIL" in line or "STOPPED" in line
            sheet.put(x + 2, row, "◦" if row % 2 else " ", words, page)
            sheet.put(x + 4, row, cut(line, width - 9), words, page, bold=bad or line.startswith("ACTUALIC"))
        sheet.put(x + 2, y + 2 + len(lines), "".join("▽△"[i % 2] for i in range(width - 4)), ink.bg, page)


class _Slide:
    def __init__(self, app, name, part, left, right):
        self.app, self.name, self.part, self.left, self.right = app, name, part, left, right
