"""Archive: a personal listening history from Last.fm, kept on this device."""

from functools import partial
import asyncio
from datetime import datetime, timezone

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import DataTable, Input, Select, TabbedContent, TabPane

from ecosystem.history import archive_store, listening_rows, listening_summary

from ..parts import AskScreen, Panel, Stat
from ..style import AMBER_HEX, DIM, FAINT, RULE, TEXT, bar, columns, plural, shades, short_number
from .base import Room

PINK = "#f07fa8"
DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
LANDMARKS = (1, 100, 250, 500, 1_000, 2_500, 5_000, 10_000, 25_000, 50_000, 100_000)


def played(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc)


def last_months(rows, count=12):
    """The last `count` calendar months up to the latest play, as (year, month) pairs, oldest first."""
    if not rows:
        return []
    end = played(rows[-1][0])
    months, year, month = [], end.year, end.month
    for _ in range(count):
        months.append((year, month))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    return months[::-1]


def monthly(rows, months, keep=None):
    """Plays per month for the given months, optionally only rows that `keep` accepts."""
    index = {month: i for i, month in enumerate(months)}
    counts = [0] * len(months)
    for row in rows:
        when = played(row[0])
        i = index.get((when.year, when.month))
        if i is not None and (keep is None or keep(row)):
            counts[i] += 1
    return counts


