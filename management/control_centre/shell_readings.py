"""graph: how a bot's memory, processor use and Discord delay have changed, and how each release compares.

    graph                     memory of the chosen bot over the last day
    graph ping @beta 6        Discord delay on beta over six hours

The control centre saves one reading a minute for each bot while it is open, and keeps them for a week on this
computer. A gap means it was closed or couldn't reach the bot.
"""

from __future__ import annotations

import json
import time

from rich.text import Text

from management.control_centre.palette import DIM, PURPLE
from management.control_centre.status import size

FILE = ".readings.jsonl"
EVERY = 60
KEEP = 7 * 24 * 3600
WIDTH = 60
BARS = "▁▂▃▄▅▆▇█"
FIGURES = {
    "memory": ("Memory", "memory_bytes", size),
    "cpu": ("Processor", "cpu_percent", lambda value: f"{value:.1f}%"),
    "ping": ("Discord delay", "latency_ms", lambda value: f"{value:.0f} ms"),
}


class Readings:
    """The shell's graph command. Shell supplies the rest."""

    def start_readings(self):
        self.last_reading, self.readings_trimmed = {}, False

    def saved_readings(self):
        rows = []
        try:
            with (self.home / FILE).open(encoding="utf-8") as lines:
                for line in lines:
                    try:
                        row = json.loads(line)
                        row["at"], row["bot"]
                    except (ValueError, TypeError, KeyError):
                        continue  # A line cut short when the computer was switched off.
                    rows.append(row)
        except OSError:
            pass
        return rows

    def remember(self, snaps, now=None):
        """Save at most one reading a minute for each bot. A full disk must never stop the control centre."""
        now = int(now or time.time())
        rows = []
        for snap in snaps:
            figures = {key: getattr(snap, field) for key, (_, field, _) in FIGURES.items()}
            if now - self.last_reading.get(snap.name, 0) < EVERY or all(value is None for value in figures.values()):
                continue
            self.last_reading[snap.name] = now
            rows.append({"at": now, "bot": snap.name, "version": snap.version, **figures})
        if not rows:
            return
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            if not self.readings_trimmed:
                self.readings_trimmed = True
                kept = [row for row in self.saved_readings() if now - row["at"] < KEEP]
                new = self.home / f"{FILE}.new"
                new.write_text("".join(json.dumps(row) + "\n" for row in kept), encoding="utf-8")
                new.replace(self.home / FILE)
            with (self.home / FILE).open("a", encoding="utf-8") as file:
                file.writelines(json.dumps(row) + "\n" for row in rows)
        except OSError:
            pass

    def graph(self, args, now=None):
        now = int(now or time.time())
        figure, hours, names = "memory", 24, []
        for word in args:
            if word in FIGURES:
                figure = word
            elif word.isdigit() and 1 <= int(word) <= 168:
                hours = int(word)
            elif word.startswith("@"):
                names.append(word)
            else:
                return self.complain("Use: graph [memory|cpu|ping] [@bot] [hours, up to 168].")
        bot, _ = self.target(names)
        title, _, shown = FIGURES[figure]
        start = now - hours * 3600
        rows = [row for row in self.saved_readings()
                if row["bot"] == bot and start < row["at"] <= now and row.get(figure) is not None]
        if not rows:
            return self.note(f"No {title.lower()} readings for {bot} in the last {hours} hours. "
                             "They are saved once a minute while the control centre is open.")
        values = [row[figure] for row in rows]
        self.say(f"{title} on {bot}, last {hours} hour{'s' * (hours != 1)}")
        self.say(self.bars(rows, figure, start, hours * 3600), PURPLE)
        self.say(f"now {shown(values[-1])} · lowest {shown(min(values))} · highest {shown(max(values))}", DIM)
        releases = {}
        for row in rows:
            releases.setdefault(row.get("version") or "unknown", []).append(row[figure])
        if len(releases) > 1:
            for version, found in releases.items():
                self.say(f"  {version:<20} average {shown(sum(found) / len(found)):<10} highest {shown(max(found)):<10} "
                         f"{len(found)} reading{'s' * (len(found) != 1)}")

    @staticmethod
    def bars(rows, figure, start, span):
        """One bar for each slice of time, from zero to the highest. An empty slice stays empty."""
        slots = [[] for _ in range(WIDTH)]
        for row in rows:
            slots[min(WIDTH - 1, (row["at"] - start) * WIDTH // span)].append(row[figure])
        averages = [sum(slot) / len(slot) if slot else None for slot in slots]
        peak = max(value for value in averages if value is not None)
        return Text("".join(" " if value is None else BARS[min(7, int(value * 8 / peak)) if peak else 0]
                            for value in averages))

    def add_readings(self, Command):
        self.add(Command("graph", "Memory, processor use or delay over time, and by release", self.graph,
                         "graph [memory|cpu|ping] [@bot] [hours]", words=tuple(FIGURES)))
