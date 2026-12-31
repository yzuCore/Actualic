from collections import Counter
import csv
from datetime import date, datetime, timedelta
import io
import json
from pathlib import Path
from statistics import median

from textual.binding import Binding

from ecosystem.history import EVENT_KINDS, event_rows

from .kit import Card, StudioApp
from .prefs import ON_OFF, Option
from .sheet import BLOCKS, cut

MARKS = {"configuration": "◆", "recovery": "✚", "moderation": "●", "availability": "▲"}
MEANS = {
    "configuration": "settings changed",
    "recovery": "backups and restores",
    "moderation": "moderation actions",
    "availability": "restarts and outages",
}
ZOOMS = ("day", "week", "month")


def bucket(day, zoom, first=0):
    if zoom == "month":
        return day.replace(day=1)
    return day - timedelta((day.weekday() - first) % 7) if zoom == "week" else day


def after(day, zoom):
    if zoom == "month":
        return (day.replace(day=28) + timedelta(4)).replace(day=1)
    return day + timedelta(7 if zoom == "week" else 1)


def spikes(totals, times):
    if len(totals) < 5:
        return []
    middle = max(1, median(totals.values()))
    return sorted((day for day, count in totals.items() if count >= middle * times), key=lambda day: -totals[day])


class DayCard(Card):
    wide, tall = 64, 14

    def __init__(self, title, counts, usual, note):
        super().__init__()
        self.heading, self.counts, self.usual, self.words = title, counts, usual, note

    def body(self, sheet):
        ink = sheet.ink
        peak = max([*self.counts.values(), *self.usual.values(), 1])
        sheet.put(4, 2, f"{sum(self.counts.values()):,} events", ink.text, bold=True)
        sheet.right(sheet.width - 4, 2, "thin bar: usual", ink.faint)
        for i, kind in enumerate(EVENT_KINDS):
            y, tone = 4 + i * 2, self.app.tone(kind)
            sheet.put(4, y, f"{MARKS[kind]} {kind}", tone)
            sheet.bar(22, y, sheet.width - 34, self.counts[kind], peak, tone, ink.raised)
            sheet.right(sheet.width - 4, y, f"{self.counts[kind]:,}", ink.text)
            sheet.put(22, y + 1, "─" * round(self.usual[kind] / peak * (sheet.width - 34)), ink.faint)
        sheet.put(4, sheet.height - 2, self.words, ink.dim, limit=sheet.width - 8)


