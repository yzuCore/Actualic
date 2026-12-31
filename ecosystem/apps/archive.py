from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
from math import atan2, cos, hypot, pi, sin, tau
from pathlib import Path

from textual.binding import Binding

from ecosystem.history import archive_store, listening_rows, listening_summary
from ecosystem.studio.rooms.archive import DAYS, LANDMARKS, MONTHS, last_months, monthly, played

from .kit import Card, StudioApp
from .prefs import ON_OFF, Option, numbers
from .sheet import cut
from .themes import mix

PAGES = ("Player", "Year wall", "Charts", "Clock", "Finds", "Milestones")
SPANS = ((0, "all time"), (365, "last year"), (90, "last 90 days"), (30, "last 30 days"), (7, "last week"))
KINDS = ("artists", "albums", "tracks")
DATABASES = (".sqlite3", ".sqlite", ".db")


def streaks(days):
    best, start, run, first, last = 0, None, 0, None, None
    for day in sorted(days):
        if last is not None and day - last == timedelta(1):
            run += 1
        else:
            run, first = 1, day
        if run > best:
            best, start = run, first
        last = day
    return best, start, run


class ArtistCard(Card):
    wide, tall = 76, 26

    def __init__(self, artist, rows, everything):
        super().__init__()
        self.heading, self.rows, self.everything = artist, rows, everything

    def body(self, sheet):
        ink, rows, half = sheet.ink, self.rows, sheet.width // 2
        months = last_months(self.everything)
        counts = monthly(rows, months)
        first, last = played(rows[0][0]), played(rows[-1][0])
        sheet.put(3, 2, f"{len(rows):,}", ink.accent, bold=True)
        sheet.put(4 + len(f"{len(rows):,}"), 2, f"plays, {100 * len(rows) / len(self.everything):.1f}% of everything", ink.text)
        sheet.put(3, 3, f"First heard {first:%d %b %Y}, last {last:%d %b %Y}", ink.dim)
        wide = max(2, (sheet.width - 8) // max(1, len(months)) - 1)
        sheet.columns(3, 5, 5, counts, ink.accent, wide=wide, gap=1)
        for i, (_, month) in enumerate(months):
            sheet.put(3 + i * (wide + 1), 10, MONTHS[month - 1][:wide], ink.faint)
        for x, title, names in (
            (3, "Tracks", Counter(row[3] for row in rows)),
            (half + 1, "Albums", Counter(row[2] for row in rows if row[2])),
        ):
            sheet.put(x, 12, title, ink.second, bold=True)
            for i, (name, count) in enumerate(names.most_common(sheet.height - 15)):
                sheet.right(x + 5, 13 + i, f"{count:,}", ink.accent)
                sheet.put(x + 6, 13 + i, name, ink.text, limit=half - 9)


class Archive(StudioApp):
    key = "archive"
    USES = ("lastfm_user", "env_file")
    READS = "A Last.fm recent tracks export (.json), or an Archive database (.sqlite3), which opens read-only."
    ABOUT = (
        "Your Last.fm history on a record player. Pick a sleeve to play it, or turn the pages for the year, the charts, "
        "the hours you listen, new finds and milestones. Times are in UTC."
    )
    OWN = (
        Option(
            "spin",
            "Turntable speed",
            (("33", "33 rpm"), ("45", "45 rpm"), ("78", "78 rpm"), ("0", "stopped")),
            "How fast the record turns.",
        ),
        Option(
            "sleeves",
            "Sleeves show",
            (("albums", "albums"), ("artists", "artists"), ("tracks", "tracks")),
            "What's in the crate.",
        ),
        Option("span", "Period", SPANS, "Which plays count everywhere except the year wall and milestones."),
        Option("sync", "Sync on opening", ON_OFF, "Fetch new plays from Last.fm when the app opens."),
        Option(
            "replay", "Replay takes", numbers(20, 10, 40, 60, unit=" seconds"), "How long Space takes to play your history back."
        ),
        Option("week", "Weeks start on", ((0, "Monday"), (6, "Sunday")), "For the year wall and the clock."),
    )
    GUIDE = (
        (
            "The player",
            (
                ("← →", "Flick through the crate"),
                ("Enter", "Open the artist"),
                ("w", "Albums, artists or tracks in the crate"),
                ("Space", "Replay your history from the first play. Again stops it"),
            ),
        ),
        (
            "Pages",
            (
                ("1 to 6, Tab", "Player, year wall, charts, clock, finds and milestones"),
                ("p", "Change the period"),
                ("↑ ↓", "Move through a list"),
                ("← →", "On the year wall, change the year. In charts, change column"),
            ),
        ),
        ("Your plays", (("u", "Choose a Last.fm user"), ("r", "Sync new plays"), ("e", "Save the charts as CSV"))),
    )
    BINDINGS = [
        *(Binding(str(i + 1), f"page({i})", show=False) for i in range(6)),
        Binding("tab", "turn(1)", show=False, priority=True),
        Binding("shift+tab", "turn(-1)", show=False, priority=True),
        Binding("left", "along(-1)", show=False),
        Binding("right", "along(1)", show=False),
        Binding("up", "down(-1)", show=False),
        Binding("down", "down(1)", show=False),
        Binding("pageup", "down(-10)", show=False),
        Binding("pagedown", "down(10)", show=False),
        Binding("enter", "look", show=False),
        Binding("space", "replay", show=False),
        Binding("w", "sleeves", show=False),
        Binding("p", "period", show=False),
        Binding("u", "user", show=False),
        Binding("r", "sync", show=False),
        Binding("e", "save", show=False),
    ]

    def __init__(self, rows=(), **kwargs):
        super().__init__(**kwargs)
        self.page, self.at, self.column, self.scroll, self.year = 0, 0, 0, 0, None
        self.replaying, self.turned = None, 0.0
        self.load(list(rows))

    def load(self, rows):
        self.all = sorted(rows)
        self.recount()

    def recount(self):
        days = self.pref("span")
        rows = self.all
        if days and rows:
            since = rows[-1][0] - days * 86_400
            rows = [row for row in rows if row[0] > since]
        self.rows = rows
        self.artists, self.albums, self.tracks, self.days, self.hours, _ = listening_summary(rows, None)
        self.year_days = Counter(played(row[0]).date() for row in self.all)
        found = {}
        for stamp, artist, _, track in self.all:
            found.setdefault(artist, (stamp, track))
        self.found = sorted(((stamp, artist, track) for artist, (stamp, track) in found.items()), reverse=True)
        years = sorted({day.year for day in self.year_days}) or [date.today().year]
        self.years, self.year = years, years[-1] if self.year not in years else self.year
        self.at = 0

    def preferred(self, key):
        if key == "span":
            self.recount()
        super().preferred(key)

    def facts(self):
        if not self.all:
            return [("off", self.busy or "no plays yet")]
        return [
            ("ok", f"{len(self.all):,} plays by {len(self.found):,} artists"),
            ("ok", f"since {played(self.all[0][0]):%d %B %Y}"),
        ]

    def opened(self, path):
        path = Path(path)
        if path.suffix.casefold() in DATABASES:
            rows = archive_store(path)
        else:
            if path.stat().st_size > 8 * 1024 * 1024:
                raise ValueError("Choose a file smaller than 8 MiB.")
            rows = listening_rows(json.loads(path.read_text(encoding="utf-8")))
        if not rows:
            raise ValueError("There are no plays in that file.")
        self.load(rows)

    def start(self):
        if self.sources is None:
            return
        user = self.sources.settings.get("lastfm_user")
        if not user:
            self.state, self.source = "waiting", "no Last.fm user yet, press u"
            return
        kept = self.sources.cached_plays(user)
        if kept:
            self.arrived(kept)
        if self.pref("sync") or not kept:
            self.action_sync()

    def arrived(self, rows):
        self.load(rows)
        self.state, self.source = "live", f"{self.sources.settings.get('lastfm_user')} on Last.fm"

    def action_sync(self):
        user = self.sources and self.sources.settings.get("lastfm_user")
        if not user:
            return self.say(
                "Choose a Last.fm user with u first." if self.sources else "Start without --sample to use Last.fm.", "warn"
            )
        before = len(self.all)

        def progress(page, pages, total):
            self.tell(f"syncing {page} of {pages}, {total:,} plays")

        def done(rows):
            self.arrived(rows)
            new = len(rows) - before
            self.say(f"{new:,} new play{'s' * (new != 1)}." if new > 0 else "You're up to date.")

        def failed(error):
            if self.state != "live":
                self.state, self.source = "waiting", str(error)
            self.say(f"Last.fm: {error}", "bad", 8)

        self.fetch("syncing with Last.fm", lambda: self.sources.lastfm_sync(user, progress), done, failed)

    def action_user(self):
        if self.sources is None:
            return self.say("Start without --sample to use Last.fm.", "warn")
        self.ask_field("lastfm_user")

    def crate(self):
        kind = self.pref("sleeves")
        if kind == "artists":
            return [(name, name, count) for name, count in self.artists.most_common(300)]
        source = self.albums if kind == "albums" else self.tracks
        return [(name, artist, count) for (artist, name), count in source.most_common(300)]

    def action_page(self, page):
        self.page, self.scroll = page, 0
        self.changed()

    def action_turn(self, by):
        self.action_page((self.page + by) % 6)

    def action_along(self, by):
        if self.page == 1:
            place = self.years.index(self.year) + by
            self.year = self.years[max(0, min(len(self.years) - 1, place))]
        elif self.page == 2:
            self.column, self.at = (self.column + by) % 3, 0
        else:
            self.at = max(0, min(len(self.crate()) - 1, self.at + by))
        self.changed()

    def action_down(self, by):
        if self.page == 2:
            self.at = max(0, min(len(self.chart(self.column)) - 1, self.at + by))
        elif self.page in (4, 5):
            self.scroll = max(0, self.scroll + by)
        elif self.page == 1:
            return self.action_along(by)
        else:
            self.at = max(0, min(len(self.crate()) - 1, self.at + by * 5))
        self.changed()

    def chart(self, column):
        if column == 0:
            return [(name, "", count) for name, count in self.artists.most_common(500)]
        source = self.albums if column == 1 else self.tracks
        return [(name, artist, count) for (artist, name), count in source.most_common(500)]

    def pick(self, i, column=None):
        if i == self.at and column in (None, self.column):
            return self.action_look()
        self.at, self.column = i, self.column if column is None else column
        self.changed()

    def action_look(self):
        if self.page == 2:
            rows = self.chart(self.column)
            artist = (rows[self.at][1] or rows[self.at][0]) if rows else None
        elif self.page == 4:
            artist = self.found[min(self.scroll, len(self.found) - 1)][1] if self.found else None
        else:
            crate = self.crate()
            artist = crate[self.at][1] if crate else None
        if artist:
            self.show_artist(artist)

    def show_artist(self, artist):
        self.push_screen(ArtistCard(artist, [row for row in self.all if row[1] == artist], self.all))

    def action_sleeves(self):
        option = self.option["sleeves"]
        self.at, self.page = 0, 0
        self.set_pref(option, option.step(self.pref("sleeves"), 1))

    def action_period(self):
        option = self.option["span"]
        self.set_pref(option, option.step(self.pref("span"), 1))
        self.say(f"Period: {option.name(self.pref('span'))}", seconds=2)

    def action_replay(self):
        if self.replaying is not None:
            self.replaying = None
        elif not self.all:
            self.say("There's nothing to replay yet.", "warn")
        elif self.still or self.pref("motion") == "still":
            self.say("Motion is still in the settings, and a replay is all motion.", "warn")
        else:
            self.page, self.replaying, self.tally, self.reached = 0, self.clock_run, Counter(), 0
        self.changed()

    def action_save(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["chart", "rank", "name", "artist", "plays"])
        for column, kind in enumerate(KINDS):
            for rank, row in enumerate(self.chart(column), 1):
                name, artist = (f"'{cell}" if cell[:1] in ("=", "+", "-", "@") else cell for cell in row[:2])
                writer.writerow([kind, rank, name, artist, row[2]])
        self.save_text(f"listening-{datetime.now():%Y%m%d}.csv", out.getvalue(), "The charts")

    def things(self):
        rows = [
            (name, f"{count:,} plays", lambda name=name: self.show_artist(name)) for name, count in self.artists.most_common()
        ]
        for kind, source in (("album", self.albums), ("track", self.tracks)):
            rows += [
                (name, f"{kind} by {artist}", lambda artist=artist: self.show_artist(artist))
                for (artist, name), _ in source.most_common(4000)
            ]
        return rows

    def step(self):
        self.moving = self.page == 0 and bool(self.all) and (self.pref("spin") != "0" or self.replaying is not None)
        super().step()

    def draw(self, sheet):
        if self.too_small(sheet, 60, 20):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        sheet.fill(0, 0, w, 1, ink.accent, " ")
        on = ink.on(ink.accent)
        sheet.put(1, 0, "ARCHIVE", on, ink.accent, bold=True)
        sheet.put(11, 0, dict(SPANS)[self.pref("span")], on, ink.accent)
        number = f"{len(self.rows):,} plays   {self.time_now()}"
        sheet.right(w - 1, 0, number, on, ink.accent)
        words, tone = self.badge()
        sheet.right(w - 1, 1, cut(words, w // 2 - 4), tone)
        x = 1
        for i, name in enumerate(PAGES):
            label = f"{i + 1} {name}" if w >= 110 else name if i == self.page else str(i + 1)
            sheet.put(x, 1, label, ink.accent if i == self.page else ink.dim, bold=i == self.page)
            sheet.hit(x, 1, len(label) + 1, 1, lambda i=i: self.action_page(i))
            x += len(label) + 3
        if not self.all:
            self.empty(sheet)
        else:
            (self.player, self.wall, self.charts, self.clock, self.finds, self.milestones)[self.page](sheet, 0, 3, w, h - 4)
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("Enter", "artist", "look"),
                ("Space", "stop" if self.replaying is not None else "replay", "replay"),
                ("w", "sleeves", "sleeves"),
                ("p", "period", "period"),
                ("u", "user", "user"),
                ("r", "sync", "sync"),
                ("f", "find", "find"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def empty(self, sheet):
        ink, w, h = sheet.ink, sheet.width, sheet.height
        self.disc(sheet, w // 2, h // 2 - 2, min(w // 4, h // 2 - 5), 0.4, ink.line, ink.faint)
        sheet.middle(0, w, h - 5, self.busy or "The crate is empty.", ink.text, bold=True)
        sheet.middle(0, w, h - 4, "" if self.busy else "u chooses a Last.fm user, o opens an export", ink.dim)

    def disc(self, sheet, cx, cy, radius, angle, first, second):
        ink = sheet.ink
        groove = ink.tint(ink.text, 0.10)
        for y in range(-radius, radius + 1):
            for x in range(-radius * 2, radius * 2 + 1):
                far = hypot(x / 2, y) / (radius + 0.35)
                if far > 1:
                    continue
                turn = (atan2(y, x / 2) - angle) % tau
                if far > 0.40:
                    fixed = (turn + angle) % pi
                    shine = max(0, 1 - abs(fixed - 0.8) * 3.2)
                    ring = int(far * radius * 2)
                    letter = "░" if shine > 0.35 else "·" if ring % 2 else " "
                    tone = mix(ink.line, ink.text, min(0.7, shine * 0.6))
                    sheet.put(cx + x, cy + y, letter, tone, groove if far < 0.97 else ink.tint(ink.text, 0.18))
                elif far > 0.07:
                    sheet.put(cx + x, cy + y, " ", None, first if turn < pi else second)
                else:
                    sheet.put(cx + x, cy + y, "●", ink.text, ink.bg)

    def player(self, sheet, x, y, width, height):
        ink = sheet.ink
        crate = self.crate()
        rack = 9 if height >= 24 else 6
        deck = height - rack - 1
        radius = min(deck // 2 - 1, width // 6)
        cx, cy = x + radius * 2 + 4, y + deck // 2
        if self.replaying is not None:
            self.replay_step()
        speed = int(self.pref("spin")) / 60 * tau * 0.35
        self.disc(sheet, cx, cy, radius, self.clock_run * speed, ink.tint(ink.accent, 0.75), ink.tint(ink.second, 0.70))
        through = (self.reached / len(self.all)) if self.replaying is not None else self.at / max(1, len(crate) - 1)
        px, py = cx + radius * 2 + 5, cy - radius + 1
        reach = 0.92 - 0.44 * through
        tx, ty = cx + radius * 2 * reach * cos(0.35), cy + radius * reach * sin(0.35)
        steps = max(1, int(abs(ty - py)))
        for i in range(steps + 1):
            k = i / steps
            sheet.put(round(px + (tx - px) * k), round(py + (ty - py) * k), "╱" if tx < px - 2 else "│", ink.text, bold=True)
        sheet.put(px - 1, py - 1, "(◍)", ink.dim)
        sheet.put(round(tx) - 1, round(ty), "▟", ink.second, bold=True)
        left = px + 6
        room = x + width - left - 2
        if room >= 20:
            if self.replaying is not None:
                self.replay_panel(sheet, left, y, room, deck)
            else:
                self.sleeve_notes(sheet, left, y, room, deck, crate)
        self.rack(sheet, x, y + deck, width, rack, crate)

    def sleeve_notes(self, sheet, x, y, width, height, crate):
        ink = sheet.ink
        name, artist, count = crate[min(self.at, len(crate) - 1)]
        kind = self.pref("sleeves")
        sheet.put(x, y + 1, "NOW ON THE DECK", ink.faint)
        sheet.put(x, y + 2, name, ink.accent, bold=True, limit=width)
        sheet.put(
            x,
            y + 3,
            artist if kind != "artists" else f"{len({row[3] for row in self.rows if row[1] == artist})} different tracks",
            ink.text,
            limit=width,
        )
        sheet.put(x, y + 5, f"{count:,}", ink.second, bold=True)
        sheet.put(x + len(f"{count:,}") + 1, y + 5, f"plays, number {self.at + 1} of your {kind}", ink.dim, limit=width - 8)
        if height >= 14:
            months = last_months(self.all)
            place = {"artists": 1, "albums": 2, "tracks": 3}[kind]
            counts = monthly(self.all, months, lambda row: row[1] == artist and row[place] == name)
            wide = max(1, min(4, (width - 12) // 12))
            tall = min(6, height - 11)
            sheet.columns(x, y + 7, tall, counts, ink.accent, wide=wide, gap=1)
            for i, (_, month) in enumerate(months):
                sheet.put(x + i * (wide + 1), y + 7 + tall, MONTHS[month - 1][:wide], ink.faint)
            self.track_list(sheet, x, y + tall + 9, width, height - tall - 12, artist, name if kind == "albums" else None)
        today = date.today()
        past = [
            row
            for row in self.all
            if (when := played(row[0])).month == today.month and when.day == today.day and when.year < today.year
        ]
        if height >= 17:
            words = (
                f"On this day in {played(past[-1][0]).year}: {past[-1][3]}, {past[-1][1]}"
                if past
                else f"Most played: {self.artists.most_common(1)[0][0]}"
            )
            sheet.put(x, y + height - 2, words, ink.dim, limit=width)

    def track_list(self, sheet, x, y, width, height, artist, album):
        if height < 3:
            return
        ink = sheet.ink
        tracks = Counter(row[3] for row in self.rows if row[1] == artist and album in (None, row[2]))
        for i, (name, count) in enumerate(tracks.most_common(height)):
            sheet.right(x + 2, y + i, i + 1, ink.faint)
            end = sheet.put(x + 4, y + i, name, ink.text, limit=width - 12)
            sheet.put(end + 1, y + i, "·" * max(0, x + width - end - 8), ink.line)
            sheet.right(x + width, y + i, f"{count:,}", ink.second)

    def replay_step(self):
        through = (self.clock_run - self.replaying) / self.pref("replay")
        goal = min(len(self.all), int(through * len(self.all)))
        for row in self.all[self.reached : goal]:
            self.tally[row[1]] += 1
        self.reached = goal
        if through >= 1.15:
            self.replaying = None
            self.say(f"That was {len(self.all):,} plays.")

    def replay_panel(self, sheet, x, y, width, height):
        ink = sheet.ink
        row = self.all[max(0, self.reached - 1)]
        sheet.put(x, y + 1, f"{played(row[0]):%d %B %Y}", ink.accent, bold=True)
        sheet.put(x, y + 2, f"{row[3]}, {row[1]}", ink.dim, limit=width)
        sheet.bar(x, y + 3, width, self.reached, len(self.all), ink.second)
        top = self.tally.most_common(height - 6)
        for i, (name, count) in enumerate(top):
            size = max(1, round(count / top[0][1] * (width - 8)))
            back = ink.tint(ink.accent if i == 0 else ink.second, 0.45 if i == 0 else 0.25)
            sheet.fill(x, y + 5 + i, size, 1, back)
            sheet.put(x + 1, y + 5 + i, name, ink.text, bold=i == 0, limit=width - 9)
            sheet.right(x + width, y + 5 + i, f"{count:,}", ink.dim)

    def rack(self, sheet, x, y, width, height, crate):
        ink = sheet.ink
        wide = 15
        fit = (width - 4) // (wide + 1)
        first = max(0, min(self.at - fit // 2, len(crate) - fit))
        for i, (name, artist, count) in enumerate(crate[first : first + fit]):
            n, chosen = first + i, first + i == self.at
            left, top = x + 2 + i * (wide + 1), y + (0 if chosen else 1)
            tone = (ink.accent, ink.second, ink.ok, ink.warn)[sum(map(ord, artist)) % 4]
            back = ink.tint(tone, 0.42 if chosen else 0.20)
            sheet.box(left, top, wide, height, fore=tone if chosen else ink.line, back=back)
            pattern = "╱╲─│░·"[sum(map(ord, name)) % 6]
            for r in range(1, height - 4):
                for c in range(wide - 2):
                    if (r * 3 + c * (1 + sum(map(ord, name)) % 3)) % 5 == 0:
                        sheet.put(left + 1 + c, top + r, pattern, tone if chosen else ink.tint(tone, 0.6))
            sheet.put(left + 1, top + max(1, height - 4), name, ink.text, bold=chosen, limit=wide - 2)
            if height >= 6:
                sheet.put(left + 1, top + height - 3, artist, ink.dim, limit=wide - 2)
            sheet.right(left + wide - 1, top + height - 2, f"{count:,}", ink.text)
            sheet.hit(left, top, wide, height, lambda n=n: self.pick(n))
        sheet.put(x, y + height, "▔" * width, ink.line)

    def wall(self, sheet, x, y, width, height):
        ink, year = sheet.ink, self.year
        start = date(year, 1, 1)
        first = self.pref("week")
        offset = (start.weekday() - first) % 7
        wide = max(1, min(3, (width - 8) // 54))
        tall = 2 if height >= 24 else 1
        counts = {day: count for day, count in self.year_days.items() if day.year == year}
        peak = max(counts.values(), default=0)
        left = x + max(6, (width - 54 * wide) // 2)
        sheet.put(left, y, str(year), ink.accent, bold=True)
        total = sum(counts.values())
        sheet.put(left + 6, y, f"{total:,} plays on {len(counts)} days", ink.text)
        if len(self.years) > 1:
            sheet.put(left + 34, y, "← → other years", ink.faint)
        for i in range(7):
            if i % 2 == 0:
                sheet.put(left - 4, y + 3 + i * tall, DAYS[(i + first) % 7], ink.faint)
        for n in range(366):
            day = start + timedelta(n)
            if day.year != year:
                break
            week, row = divmod(n + offset, 7)
            if day.day == 1:
                sheet.put(left + (week + bool(row)) * wide, y + 2, MONTHS[day.month - 1], ink.dim)
            count = counts.get(day, 0)
            tone = ink.tint(ink.accent, 0.22 + 0.78 * (count / peak) ** 0.6) if count else ink.raised
            for r in range(tall):
                sheet.put(
                    left + week * wide,
                    y + 3 + row * tall + r,
                    " " * wide if wide > 1 else "■",
                    tone if wide == 1 else None,
                    tone if wide > 1 else None,
                )
        row = y + 4 + 7 * tall
        if row + 8 < y + height:
            months = [(year, month) for month in range(1, 13)]
            sums = Counter()
            for day, count in counts.items():
                sums[day.month] += count
            size = max(2, (54 * wide) // 12 - 1)
            tops = min(8, y + height - row - 2)
            sheet.columns(left, row, tops, [sums[month] for _, month in months], ink.second, wide=size, gap=1)
            for i in range(12):
                sheet.put(left + i * (size + 1), row + tops, f"{MONTHS[i][:size]}", ink.dim)
                if size >= 6 and sums[i + 1]:
                    sheet.right(left + i * (size + 1) + size, row + tops, f"{sums[i + 1]:,}", ink.faint)

    def charts(self, sheet, x, y, width, height):
        ink = sheet.ink
        shown = 3 if width >= 108 else 1
        size = (width - 2) // shown
        for place in range(shown):
            column = place if shown == 3 else self.column
            rows, left, active = self.chart(column), x + 1 + place * size, column == self.column
            sheet.put(left + 1, y, KINDS[column].upper(), ink.accent if active else ink.dim, bold=True)
            sheet.put(left + 10, y, f"{len(rows):,}" + ("+" if len(rows) == 500 else ""), ink.faint)
            room = (height - 2) // 2
            first = max(0, min(self.at - room + 1, len(rows) - room)) if active else 0
            peak = rows[0][2] if rows else 1
            for i, (name, artist, count) in enumerate(rows[first : first + room]):
                row, n = y + 2 + i * 2, first + i
                chosen = active and n == self.at
                if chosen:
                    sheet.fill(left, row, size - 1, 2, ink.tint(ink.accent, 0.22))
                sheet.right(left + 4, row, n + 1, ink.second if n < 3 else ink.faint, bold=n < 3)
                end = sheet.put(left + 5, row, name, ink.text, bold=chosen, limit=size - 14)
                if artist and end < left + size - 14:
                    sheet.put(end + 1, row, artist, ink.dim, limit=left + size - 9 - end)
                sheet.right(left + size - 2, row, f"{count:,}", ink.accent)
                sheet.bar(
                    left + 5,
                    row + 1,
                    size - 8,
                    count,
                    peak,
                    (ink.accent, ink.second, ink.ok)[column],
                    ink.bg if not chosen else ink.tint(ink.accent, 0.22),
                )
                sheet.hit(left, row, size - 1, 2, lambda n=n, column=column: self.pick(n, column))

    def clock(self, sheet, x, y, width, height):
        ink = sheet.ink
        hours = [sum(self.hours[day][hour] for day in range(7)) for hour in range(24)]
        peak = max(hours) or 1
        radius = min(height // 2 - 2, width // 5)
        cx, cy = x + radius * 2 + 6, y + height // 2
        now = datetime.now(timezone.utc).hour
        for hour, count in enumerate(hours):
            angle = hour / 24 * tau - pi / 2
            size = 0.30 + 0.62 * count / peak
            best = count == peak
            for step in range(int(radius * 3)):
                far = 0.30 + step / (radius * 3) * 0.70
                if far > size:
                    break
                for side in (-0.07, 0, 0.07):
                    px, py = cx + cos(angle + side) * far * radius * 2, cy + sin(angle + side) * far * radius
                    sheet.put(
                        round(px),
                        round(py),
                        "█" if best else "▓",
                        ink.second if best else mix(ink.bg, ink.accent, 0.35 + 0.65 * far),
                    )
            if hour % 3 == 0:
                sheet.put(
                    round(cx + cos(angle) * radius * 2.1) - 1,
                    round(cy + sin(angle) * radius * 1.04),
                    f"{hour:02}",
                    ink.text if hour == now // 3 * 3 else ink.dim,
                )
        best = hours.index(peak)
        sheet.middle(cx - 6, 13, cy - 1, "you peak at", ink.dim)
        sheet.middle(cx - 6, 13, cy, f"{best:02}:00", ink.second, bold=True)
        left = cx + radius * 2 + 10
        wide = min(3, (x + width - left - 6) // 24)
        if wide < 1:
            return
        top = y + max(1, height // 2 - 8)
        first = self.pref("week")
        most = max((self.hours[day][hour] for day in range(7) for hour in range(24)), default=1) or 1
        for i in range(7):
            day = (i + first) % 7
            sheet.put(left, top + i * 2, DAYS[day], ink.dim)
            for hour in range(24):
                count = self.hours[day][hour]
                tone = ink.tint(ink.accent, 0.15 + 0.85 * (count / most) ** 0.7) if count else ink.raised
                sheet.put(
                    left + 5 + hour * wide,
                    top + i * 2,
                    "■" * wide if wide == 1 else " " * wide,
                    tone if wide == 1 else None,
                    None if wide == 1 else tone,
                )
        for hour in range(0, 24, 6):
            sheet.put(left + 5 + hour * wide, top + 14, f"{hour:02}:00", ink.faint)
        totals = [sum(self.hours[day].values()) for day in range(7)]
        weekend = totals[5] + totals[6]
        sheet.put(left, top + 16, f"Busiest day: {DAYS[totals.index(max(totals))]}", ink.text)
        sheet.put(left, top + 17, f"{100 * weekend / max(1, sum(totals)):.0f}% of plays are at the weekend", ink.dim)

    def finds(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.put(x + 2, y, "FIRST PLAYS", ink.accent, bold=True)
        sheet.put(x + 15, y, f"{len(self.found):,} artists, newest first", ink.dim)
        room = height - 2
        self.scroll = min(self.scroll, max(0, len(self.found) - 1))
        first = max(0, min(self.scroll - room // 2, len(self.found) - room))
        year = None
        for i, (stamp, artist, track) in enumerate(self.found[first : first + room]):
            row, when, chosen = y + 2 + i, played(stamp), first + i == self.scroll
            if chosen:
                sheet.fill(x + 1, row, width - 2, 1, ink.tint(ink.accent, 0.25))
            if when.year != year:
                sheet.put(x + 2, row, str(when.year), ink.second, bold=True)
                year = when.year
            sheet.put(x + 8, row, f"{when:%d %b}", ink.dim)
            sheet.put(x + 16, row, "◆" if chosen else "│", ink.accent if chosen else ink.edge)
            sheet.put(x + 19, row, artist, ink.text, bold=chosen, limit=width // 3)
            sheet.put(x + 21 + width // 3, row, f"with {track}", ink.dim, limit=width // 3)
            sheet.right(x + width - 2, row, f"{self.artists.get(artist, 0):,}", ink.accent)
            sheet.hit(
                x,
                row,
                width,
                1,
                lambda n=first + i: (setattr(self, "scroll", n), self.changed()) if n != self.scroll else self.action_look(),
            )

    def milestones(self, sheet, x, y, width, height):
        ink, best = sheet.ink, streaks(self.year_days)
        days = max(1, (played(self.all[-1][0]).date() - played(self.all[0][0]).date()).days + 1)
        busiest = max(self.year_days.items(), key=lambda row: row[1])
        facts = [
            ("Longest streak", f"{best[0]} days, from {best[1]:%d %b %Y}"),
            ("Streak at the end", f"{best[2]} day{'s' * (best[2] != 1)}"),
            ("Busiest day", f"{busiest[0]:%d %b %Y}, {busiest[1]:,} plays"),
            ("Average", f"{len(self.all) / days:.1f} plays a day"),
        ]
        size = (width - 4) // len(facts) if width >= 100 else (width - 4) // 2
        for i, (label, value) in enumerate(facts):
            left, top = (x + 2 + i * size, y) if width >= 100 else (x + 2 + i % 2 * size, y + i // 2 * 4)
            sheet.box(left, top, size - 1, 4, fore=ink.line)
            sheet.put(left + 2, top + 1, label, ink.dim, limit=size - 5)
            sheet.put(left + 2, top + 2, value, ink.text, bold=True, limit=size - 5)
        top = y + (5 if width >= 100 else 9)
        reached = [mark for mark in LANDMARKS if mark <= len(self.all)]
        ahead = next((mark for mark in LANDMARKS if mark > len(self.all)), None)
        rows = [(f"Play {mark:,}", self.all[mark - 1]) for mark in reached]
        room = y + height - top - 2
        for i, (label, (stamp, artist, _, track)) in enumerate(reversed(rows[-room:])):
            sheet.put(x + 3, top + i, "●", ink.accent if i == 0 else ink.edge)
            sheet.put(x + 6, top + i, label, ink.second, bold=True)
            sheet.put(x + 20, top + i, f"{played(stamp):%d %b %Y}", ink.dim)
            sheet.put(x + 34, top + i, f"{track}, {artist}", ink.text, limit=width - 38)
        if ahead:
            sheet.put(x + 3, y + height - 1, f"{ahead - len(self.all):,} to go until play {ahead:,}", ink.dim)
            sheet.bar(x + 40, y + height - 1, max(4, width - 44), len(self.all), ahead, ink.accent)

    def scrolled(self, by, event):
        self.action_down(by) if self.page else self.action_along(by)


__all__ = ["Archive", "streaks"]
