from difflib import unified_diff
from math import ceil
from pathlib import Path

from textual.binding import Binding

from ecosystem import museum
from ecosystem.studio.style import plural

from .kit import Card, Find, StudioApp, Viewer
from .prefs import OFF_ON, Option
from .sheet import cut

ROOMS = ("Gallery", "Growth", "Catalogue")
MEASURES = (("commands", "commands"), ("lines", "lines of code"), ("files", "files"))
FRAMES = {"gilt": "╔╗╚╝═║", "plain": "┌┐└┘─│", "heavy": "┏┓┗┛━┃"}


def size_of(version, measure):
    return {"commands": len(version.commands), "lines": version.lines, "files": len(version.files)}[measure]


class ExhibitCard(Card):
    wide, tall = 110, 40
    note = "Tab changes list   Enter reads a file   d what changed in it   Esc closes"

    def __init__(self, version, before):
        super().__init__()
        self.heading, self.version, self.before = version.title, version, before
        self.list, self.at = 0, 0
        change = (
            museum.compare(before, version)
            if before
            else {
                "added": sorted(version.commands),
                "removed": [],
                "files_added": [],
                "files_removed": [],
                "lines": version.lines,
            }
        )
        self.change = change
        old = before.files if before else {}
        self.lists = [
            (
                "Files",
                [
                    (name, f"{lines:,}", "+" if name not in old else "~" if old[name] != lines else " ")
                    for name, lines in version.files.items()
                ],
            ),
            ("New commands", [(f".{name}", "", "+") for name in change["added"]]),
            ("Gone", [(f".{name}", "", "−") for name in change["removed"]]),
        ]

    def body(self, sheet):
        ink, version = sheet.ink, self.version
        sheet.put(3, 2, f"{version.when:%d %B %Y}", ink.accent, bold=True)
        sheet.put(
            3,
            3,
            f"{plural(version.lines, 'line')} in {plural(len(version.files), 'file')}, "
            f"{plural(len(version.commands), 'command')}",
            ink.text,
            limit=sheet.width - 6,
        )
        sheet.put(
            3,
            4,
            f"Found in {version.place}" + (f" and {len(version.also)} more" if version.also else ""),
            ink.dim,
            limit=sheet.width - 6,
        )
        if self.before:
            lines = self.change["lines"]
            sheet.put(
                3,
                5,
                f"{'+' if lines >= 0 else '−'}{abs(lines):,} lines since {self.before.title}",
                ink.dim,
                limit=sheet.width - 6,
            )
        x = 3
        for i, (name, rows) in enumerate(self.lists):
            words = f" {name} {len(rows)} "
            on = i == self.list
            sheet.put(x, 7, words, ink.text if on else ink.dim, ink.tint(ink.accent, 0.35) if on else None, bold=on)
            sheet.hit(x, 7, len(words), 1, lambda i=i: self.turn(i))
            x += len(words) + 1
        rows, room = self.lists[self.list][1], sheet.height - 11
        self.at = max(0, min(self.at, len(rows) - 1))
        first = max(0, min(self.at - room // 2, len(rows) - room))
        for y, (name, detail, mark) in enumerate(rows[first : first + room], 9):
            i = first + y - 9
            if i == self.at:
                sheet.fill(2, y, sheet.width - 4, 1, ink.tint(ink.accent, 0.28))
            sheet.put(3, y, mark, {"+": ink.ok, "−": ink.bad, "~": ink.warn}.get(mark, ink.dim))
            sheet.put(5, y, name, ink.text, limit=sheet.width - 18)
            sheet.right(sheet.width - 4, y, detail, ink.dim)
            sheet.hit(2, y, sheet.width - 4, 1, lambda i=i: self.pick(i))
        if not rows:
            sheet.put(5, 9, "None.", ink.dim)

    def turn(self, i):
        self.list, self.at = i % 3, 0
        self.paint()

    def pick(self, i):
        if i == self.at and self.list == 0:
            self.read(False)
        self.at = i
        self.paint()

    def on_key(self, event):
        steps = {"up": -1, "down": 1, "pageup": -10, "pagedown": 10, "home": -(10**6), "end": 10**6}
        if event.key in steps:
            self.at += steps[event.key]
            self.paint()
        elif event.key in ("tab", "right", "left", "shift+tab"):
            event.stop()
            event.prevent_default()
            self.turn(self.list + (1 if event.key in ("tab", "right") else -1))
        elif event.key in ("enter", "d") and self.list == 0:
            self.read(event.key == "d")

    def read(self, changes):
        rows = self.lists[0][1]
        if not rows:
            return
        name = rows[min(self.at, len(rows) - 1)][0]
        try:
            text = self.version.text(name)
            if changes:
                old = self.before.text(name) if self.before and name in self.before.files else ""
                lines = unified_diff(
                    old.splitlines(),
                    text.splitlines(),
                    self.before.title if self.before else "nothing",
                    self.version.title,
                    lineterm="",
                )
                text = "\n".join(lines) or "This file is the same in both."
        except (OSError, ValueError, KeyError) as error:
            return self.app.say(str(error), "bad")
        self.app.push_screen(
            Viewer(f"{self.version.title}: {name}", text, "change.diff" if changes else name, numbers=not changes)
        )

    def scrolled(self, by, event):
        self.at += by
        self.paint()


class Museum(StudioApp):
    key = "museum"
    READS = "A ZIP of an old version. It's read in memory and never unpacked or run."
    ABOUT = (
        "Every old version of the bot near this checkout: Git tags, folders and ZIPs. Nothing here is run, and anything "
        "that looks like a password or key is blanked before it's shown."
    )
    OWN = (
        Option(
            "frame", "Picture frames", (("gilt", "gilt"), ("plain", "plain"), ("heavy", "heavy")), "What the exhibits hang in."
        ),
        Option(
            "partial", "Partial copies", (("show", "on the wall"), ("hide", "in storage")), "Versions with some files missing."
        ),
        Option("measure", "Growth counts", MEASURES, "What the growth room measures."),
        Option("lamps", "Lamps", (("all", "all lit"), ("near", "only near you")), "How the gallery is lit."),
        Option("newest", "Start at the newest", OFF_ON, "Otherwise the visit starts at the beginning."),
    )
    GUIDE = (
        (
            "The gallery",
            (
                ("← →", "Walk to the next exhibit"),
                ("Home End", "The first or last"),
                ("Enter", "Look closer: files, new commands and changes"),
                ("c", "Mark one, then press c at another to compare them"),
            ),
        ),
        (
            "Around",
            (
                ("Tab", "Gallery, growth and catalogue"),
                ("m", "What the growth room measures"),
                ("/", "Find a version, or when a command first appeared"),
                ("o", "Bring in another ZIP"),
                ("r", "Look for versions again"),
            ),
        ),
    )
    BINDINGS = [
        Binding("left,up", "walk(-1)", show=False),
        Binding("right,down", "walk(1)", show=False),
        Binding("pageup", "walk(-10)", show=False),
        Binding("pagedown", "walk(10)", show=False),
        Binding("home", "walk(-99999)", show=False),
        Binding("end", "walk(99999)", show=False),
        Binding("enter", "look", show=False),
        Binding("tab", "room(1)", show=False, priority=True),
        Binding("shift+tab", "room(-1)", show=False, priority=True),
        Binding("c", "compare", show=False),
        Binding("m", "measure", show=False),
        Binding("r", "fresh", show=False),
    ]

    def __init__(self, versions=(), root=None, **kwargs):
        super().__init__(**kwargs)
        self.root, self.room, self.marked, self.unreadable = root, 0, None, []
        self.place = 0.0
        self.collection = list(versions)
        self.at = max(0, len(self.versions) - 1) if self.pref("newest") else 0
        self.place = float(self.at)

    @property
    def versions(self):
        return [version for version in self.collection if self.pref("partial") == "show" or not version.partial]

    def preferred(self, key):
        self.at = max(0, min(self.at, len(self.versions) - 1))
        super().preferred(key)

    def facts(self):
        if not self.collection:
            return [("off", self.busy or "the walls are bare")]
        return [
            ("ok", f"{len(self.collection)} versions on the walls"),
            ("ok", "keys and passwords blanked"),
            ("ok", "nothing here is ever run"),
        ]

    def start(self):
        if self.sources is None or self.collection:
            return
        root = self.root or self.sources.root

        def report(number, count, place):
            if not self.is_running:
                raise InterruptedError("The Museum was closed.")
            self.tell(f"hanging {number} of {count}: {place}")

        def found(versions):
            if self.is_running:
                self.call_from_thread(self.hang, versions)

        self.fetch("looking for old versions", lambda: museum.collect(museum.shelves(root), report, found), self.arrived)

    def hang(self, versions):
        watched = self.versions[self.at] if self.versions else None
        newest = not self.versions or self.at == len(self.versions) - 1
        self.collection = versions
        self.state, self.source = "live", f"{plural(len(versions), 'version')} near this checkout"
        self.at = max(0, len(self.versions) - 1) if self.pref("newest") and newest else (
            self.versions.index(watched) if watched in self.versions else 0
        )
        self.place = float(self.at)
        self.changed()

    def arrived(self, answer):
        versions, self.unreadable = answer
        self.hang(versions)
        if self.unreadable:
            self.say(f"{plural(len(self.unreadable), 'place')} couldn't be read.", "warn")
        elif not versions:
            self.state, self.source = "waiting", "no old versions near this checkout"

    def action_fresh(self):
        if self.sources is None:
            return self.say("Start without --sample to look on this PC.", "warn")
        self.collection = []
        self.start()

    def opened(self, path):
        found, _ = museum.collect([(Path(path).name, museum.ZipShelf(Path(path)), None)])
        if not found:
            raise ValueError("There's no version of the bot in that ZIP.")
        self.collection = sorted([*self.collection, *found], key=lambda version: version.when)
        self.at = self.versions.index(found[0]) if found[0] in self.versions else 0

    def action_walk(self, by):
        self.at = max(0, min(len(self.versions) - 1, self.at + by))
        if self.still or self.pref("motion") == "still":
            self.place = float(self.at)
        self.changed()

    def go(self, version):
        if version in self.versions:
            self.at, self.room = self.versions.index(version), 0
            self.action_walk(0)

    def pick(self, i):
        if i == self.at:
            return self.action_look()
        self.at = i
        self.action_walk(0)

    def action_look(self):
        if self.versions:
            version = self.versions[self.at]
            self.push_screen(ExhibitCard(version, museum.previous(self.versions, version)))

    def action_room(self, by):
        self.room = (self.room + by) % 3
        self.changed()

    def action_measure(self):
        option = self.option["measure"]
        self.room = 1
        self.set_pref(option, option.step(self.pref("measure"), 1))

    def action_compare(self):
        if not self.versions:
            return
        version = self.versions[self.at]
        if self.marked is None or self.marked not in self.versions or self.marked is version:
            self.marked = version
            return self.say(f"{version.title} is marked. Walk to another and press c.")
        old, new = sorted((self.marked, version), key=self.versions.index)
        self.marked = None
        self.push_screen(ExhibitCard(new, old))

    def things(self):
        rows = [
            (version.title, f"{version.when:%d %b %Y}", lambda version=version: self.go(version)) for version in self.versions
        ]
        first = {}
        for version in self.versions:
            for name in version.commands:
                first.setdefault(name, version)
        return rows + [
            (f".{name}", f"first in {version.title}", lambda version=version: self.go(version))
            for name, version in sorted(first.items())
        ]

    def step(self):
        away = self.at - self.place
        self.moving = abs(away) > 0.01
        if self.moving:
            self.place += away * 0.28 if abs(away) < 8 else away - (6 if away > 0 else -6)
        else:
            self.place = float(self.at)
        super().step()

    def draw(self, sheet):
        if self.too_small(sheet, 60, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        sheet.put(2, 0, "THE MUSEUM", ink.accent, bold=True)
        x = 16
        for i, name in enumerate(ROOMS):
            sheet.put(x, 0, name, ink.text if i == self.room else ink.dim, bold=i == self.room)
            sheet.hit(x, 0, len(name), 1, lambda i=i: (setattr(self, "room", i), self.changed()))
            x += len(name) + 2
        words, tone = self.badge()
        clock = self.time_now()
        sheet.right(w - 2, 0, clock, ink.dim)
        sheet.right(w - len(clock) - 4, 0, cut(words, max(0, w - len(clock) - x - 6)), tone)
        if not self.versions:
            self.wall(sheet, 0, 1, w, h - 2)
            sheet.middle(0, w, h // 2 - 2, self.busy or "The walls are bare.", ink.text, bold=True)
            sheet.middle(
                0, w, h // 2, "" if self.busy else "r looks for old versions near this checkout, o brings in a ZIP", ink.dim
            )
        else:
            (self.gallery, self.growth, self.catalogue)[self.room](sheet, 0, 1, w, h - 2)
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("← →", "walk", "walk(1)"),
                ("Enter", "look closer", "look"),
                ("c", "compare", "compare"),
                ("Tab", ROOMS[(self.room + 1) % 3].lower(), "room(1)"),
                ("f", "find", "find"),
                ("o", "add a ZIP", "open_file"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def wall(self, sheet, x, y, width, height):
        ink = sheet.ink
        floor = max(3, height // 5)
        paper = ink.tint(ink.second, 0.07)
        shift = round(self.place * 40)
        sheet.fill(x, y, width, height - floor, paper, " ")
        for row in range(y + 2, y + height - floor - 1, 3):
            for column in range(-(shift + row * 3) % 10, width, 10):
                sheet.put(x + column, row, "⁘", ink.tint(ink.second, 0.20), paper)
        sheet.put(x, y, "▔" * width, ink.edge, paper)
        sheet.put(x, y + height - floor, "▀" * width, ink.edge, ink.raised)
        middle = width / 2
        for r in range(1, floor):
            sheet.fill(x, y + height - floor + r, width, 1, ink.raised, " ")
            spread = 6 + r * 5
            offset = (shift * (r + 2) / 3) % spread
            for n in range(-int(middle / spread) - 2, int(middle / spread) + 3):
                sheet.put(int(x + middle + n * spread - offset), y + height - floor + r, "╱" if n < 0 else "╲", ink.line)
        return height - floor

    def gallery(self, sheet, x, y, width, height):
        ink, versions = sheet.ink, self.versions
        tall = self.wall(sheet, x, y, width, height)
        big = min(44, width - 16)
        spacing = big + 6
        near = round(self.place)
        peak = max(len(version.commands) for version in versions) or 1
        for i in sorted(range(max(0, near - 3), min(len(versions), near + 4)), key=lambda i: -abs(i - self.place)):
            away = i - self.place
            left = round(x + width / 2 + away * spacing - big / 2)
            if left + big < x or left > x + width:
                continue
            self.exhibit(sheet, i, versions[i], left, y + 3, big, tall - 8, abs(away) < 0.5, peak)
        feet = y + height - 2
        pose = ("╱ ╲", "│ │")[int(self.place * 5) % 2 if self.moving else 0]
        for r, line in enumerate((" ◯ ", "╱█╲", pose)):
            sheet.put(x + width // 2 - 1, feet - 2 + r, line, ink.text)
        sheet.right(x + width - 2, y + height - 1, f"{self.at + 1} of {len(versions)}", ink.dim, ink.raised)

    def exhibit(self, sheet, i, version, x, y, width, height, near, peak):
        ink = sheet.ink
        lit = near or self.pref("lamps") == "all"
        frame = FRAMES[self.pref("frame")]
        tone = ink.accent if near else ink.edge
        back = ink.tint(ink.accent, 0.12) if near else ink.panel
        if lit:
            sheet.middle(x, width, y - 2, "▂▄▂", ink.warn if near else ink.dim)
            sheet.middle(x, width, y - 1, "╱   ╲", ink.tint(ink.warn, 0.5))
        sheet.fill(x, y, width, height, back, " ")
        sheet.put(x, y, frame[0] + frame[4] * (width - 2) + frame[1], tone, back)
        sheet.put(x, y + height - 1, frame[2] + frame[4] * (width - 2) + frame[3], tone, back)
        for r in range(1, height - 1):
            sheet.put(x, y + r, frame[5], tone, back)
            sheet.put(x + width - 1, y + r, frame[5], tone, back)
        sheet.hit(x, y, width, height + 4, lambda: self.pick(i))
        towers = sorted(version.files.items(), key=lambda row: -row[1])[: width - 6]
        towers.sort()
        most = max((lines for _, lines in towers), default=1) or 1
        room = height - 4
        wide = max(1, min(4, (width - 6) // max(1, len(towers))))
        counts = [lines for _, lines in towers]
        start = x + (width - len(towers) * wide) // 2
        sheet.columns(start, y + 1, room, counts, ink.accent if lit else ink.line, peak=most * 1.05, wide=wide)
        for c, (name, lines) in enumerate(towers):
            for r in range(1, int(lines / most * room)):
                if (sum(map(ord, name)) + r * 7 + c) % 5 == 0:
                    sheet.put(
                        start + c * wide, y + 1 + room - r, "▪", ink.bg if lit else ink.panel, ink.accent if lit else ink.line
                    )
        sheet.middle(x + 1, width - 2, y + height - 3, "─" * min(width - 6, 60), ink.line)
        sheet.middle(
            x + 1, width - 2, y + height - 2, f"{plural(version.lines, 'line')}, {plural(len(version.files), 'file')}", ink.dim
        )
        plaque = min(width - 6, 34)
        left = x + (width - plaque) // 2
        brass = ink.tint(ink.warn, 0.30 if near else 0.14)
        sheet.fill(left, y + height + 1, plaque, 2, brass, " ")
        sheet.middle(
            left,
            plaque,
            y + height + 1,
            cut(version.title + (" (part)" if version.partial else "") + (" ◆" if version is self.marked else ""), plaque - 2),
            ink.text,
            brass,
            bold=True,
        )
        sheet.middle(
            left, plaque, y + height + 2, f"{version.when:%d %b %Y}  {plural(len(version.commands), 'command')}", ink.text, brass
        )

    def growth(self, sheet, x, y, width, height):
        ink, versions, measure = sheet.ink, self.versions, self.pref("measure")
        values = [size_of(version, measure) for version in versions]
        peak = max(values) or 1
        sheet.put(x + 2, y + 1, dict(MEASURES)[measure].upper(), ink.accent, bold=True)
        sheet.put(x + 4 + len(dict(MEASURES)[measure]), y + 1, "m measures something else", ink.faint)
        left, room, tall = x + 10, width - 13, height - 7
        for mark in sorted({round(peak * part / 4) for part in range(1, 5)} - {0}):
            row = y + 3 + round(tall * (1 - mark / peak))
            sheet.right(left - 1, row, f"{mark:,}", ink.faint)
            sheet.put(left, row, "┈" * room, ink.line)
        wide = max(1, min(6, room // len(versions)))
        first = max(0, min(self.at - room // wide // 2, len(versions) - room // wide))
        for i, version in enumerate(versions[first : first + room // wide]):
            n, chosen = first + i, first + i == self.at
            size = values[n] / peak * tall * 8
            place = left + i * wide
            sheet.columns(
                place,
                y + 3,
                tall,
                [values[n]],
                ink.second if chosen else ink.tint(ink.accent, 0.45 if version.partial else 0.85),
                peak=peak,
                wide=max(1, wide - (wide > 2)),
            )
            sheet.hit(place, y + 3, wide, tall, lambda n=n: self.pick(n))
            if chosen:
                sheet.middle(place, max(1, wide - (wide > 2)), y + 2 + tall - ceil(size / 8), "▼", ink.text)
        sheet.across(left, y + 3 + tall, room, ink.edge)
        version = versions[self.at]
        before = museum.previous(versions, version)
        change = values[self.at] - size_of(before, measure) if before else values[self.at]
        since = f"{'+' if change >= 0 else '−'}{abs(change):,} on the one before" if before else "the first one"
        sheet.put(left, y + 4 + tall, f"{version.title}, {version.when:%d %b %Y}", ink.text, bold=True)
        sheet.put(left, y + 5 + tall, f"{values[self.at]:,} {dict(MEASURES)[measure]}, {since}", ink.dim)

    def catalogue(self, sheet, x, y, width, height):
        ink, versions = sheet.ink, self.versions
        for column, words in (
            (2, "VERSION"),
            (26, "DATE"),
            (width - 32, "COMMANDS"),
            (width - 20, "FILES"),
            (width - 9, "LINES"),
        ):
            sheet.put(x + column, y + 1, words, ink.second, bold=True)
        room = height - 4
        first = max(0, min(self.at - room // 2, len(versions) - room))
        for r, version in enumerate(versions[first : first + room]):
            i, row = first + r, y + 3 + r
            if i == self.at:
                sheet.fill(x, row, width, 1, ink.tint(ink.accent, 0.28))
            sheet.put(x + 1, row, "◆" if version is self.marked else " ", ink.warn)
            sheet.put(x + 2, row, version.title, ink.text, bold=i == self.at, limit=22)
            sheet.put(x + 26, row, f"{version.when:%d %b %Y}", ink.dim)
            sheet.put(x + 39, row, version.place, ink.faint, limit=max(0, width - 74))
            sheet.right(x + width - 24, row, f"{len(version.commands):,}", ink.accent)
            sheet.right(x + width - 15, row, f"{len(version.files):,}", ink.text)
            sheet.right(x + width - 4, row, f"{version.lines:,}", ink.text)
            sheet.hit(x, row, width, 1, lambda i=i: self.pick(i))

    def scrolled(self, by, event):
        self.action_walk(by)


__all__ = ["Museum", "Find"]