class Timeline(StudioApp):
    key = "timeline"
    USES = ("bot", "database")
    READS = "A JSON list of dates, kinds and counts."
    ABOUT = (
        "What the bot has been doing, day by day: settings changed, moderation, backups and restarts. These are totals "
        "for each day only. No names, servers or messages are ever read."
    )
    OWN = (
        Option(
            "flow",
            "Streams",
            (("river", "a river"), ("stack", "stacked up"), ("lanes", "a lane each")),
            "How the four kinds are drawn together.",
        ),
        Option(
            "spike",
            "Call it a spike at",
            ((3, "3 times the usual"), (2, "twice the usual"), (5, "5 times the usual"), (0, "never")),
            "Marks days much busier than the middle day.",
        ),
        Option(
            "speed",
            "Play speed",
            (("steady", "steady"), ("slow", "slow"), ("quick", "quick")),
            "How fast Space moves through the days.",
        ),
        Option("week", "Weeks start on", ((0, "Monday"), (6, "Sunday")), "For the week view."),
        Option("numbers", "Totals above the river", ON_OFF, "The count for each day, where there's room."),
    )
    GUIDE = (
        (
            "Moving through time",
            (
                ("← →", "Another day. With Shift, ten"),
                ("Home End", "The first or last day"),
                ("+ −", "Days, weeks or months"),
                ("Space", "Play through the days"),
                ("Enter", "That day beside the usual"),
                ("n", "The next spike"),
            ),
        ),
        (
            "What's shown",
            (
                ("1 to 4", "Show or hide a kind"),
                ("v", "River, stacked or a lane each"),
                ("c", "Mark a start for comparing. Again compares it with where you are"),
                ("e", "Save the days as CSV"),
                ("r", "Read the bot again"),
            ),
        ),
    )
    BINDINGS = [
        *(Binding(str(i + 1), f"show_kind({i})", show=False) for i in range(4)),
        Binding("left", "along(-1)", show=False),
        Binding("right", "along(1)", show=False),
        Binding("shift+left,pageup", "along(-10)", show=False),
        Binding("shift+right,pagedown", "along(10)", show=False),
        Binding("home", "along(-99999)", show=False),
        Binding("end", "along(99999)", show=False),
        Binding("plus,equals_sign", "zoom(-1)", show=False),
        Binding("minus", "zoom(1)", show=False),
        Binding("space", "play", show=False),
        Binding("enter", "look", show=False),
        Binding("n", "spike", show=False),
        Binding("v", "flow", show=False),
        Binding("c", "compare", show=False),
        Binding("e", "save", show=False),
        Binding("r", "fresh", show=False),
    ]

    def __init__(self, payload=(), **kwargs):
        super().__init__(**kwargs)
        self.hidden, self.zoom, self.at, self.playing, self.servers, self.anchor = set(), 0, 0, None, None, None
        self.load(event_rows(list(payload)) if payload else [])

    def load(self, rows):
        self.rows = [(date.fromisoformat(day), kind, count) for day, kind, count in rows]
        self.gather(last=True)

    def gather(self, last=False):
        zoom, kept = ZOOMS[self.zoom], self.days[self.at] if getattr(self, "days", None) else None
        self.totals = {}
        for day, kind, count in self.rows:
            self.totals.setdefault(bucket(day, zoom, self.pref("week")), Counter())[kind] += count
        self.days = []
        if self.totals:
            day, end = min(self.totals), max(self.totals)
            while day <= end:
                self.days.append(day)
                day = after(day, zoom)
        self.recount()
        self.anchor = None
        self.at = len(self.days) - 1 if last or kept is None else max(0, sum(day <= kept for day in self.days) - 1)
        self.at = max(0, self.at)

    def recount(self):
        self.shown = {
            day: sum(count for kind, count in self.totals.get(day, {}).items() if kind not in self.hidden) for day in self.days
        }
        self.peaks = spikes(self.shown, self.pref("spike")) if self.pref("spike") else []

    def preferred(self, key):
        if key in ("week", "spike"):
            self.gather()
        super().preferred(key)

    def facts(self):
        if not self.rows:
            return [("off", self.busy or "no events yet")]
        return [
            ("ok", f"{sum(row[2] for row in self.rows):,} events over {(self.rows[-1][0] - self.rows[0][0]).days + 1} days"),
            ("ok", "daily totals only, no names or messages"),
        ]

    def opened(self, path):
        self.load(event_rows(json.loads(Path(path).read_text(encoding="utf-8"))))
        self.servers = None

    def start(self):
        if self.sources is not None:
            self.fetch("reading the bot's days", self.from_bot(self.sources.events), self.arrived)

    def arrived(self, answer):
        rows, self.servers = answer
        self.load(event_rows(rows))
        where = self.sources.bot() or "this pc"
        self.state, self.source = "live", f"{where}, {self.servers} servers" if self.servers else where

    def action_fresh(self):
        if self.sources is None:
            return self.say("Start without --sample to read the bot.", "warn")
        self.start()

    def action_along(self, by):
        self.playing = None
        self.at = max(0, min(len(self.days) - 1, self.at + by))
        self.changed()

    def go(self, day):
        self.at = max(0, sum(other <= day for other in self.days) - 1)
        self.changed()

    def action_zoom(self, by):
        self.zoom = max(0, min(2, self.zoom + by))
        self.gather()
        self.changed()

    def action_show_kind(self, i):
        self.hidden ^= {EVENT_KINDS[i]}
        if len(self.hidden) == 4:
            self.hidden = set()
        self.recount()
        self.changed()

    def action_flow(self):
        option = self.option["flow"]
        self.set_pref(option, option.step(self.pref("flow"), 1))

    def action_play(self):
        if self.playing is not None:
            self.playing = None
        elif self.still or self.pref("motion") == "still":
            self.say("Motion is still in the settings.", "warn")
        elif self.days:
            self.at = 0 if self.at == len(self.days) - 1 else self.at
            self.playing = (self.clock_run, self.at)
        self.moving = self.playing is not None
        self.changed()

    def action_spike(self):
        if not self.peaks:
            return self.say("No spikes here.", "warn", 2)
        ahead = sorted(self.peaks)
        self.go(next((day for day in ahead if day > self.days[self.at]), ahead[0]))

    def usual(self):
        count = max(1, len(self.days))
        whole = Counter()
        for counts in self.totals.values():
            whole.update(counts)
        return {kind: whole[kind] / count for kind in EVENT_KINDS}

    def action_look(self):
        if self.days:
            day = self.days[self.at]
            self.push_screen(
                DayCard(
                    self.called(day),
                    self.totals.get(day, Counter()),
                    self.usual(),
                    f"{self.shown[day] / max(1, sum(self.shown.values())) * 100:.1f}% of what's on screen",
                )
            )

    def action_compare(self):
        if not self.days:
            return
        if self.anchor is None:
            self.anchor = self.at
            return self.say("Start marked. Move, then press c again.")
        a, b = sorted((self.anchor, self.at))
        size = b - a + 1
        now, before = Counter(), Counter()
        for i in range(a, b + 1):
            now.update(self.totals.get(self.days[i], {}))
            if i - size >= 0:
                before.update(self.totals.get(self.days[i - size], {}))
        self.anchor = None
        usual = {kind: before[kind] for kind in EVENT_KINDS}
        self.push_screen(
            DayCard(
                f"{self.called(self.days[a])} to {self.called(self.days[b])}",
                now,
                usual,
                f"The thin bars are the {size} {ZOOMS[self.zoom]}s before",
            )
        )

    def action_save(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow([ZOOMS[self.zoom], *EVENT_KINDS, "total"])
        for day in self.days:
            counts = self.totals.get(day, Counter())
            writer.writerow([day.isoformat(), *(counts[kind] for kind in EVENT_KINDS), sum(counts.values())])
        self.save_text(f"timeline-{datetime.now():%Y%m%d}.csv", out.getvalue(), "The timeline")

    def things(self):
        return [(self.called(day), f"{self.shown[day]:,} events", lambda day=day: self.go(day)) for day in reversed(self.days)]

    def called(self, day):
        return f"{day:%B %Y}" if self.zoom == 2 else f"week of {day:%d %b %Y}" if self.zoom == 1 else f"{day:%a %d %b %Y}"

    def tone(self, kind):
        ink = self.ink
        return {"configuration": ink.second, "recovery": ink.ok, "moderation": ink.accent, "availability": ink.bad}[kind]

    def step(self):
        if self.playing is not None:
            pace = {"slow": 3, "steady": 8, "quick": 20}[self.pref("speed")]
            self.at = self.playing[1] + int((self.clock_run - self.playing[0]) * pace)
            if self.at >= len(self.days) - 1:
                self.at, self.playing, self.moving = len(self.days) - 1, None, False
        super().step()

    def draw(self, sheet):
        if self.too_small(sheet, 60, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        sheet.put(1, 0, "TIMELINE", ink.accent, bold=True)
        sheet.put(12, 0, f"by {ZOOMS[self.zoom]}", ink.dim)
        words, tone = self.badge()
        clock = self.time_now()
        sheet.right(w - 1, 0, clock, ink.dim)
        sheet.right(w - len(clock) - 3, 0, cut(words, w - len(clock) - 26), tone)
        if not self.days:
            for y in range(h // 2 - 2, h // 2 + 3):
                sheet.put(0, y, "~ " * (w // 2), ink.line)
            sheet.middle(0, w, h // 2, f"  {self.busy or 'A dry river: no events yet.'}  ", ink.text, ink.bg)
            sheet.middle(
                0, w, h // 2 + 4, "" if self.busy else "r reads the bot, o opens a file, s changes where to look", ink.dim
            )
        else:
            self.legend(sheet, 1, 1, w - 2)
            self.river(sheet, 0, 3, w, h - 11)
            self.scale(sheet, 0, h - 8, w)
            self.day(sheet, 0, h - 6, w, 4)
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("← →", "day", "along(-1)"),
                ("Space", "stop" if self.playing is not None else "play", "play"),
                ("Enter", "that day", "look"),
                ("+ −", "zoom", "zoom(1)"),
                ("n", "spike", "spike"),
                ("v", "shape", "flow"),
                ("c", "compare", "compare"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def legend(self, sheet, x, y, width):
        for i, kind in enumerate(EVENT_KINDS):
            on = kind not in self.hidden
            words = f"{i + 1} {MARKS[kind]} {kind}"
            if x + len(words) > width:
                return
            sheet.put(x, y, words, self.tone(kind) if on else sheet.ink.line)
            sheet.hit(x, y, len(words), 1, lambda i=i: self.action_show_kind(i))
            x += len(words) + 3

    def window(self, width):
        wide = max(1, min(12, width / max(1, len(self.days))))
        fit = int(width / wide + 0.001)
        return max(0, min(self.at - fit // 2, len(self.days) - fit)), wide, fit

    def river(self, sheet, x, y, width, height):
        ink, flow = sheet.ink, self.pref("flow")
        first, wide, fit = self.window(width)
        days = self.days[first : first + fit]
        left = x + int(width - len(days) * wide) // 2
        self.left = left
        kinds = [kind for kind in EVENT_KINDS if kind not in self.hidden]
        peak = max((self.shown[day] for day in self.days), default=1) or 1
        eighths = height * 8
        lane = height // max(1, len(kinds))
        tops = {kind: max((self.totals.get(day, {}).get(kind, 0) for day in self.days), default=1) or 1 for kind in kinds}
        for c in range(round(len(days) * wide)):
            spot = (c + 0.5) / wide - 0.5
            low = max(0, min(len(days) - 1, int(spot // 1)))
            high = min(len(days) - 1, low + 1)
            part = min(1, max(0, spot - low)) if wide > 1 else 0
            part = part * part * (3 - 2 * part)
            here = min(len(days) - 1, int(c / wide))
            future = self.playing is not None and first + here > self.at
            sizes = [
                self.totals.get(days[low], {}).get(kind, 0) * (1 - part) + self.totals.get(days[high], {}).get(kind, 0) * part
                for kind in kinds
            ]
            if flow == "lanes":
                for k, kind in enumerate(kinds):
                    tall = sizes[k] / tops[kind] * (lane - 1) * 8
                    self.pillar(sheet, left + c, y + (k + 1) * lane, 0, [(tall, self.tone(kind))], future)
                continue
            total = sum(sizes) / peak * eighths * 0.92
            base = (eighths - total) / 2 if flow == "river" else 0
            layers = [(sizes[k] / peak * eighths * 0.92, self.tone(kind)) for k, kind in reversed(list(enumerate(kinds)))]
            self.pillar(sheet, left + c, y + height, base, layers, future)
        for i, day in enumerate(days):
            place, size = left + round(i * wide), round((i + 1) * wide) - round(i * wide)
            if day in self.peaks[:12]:
                sheet.middle(place, size, y, "▼", ink.warn)
            elif self.pref("numbers") and wide >= 5 and flow != "lanes":
                sheet.middle(place, size, y, f"{self.shown[day]}", ink.faint)
            sheet.hit(place, y, size, height, lambda day=day: self.action_look() if self.days[self.at] == day else self.go(day))
        spot = left + int((self.at - first + 0.5) * wide)
        for r in range(y, y + height):
            if sheet.char(spot, r) == " ":
                sheet.put(spot, r, "┆", ink.text)
        if self.anchor is not None and first <= self.anchor < first + fit:
            for r in range(y, y + height, 2):
                sheet.put(left + int((self.anchor - first + 0.5) * wide), r, "┊", ink.warn)

    def pillar(self, sheet, x, floor, base, layers, faint):
        ink, cells, low = self.ink, {}, base
        for tall, tone in layers:
            tone = ink.tint(tone, 0.25) if faint else tone
            for cell in range(int(low // 8), int((low + tall) // 8) + 1):
                part = min(low + tall, cell * 8 + 8) - max(low, cell * 8)
                if part > 0:
                    cells.setdefault(cell, []).append((part, tone))
            low += tall
        for cell, parts in cells.items():
            under = max(0, base - cell * 8) if cell == int(base // 8) else 0
            over = 8 - under - sum(part for part, _ in parts)
            parts = [(under, ink.bg), *parts, (over, ink.bg)]
            keep = sorted(sorted(range(len(parts)), key=lambda i: -parts[i][0])[:2])
            (first, below), (second, above) = parts[keep[0]], parts[keep[1]]
            sheet.put(x, floor - 1 - cell, BLOCKS[round(first / (first + second) * 8)], below, above)

    def scale(self, sheet, x, y, width):
        ink = sheet.ink
        first, wide, fit = self.window(width)
        days, last = self.days[first : first + fit], -99
        sheet.across(x, y, width, ink.edge)
        for i, day in enumerate(days):
            place = self.left + int((i + 0.5) * wide)
            chosen = first + i == self.at
            if chosen:
                sheet.put(place, y, "◆", ink.text, bold=True)
            words = f"{day:%b %Y}" if self.zoom == 2 else f"{day:%d %b}"
            if place - last >= len(words) + 3 and place + len(words) < x + width:
                sheet.put(place - 1, y + 1, words, ink.text if chosen else ink.dim)
                last = place

    def day(self, sheet, x, y, width, height):
        ink, day = sheet.ink, self.days[self.at]
        counts, usual = self.totals.get(day, Counter()), self.usual()
        sheet.box(x, y, width, height + 1, self.called(day), ink.line, f"{self.shown[day]:,} events", name=ink.text)
        size = (width - 4) // 4
        for i, kind in enumerate(EVENT_KINDS):
            left, tone = x + 2 + i * size, self.tone(kind)
            sheet.put(left, y + 1, f"{MARKS[kind]} {counts[kind]:,}", tone, bold=True)
            sheet.put(left, y + 2, kind if size < 24 else MEANS[kind], ink.text, limit=size - 1)
            times = counts[kind] / usual[kind] if usual[kind] else 0
            sheet.put(
                left,
                y + 3,
                "none, as usual" if not counts[kind] and usual[kind] < 0.5 else f"{times:.1f}× usual" if size >= 12 else "",
                ink.warn if times >= 3 else ink.faint,
                limit=size - 1,
            )

    def scrolled(self, by, event):
        self.action_along(by)


__all__ = ["Timeline", "bucket", "spikes"]
