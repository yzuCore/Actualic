from collections import deque
import csv
from datetime import datetime
import io
import json
from pathlib import Path
import time

from textual.binding import Binding

from ecosystem.studio.rooms.frequencies import clock, reading, uptime
from ecosystem.workflows import frequencies

from .kit import Card, StudioApp, plain
from .prefs import OFF_ON, Option, numbers
from .sheet import cut

CHANNELS = (("playing", "PLAYING", "", 0), ("cpu", "CPU", "%", 1), ("memory", "MEMORY", " MB", 2), ("deficit", "DROPPED", "", 3))
KEPT = 4000


class NodeCard(Card):
    heading, wide = "The node", 74

    def __init__(self, report):
        super().__init__()
        self.report = report

    def height_wanted(self):
        return 11 + max(len(self.report["plugins"]), len(self.report["sources"]))

    def body(self, sheet):
        ink, report = sheet.ink, self.report
        sheet.put(4, 2, "Lavalink", ink.dim)
        sheet.put(16, 2, report["version"], ink.text, bold=True)
        sheet.put(4, 3, "Lavaplayer", ink.dim)
        sheet.put(16, 3, report["player"], ink.text)
        sheet.put(
            4,
            5,
            report["warning"] or "Both match the versions Actualic is pinned to.",
            ink.warn if report["warning"] else ink.ok,
            limit=sheet.width - 8,
        )
        half = sheet.width // 2
        sheet.put(4, 7, "Plugins", ink.second, bold=True)
        sheet.put(half, 7, "Sources", ink.second, bold=True)
        for i, plugin in enumerate(report["plugins"] or [{"name": "none", "version": ""}]):
            sheet.put(4, 8 + i, f"{plugin['name']} {plugin['version']}", ink.text, limit=half - 6)
        for i, source in enumerate(report["sources"] or ["none"]):
            sheet.put(half, 8 + i, source, ink.text, limit=half - 4)


