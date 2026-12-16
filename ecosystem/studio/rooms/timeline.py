"""Timeline: replay daily event counts by category, one day at a time."""

from functools import partial
import asyncio
from collections import Counter, defaultdict
from datetime import date, timedelta

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Input, Select

from ecosystem.history import EVENT_KINDS, event_rows

from ..parts import Box, Panel
from ..style import DIM, FAINT, SPARK, TEXT, bar, plural, tint
from .base import DatabaseRoom

CORAL = "#ee8a63"
LANES = {"moderation": "#ee8a63", "configuration": "#6aa9f0", "recovery": "#6fd39a", "availability": "#e8a547"}


class Timeline(DatabaseRoom):
    key = "timeline"
    title = "Timeline"
    accent = CORAL
    summary = "Replay server activity"
    audience = "for operators"
    about = ("Step through daily counts of moderation, configuration, recovery and availability events, read "
             "from the bot's database (opened read-only). It reads totals only, so individual incidents and the "
             "people involved stay out of the app.")
    accepts = "an event file (.json): a list of date, kind and count entries"
    HINTS = (("[ ]", "previous / next day"), ("tab", "move"))
    BINDINGS = [Binding("left_square_bracket,ctrl+left", "step(-1)", "Previous day"),
                Binding("right_square_bracket,ctrl+right", "step(1)", "Next day")]

    DEFAULT_CSS = """
    Timeline #lanes { margin-bottom: 1; }
    Timeline #timeline-main { height: 1fr; }
    Timeline #day { width: 44; height: 1fr; }
    Timeline #table-box { width: 1fr; margin-left: 1; }
    Timeline.narrow #timeline-main { layout: vertical; height: auto; }
    Timeline.narrow #table-box { height: 14; }
    Timeline.narrow #day { width: 1fr; height: auto; }
    Timeline.narrow #table-box { margin: 1 0 0 0; }
    """

    def __init__(self, rows):
        super().__init__()
        self.rows = event_rows(rows)
        self.position = 0

    def compose(self):
        with Horizontal(classes="controls"):
            yield Select([("All categories", "all"), *((kind.title(), kind) for kind in EVENT_KINDS)],
                         value="all", allow_blank=False, id="kind")
            yield Input(placeholder="Filter dates, e.g. 2026-12", id="date")
        yield Panel("Activity", id="lanes")
        with Horizontal(id="timeline-main"):
            yield Panel("Day", id="day")
            with Box("Records", id="table-box"):
                yield DataTable(id="chronology", cursor_type="row", zebra_stripes=True)

    def on_mount(self):
        self.query_one("#chronology", DataTable).add_columns("Date", "Category", "Count", "")
        self.refilter(last=True)

    def load(self, payload, source):
        self.rows = event_rows(payload)
        self.live = False
        self.refilter(last=True)

    async def read_database(self, database):
        from ecosystem.studio.sources import bot_events

        try:
            payload, servers = await asyncio.to_thread(bot_events, database)
            rows = event_rows(payload)
        except Exception as error:  # a locked or unexpected database leaves the samples in place
            self.notify(f"Couldn't read the bot's database: {error}", title="Timeline", severity="error")
            return
        if not rows:
            self.hint = "no events in the bot's database yet"
            self.announce()
            return
        self.rows = rows
        self.refilter(last=True)
        self.went_live(f"bot database · {plural(servers, 'server')}")

    def status(self):
        if not self.rows:
            return None
        last = date.fromisoformat(self.rows[-1][0])
        week = sum(count for day, _, count in self.rows if date.fromisoformat(day) > last - timedelta(days=7))
        return Text(f"{week:,} in 7 days", style=DIM)

    def glance(self):
        if not self.rows:
            return None
        totals = Counter()
        for day, _, count in self.rows:
            totals[day] += count
        day, count = max(totals.items(), key=lambda item: item[1])
        return Text(f"{plural(sum(totals.values()), 'event')}, most on {day} with {count:,}", style=DIM)

    def find(self):
        def show(day):
            if day in self.days:
                self.position = self.days.index(day)
                self.redraw()
        return [(day, f"day with {plural(sum(self.by_day[day].values()), 'event')}", partial(show, day))
                for day in reversed(self.days)]

    @on(Select.Changed, "#kind")
    @on(Input.Changed, "#date")
    def filters_changed(self):
        self.refilter(last=True)

    def refilter(self, last=False):
        kind = self.query_one("#kind", Select).value
        prefix = self.query_one("#date", Input).value.strip()
        self.filtered = [row for row in self.rows if row[0].startswith(prefix) and kind in ("all", row[1])]
        self.days = sorted({day for day, _, _ in self.filtered})
        self.by_day = defaultdict(Counter)
        for day, group, count in self.filtered:
            self.by_day[day][group] += count
        if last:
            self.position = max(0, len(self.days) - 1)
        table = self.query_one("#chronology", DataTable)
        table.clear()
        peak = max((count for _, _, count in self.filtered), default=1)
        for day, group, count in self.filtered:
            table.add_row(day, Text(group.title(), style=LANES[group]), f"{count:,}",
                          bar(count, peak, 16, LANES[group]), key=day + group)
        if last and table.row_count:
            table.move_cursor(row=table.row_count - 1, animate=False)
        self.redraw()

    def action_step(self, step):
        if self.days:
            self.position = max(0, min(len(self.days) - 1, self.position + step))
            self.redraw()

    @on(DataTable.RowSelected, "#chronology")
    def row_chosen(self, event):
        day = event.row_key.value[:10]
        if day in self.days:
            self.position = self.days.index(day)
            self.redraw()

    def redraw(self):
        lanes, panel = self.query_one("#lanes", Panel), self.query_one("#day", Panel)
        if not self.days:
            lanes.update(Text("No records match these filters.", style=DIM))
            panel.update(Text("Clear the filters, or press o to open an event file.", style=DIM))
            return
        # One column per calendar day, quiet days included, so the chart keeps time to scale.
        first, last = date.fromisoformat(self.days[0]), date.fromisoformat(self.days[-1])
        calendar = [(first + timedelta(days=n)).isoformat() for n in range((last - first).days + 1)]
        room = max(10, (lanes.content_size.width or 90) - 16)
        cell = max(1, min(4, room // len(calendar)))
        fits = room // cell
        chosen = calendar.index(self.days[self.position])
        end = min(len(calendar), max(chosen + 1, fits))
        window = calendar[max(0, end - fits):end]
        text = Text()
        for kind in EVENT_KINDS:
            counts = [self.by_day[day][kind] for day in window]
            if not any(counts) and self.query_one("#kind", Select).value not in ("all", kind):
                continue
            peak = max(counts) or 1
            text.append(f"{kind.title():<15}", style=LANES[kind])
            for day, count in zip(window, counts):
                selected = day == self.days[self.position]
                glyph = SPARK[min(7, (count * 8 - 1) // peak)] if count else "·"
                colour = LANES[kind] if count else FAINT
                # The chosen day is a lit column across every lane, so it's easy to find.
                text.append((glyph * cell) if count else glyph.ljust(cell),
                            style=f"bold {colour} on {tint(CORAL, 0.35)}" if selected else colour)
            text.append("\n")
        text.append(f"{'':<15}{window[0]}", style=FAINT)
        tail = window[-1]
        gap = len(window) * cell - len(window[0]) - len(tail)
        text.append(" " * gap + tail if gap >= 2 else "", style=FAINT)
        lanes.update(text)
        quiet = len(calendar) - len(self.days)
        lanes.border_subtitle = (f"{plural(len(calendar), 'day')} · {quiet:,} without events"
                                 + (f" · showing {len(window)}" if len(window) < len(calendar) else ""))
        day = self.days[self.position]
        counts = self.by_day[day]
        total = sum(counts.values())
        card = Text(f"{date.fromisoformat(day):%A %d %B %Y}\n", style=f"bold {TEXT}")
        card.append(f"day {self.position + 1} of {len(self.days)} · {plural(total, 'event')}\n\n", style=DIM)
        peak = max(counts.values(), default=1)
        for kind in EVENT_KINDS:
            count = counts.get(kind, 0)
            card.append(f"{kind.title():<15}", style=LANES[kind] if count else FAINT)
            card.append_text(bar(count, peak, 16, LANES[kind]))
            card.append(f" {count:>4,}\n", style=TEXT if count else FAINT)
        busiest = max(self.days, key=lambda d: sum(self.by_day[d].values()))
        card.append("\nbusiest  ", style=DIM)
        card.append(f"{busiest} · {plural(sum(self.by_day[busiest].values()), 'event')}", style=TEXT)
        panel.update(card)
        panel.border_subtitle = "[ ] step through days"

    def on_resize(self, event):
        self.call_after_refresh(self.redraw)