class Archive(Room):
    key = "archive"
    title = "Archive"
    accent = PINK
    summary = "Your listening history"
    audience = "for members"
    about = ("Your Last.fm listening history on this device: when you listen, who you play most, when each "
             "artist first appeared and your milestone plays. Set your username with u and Studio fetches "
             "your plays with the bot's Last.fm key, keeping a copy in runtime/studio so later syncs only "
             "fetch what's new. You can also open an export or an Archive database.")
    accepts = "a Last.fm recent-tracks export (.json) or an Archive database (.sqlite3)"
    HINTS = (("tab", "move"), ("←→", "sections"), ("u", "Last.fm user"), ("r", "sync"))
    BINDINGS = [Binding("u", "user", "Last.fm user"), Binding("r", "sync", "Sync")]

    DEFAULT_CSS = """
    Archive .stats { height: 4; margin-bottom: 1; }
    Archive TabbedContent { height: 1fr; }
    Archive TabPane { padding: 0; }
    Archive #overview, Archive #milestone-tab { margin-top: 1; }
    Archive #rankings, Archive #discoveries { margin-top: 1; }
    Archive #overview { height: 1fr; }
    Archive #rhythm { width: 2fr; height: 1fr; }
    Archive #top-artists { width: 1fr; height: 1fr; margin-left: 1; }
    Archive #rank-kind { width: 30; margin-bottom: 1; }
    Archive #milestone-tab { height: 1fr; }
    Archive #lookup { width: 1fr; }
    Archive #landmarks { width: 1fr; height: 1fr; margin-left: 1; }
    Archive #milestone { height: auto; min-height: 5; }
    Archive #streaks { height: auto; margin-top: 1; }
    Archive.narrow #overview, Archive.narrow #milestone-tab { layout: vertical; }
    Archive.narrow #top-artists, Archive.narrow #landmarks { margin-left: 0; margin-top: 1; }
    Archive.narrow .stats Stat:last-child { display: none; }
    Archive.narrow TabbedContent, Archive.narrow #overview, Archive.narrow #milestone-tab { height: auto; }
    Archive.narrow #rhythm, Archive.narrow #top-artists, Archive.narrow #lookup, Archive.narrow #landmarks {
        width: 1fr; height: auto;
    }
    Archive.narrow #rankings, Archive.narrow #discoveries { height: 16; }
    """

    def __init__(self, rows):
        super().__init__()
        self.syncing = None  # "page 3 of 40" while a sync runs
        self.set_rows(rows)

    def set_rows(self, rows):
        self.rows = sorted(rows)
        self.summary_data = listening_summary(self.rows)

    def compose(self):
        with Horizontal(classes="stats"):
            for name in ("plays", "artists", "days", "top"):
                yield Stat(self.accent, id=f"stat-{name}")
        with TabbedContent(id="archive-tabs"):
            with TabPane("Overview", id="tab-overview"):
                with Horizontal(id="overview"):
                    yield Panel("Listening rhythm", id="rhythm")
                    yield Panel("Most played", id="top-artists")
            with TabPane("Rankings", id="tab-rankings"):
                yield Select([("Artists", 0), ("Albums", 1), ("Tracks", 2)], value=0, allow_blank=False,
                             id="rank-kind")
                yield DataTable(id="rankings", cursor_type="row", zebra_stripes=True)
            with TabPane("Discoveries", id="tab-discoveries"):
                yield DataTable(id="discoveries", cursor_type="row", zebra_stripes=True)
            with TabPane("Milestones", id="tab-milestones"):
                with Horizontal(id="milestone-tab"):
                    with Vertical(id="lookup"):
                        yield Input(placeholder="Find a play by number, e.g. 1000", type="integer", id="ordinal")
                        yield Panel("Milestone", id="milestone")
                        yield Panel("Streaks", id="streaks")
                    yield Panel("Landmarks", id="landmarks")

    def on_mount(self):
        self.query_one("#rankings", DataTable).add_columns("#", "Name", "Plays", "")
        self.query_one("#discoveries", DataTable).add_columns("First played", "Artist", "Plays since")
        self.refresh_view()

    def load(self, payload, source):
        rows = listening_rows(payload)
        if not rows:
            raise ValueError("That export has no dated plays.")
        self.live = False
        self.set_rows(rows)
        self.refresh_view()

    def load_path(self, path):
        if path.suffix.lower() not in {".sqlite3", ".sqlite", ".db"}:
            return False
        import sqlite3

        try:
            rows = archive_store(path)
        except sqlite3.Error:
            raise ValueError("Couldn't open that database. Check the file and its permissions.") from None
        self.set_rows(rows)
        self.refresh_view()
        return True

    # Live ----------------------------------------------------------------------------------------

    def connect(self, sources):
        super().connect(sources)
        user = sources.settings.get("lastfm_user")
        if not user:
            self.hint = "press u to use your Last.fm"
            self.announce()
            return
        cached = sources.cached_plays(user)
        if cached:
            self.set_rows(cached)
            if self.is_mounted:
                self.refresh_view()
            self.went_live(f"Last.fm · {user}")
        if sources.secrets().get("LASTFM_API_KEY"):
            self.action_sync()
        elif not cached:
            self.hint = "add LASTFM_API_KEY to the bot's .env"
            self.announce()

    def status(self):
        if self.syncing:
            return Text("syncing", style=AMBER_HEX)
        return Text(short_number(len(self.rows)), style=DIM) if self.rows else None

    def glance(self):
        if not self.rows:
            return None
        artist, count = self.summary_data[0].most_common(1)[0]
        return Text(f"{plural(len(self.rows), 'play')}, led by {artist} with {count:,}", style=DIM)

    def find(self):
        def show(row):
            self.query_one("#archive-tabs", TabbedContent).active = "tab-rankings"
            self.query_one("#rank-kind", Select).value = 0
            self.show_rankings(0)
            table = self.query_one("#rankings", DataTable)
            table.move_cursor(row=row)
            table.focus()
        return [(artist, f"artist, {plural(count, 'play')}", partial(show, row))
                for row, (artist, count) in enumerate(self.summary_data[0].most_common(100))]

    def action_user(self):
        if self.sources is None:
            self.notify("Studio was started with --sample, so it only shows sample data.", severity="warning")
            return

        def chosen(name):
            if name:
                try:
                    self.sources.save(lastfm_user=name)
                except OSError:
                    self.notify("Couldn't save the username. Check the runtime folder.", severity="error")
                    return
                self.connect(self.sources)

        self.app.push_screen(AskScreen("Your Last.fm username", "Archive fetches your plays with the bot's "
                                       "Last.fm key and keeps them on this device.", "username",
                                       self.sources.settings.get("lastfm_user", "")), chosen)

    def action_sync(self):
        user = self.sources and self.sources.settings.get("lastfm_user")
        if not user:
            self.action_user()
            return
        if self.syncing:
            return
        self.syncing = "starting"
        self.source = f"Last.fm · {user} · syncing"
        self.announce()
        self.run_worker(self.sync(user), exclusive=True, group="lastfm", exit_on_error=False)

    async def sync(self, user):
        app = self.app

        def progress(page, pages, total):
            def show():
                self.syncing = f"page {page} of {pages}"
                self.source = f"Last.fm · {user} · {self.syncing} · {total:,} plays"
                self.announce()
            app.call_from_thread(show)

        try:
            rows = await asyncio.to_thread(self.sources.lastfm_sync, user, progress)
        except Exception as error:  # a network or account problem must leave the room usable
            self.syncing = None
            self.source = f"Last.fm · {user}" if self.live else self.idle
            self.hint = "r to try again"
            self.notify(f"Couldn't sync {user}: {error}", title="Archive", severity="error")
            self.announce()
            return
        self.syncing = None
        if rows:
            added = len(rows) - len(self.rows) if self.live else len(rows)
            self.set_rows(rows)
            self.refresh_view()
            self.went_live(f"Last.fm · {user}")
            if added:
                self.notify(f"{plural(added, 'new play')} from Last.fm.", title="Archive", timeout=4)
        else:
            self.source, self.hint = self.idle, f"{user} has no plays yet"
            self.notify(f"{user} has no plays on Last.fm yet.", title="Archive", severity="warning")
            self.announce()

    # Drawing -------------------------------------------------------------------------------------

    def refresh_view(self):
        artists, _, _, days, hours, _ = self.summary_data
        total = len(self.rows)
        months = last_months(self.rows)
        self.query_one("#stat-plays", Stat).show(f"{total:,}", "plays", trend=monthly(self.rows, months))
        seen, growth = set(), []
        index = {month: i for i, month in enumerate(months)}
        new = [0] * len(months)
        for stamp, artist, *_ in self.rows:
            if artist not in seen:
                seen.add(artist)
                when = played(stamp)
                if (when.year, when.month) in index:
                    new[index[when.year, when.month]] += 1
        self.query_one("#stat-artists", Stat).show(f"{len(artists):,}", "artists", trend=new)
        span = (max(days) - min(days)).days + 1 if days else 0
        active = [sum(1 for day in days if (day.year, day.month) == month) for month in months]
        self.query_one("#stat-days", Stat).show(f"{len(days):,}", "active days", f"/ {span:,}" if span else "",
                                                trend=active)
        if artists:
            name, count = artists.most_common(1)[0]
            self.query_one("#stat-top", Stat).show(name, f"top artist · {plural(count, 'play')}",
                                                   trend=monthly(self.rows, months, lambda row: row[1] == name))
        else:
            self.query_one("#stat-top", Stat).show("-", "top artist")
        rhythm = self.query_one("#rhythm", Panel)
        rhythm.border_subtitle = (f"{min(days):%d %b %Y} – {max(days):%d %b %Y}" if days else "")
        rhythm.update(self.heatmap(hours))
        self.call_after_refresh(self.redraw_sized)
        self.announce()
        self.show_rankings(self.query_one("#rank-kind", Select).value)
        self.show_discoveries()
        self.query_one("#landmarks", Panel).update(self.landmarks())
        self.query_one("#streaks", Panel).update(self.streaks())
        self.query_one("#milestone", Panel).update(
            Text("Type a play number and press Enter.", style=DIM) if total else self.empty())

    def empty(self):
        return Text("No plays yet. Press o to open a Last.fm export.", style=DIM)

    def heatmap(self, hours):
        if not hours:
            return self.empty()
        panel = self.query_one("#rhythm")
        inner, tall = panel.content_size.width or 60, panel.content_size.height or 0
        cell = max(1, min(4, (inner - 7) // 24))
        peak = max(value for day in hours.values() for value in day.values())
        steps = shades(self.accent)
        text = Text("      ", style=DIM)
        for hour in range(0, 24, 3):
            text.append(f"{hour:02d}".ljust(3 * cell), style=DIM)
        text.append("\n")
        busiest = (0, 0, 0)
        for day, name in enumerate(DAYS):
            text.append(f" {name}  ", style=TEXT)
            for hour in range(24):
                count = hours.get(day, {}).get(hour, 0)
                busiest = max(busiest, (count, -day, -hour))
                if count:
                    text.append("█" * cell, style=steps[min(3, (count * 4 - 1) // peak)])
                else:
                    text.append("·".ljust(cell), style=RULE)
            text.append("\n")
        count, day, hour = busiest[0], -busiest[1], -busiest[2]
        text.append("\n less ", style=DIM)
        text.append("· ", style=FAINT)
        for colour in steps:
            text.append("██", style=colour)
        text.append(" more    " if inner >= 62 else " more\n ", style=DIM)
        text.append("busiest ", style=DIM)
        text.append(f"{DAYS[day]} {hour:02d}:00", style=f"bold {TEXT}")
        text.append(f" · {plural(count, 'play')}", style=DIM)
        text.append_text(self.months(inner))
        spare = tall - 21
        if spare >= 5:
            text.append_text(self.weeks(inner, min(12, spare - 2)))
        text.append("\n\n times are UTC", style=FAINT)
        return text

    def months(self, inner=60):
        months = last_months(self.rows)
        counts = monthly(self.rows, months)
        width = max(3, min(8, (inner - 2) // 12 - 1))
        text = Text("\n\n plays by month\n", style=DIM)
        for line in columns(counts, 3, self.accent, gap=1, width=width).split("\n"):
            text.append(" ")
            text.append_text(line)
            text.append("\n")
        text.append(" ")
        for year, month in months:
            text.append(f"{MONTHS[month - 1]:<{width}} ", style=FAINT)
        return text

    def weeks(self, inner, height):
        """Plays in each week, newest on the right, as many weeks as fit the panel."""
        if not self.rows:
            return Text()
        latest = played(self.rows[-1][0]).date()
        count = max(8, inner - 2)
        totals = [0] * count
        for stamp, *_ in self.rows:
            age = (latest - played(stamp).date()).days // 7
            if age < count:
                totals[count - 1 - age] += 1
        first = next((i for i, value in enumerate(totals) if value), count - 1)
        totals = totals[first:]
        width = max(1, min(6, (inner - 2) // len(totals)))
        text = Text(f"\n\n plays per week · last {plural(len(totals), 'week')} · busiest {max(totals):,}\n",
                    style=DIM)
        for line in columns(totals, height, self.accent, width=width).split("\n"):
            text.append(" ")
            text.append_text(line)
            text.append("\n")
        text.rstrip()
        return text

    def top_artists(self, artists):
        if not artists:
            return self.empty()
        box = self.query_one("#top-artists")
        inner = box.content_size.width or 30
        leaders = artists.most_common(max(10, min(50, box.content_size.height or 10)))
        peak = leaders[0][1]
        count_width = len(f"{peak:,}") + 1
        longest = max(len(name) for name, _ in leaders) + 1
        name_width = max(8, min(longest, 17, inner - 4 - count_width - 5))
        bar_width = max(3, inner - 4 - name_width - count_width - 1)
        text = Text()
        for i, (name, count) in enumerate(leaders, 1):
            text.append(f"{i:>2}  ", style=FAINT)
            label = name if len(name) <= name_width - 1 else name[: name_width - 2] + "…"
            text.append(f"{label:<{name_width}}", style=TEXT)
            text.append_text(bar(count, peak, bar_width, self.accent))
            text.append(f"{count:>{count_width},}", style=DIM)
            if i < len(leaders):
                text.append("\n")
        return text

    def redraw_sized(self):
        self.query_one("#top-artists", Panel).update(self.top_artists(self.summary_data[0]))
        self.query_one("#rhythm", Panel).update(self.heatmap(self.summary_data[4]))

    def on_resize(self, event):
        self.call_after_refresh(self.redraw_sized)

    @on(Select.Changed, "#rank-kind")
    def kind_changed(self, event):
        self.show_rankings(event.value)

    def show_rankings(self, kind):
        kind = kind if isinstance(kind, int) else 0
        table = self.query_one("#rankings", DataTable)
        table.clear()
        leaders = self.summary_data[kind].most_common(100)
        peak = leaders[0][1] if leaders else 1
        for i, (name, count) in enumerate(leaders, 1):
            label = f"{name[1]} · {name[0]}" if isinstance(name, tuple) else name
            table.add_row(Text(str(i), style=FAINT), Text(label, style=TEXT), f"{count:,}",
                          bar(count, peak, 20, self.accent))

    def show_discoveries(self):
        artists, _, _, _, _, discoveries = self.summary_data
        table = self.query_one("#discoveries", DataTable)
        table.clear()
        for artist, day in sorted(discoveries.items(), key=lambda item: (item[1], item[0]))[:500]:
            table.add_row(f"{day:%d %b %Y}", Text(artist, style=TEXT), f"{artists[artist]:,}")

    def play_line(self, position):
        stamp, artist, album, title = self.rows[position - 1]
        text = Text(f"#{position:,}  ", style=f"bold {self.accent}")
        text.append(f"{title}\n", style=f"bold {TEXT}")
        text.append(f"      {artist}", style=TEXT)
        text.append(f" · {album}" if album else "", style=DIM)
        text.append(f"\n      {played(stamp):%a %d %b %Y · %H:%M} UTC", style=DIM)
        return text

    def landmarks(self):
        total = len(self.rows)
        if not total:
            return self.empty()
        marks = [mark for mark in LANDMARKS if mark <= total]
        if marks[-1] != total:
            marks.append(total)
        width = len(f"#{total:,}") + 2
        text = Text()
        for i, mark in enumerate(marks):
            stamp, artist, _, title = self.rows[mark - 1]
            text.append(f"{f'#{mark:,}':<{width}}", style=f"bold {self.accent}")
            text.append(title, style=f"bold {TEXT}")
            text.append(f" · {artist}\n", style=TEXT)
            text.append(" " * width + f"{played(stamp):%a %d %b %Y}", style=DIM)
            text.append("  latest" if mark == total else "", style=FAINT)
            if i + 1 < len(marks):
                text.append("\n")
        return text

    def streaks(self):
        days = sorted(self.summary_data[3])
        if not days:
            return self.empty()
        best = run = (1, days[0], days[0])
        gap = (0, days[0], days[0])
        for before, day in zip(days, days[1:]):
            step = (day - before).days
            run = (run[0] + 1, run[1], day) if step == 1 else (1, day, day)
            best = max(best, run, key=lambda item: item[0])
            if step - 1 > gap[0]:
                gap = (step - 1, before, day)
        text = Text(f"{best[0]:,}", style=f"bold {self.accent}")
        text.append(" days in a row  ", style=TEXT)
        text.append(f"{best[1]:%d %b} – {best[2]:%d %b %Y}\n", style=DIM)
        text.append(f"{gap[0]:,}", style=f"bold {self.accent}")
        text.append(" days without a play  " if gap[0] != 1 else " day without a play  ", style=TEXT)
        text.append(f"after {gap[1]:%d %b %Y}" if gap[0] else "none yet", style=DIM)
        return text

    @on(Input.Submitted, "#ordinal")
    def milestone(self, event):
        value = event.value
        position = int(value) if value.isascii() and value.isdecimal() and len(value) <= 6 else 0
        panel = self.query_one("#milestone", Panel)
        if not 1 <= position <= len(self.rows):
            panel.update(Text(f"Choose a number from 1 to {len(self.rows):,}.", style=DIM))
            return
        panel.update(self.play_line(position))
