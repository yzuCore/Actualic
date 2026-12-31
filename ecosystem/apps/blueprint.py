from collections import Counter
import csv
from datetime import datetime
import io
from pathlib import Path

from textual.binding import Binding

from ecosystem.blueprint import blueprint
from ecosystem.studio.rooms.blueprint import import_cycle

from .kit import Ask, StudioApp, Viewer
from .prefs import OFF_ON, ON_OFF, Option
from .sheet import cut

SHEETS = ("Module", "Hot spots", "Loops", "Changes")
MEASURES = (("used", "used by"), ("uses", "imports"), ("commands", "commands"), ("tests", "test files"), ("tables", "tables"))


def loops(modules):
    found = {}
    for name in modules:
        ring = import_cycle(modules, name)
        if ring:
            found.setdefault(frozenset(ring), ring)
    return sorted(found.values(), key=lambda ring: (len(ring), ring))


class Blueprint(StudioApp):
    key = "blueprint"
    ABOUT = (
        "How the bot fits together, read from its source without running it. The module in the middle is wired to what "
        "uses it on the left and what it imports on the right."
    )
    OWN = (
        Option("paper", "Paper", (("grid", "squared"), ("dots", "dotted"), ("plain", "plain")), "What the drawing is on."),
        Option("tests", "Draw tests", OFF_ON, "Include test files among the modules that use this one."),
        Option("near", "Order wires by", (("name", "name"), ("busy", "how much they're used")), "Which neighbour comes first."),
        Option("refs", "Edge references", ON_OFF, "The letters and numbers around the border."),
        Option("measure", "Hot spots count", MEASURES, "What the Hot spots sheet ranks modules by."),
    )
    GUIDE = (
        (
            "The drawing",
            (
                ("← →", "Cross between what uses it and what it imports"),
                ("↑ ↓", "Choose a wire"),
                ("Enter", "Follow it: that module becomes the drawing"),
                ("Backspace", "Go back"),
                ("v", "Read this module's source"),
                ("m", "Go to a random module"),
            ),
        ),
        (
            "Sheets",
            (
                ("Tab", "Module, hot spots, loops and changes"),
                ("h", "What hot spots counts"),
                ("c", "Compare with a Git branch, tag or commit"),
                ("e", "Save the whole parts list as CSV"),
            ),
        ),
    )
    BINDINGS = [
        Binding("up", "move(-1)", show=False),
        Binding("down", "move(1)", show=False),
        Binding("pageup", "move(-10)", show=False),
        Binding("pagedown", "move(10)", show=False),
        Binding("left", "side(0)", show=False),
        Binding("right", "side(1)", show=False),
        Binding("enter", "follow", show=False),
        Binding("backspace", "retrace", show=False),
        Binding("tab", "sheet(1)", show=False, priority=True),
        Binding("shift+tab", "sheet(-1)", show=False, priority=True),
        Binding("v", "source", show=False),
        Binding("m", "random", show=False),
        Binding("h", "measure", show=False),
        Binding("c", "compare", show=False),
        Binding("e", "save", show=False),
    ]

    def __init__(self, root, compare=None, index=None, **kwargs):
        super().__init__(**{**kwargs, "sources": None, "source": "this checkout"})
        self.root, self.against = Path(root), compare
        self.state, self.source = "file", Path(root).name
        self.modules, self.changes, self.lines = {}, [], {}
        self.module, self.trail, self.sheet_at = "bot", [], 0
        self.side, self.at, self.top = 1, [0, 0], [0, 0]
        self.row = 0
        self.drawn_at = 0.0
        self.problem = ""
        if index:
            self.arrived((index, {}))

    def start(self):
        if self.modules:
            return

        def work():
            index = blueprint(self.root, self.against)
            lines = {}
            for name, item in index["modules"].items():
                with (self.root / item["path"]).open("rb") as stream:
                    lines[name] = sum(1 for _ in stream)
            return index, lines

        self.fetch("reading the source", work, self.arrived, self.failed)

    def failed(self, error):
        self.problem = str(error)
        self.state, self.source = "waiting", self.problem
        self.say(self.problem, "bad", 8)

    def arrived(self, answer):
        index, self.lines = answer
        self.modules, self.changes = index["modules"], index["changes"]
        self.rings = loops(self.modules)
        if self.module not in self.modules:
            self.module = next(iter(self.modules))
        self.drawn_at = self.clock_run
        if self.against:
            self.sheet_at = 3

    def facts(self):
        if not self.modules:
            return [("off", self.busy or "source not read yet")]
        commands = sum(len(item["commands"]) for item in self.modules.values())
        return [
            ("ok", f"{len(self.modules):,} modules, {sum(self.lines.values()):,} lines"),
            ("ok", f"{commands:,} commands placed"),
            ("ok", "no import loops") if not self.rings else ("bad", f"{len(self.rings)} import loops"),
        ]

    def neighbours(self):
        item = self.modules[self.module]
        users = [*item["usedBy"], *(item["tests"] if self.pref("tests") else [])]
        uses = list(item["imports"])
        if self.pref("near") == "busy":
            for names in (users, uses):
                names.sort(key=lambda name: (-len(self.modules[name]["usedBy"]), name))
        return users, uses

    def visit(self, name, remember=True):
        if name == self.module or name not in self.modules:
            self.sheet_at = 0
            return self.changed()
        if remember:
            self.trail = [*self.trail[-60:], self.module]
        self.module, self.sheet_at, self.at, self.top = name, 0, [0, 0], [0, 0]
        self.drawn_at = self.clock_run
        users, uses = self.neighbours()
        self.side = 1 if uses else 0
        self.changed()

    def rows(self):
        if self.sheet_at == 1:
            return self.hot()
        return self.rings if self.sheet_at == 2 else self.changes

    def hot(self):
        measure = self.pref("measure")
        size = {
            "used": lambda item: len(item["usedBy"]),
            "uses": lambda item: len(item["imports"]),
            "commands": lambda item: len(item["commands"]),
            "tests": lambda item: len(item["tests"]),
            "tables": lambda item: len(item["tables"]) + len(item["tablesUsed"]),
        }[measure]
        rows = [(name, size(item)) for name, item in self.modules.items() if not name.startswith("tests")]
        return sorted((row for row in rows if row[1]), key=lambda row: (-row[1], row[0]))

    def action_move(self, by):
        if not self.modules:
            return
        if self.sheet_at:
            self.row = max(0, min(len(self.rows()) - 1, self.row + by))
        else:
            names = self.neighbours()[self.side]
            if names:
                self.at[self.side] = max(0, min(len(names) - 1, self.at[self.side] + by))
        self.changed()

    def action_side(self, side):
        if self.modules and self.sheet_at == 0 and self.neighbours()[side]:
            self.side = side
        self.changed()

    def action_follow(self):
        if not self.modules:
            return
        if self.sheet_at == 0:
            names = self.neighbours()[self.side]
            if names:
                self.visit(names[min(self.at[self.side], len(names) - 1)])
        elif self.rows():
            row = self.rows()[min(self.row, len(self.rows()) - 1)]
            if self.sheet_at == 3:
                path = row.split("\t")[-1]
                name = next((name for name, item in self.modules.items() if item["path"] == path), None)
                return self.visit(name) if name else self.say("That file isn't one of the bot's modules now.", "warn")
            self.visit(row[0])

    def action_retrace(self):
        if self.trail:
            self.visit(self.trail.pop(), remember=False)
        else:
            self.say("This is where you started.", "warn", 2)

    def action_sheet(self, by):
        self.sheet_at, self.row = (self.sheet_at + by) % len(SHEETS), 0
        self.changed()

    def action_random(self):
        from random import choice

        if self.modules:
            self.visit(choice([name for name in self.modules if not name.startswith("tests")]))

    def action_measure(self):
        option = self.option["measure"]
        self.set_pref(option, option.step(self.pref("measure"), 1))
        self.sheet_at, self.row = 1, 0
        self.changed()

    def action_source(self, line=1):
        if self.modules:
            path = self.modules[self.module]["path"]
            text = (self.root / path).read_text(encoding="utf-8", errors="replace")
            self.push_screen(Viewer(path, text, path, line))

    def action_compare(self):
        def done(name):
            if name:
                self.against, self.modules = name.strip(), {}
                self.start()

        self.push_screen(Ask("Compare with", "A Git branch, tag or commit, such as main or v2026.12.31.1."), done)

    def action_save(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["module", "path", "lines", "used by", "imports", "commands", "tests", "tables"])
        for name, item in self.modules.items():
            writer.writerow(
                [
                    name,
                    item["path"],
                    self.lines.get(name, ""),
                    len(item["usedBy"]),
                    len(item["imports"]),
                    len(item["commands"]),
                    len(item["tests"]),
                    " ".join(item["tables"]),
                ]
            )
        self.save_text(f"parts-list-{datetime.now():%Y%m%d}.csv", out.getvalue(), "The parts list")

    def things(self):
        rows = []
        for name, item in self.modules.items():
            rows.append((name, f"{self.lines.get(name, 0):,} lines", lambda name=name: self.visit(name)))
            rows += [
                (f".{command}", name, lambda name=name, line=line: (self.visit(name), self.action_source(line)))
                for command, line in item["commands"].items()
            ]
            rows += [(table, f"table in {name}", lambda name=name: self.visit(name)) for table in item["tables"]]
        return rows

    def step(self):
        self.moving = self.clock_run - self.drawn_at < 0.9
        super().step()

    def draw(self, sheet):
        if self.too_small(sheet, 60, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        paper = self.pref("paper")
        if paper != "plain":
            faint = ink.tint(ink.accent, 0.20)
            for y in range(h - 1):
                if paper == "dots":
                    if y % 2 == 0:
                        sheet.put(0, y, ("·   " * (w // 4 + 1))[:w], faint)
                else:
                    line = "┼───────" if y % 4 == 0 else "│       "
                    sheet.put(0, y, (line * (w // 8 + 1))[:w], ink.tint(ink.accent, 0.13))
        sheet.box(1, 0, w - 2, h - 1, fore=ink.edge)
        if self.pref("refs"):
            for i in range(8):
                x = 1 + (2 * i + 1) * (w - 2) // 16
                sheet.put(x, 0, f" {i + 1} ", ink.dim)
            for i in range(6):
                sheet.put(1, (2 * i + 1) * (h - 1) // 12, "ABCDEF"[i], ink.dim)
        block = 7 if h >= 30 else 5
        if not self.modules:
            sheet.middle(2, w - 4, h // 2, self.problem or "Reading the source…", ink.bad if self.problem else ink.text)
        else:
            (self.module_sheet, self.hot_sheet, self.loop_sheet, self.change_sheet)[self.sheet_at](
                sheet, 3, 1, w - 6, h - block - 2
            )
        self.title_block(sheet, 1, h - 1 - block, w - 2, block)
        self.keys(
            sheet,
            2,
            h - 1,
            (
                ("Enter", "follow", "follow"),
                ("⌫", "back", "retrace"),
                ("v", "source", "source"),
                ("Tab", SHEETS[(self.sheet_at + 1) % 4].lower(), "sheet(1)"),
                ("f", "find", "find"),
                ("c", "compare", "compare"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def title_block(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.fill(x + 1, y + 1, width - 2, height - 2, ink.panel, " ")
        sheet.across(x, y, width, ink.edge)
        sheet.put(x, y, sheet.frame[6], ink.edge)
        sheet.put(x + width - 1, y, sheet.frame[7], ink.edge)
        item = self.modules.get(self.module)
        cells = [("DRAWING", self.module if item else "none"), ("PATH", item["path"] if item else "")]
        if item:
            cells += [
                ("LINES", f"{self.lines.get(self.module, 0):,}"),
                ("COMMANDS", str(len(item["commands"]))),
                ("TESTS", str(len(item["tests"]))),
                ("TABLES", str(len(item["tables"]) + len(item["tablesUsed"]))),
            ]
        widths = [max(18, width * 24 // 100), max(20, width * 30 // 100), 9, 10, 7, 8]
        left = x + 1
        for (label, value), wide in zip(cells, widths):
            if left + wide > x + width - 14:
                break
            sheet.put(left + 1, y + 1, label, ink.faint)
            sheet.put(left + 1, y + 2, value, ink.text, bold=label == "DRAWING", limit=wide - 2)
            left += wide
            sheet.put(left, y, sheet.frame[8], ink.edge)
            sheet.down(left, y + 1, 2, ink.edge)
            left += 1
        sheet.right(x + width - 2, y + 1, self.time_now(), ink.dim)
        sheet.right(x + width - 2, y + 2, "BLUEPRINT", ink.accent, bold=True)
        row = y + 3 if height < 7 else y + 4
        if height >= 7:
            sheet.across(x + 1, y + 3, width - 2, ink.edge)
        x = x + 2
        for i, name in enumerate(SHEETS):
            words = f" {name} "
            back = ink.tint(ink.accent, 0.35) if i == self.sheet_at else None
            sheet.put(x, row, words, ink.text if i == self.sheet_at else ink.dim, back, bold=i == self.sheet_at)
            sheet.hit(x, row, len(words), 1, lambda i=i: (setattr(self, "sheet_at", i), setattr(self, "row", 0), self.changed()))
            x += len(words) + 1
        words, tone = self.badge()
        sheet.right(width - 1, row, cut(words, max(0, width - x - 3)), tone)
        if height >= 7 and item:
            names = "  ".join(f".{name}" for name in item["commands"]) or "This module has no commands of its own."
            sheet.put(3, row + 1, names, ink.dim, limit=width - 5)

    def module_sheet(self, sheet, x, y, width, height):
        ink, item = sheet.ink, self.modules[self.module]
        users, uses = self.neighbours()
        wide = min(34, (width - 26) // 2 - 4)
        middle, mid_wide = x + width // 2, min(30, max(20, len(self.module) + 6), width - 2 * wide - 8)
        cx, cy = middle - mid_wide // 2, y + height // 2 - 3
        grown = min(1.0, (self.clock_run - self.drawn_at) / 0.5) if self.moving else 1.0
        for side, names, title in ((0, users, "USED BY"), (1, uses, "IMPORTS")):
            left = x + 1 if side == 0 else x + width - wide - 1
            room = height - 5
            self.at[side] = min(self.at[side], max(0, len(names) - 1))
            at = self.at[side]
            self.top[side] = top = max(0, min(max(self.top[side], at - room + 1), at, max(0, len(names) - room)))
            shown = names[top : top + room]
            begin = y + 3 + max(0, (room - len(shown)) // 2)
            sheet.put(left, y + 1, f"{title}  {len(names)}", ink.second, bold=True)
            if not names:
                sheet.put(left, y + height // 2, "nothing" if side else "nothing imports it", ink.faint)
            for i, name in enumerate(shown):
                row, chosen = begin + i, side == self.side and top + i == at
                port = cy + 2 + (i % 3)
                bend = left + wide + 2 + i % 3 if side == 0 else left - 3 - i % 3
                if chosen or not (self.side == side):
                    tone = ink.accent if chosen else ink.edge
                else:
                    tone = ink.edge
                if grown >= 1 or i < len(shown) * grown:
                    if side == 0:
                        sheet.wire(left + min(wide, len(name) + 1), row, cx - 1, port, tone, bend)
                    else:
                        sheet.wire(cx + mid_wide, port, left - 1, row, tone, bend)
            for i, name in enumerate(shown):
                row, chosen = begin + i, side == self.side and top + i == at
                if chosen:
                    port, bend = cy + 2 + i % 3, left + wide + 2 + i % 3 if side == 0 else left - 3 - i % 3
                    if side == 0:
                        sheet.wire(left + min(wide, len(name) + 1), row, cx - 1, port, ink.accent, bend)
                    else:
                        sheet.wire(cx + mid_wide, port, left - 1, row, ink.accent, bend)
                back = ink.tint(ink.accent, 0.38) if chosen else ink.bg
                sheet.put(
                    left, row, cut(name, wide), ink.text if chosen or not name.startswith("tests") else ink.dim, back, bold=chosen
                )
                sheet.hit(left, row, wide, 1, lambda side=side, i=top + i: self.press(side, i))
            if len(names) > room:
                sheet.put(left, y + height - 1, f"{top + 1}–{top + len(shown)} of {len(names)}", ink.faint, ink.bg)
        sheet.box(cx, cy, mid_wide, 7, fore=ink.accent, back=ink.panel)
        sheet.middle(cx + 1, mid_wide - 2, cy + 2, self.module.split(".")[-1], ink.text, bold=True)
        sheet.middle(cx + 1, mid_wide - 2, cy + 3, ".".join(self.module.split(".")[:-1]) or "the bot itself", ink.dim)
        sheet.middle(cx + 1, mid_wide - 2, cy + 4, f"{self.lines.get(self.module, 0):,} lines", ink.dim)
        sheet.hit(cx, cy, mid_wide, 7, self.action_source)
        sheet.put(cx, cy + 8, "├" + "─" * (mid_wide - 2) + "┤", ink.dim)
        tables = item["tables"] + item["tablesUsed"]
        note = f" {len(tables)} table{'s' * (len(tables) != 1)} " if tables else " no tables "
        sheet.middle(cx, mid_wide, cy + 8, note, ink.dim, ink.bg)
        for i, table in enumerate(tables[: max(0, y + height - cy - 11)]):
            sheet.middle(cx - 4, mid_wide + 8, cy + 9 + i, table, ink.second if table in item["tables"] else ink.faint, ink.bg)

    def press(self, side, i):
        if self.side == side and self.at[side] == i:
            return self.action_follow()
        self.side, self.at[side] = side, i
        self.changed()

    def listing(self, sheet, x, y, width, height, rows, write, empty):
        ink = sheet.ink
        if not rows:
            sheet.middle(x, width, y + height // 2, empty, ink.ok)
            return
        room = height - 4
        self.row = min(self.row, len(rows) - 1)
        first = max(0, min(self.row - room // 2, len(rows) - room))
        for i, row in enumerate(rows[first : first + room]):
            at, chosen = y + 3 + i, first + i == self.row
            sheet.fill(x + 1, at, width - 2, 1, ink.tint(ink.accent, 0.30) if chosen else ink.bg, " ")
            write(at, row, chosen, first + i)
            sheet.hit(x, at, width, 1, lambda i=first + i: self.choose(i))

    def choose(self, i):
        if self.row == i:
            return self.action_follow()
        self.row = i
        self.changed()

    def hot_sheet(self, sheet, x, y, width, height):
        ink, rows = sheet.ink, self.hot()
        words = dict(MEASURES)[self.pref("measure")]
        sheet.put(x + 2, y + 1, f"HOT SPOTS  by {words}", ink.second, bold=True)
        sheet.put(x + 26 + len(words), y + 1, "h counts something else", ink.faint)
        peak = rows[0][1] if rows else 1

        def write(at, row, chosen, i):
            sheet.right(x + 6, at, i + 1, ink.faint)
            sheet.put(x + 8, at, row[0], ink.text, bold=chosen, limit=36)
            sheet.right(x + 50, at, row[1], ink.accent)
            sheet.bar(x + 52, at, max(4, width - 55), row[1], peak, ink.accent, ink.tint(ink.accent, 0.2))

        self.listing(sheet, x, y, width, height, rows, write, "Nothing to count.")

    def loop_sheet(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.put(x + 2, y + 1, f"IMPORT LOOPS  {len(self.rings)}", ink.second, bold=True)

        def write(at, ring, chosen, i):
            sheet.put(x + 3, at, " → ".join(ring), ink.text if chosen else ink.dim, limit=width - 6)

        self.listing(sheet, x, y, width, height, self.rings, write, "No module imports itself through another.")

    def change_sheet(self, sheet, x, y, width, height):
        ink = sheet.ink
        kinds = Counter(row[:1] for row in self.changes)
        title = f"CHANGES since {self.against}" if self.against else "CHANGES"
        sheet.put(x + 2, y + 1, title, ink.second, bold=True)
        if self.against:
            sheet.put(x + 5 + len(title), y + 1, f"{kinds['A']} added, {kinds['M']} changed, {kinds['D']} removed", ink.dim)

        def write(at, row, chosen, i):
            kind, path = row[:1], row.split("\t")[-1]
            tone, mark = {"A": (ink.ok, "+"), "D": (ink.bad, "−")}.get(kind, (ink.warn, "~"))
            sheet.put(x + 3, at, mark, tone, bold=True)
            sheet.put(x + 5, at, path, ink.text, limit=width - 8)

        self.listing(
            sheet,
            x,
            y,
            width,
            height,
            self.changes,
            write,
            "Nothing has changed." if self.against else "Press c to compare with a branch, tag or commit.",
        )

    def scrolled(self, by, event):
        self.action_move(by * 2 if self.sheet_at else by)


__all__ = ["Blueprint", "loops"]
