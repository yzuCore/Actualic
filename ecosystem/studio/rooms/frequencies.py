"""Frequencies: the music node's health and load, live from Lavalink or from a saved report."""

import asyncio
from collections import deque
import time

from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable

from ecosystem.workflows import frequencies

from ..parts import Box, Panel, Stat
from ..style import AMBER_HEX, DIM, FAINT, GREEN, RED, TEXT, bar, chip, columns, plural
from .base import NO_DATA, Room

MINT = "#6fd39a"
POLL = 5  # seconds between readings from a live node
SERVER_POLL = 10  # each reading from the server is an SSH connection of its own
SERIES = (("playing", "players playing", "", MINT), ("cpu", "Lavalink CPU", "%", "#5cc8d6"),
          ("memory", "memory used", " MB", "#a68cf0"), ("deficit", "frames dropped", "", AMBER_HEX))


def clock(ms):
    if ms is None:
        return "?"
    minutes, seconds = divmod(ms // 1000, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def uptime(ms):
    if not ms:
        return "-"
    minutes = ms // 60_000
    days, minutes = divmod(minutes, 1440)
    hours, minutes = divmod(minutes, 60)
    return f"{days}d {hours}h" if days else f"{hours}h {minutes}m"


def reading(stats):
    """One chart point from Lavalink's /v4/stats answer."""
    def number(value, scale=1):
        return round(value * scale, 1) if type(value) in (int, float) else 0

    frames = stats.get("frameStats") if isinstance(stats.get("frameStats"), dict) else {}
    cpu = stats.get("cpu") if isinstance(stats.get("cpu"), dict) else {}
    memory = stats.get("memory") if isinstance(stats.get("memory"), dict) else {}
    return {"playing": number(stats.get("playingPlayers")), "players": number(stats.get("players")),
            "cpu": number(cpu.get("lavalinkLoad"), 100), "memory": round(number(memory.get("used")) / 1_048_576),
            "deficit": number(frames.get("deficit"))}


class Frequencies(Room):
    key = "frequencies"
    title = "Frequencies"
    accent = MINT
    summary = "Check the music node"
    audience = "for operators"
    about = ("The music node at a glance: whether its versions match what Actualic expects, which sources and "
             "plugins are loaded, and how busy it is. On an operator's PC, or with the Lavalink password in the bot's .env, Studio "
             "reads the node every few seconds and charts players, CPU, memory and dropped audio frames. "
             "It only reads: nothing here can stop, skip or change playback.")
    accepts = "a saved node report (.json) with info, stats and queue"
    HINTS = (("↑↓", "queue"), ("r", "reconnect"))
    BINDINGS = [Binding("r", "reconnect", "Reconnect")]

    DEFAULT_CSS = """
    Frequencies .stats { height: 4; margin-bottom: 1; }
    Frequencies #middle { height: 14; margin-bottom: 1; }
    Frequencies #health { width: 1fr; height: 1fr; }
    Frequencies #load { width: 1fr; height: 1fr; margin-left: 1; }
    Frequencies #queue-box { height: 1fr; }
    Frequencies.live #middle { height: 1fr; margin-bottom: 0; }
    Frequencies.live #queue-box { display: none; }
    Frequencies.narrow .stats Stat:last-child { display: none; }
    Frequencies.narrow #middle { layout: vertical; height: auto; }
    Frequencies.narrow #health, Frequencies.narrow #load { height: auto; }
    Frequencies.narrow #load { margin: 1 0 0 0; }
    Frequencies.narrow #queue-box { height: auto; min-height: 12; }
    """

    def __init__(self, report, history=()):
        super().__init__()
        self.report = frequencies(report)
        self.history = deque(history, maxlen=240)
        self.reachable = None  # None until a live node has been tried, then True or False
        self.checked = None
        self.timer = None
        self.every = POLL
        self.reading = False

    def compose(self):
        with Horizontal(classes="stats"):
            for name in ("lavalink", "player", "players", "uptime"):
                yield Stat(self.accent, id=f"stat-{name}")
        with Horizontal(id="middle"):
            yield Panel("Node health", id="health")
            yield Panel("Load", id="load")
        with Box("Queue", id="queue-box"):
            yield DataTable(id="queue", cursor_type="row", zebra_stripes=True)

    def on_mount(self):
        self.query_one("#queue", DataTable).add_columns("#", "Track", "Uploader", "Length", "")
        self.redraw()

    def load(self, payload, source):
        self.report = frequencies(payload)
        self.stop_polling()
        self.live, self.reachable = False, None
        self.set_class(False, "live")
        self.history = deque(maxlen=240)
        self.redraw()

    # Live ----------------------------------------------------------------------------------------

    def connect(self, sources):
        super().connect(sources)
        self.stop_polling()
        if not sources.bot() and not sources.secrets().get("LAVALINK_PASSWORD"):
            self.hint = "add LAVALINK_PASSWORD to the bot's .env"
            self.redraw()
            self.announce()
            return
        self.every = SERVER_POLL if sources.bot() else POLL
        self.reachable = None
        self.poll()
        self.timer = self.set_interval(self.every, self.tick)

    def stop_polling(self):
        if self.timer is not None:
            self.timer.stop()
            self.timer = None

    def action_reconnect(self):
        if self.sources is None:
            self.notify("Studio was started with --sample, so it only shows sample data.", severity="warning")
            return
        self.connect(self.sources)

    def tick(self):
        # Every reading from the server runs a program there, so it only happens while someone is looking.
        if not self.sources.bot() or self.app.room is self:
            self.poll()

    def poll(self):
        if self.reading:
            return  # the last reading is still on its way
        self.reading = True
        self.run_worker(self.read_node(), exclusive=True, group="lavalink", exit_on_error=False)

    async def read_node(self):
        try:
            try:
                payload, stats = await asyncio.to_thread(self.sources.lavalink)
            finally:
                self.reading = False
            report = frequencies(payload)
        except Exception as error:  # an unreachable node is a state to show, not a crash
            first = self.reachable is not False
            self.reachable = False
            self.hint = f"no node at {self.sources.lavalink_place()}: {error} · r to retry"
            if self.live:
                self.source = f"Lavalink · unreachable since {time.strftime('%H:%M')}"
            if first:
                self.notify(f"Lavalink: {error}", title="Frequencies", severity="warning", timeout=4)
            self.redraw()
            self.announce()
            return
        if not self.live:
            self.history.clear()
            self.set_class(True, "live")
        self.reachable, self.checked = True, time.strftime("%H:%M:%S")
        self.report = report
        self.history.append(reading(stats))
        self.redraw()
        self.went_live(f"Lavalink · {self.sources.lavalink_place()}")

    def status(self):
        if self.live and self.reachable is False:
            return Text("offline", style=RED)
        if self.reachable is False:
            return Text("no node", style=FAINT)
        if self.source == NO_DATA:
            return None
        stats = self.report["stats"]
        if self.live and "playingPlayers" in stats:
            return Text(f"{stats['playingPlayers']} playing", style=GREEN)
        return Text("healthy", style=DIM) if not self.report["warning"] else Text("check", style=AMBER_HEX)

    def glance(self):
        if self.reachable is False:
            return Text("The music node isn't answering", style=RED if self.live else DIM)
        if self.source == NO_DATA:
            return Text("Waiting for the music node", style=DIM)
        if self.report["warning"]:
            return Text("The music node's versions need checking", style=AMBER_HEX)
        stats = self.report["stats"]
        playing = f", {stats['playingPlayers']:,} playing" if "playingPlayers" in stats else ""
        return Text(f"Music node healthy{playing}", style=DIM)

    # Drawing -------------------------------------------------------------------------------------

    def redraw(self):
        node = self.report
        stats = node["stats"]
        history = list(self.history)
        self.query_one("#stat-lavalink", Stat).show(node["version"], "Lavalink")
        self.query_one("#stat-player", Stat).show(node["player"], "LavaPlayer")
        if "players" in stats and "playingPlayers" in stats:
            self.query_one("#stat-players", Stat).show(f"{stats['playingPlayers']:,}", "playing",
                                                       f"/ {stats['players']:,} connected",
                                                       trend=[point["playing"] for point in history])
        else:
            self.query_one("#stat-players", Stat).show("-", "players not reported")
        self.query_one("#stat-uptime", Stat).show(uptime(stats.get("uptime")), "node uptime",
                                                  trend=[point["cpu"] for point in history])
        self.query_one("#health", Panel).update(self.health())
        self.call_after_refresh(self.draw_load)
        self.draw_queue()

    def health(self):
        node, stats = self.report, self.report["stats"]
        text = Text()
        if self.live and self.reachable is False:
            text.append_text(chip("UNREACHABLE", RED))
            text.append("  showing the last reading\n", style=DIM)
        elif self.source == NO_DATA:
            text.append_text(chip("CONNECTING" if self.hint == "connecting…" else "NOT CONNECTED", AMBER_HEX))
            text.append(f"  {self.hint}", style=DIM)
            return text
        elif node["warning"]:
            text.append_text(chip("CHECK VERSIONS", AMBER_HEX))
            text.append(f"  {node['warning']}\n", style=TEXT)
        else:
            text.append_text(chip("HEALTHY", GREEN))
            text.append("  versions match the audio stack Actualic expects\n", style=DIM)
        text.append("\nsources  ", style=DIM)
        text.append(", ".join(node["sources"]) or "none reported", style=TEXT if node["sources"] else FAINT)
        text.append("\nplugins  ", style=DIM)
        plugins = ", ".join(f"{p['name']} {p['version']}" for p in node["plugins"])
        text.append(plugins or "none", style=TEXT if plugins else FAINT)
        if "players" in stats and "playingPlayers" in stats:
            text.append("\nload     ", style=DIM)
            text.append_text(bar(stats["playingPlayers"], max(1, stats["players"]), 24, self.accent))
            share = stats["playingPlayers"] / max(1, stats["players"])
            text.append(f"  {share:.0%} of players are playing", style=DIM)
        if self.live:
            text.append("\nnode     ", style=DIM)
            text.append(self.sources.lavalink_place(), style=TEXT)
            text.append(f"\nchecked  {self.checked or '-'}", style=DIM)
            text.append(f" · every {self.every} seconds", style=FAINT)
        return text

    def draw_load(self):
        panel = self.query_one("#load", Panel)
        history = list(self.history)
        if not history:
            panel.update(Text("No readings yet.", style=DIM))
            return
        width = max(10, (panel.content_size.width or 40) - 2)  # a margin, so no line ever wraps
        rows = panel.content_size.height if self.live else 0
        height = max(1, min(6, (rows - 8) // 4)) if rows else 2
        text = Text()
        for i, (key, label, unit, colour) in enumerate(SERIES):
            values = [point[key] for point in history][-width:]
            now, peak = values[-1], max(values)
            text.append(f"{label:<16}", style=TEXT)
            text.append(f"{now:,g}{unit}", style=f"bold {colour}")
            text.append(f" now · peak {peak:,g}{unit}\n", style=DIM)
            text.append_text(columns(values, height, colour))
            if i + 1 < len(SERIES):
                text.append("\n")
        span = len(history) * self.every
        panel.border_subtitle = (f"last {span // 60} min" if span >= 120 else f"last {span} s") + \
            ("" if self.live else " · sample readings")
        panel.update(text)

    def draw_queue(self):
        node = self.report
        table = self.query_one("#queue", DataTable)
        table.clear()
        queue = node["queue"]
        longest = max((row["durationMs"] or 0 for row in queue), default=0)
        inner = self.query_one("#queue-box").content_size.width or 80
        title = max((len(row["title"] or "") for row in queue), default=10)
        author = max((len(row["author"] or "") for row in queue), default=10)
        width = max(10, min(60, inner - title - author - 22))
        for i, row in enumerate(queue, 1):
            table.add_row(Text("▶" if i == 1 else str(i), style=self.accent if i == 1 else FAINT),
                          Text(row["title"] or "Unknown", style=f"bold {TEXT}" if i == 1 else TEXT),
                          Text(row["author"] or "Unknown", style=DIM), clock(row["durationMs"]),
                          bar(row["durationMs"] or 0, longest, width, self.accent))
        known = [row["durationMs"] for row in queue if row["durationMs"] is not None]
        box = self.query_one("#queue-box")
        box.border_subtitle = (f"{plural(len(queue), 'track')} · {clock(sum(known))} in total"
                               if queue else "")
        if not queue:
            table.add_row("", Text("The queue shows here when you open a saved report." if self.source == NO_DATA else
                                   "Nothing was queued when this report was saved.", style=DIM), "", "", "")

    def on_resize(self, event):
        self.call_after_refresh(self.draw_load)
        self.call_after_refresh(self.draw_queue)