class Frequencies(StudioApp):
    key = "frequencies"
    USES = ("bot", "lavalink", "env_file")
    READS = "A saved Lavalink report: JSON with info, stats and queue."
    moving = True
    ABOUT = (
        "The Lavalink node that plays the music, on a rack of scopes. It takes a reading every few seconds, keeps a log, "
        "and can warn you when a reading crosses a line. It only reads: nothing here can stop the music."
    )
    OWN = (
        Option(
            "every",
            "Read every",
            numbers(5, 10, 30, 60, 2, unit=" seconds"),
            "From the server it's never more often than every 10 seconds.",
        ),
        Option("cpu_line", "CPU alarm", ((80, "80%"), (50, "50%"), (95, "95%"), (0, "off")), "Log an alarm above this."),
        Option(
            "memory_line",
            "Memory alarm",
            ((0, "off"), (512, "512 MB"), (1024, "1 GB"), (2048, "2 GB")),
            "Log an alarm above this.",
        ),
        Option(
            "drop_line",
            "Dropped frames alarm",
            ((1, "any"), (50, "50"), (500, "500"), (0, "off")),
            "Log an alarm at this many or more.",
        ),
        Option("trace", "Trace", (("line", "line"), ("bars", "bars"), ("glow", "line with a fill")), "How the scopes draw."),
        Option("sweep", "Sweep line", OFF_ON, "A line that travels across the scopes between readings."),
    )
    GUIDE = (
        (
            "Scopes",
            (
                ("Space", "Freeze the picture. Readings still arrive"),
                ("← →", "Move the cursor to read a moment"),
                ("+ −", "Show less or more time"),
                ("↑ ↓", "Choose a channel"),
                ("Enter", "Give that channel the whole rack"),
                ("Esc", "Let go of the cursor and show every channel"),
            ),
        ),
        (
            "The node",
            (
                ("i", "Versions, plugins and sources"),
                ("r", "Take a reading now"),
                ("m", "Mark this moment in the log"),
                ("e", "Save the readings as CSV"),
            ),
        ),
    )
    BINDINGS = [
        Binding("space", "freeze", show=False),
        Binding("left", "cursor(-1)", show=False),
        Binding("right", "cursor(1)", show=False),
        Binding("shift+left", "cursor(-10)", show=False),
        Binding("shift+right", "cursor(10)", show=False),
        Binding("up", "channel(-1)", show=False),
        Binding("down", "channel(1)", show=False),
        Binding("enter", "solo", show=False),
        Binding("plus,equals_sign", "zoom(-1)", show=False),
        Binding("minus", "zoom(1)", show=False),
        Binding("escape", "let_go", show=False),
        Binding("i", "node", show=False),
        Binding("r", "fresh", show=False),
        Binding("m", "mark", show=False),
        Binding("e", "save", show=False),
    ]

    def __init__(self, report=None, history=(), **kwargs):
        super().__init__(**kwargs)
        self.report = frequencies(report if report is not None else {})
        now = time.time()
        self.readings = deque(((now - (len(history) - i) * 5, point) for i, point in enumerate(history)), KEPT)
        self.diary = deque(maxlen=300)
        self.frozen, self.cursor, self.picked, self.alone, self.zoom = None, None, 0, False, 1
        self.next_read, self.over, self.waiting_since = 0.0, set(), 0.0
        self.note("sample data loaded" if self.state == "sample" else "rack switched on")

    def note(self, words, kind="info", when=None):
        self.diary.append((when or time.time(), kind, words))

    def facts(self):
        if self.state == "waiting" and not self.readings:
            return [("off", self.busy or self.source)]
        return [("ok", f"Lavalink {self.report['version']}"), ("ok", f"{len(self.readings):,} readings on the scopes")]

    def opened(self, path):
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        self.report = frequencies(payload)
        self.readings.clear()
        stats = payload.get("stats") if isinstance(payload, dict) else None
        if isinstance(stats, dict) and stats:
            self.readings.append((time.time(), reading(stats)))
        self.note(f"opened {Path(path).name}")
        self.next_read = float("inf")

    def start(self):
        if self.sources is not None:
            self.state, self.source = "waiting", f"calling {self.sources.lavalink_place()}"
            self.next_read = 0.0

    def gap(self):
        return max(self.pref("every"), 10) if self.sources and self.sources.bot() else self.pref("every")

    def each_second(self):
        if self.sources is not None and not self.busy and time.monotonic() >= self.next_read:
            self.take()
        super().each_second()

    def take(self):
        self.next_read = time.monotonic() + self.gap()
        self.fetch("reading" if self.readings else "calling the node", self.sources.lavalink, self.arrived, self.lost)

    def arrived(self, answer):
        report, stats = answer
        self.report = frequencies(report)
        if self.state != "live":
            self.note(f"connected to {self.sources.lavalink_place()}", "ok")
        self.state, self.source = "live", self.sources.lavalink_place()
        self.next_read = time.monotonic() + self.gap()
        if isinstance(stats, dict):
            point = reading(stats)
            if self.readings and point["players"] != self.readings[-1][1]["players"]:
                self.note(f"players {self.readings[-1][1]['players']:g} → {point['players']:g}")
            self.readings.append((time.time(), point))
            self.check_limits(point)

    def lost(self, error):
        if self.state == "live":
            self.note(f"lost the node: {plain(error)}", "bad")
        self.state, self.source = "waiting", plain(error)
        self.next_read = time.monotonic() + max(15, self.gap())
        if self.pref("bell"):
            self.bell()

    def check_limits(self, point):
        for key, option, words in (
            ("cpu", "cpu_line", "CPU {:g}%"),
            ("memory", "memory_line", "memory {:g} MB"),
            ("deficit", "drop_line", "{:g} frames dropped"),
        ):
            line = self.pref(option)
            high = bool(line) and point[key] >= line
            if high and key not in self.over:
                self.over.add(key)
                self.note(words.format(point[key]), "bad")
                self.say(f"Alarm: {words.format(point[key])}", "bad")
            elif not high and key in self.over:
                self.over.discard(key)
                self.note(f"{words.format(point[key])}, back to normal", "ok")

    def shown(self):
        return self.frozen if self.frozen is not None else list(self.readings)

    def action_freeze(self):
        self.frozen = list(self.readings) if self.frozen is None else None
        self.changed()

    def action_cursor(self, by):
        if self.shown():
            self.cursor = max(0, (0 if self.cursor is None else self.cursor) - by)
            if self.frozen is None:
                self.frozen = list(self.readings)
            self.cursor = min(self.cursor, len(self.frozen) - 1)
        self.changed()

    def action_channel(self, by):
        self.picked = (self.picked + by) % 4
        self.changed()

    def action_solo(self):
        self.alone = not self.alone
        self.changed()

    def action_let_go(self):
        self.cursor, self.frozen, self.alone = None, None, False
        self.changed()

    def action_zoom(self, by):
        self.zoom = max(1, min(16, self.zoom * 2 if by > 0 else self.zoom // 2))
        self.changed()

    def action_node(self):
        self.push_screen(NodeCard(self.report))

    def action_fresh(self):
        if self.sources is None:
            return self.say("There's no live node behind this data.", "warn")
        if not self.busy:
            self.take()

    def action_mark(self):
        self.note("marked", "mark")
        self.say("Marked in the log.", seconds=2)

    def action_save(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["time", "playing", "players", "cpu %", "memory MB", "frames dropped"])
        for when, point in self.shown():
            writer.writerow(
                [
                    datetime.fromtimestamp(when).isoformat(timespec="seconds"),
                    *(point[key] for key in ("playing", "players", "cpu", "memory", "deficit")),
                ]
            )
        self.save_text(f"readings-{datetime.now():%Y%m%d-%H%M}.csv", out.getvalue(), "The readings")

    def pick(self, i):
        self.alone = not self.alone if self.picked == i else self.alone
        self.picked = i
        self.changed()

    def things(self):
        rows = [(words, "log", lambda: None) for _, _, words in reversed(self.diary)]
        rows += [
            (name.capitalize(), "scope", lambda i=i: (setattr(self, "picked", i), setattr(self, "alone", True)))
            for i, (_, name, _, _) in enumerate(CHANNELS)
        ]
        return rows + [(track["title"], track["author"], lambda: None) for track in self.report["queue"]]

    def tone(self, i):
        ink = self.ink
        return (ink.accent, ink.second, ink.ok if ink.ok != ink.accent else ink.text, ink.bad)[i]

    def draw(self, sheet):
        if self.too_small(sheet, 60, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        for y in range(h):
            sheet.put(0, y, "▐" if y % 3 else "◎", ink.line)
            sheet.put(w - 1, y, "▌" if y % 3 else "◎", ink.line)
        sheet.fill(2, 0, w - 4, 3, ink.panel, " ")
        sheet.put(4, 1, "FREQUENCIES", ink.accent, bold=True)
        words, tone = self.badge()
        beat = self.state == "live" and int(self.clock_run * 2) % 2 == 0
        sheet.put(18, 1, "◉" if beat else "○", tone)
        sheet.put(20, 1, cut(words, max(0, w - 62)), tone)
        up = self.report["stats"].get("uptime")
        sheet.right(
            w - 4,
            1,
            "   ".join(
                part
                for part in (f"up {uptime(up)}" if up else "", "FROZEN" if self.frozen is not None else "", self.time_now())
                if part
            ),
            ink.warn if self.frozen is not None else ink.dim,
        )
        side = 30 if w >= 96 else 0
        foot = max(5, h // 5)
        top, room = 3, h - 4 - foot
        width = w - 4 - side
        channels = [self.picked] if self.alone else range(4)
        points = self.shown()
        columns = (width - 12) * 2
        step = self.zoom
        visible = points[::-1][: columns * step][::step][::-1]
        each = room // len(channels)
        for n, i in enumerate(channels):
            tall = each if n < len(channels) - 1 else room - each * (len(channels) - 1)
            self.scope(sheet, 2, top + n * each, width, tall, i, visible, columns)
        if side:
            self.meters(sheet, w - 2 - side, top, side, room, points)
        self.logbook(sheet, 2, h - 1 - foot, w - 4 - side, foot)
        self.queue(sheet, w - 2 - side, h - 1 - foot, side, foot)
        self.keys(
            sheet,
            2,
            h - 1,
            (
                ("Space", "go on" if self.frozen is not None else "freeze", "freeze"),
                ("← →", "read a moment", "cursor(-1)"),
                ("+ −", "time", "zoom(1)"),
                ("Enter", "one channel", "solo"),
                ("i", "node", "node"),
                ("e", "save", "save"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
            w - 4,
        )

    def scope(self, sheet, x, y, width, height, i, visible, columns):
        ink = sheet.ink
        key, name, unit, _ = CHANNELS[i]
        tone, chosen = self.tone(i), i == self.picked
        values = [point[key] for _, point in visible]
        peak = max([*values, 1]) * 1.15
        screen = ink.tint(tone, 0.05)
        sheet.fill(x, y, width, height, ink.panel, " ")
        gx, gw, gh = x + 11, width - 12, height - 1
        sheet.fill(gx, y, gw, gh, screen, " ")
        for r in range(0, gh, 2):
            sheet.put(gx, y + r, ("·" + " " * 7) * (gw // 8) + "·"[: gw % 8], ink.tint(tone, 0.30))
        sheet.put(x + 1, y, "▸" if chosen else " ", tone)
        sheet.put(x + 2, y, name, tone if chosen else ink.dim, bold=True)
        at = None if self.cursor is None else len(self.shown()) - 1 - self.cursor
        point = self.shown()[at][1] if at is not None and self.shown() else visible[-1][1] if visible else None
        if height >= 3:
            sheet.put(x + 2, y + 1, f"{point[key]:g}{unit}" if point else "no data", ink.text if point else ink.faint, bold=True)
        if height >= 5 and values:
            sheet.put(x + 2, y + 2, f"top {max(values):g}", ink.faint)
            sheet.put(x + 2, y + 3, f"avg {sum(values) / len(values):.0f}", ink.faint)
        line = {"cpu": "cpu_line", "memory": "memory_line", "deficit": "drop_line"}.get(key)
        limit = self.pref(line) if line else 0
        if limit and limit < peak:
            row = y + round((1 - limit / peak) * (gh - 1))
            sheet.put(gx, row, "╌" * gw, ink.bad)
        padded = [None] * (columns - len(values)) + values
        style = self.pref("trace")
        if style != "line":
            half = [max((v for v in padded[c * 2 : c * 2 + 2] if v is not None), default=0) for c in range(gw)]
            sheet.columns(gx, y, gh, half, tone if style == "bars" else ink.tint(tone, 0.28), peak=peak)
        if style != "bars":
            sheet.trace(gx, y, gw, gh, padded, peak, tone)
        if self.pref("sweep") and self.state == "live" and self.frozen is None:
            sweep = gx + int(self.clock_run * 14) % gw
            for r in range(gh):
                sheet.put(sweep, y + r, "│", ink.tint(tone, 0.5))
        if self.cursor is not None and visible:
            spot = gx + gw - 1 - self.cursor // self.zoom // 2
            if spot >= gx:
                for r in range(gh):
                    sheet.put(spot, y + r, "┃", ink.text)
        sheet.hit(x, y, width, height, lambda: self.pick(i))

    def meters(self, sheet, x, y, width, height, points):
        ink, point = sheet.ink, points[-1][1] if points else None
        if self.cursor is not None and points:
            when, point = points[len(points) - 1 - self.cursor]
        sheet.box(x + 1, y, width - 1, height, "Levels", ink.line, back=ink.panel)
        if point is None:
            sheet.middle(x + 1, width - 1, y + height // 2, "no reading yet", ink.faint)
            return
        if self.cursor is not None:
            sheet.put(x + 3, y + 1, f"{datetime.fromtimestamp(when):%H:%M:%S}", ink.text, bold=True)
        else:
            sheet.put(x + 3, y + 1, "now", ink.dim)
        tall = max(3, height - 8)
        tops = (
            max(1, point["players"]),
            100,
            max(512, max(p["memory"] for _, p in points)),
            max(10, max(p["deficit"] for _, p in points)),
        )
        for i, (key, name, _, _) in enumerate(CHANNELS):
            left = x + 4 + i * 6
            level = min(1, point[key] / tops[i]) if tops[i] else 0
            lit = round(level * tall)
            for r in range(tall):
                on = tall - r <= lit
                high = tall - r > tall * 0.8
                sheet.put(left, y + 3 + r, "▆▆▆", (ink.bad if high and i else self.tone(i)) if on else ink.line)
            sheet.middle(left - 1, 5, y + 3 + tall, ("PLY", "CPU", "MEM", "DRP")[i], ink.dim)
            sheet.middle(left - 1, 5, y + 4 + tall, f"{point[key]:.0f}", ink.text)
        sheet.put(x + 3, y + height - 2, f"{point['playing']:g} of {point['players']:g} players busy", ink.dim, limit=width - 5)

    def logbook(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.box(x, y, width, height, "Log", ink.line)
        tones = {"info": ink.dim, "ok": ink.ok, "bad": ink.bad, "mark": ink.warn}
        for i, (when, kind, words) in enumerate(list(self.diary)[-(height - 2) :]):
            sheet.put(x + 2, y + 1 + i, f"{datetime.fromtimestamp(when):%H:%M:%S}", ink.faint)
            sheet.put(x + 12, y + 1 + i, {"info": "·", "ok": "●", "bad": "▲", "mark": "◆"}[kind], tones[kind])
            sheet.put(x + 14, y + 1 + i, words, tones[kind] if kind != "info" else ink.text, limit=width - 16)
        span = (
            len(self.shown()) and self.shown()[-1][0] - self.shown()[max(0, len(self.shown()) - (width - 12) * 2 * self.zoom)][0]
        )
        sheet.right(x + width - 2, y, f" {span / 60:.0f} min on screen " if span else "", ink.dim)

    def queue(self, sheet, x, y, width, height):
        if not width:
            return
        ink, tracks = sheet.ink, self.report["queue"]
        sheet.box(x + 1, y, width - 1, height, f"Queue {len(tracks)}" if tracks else "Node", ink.line)
        if tracks:
            for i, track in enumerate(tracks[: height - 2]):
                sheet.put(x + 3, y + 1 + i, track["title"], ink.text, limit=width - 12)
                sheet.right(x + width - 2, y + 1 + i, clock(track["durationMs"]), ink.dim)
            return
        rows = [
            f"Lavalink {self.report['version']}",
            f"{len(self.report['plugins'])} plugins, {len(self.report['sources'])} sources",
            "Lavalink doesn't share queues",
        ]
        for i, words in enumerate(rows[: height - 2]):
            sheet.put(x + 3, y + 1 + i, words, ink.text if i == 0 else ink.dim, limit=width - 5)

    def scrolled(self, by, event):
        self.action_zoom(by)
