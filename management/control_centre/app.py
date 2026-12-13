"""The Actualic control centre: a Textual front end shared by the management and VPS consoles."""

from __future__ import annotations

import math
import os
import subprocess
import time
from collections import deque
from dataclasses import replace
from functools import partial

import numpy as np
from rich.color import Color
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, RichLog, Static

from management.control_centre import eye
from management.control_centre.animator import AMBER, STYLES, Animator
from management.control_centre.animator import Style as EyeStyle
from management.control_centre.alerts import Alerts
from management.control_centre.backend import Back, LogLine, failure_message
from management.control_centre.shell import Shell
from management.control_centre.status import LABELS, Mood, classify, duration, health_note, meaning, size

BG = "#0b0a0f"
PANEL = "#100e16"
LINE = "#2a2338"
LINE_HI = "#6e5e9c"
TEXT = "#d4cfe0"
DIM = "#6f6884"
FAINT = "#433c55"
PURPLE = "#9d8cd6"
AMBER_HEX = "#e8a547"
RED = "#ef5a6f"

QUALITY = {  # name: (detail, frames per second, colour bits dropped)
    "high": (2, 20, 2),
    "medium": (1, 24, 3),
    "low": (0, 15, 4),
}


def cell_aspect():
    """Character cell height over width. Most terminal fonts are close to 2."""
    try:
        return min(2.6, max(1.5, float(os.environ.get("ACTUALIC_CELL_ASPECT", "2.0"))))
    except ValueError:
        return 2.0
SPARK = "▁▂▃▄▅▆▇█"
PING_SCALE = 200  # ms at the top of the ping graph unless a reading goes higher
BG_COLOR = Color.parse(BG)
LOG_FILTERS = {
    "all": None,
    "warnings": {"WARNING", "ERROR", "CRITICAL"},
    "errors": {"ERROR", "CRITICAL"},
}


def hex_colour(rgb):
    return "#{:02x}{:02x}{:02x}".format(*(int(max(0, min(1, c)) * 255) for c in rgb))


def mood_colour(mood):
    return hex_colour(STYLES[mood].iris)


# Eye ---------------------------------------------------------------------------------------------


class EyeView(Widget):
    """Draws the eye. Any failure here stops the animation and nothing else."""

    DEFAULT_CSS = "EyeView { width: 1fr; height: 1fr; }"

    def __init__(self, motion, **kwargs):
        super().__init__(**kwargs)
        self.motion = motion
        self.quality = "high"
        self.auto_quality = True
        self.strips = []
        self.last_key = None
        self.last_tick = time.monotonic()
        self.costs = deque(maxlen=30)
        self.failed = None
        self.timer = None
        self.styles_cache = {}
        self.aspect = cell_aspect()

    def on_mount(self):
        self.set_quality(self.quality)

    def set_quality(self, name):
        self.quality = name
        detail, fps, _ = QUALITY[name]
        self.motion.detail = detail
        if self.motion.reduced_motion:
            fps = min(fps, 12)
        if self.timer:
            self.timer.stop()
        self.timer = self.set_interval(1 / fps, self.tick)
        self.last_key = None

    def tick(self):
        if self.failed:
            return
        now = time.monotonic()
        dt, self.last_tick = now - self.last_tick, now
        try:
            self.motion.update(dt)
            look = self.motion.look()
            width, height = self.size.width, self.size.height
            key = self._key(look, width, height)
            if key == self.last_key:
                return
            self.last_key = key
            started = time.perf_counter()
            frame = eye.render(width, height, look, self.motion.t, aspect=self.aspect)
            self.strips = self._strips(frame)
            self._measure(time.perf_counter() - started)
            self.refresh()
        except Exception as error:  # the console must keep working without the picture
            self.failed = type(error).__name__
            self.strips = []
            self.refresh()
            self.app.renderer_failed(self.failed)

    def _key(self, look, width, height):
        """Frames that would look the same are skipped, which matters most over SSH."""
        a = self.motion
        clock = round(a.t * QUALITY[self.quality][1]) if a.animating() else round(a.t * 2)
        rounded = tuple(round(v, 3) if isinstance(v, float) else v for v in vars(look).values() if v != look.seed)
        return (width, height, clock, rounded)

    def _measure(self, cost):
        self.costs.append(cost)
        if not self.auto_quality or len(self.costs) < self.costs.maxlen:
            return
        budget = 1 / QUALITY[self.quality][1]
        if sum(self.costs) / len(self.costs) > budget * 0.65 and self.quality != "low":
            self.set_quality({"high": "medium", "medium": "low"}[self.quality])
            self.costs.clear()
            self.app.notice(f"Animation quality lowered to {self.quality} to keep the console responsive.")

    def _style(self, key):
        style = self.styles_cache.get(key)
        if style is None:
            style = Style(color=Color.from_rgb(key >> 16, (key >> 8) & 255, key & 255), bgcolor=BG_COLOR)
            if len(self.styles_cache) > 4096:
                self.styles_cache.clear()
            self.styles_cache[key] = style
        return style

    def _strips(self, frame):
        drop = QUALITY[self.quality][2]
        rgb = (frame.rgb >> drop << drop).astype(np.int32)
        keys = (rgb[..., 0] << 16) | (rgb[..., 1] << 8) | rgb[..., 2]
        # A space shows only the background, so it takes its neighbour's colour and the run continues.
        blank = frame.chars == " "
        height, width = keys.shape
        idx = np.where(blank, 0, np.arange(width))
        np.maximum.accumulate(idx, axis=1, out=idx)
        keys = np.take_along_axis(keys, idx, axis=1)
        strips = []
        for y in range(height):
            row = keys[y]
            text = "".join(frame.chars[y])
            cuts = np.flatnonzero(row[1:] != row[:-1]) + 1
            starts = [0, *cuts.tolist()]
            ends = [*cuts.tolist(), width]
            strips.append(Strip([Segment(text[s:e], self._style(int(row[s]))) for s, e in zip(starts, ends)], width))
        return strips

    def render_line(self, y):
        width = self.size.width
        if self.failed:
            if y == self.size.height // 2:
                message = f"eye renderer stopped ({self.failed}); console still working"[:width]
                pad = max(0, (width - len(message)) // 2)
                return Strip([Segment(" " * pad + message, Style(color=DIM, bgcolor=BG))])
            return Strip.blank(width, Style(bgcolor=BG))
        if y < len(self.strips) and self.strips[y].cell_length == width:
            return self.strips[y]
        return Strip.blank(width, Style(bgcolor=BG))

    def on_resize(self, event):
        self.last_key = None


# Panels ------------------------------------------------------------------------------------------


class TopBar(Widget):
    DEFAULT_CSS = f"TopBar {{ height: 1; background: {BG}; }}"

    def render(self):
        app = self.app
        left = Text()
        left.append(" ◢◤ ", style=f"bold {PURPLE}")
        left.append("A C T U A L I C", style=f"bold {TEXT}")
        left.append("   control centre", style=DIM)
        left.append(f" · {app.backend.title.lower()}", style=FAINT)
        right = Text()
        if app.backend.demo:
            right.append(" DEMO DATA ", style=f"bold {BG} on {AMBER_HEX}")
            right.append("  ")
        elif getattr(app.backend, "replay", False):
            right.append(" REPLAY ", style=f"bold {BG} on {AMBER_HEX}")
            right.append("  ")
        if app.recorder is not None:
            right.append("● rec  ", style=RED)
        motion = "reduced motion" if app.motion.reduced_motion else "full motion"
        right.append(f"{motion} · {app.eye_view.quality} quality  ", style=FAINT)
        right.append(time.strftime("%H:%M:%S "), style=DIM)
        gap = max(1, self.size.width - left.cell_len - right.cell_len)
        return left + Text(" " * gap) + right


class MoodLine(Widget):
    """Status in words under the eye, so colour is never the only signal."""

    DEFAULT_CSS = f"MoodLine {{ height: 3; background: {BG}; padding: 0 2; }}"

    def render(self):
        app = self.app
        snap = app.snaps.get(app.selected)
        if snap is None:
            return Text("waiting for the first status reading…", style=DIM)
        mood = classify(snap)
        label, _ = LABELS[mood]
        colour = mood_colour(mood)
        line = Text()
        line.append("● " if mood != Mood.LOST or int(time.time() * 2) % 2 else "○ ", style=colour)
        line.append(label, style=f"bold {colour}")
        line.append(f"   {app.selected} · {meaning(snap, mood)}", style=TEXT)
        if snap.version:
            line.append(f" · {snap.version}", style=DIM)
        if snap.uptime is not None:
            line.append(f" · up {duration(snap.uptime)}", style=DIM)
        note = health_note(snap)
        second = Text()
        progress, caption = progress_of(snap)
        if progress is not None:
            second = bar(progress, max(10, min(40, self.size.width - 40)), colour)
            second.append(f" {progress:>4.0%}  {caption}", style=DIM)
        elif snap.deploy_step:
            second.append("◌ ", style=colour)
            second.append(snap.deploy_step, style=DIM)
        elif note:
            second.append("▲ ", style=AMBER_HEX)
            second.append(note, style=DIM)
        return Text("\n").join([line, second])


def progress_of(snap):
    if snap.deploy_step is not None and snap.deploy_progress is not None:
        return snap.deploy_progress, snap.deploy_step
    if snap.tests == "running" and snap.tests_total:
        return (snap.tests_done or 0) / snap.tests_total, f"{snap.tests_done or 0} of {snap.tests_total} tests"
    return None, ""


def bar(fraction, width, colour):
    fraction = max(0.0, min(1.0, fraction))
    full = int(fraction * width)
    text = Text("▕", style=FAINT)
    text.append("█" * full, style=colour)
    if full < width:
        partial_cell = " ▏▎▍▌▋▊▉"[int((fraction * width - full) * 8)]
        text.append(partial_cell, style=colour)
        text.append("░" * (width - full - 1), style=FAINT)
    text.append("▏", style=FAINT)
    return text


class Card(Static, can_focus=True):
    DEFAULT_CSS = f"""
    Card {{ height: auto; min-height: 6; border: round {LINE}; background: {PANEL}; padding: 0 1; margin: 0 0 1 0; }}
    Card.selected {{ border: round {LINE_HI}; }}
    Card:focus {{ border: round {PURPLE}; }}
    Card.alert {{ border: round {RED}; }}
    """

    def __init__(self, instance, **kwargs):
        super().__init__(**kwargs)
        self.instance = instance
        self.history = deque(maxlen=24)
        self.border_title = instance.upper()

    def on_click(self, event):
        self.app.select_instance(self.instance, manual=True)

    def key_enter(self):
        self.app.select_instance(self.instance, manual=True)

    def record(self, snap):
        """One sample per status reading; redraws (selecting a card, the clock) add nothing."""
        if snap.latency_ms is not None:
            self.history.append(snap.latency_ms)

    def show(self, snap, selected):
        mood = classify(snap)
        colour = mood_colour(mood)
        label, _ = LABELS[mood]
        accent = AMBER_HEX if self.instance == "beta" else PURPLE
        self.border_title = f"[b {accent}]{self.instance.upper()}[/]"
        self.border_subtitle = f"[{colour}]● {label}[/]" + (" [dim]◀ eye[/]" if selected else "")
        self.set_class(selected, "selected")
        self.set_class(mood in (Mood.ERROR, Mood.LOST) and not selected, "alert")
        out = Text()
        out.append("release  ", style=DIM)
        out.append(f"{snap.version or '-'}\n", style=TEXT)
        out.append("uptime   ", style=DIM)
        out.append(f"{duration(snap.uptime):<10}", style=TEXT)
        out.append("ping ", style=DIM)
        out.append(f"{snap.latency_ms:.0f} ms\n" if snap.latency_ms is not None else "-\n", style=TEXT)
        out.append("memory   ", style=DIM)
        out.append(f"{size(snap.memory_bytes):<10}", style=TEXT)
        out.append("cpu  ", style=DIM)
        out.append(f"{snap.cpu_percent:.1f}%\n" if snap.cpu_percent is not None else "-\n", style=TEXT)
        progress, caption = progress_of(snap)
        width = max(8, self.size.width - 4)
        if progress is not None:
            out.append_text(bar(progress, max(6, width - 12), colour))
            out.append(f" {progress:.0%}", style=DIM)
        elif snap.deploy_step:
            out.append("◌ ", style=colour)
            out.append(snap.deploy_step[: width - 2], style=DIM)
        elif health_note(snap):
            out.append("▲ ", style=AMBER_HEX)
            out.append(health_note(snap)[: width - 2], style=DIM)
        elif self.history:
            # A fixed floor keeps a 104 ms vs 115 ms wobble from filling the whole height.
            top = max(PING_SCALE, max(self.history))
            spark = "".join(SPARK[min(7, int(v / top * 7))] for v in self.history)
            out.append(spark[-max(4, width - 10):], style=FAINT)
            out.append("  ping", style=FAINT)
        self.update(out)


class ConfirmScreen(ModalScreen):
    """Typed confirmation for actions that replace or restore a release."""

    DEFAULT_CSS = f"""
    ConfirmScreen {{ align: center middle; background: {BG} 70%; }}
    #confirm {{ width: 64; height: auto; border: round {RED}; background: {PANEL}; padding: 1 2; }}
    #confirm Input {{ margin-top: 1; border: tall {LINE}; background: {BG}; }}
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, action, instance):
        super().__init__()
        self.action = action
        self.instance = instance

    def compose(self):
        with Vertical(id="confirm"):
            text = Text()
            text.append(f"{self.action.label} · {self.instance}\n", style=f"bold {TEXT}")
            if self.action.warning:
                text.append(f"{self.action.warning}\n", style=DIM)
            text.append(f"Type {self.action.confirm} to confirm, or Esc to cancel.", style=DIM)
            yield Static(text)
            if self.action.details:
                yield Static(Text("Working out what would change…", style=FAINT), id="details")
            yield Input(placeholder=self.action.confirm)

    def on_mount(self):
        if self.action.details:
            self.run_worker(self._details, thread=True, group="details")

    def _details(self):
        try:
            lines = list(self.action.details(self.instance))
        except Exception as error:  # the confirmation must still work without the summary
            lines = [f"Couldn't work out what would change ({type(error).__name__})."]
        self.app.call_from_thread(self._show_details, lines)

    def _show_details(self, lines):
        text = Text()
        for line in lines:
            colour = AMBER_HEX if line.startswith(("Uncommitted", "The upload folder doesn't", "No commit",
                                                   "This folder isn't")) else DIM
            text.append(f"\n{line}", style=colour)
        try:
            self.query_one("#details", Static).update(text)
        except Exception:
            pass  # dismissed before the summary arrived

    def on_input_submitted(self, event):
        event.stop()
        self.dismiss(event.value.strip() == self.action.confirm)

    def action_cancel(self):
        self.dismiss(False)


class HelpScreen(ModalScreen):
    DEFAULT_CSS = f"""
    HelpScreen {{ align: center middle; background: {BG} 70%; }}
    #help {{ width: 66; height: auto; border: round {LINE_HI}; background: {PANEL}; padding: 1 2; }}
    """
    BINDINGS = [Binding("escape,question_mark,q", "app.pop_screen", "Close")]

    def compose(self):
        app = self.app
        text = Text()
        text.append("Keys\n\n", style=f"bold {TEXT}")
        rows = [(a.key, a.label + (f"  (type {a.confirm}" + (f" on {', '.join(a.confirm_on)})" if a.confirm_on else ")")
                                   if a.confirm else "")) for a in app.ops]
        if getattr(app.backend, "classic", False):
            rows.append(("c", "Leave for the classic menu"))
        if not app.backend.demo and not getattr(app.backend, "replay", False):
            rows.append(("t", "Run the full regression suite on this PC"))
        rows += [(":", "Shell: type commands (help lists them), Esc closes"),
                 ("p / b", "Point the eye at production / beta"), ("tab", "Move between cards"),
                 ("f", "Log filter: all / warnings / errors"), ("m", "Reduced motion on or off"),
                 ("v", "Animation quality"), ("q", "Quit")]
        if app.backend.demo:
            rows += [("1-7", "Demo: offline, online, starting, maintenance, testing, error, lost"),
                     ("a", "Demo: replay the guided tour")]
        for key, label in rows:
            text.append(f"  {key:<8}", style=PURPLE)
            text.append(f"{label}\n", style=TEXT)
        text.append("\nColours: green online · purple starting · amber maintenance · cyan testing\n"
                    "red error · grey offline · flickering grey and red: connection lost", style=DIM)
        yield Static(text, id="help")


# Shell -------------------------------------------------------------------------------------------


class ShellInput(Input):
    """The shell's command line: Up and Down walk the history, Tab completes, Esc closes."""

    BINDINGS = [
        Binding("escape", "close", "Close", show=False),
        Binding("up", "older", show=False),
        Binding("down", "newer", show=False),
        Binding("tab", "complete", show=False),
        Binding("ctrl+l", "clear", show=False),
    ]

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.position = None

    def action_close(self):
        self.app.close_shell()

    def action_clear(self):
        self.app.shell_log.clear()

    def _recall(self, step):
        history = self.app.shell.history
        if not history:
            return
        index = len(history) if self.position is None else self.position
        index = max(0, min(len(history), index + step))
        self.position = index if index < len(history) else None
        self.value = history[index] if index < len(history) else ""
        self.cursor_position = len(self.value)

    def action_older(self):
        self._recall(-1)

    def action_newer(self):
        self._recall(1)

    def action_complete(self):
        options = self.app.shell.complete(self.value)
        if not options:
            return
        common = os.path.commonprefix(options)
        if len(options) == 1:
            self.value = options[0] + " "
        elif len(common) > len(self.value):
            self.value = common
        else:
            self.app.shell_write(Text("  ".join(option.split(" ")[-1] for option in options), style=DIM))
        self.cursor_position = len(self.value)


class AppHost:
    """The shell's view of the control centre. Commands run on a worker thread, so every change to
    the screen goes back through call_from_thread."""

    def __init__(self, app):
        self.app = app

    def write(self, renderable):
        self.app.call_from_thread(self.app.shell_write, renderable)

    def test_status(self, instance, state, label):
        self.app.call_from_thread(self.app.set_test_status, instance, state, label)

    def actions(self):
        return self.app.ops

    def refresh(self):
        pass  # the control centre polls on its own

    def snapshot(self, name):
        return self.app.display_snapshot(name)

    def selected(self):
        return self.app.selected

    def select(self, name):
        self.app.call_from_thread(self.app.select_instance, name, True)

    def log_lines(self):
        return list(self.app.log_history)

    def width(self):
        return self.app.shell_log.size.width or 80

    def start_action(self, action, instance):
        return self.app.call_from_thread(self.app.request_action, action, instance)

    def record(self, mode):
        return self.app.call_from_thread(self.app.shell_record, mode)

    def alerts(self, mode):
        return self.app.call_from_thread(self.app.shell_alerts, mode)

    def clear(self):
        self.app.call_from_thread(self.app.shell_log.clear)

    def close(self):
        self.app.call_from_thread(self.app.close_shell)


# App ---------------------------------------------------------------------------------------------


class ControlCentre(App):
    CSS = f"""
    Screen {{ background: {BG}; color: {TEXT}; }}
    #body {{ height: 1fr; }}
    #stage {{ width: 1fr; }}
    #side {{ width: 46; padding: 0 1 0 0; }}
    #cards {{ height: auto; }}
    #log {{ height: 1fr; border: round {LINE}; background: {PANEL}; scrollbar-size-vertical: 1; overflow-x: hidden;
            scrollbar-color: {FAINT}; scrollbar-background: {PANEL}; }}
    #keys {{ height: 1; background: {BG}; padding: 0 1; }}
    #notice {{ height: 1; background: {BG}; padding: 0 2; color: {DIM}; }}
    Screen.narrow #body {{ layout: vertical; }}
    Screen.narrow #side {{ width: 1fr; height: auto; padding: 0 1; }}
    Screen.narrow #cards {{ layout: horizontal; }}
    Screen.narrow Card {{ width: 1fr; }}
    Screen.narrow #log {{ height: 8; }}
    Screen.short #stage EyeView {{ display: none; }}
    #shell {{ height: 45%; display: none; border: round {LINE_HI}; background: {PANEL}; padding: 0 1; }}
    #shell.open {{ display: block; }}
    Screen.narrow #shell {{ height: 60%; }}
    #shell-out {{ height: 1fr; background: {PANEL}; scrollbar-size-vertical: 1; overflow-x: hidden;
                  scrollbar-color: {FAINT}; scrollbar-background: {PANEL}; }}
    #shell-in {{ height: 1; border: none; background: {PANEL}; padding: 0; }}
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("question_mark", "help", "Help"),
        Binding("p", "select('production')", "Production", show=False),
        Binding("b", "select('beta')", "Beta", show=False),
        Binding("m", "motion", "Motion", show=False),
        Binding("v", "quality", "Quality", show=False),
        Binding("f", "filter_log", "Filter log", show=False),
        Binding("colon,grave_accent", "open_shell", "Shell", show=False),
    ]

    def __init__(self, backend, reduced_motion=False, quality=None, record=False):
        super().__init__()
        self.backend = backend
        self.ops = backend.actions()
        self.motion = Animator()
        self.motion.style = EyeStyle(STYLES[Mood.OFFLINE].iris, 0.0, 1.4)  # starts shut, then wakes
        self.motion.reduced_motion = reduced_motion
        self.eye_view = EyeView(self.motion)
        if quality:
            self.eye_view.quality, self.eye_view.auto_quality = quality, False
        elif os.environ.get("SSH_CONNECTION"):
            self.eye_view.quality = "medium"
        self.selected = backend.instances[0]
        self.follow = backend.demo  # the demo tour moves the eye to whatever changed
        self.snaps = {}
        self.github_states = {}
        self.local_tests = {}
        self.cards = {name: Card(name) for name in backend.instances}
        self.working = False
        self.polling = False
        self.poll_again = False
        self.log_filter = "all"
        self.log_history = deque(maxlen=500)
        self.log_view = RichLog(id="log", max_lines=500, wrap=True, markup=False, highlight=False, min_width=20)
        self.log_view.border_title = f"[{DIM}]LIVE LOG[/]"
        self.mood_line = MoodLine()
        self.top_bar = TopBar()
        self.notice_view = Static(id="notice")
        self.shell_log = RichLog(id="shell-out", max_lines=2000, wrap=True, markup=False, highlight=False,
                                 min_width=20)
        self.shell_input = ShellInput(id="shell-in", placeholder="type a command · help lists them · Esc closes")
        self.shell_panel = Vertical(self.shell_log, self.shell_input, id="shell")
        self.shell_panel.border_title = f"[{DIM}]SHELL[/]"
        self.shell = Shell(backend, AppHost(self))
        self.shell_busy = None
        self.shell_greeted = False
        replaying = getattr(backend, "replay", False)
        self.alerts = Alerts(enabled=not (backend.demo or replaying))
        self.recorder = None
        self.record_at_start = record and not (backend.demo or replaying)
        self.replay_done = False

    def compose(self) -> ComposeResult:
        yield self.top_bar
        with Horizontal(id="body"):
            with Vertical(id="stage"):
                yield self.eye_view
                yield self.mood_line
            with Vertical(id="side"):
                with Vertical(id="cards"):
                    yield from self.cards.values()
                # min_width defaults to 78, which wraps wider than the panel and cuts the middle off each line.
                yield self.log_view
        yield self.shell_panel
        yield self.notice_view
        yield Static(self._keys_text(), id="keys")

    def on_mount(self):
        for action in self.ops:
            self.bind(action.key, f"run('{action.key}')", description=action.label, show=False)
        if self.backend.demo:
            for number, mood in enumerate(
                (Mood.OFFLINE, Mood.ONLINE, Mood.STARTING, Mood.MAINTENANCE, Mood.TESTING, Mood.ERROR, Mood.LOST), 1
            ):
                self.bind(str(number), f"force('{mood.value}')", show=False)
            self.bind("a", "tour", show=False)
            self.notice("Demo data: nothing here touches a real bot. Press ? for keys.")
        else:
            self.notice("Live data. Press ? for keys.")
        if getattr(self.backend, "classic", False):
            self.bind("c", "classic", show=False)
        if self.record_at_start:
            self.notice(self.shell_record("start"))
        self.set_interval(getattr(self.backend, "poll_interval", 2.0), self.poll)
        self.set_interval(1.0, self._clock)
        if not self.backend.demo and not getattr(self.backend, "replay", False):
            self.bind("t", "regression_tests", show=False)
        if getattr(self.backend, "github_checks", None) is not None:
            self.set_interval(120, self.poll_github)
            self.poll_github()
        self.poll()
        self._layout_classes(self.size.width, self.size.height)

    # Polling ------------------------------------------------------------------------------------

    def poll(self, refresh=False):
        # Cancelling a Textual worker does not stop its running thread.
        if self.polling:
            self.poll_again |= refresh
            return
        self.polling = True
        self.run_worker(self._fetch, thread=True, group="poll")

    def poll_github(self):
        self.run_worker(self._fetch_github, thread=True, group="github")

    def _fetch_github(self):
        states = self.backend.github_checks()
        self.call_from_thread(self._github_polled, states)

    def _github_polled(self, states):
        for name, state in states.items():
            if state == "failed" and self.github_states.get(name) != "failed":
                branch = "main" if name == "production" else "development"
                self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", name,
                                       f"GitHub tests failed on {branch}.", True))
        self.github_states.update(states)
        self._refresh_panels()

    def _fetch(self):
        lines, snaps, failure = [], None, None
        def read_logs():
            nonlocal lines, failure
            try:
                lines = self.backend.logs()
            except Exception as error:
                failure = f"Log check failed ({type(error).__name__}). Retrying."

        if not self.backend.demo:
            read_logs()
        try:
            snaps = self.backend.snapshots()
        except Exception as error:
            failure = f"Status check failed ({type(error).__name__}). Retrying."
        if self.backend.demo:
            read_logs()
        recorder = self.recorder
        if recorder is not None:
            try:
                recorder.write(snaps, lines)
            except OSError:
                self.recorder = None
                failure = "Recording stopped: the file couldn't be written."
        self.call_from_thread(self._polled, snaps, lines, failure)

    def _polled(self, snaps, lines, failure):
        refresh = self.poll_again
        self.polling = self.poll_again = False
        self.apply(None if refresh else snaps, lines)
        if refresh:
            self.poll()
        elif failure and not self.working:
            self.notice(failure)

    def apply(self, snaps, lines):
        if snaps is not None:
            self.snaps = snaps
            for name, snap in snaps.items():
                if name in self.cards and snap.reachable:
                    self.cards[name].record(snap)
            hint = getattr(self.backend, "focus_hint", None)
            if self.follow and getattr(self.backend, "tour", False) and hint in snaps:
                self.select_instance(hint)
        for line in lines:
            self.write_log(line)
            if line.significant and (line.instance in (None, self.selected)):
                self._glance_at_log()
        if snaps is not None:
            shown = {name: self.display_snapshot(name) for name in snaps}
            for title, body in self.alerts.observe(shown):
                self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", None, f"{title}. {body}", True))
                self.bell()
            if getattr(self.backend, "replay", False) and self.backend.finished() and not self.replay_done:
                self.replay_done = True
                self.notice("Replay finished. Press q to leave.")
        self._refresh_panels()

    def _refresh_panels(self):
        selected = None
        for name, card in self.cards.items():
            snap = self.display_snapshot(name)
            if snap is not None:
                card.show(snap, name == self.selected)
                if name == self.selected:
                    selected = snap
        if selected is not None:
            self.motion.set_mood(classify(selected), accent=AMBER if self.selected == "beta" else None)
        self.mood_line.refresh()

    def display_snapshot(self, name):
        snap = self.snaps.get(name)
        decorate = getattr(self.backend, "action_status", None)
        if snap is None:
            return None
        if name in self.github_states:
            snap = replace(snap, github_checks=self.github_states[name])
        if name in self.local_tests:
            state, label = self.local_tests[name]
            if state == "running" or snap.tests != "running":
                snap = replace(snap, tests=state, tests_label=label, tests_done=None, tests_total=None)
        return decorate(snap) if decorate is not None else snap

    def set_test_status(self, instance, state, label):
        if state in ("running", "failed", "warning"):
            self.local_tests[instance] = (state, label)
        else:
            self.local_tests.pop(instance, None)
        self._refresh_panels()

    def _clock(self):
        self.top_bar.refresh()
        self._refresh_panels()

    def write_log(self, line):
        self.log_history.append(line)
        self._show_log_line(line)

    def _show_log_line(self, line):
        levels = LOG_FILTERS[self.log_filter]
        if levels is not None and line.level not in levels:
            return
        colour = {"WARNING": AMBER_HEX, "ERROR": RED, "CRITICAL": RED}.get(line.level, DIM)
        text = Text(f"{line.stamp} ", style=FAINT)
        text.append(f"{line.level[:4]:<4} ", style=colour)
        if line.instance:
            tag = "prod" if line.instance == "production" else line.instance
            text.append(f"{tag:<4} ", style=AMBER_HEX if line.instance == "beta" else PURPLE)
        text.append(line.text, style=TEXT if line.level == "INFO" else colour)
        self.log_view.write(text)

    def notice(self, message):
        self.notice_view.update(Text(message, style=DIM))

    def renderer_failed(self, name):
        self.notice(f"The eye stopped drawing ({name}). Status, logs and actions still work.")

    # Eye direction ------------------------------------------------------------------------------

    def _towards(self, x, y):
        region = self.eye_view.region
        if not region.width or not region.height:
            return None
        dx = (x - (region.x + region.width / 2)) / (region.width / 2)
        dy = (y - (region.y + region.height / 2)) / (region.height / 2)
        return math.tanh(dx * 1.3), math.tanh(dy * 1.3)

    def on_mouse_move(self, event: events.MouseMove):
        gaze = self._towards(event.screen_x, event.screen_y)
        if gaze:
            self.motion.point(*gaze)

    def _glance_at_log(self):
        log = self.log_view.region
        gaze = self._towards(log.x + log.width / 2, log.y + log.height / 2)
        if gaze:
            self.motion.look_at(*gaze)

    # Layout -------------------------------------------------------------------------------------

    def on_resize(self, event: events.Resize):
        self._layout_classes(event.size.width, event.size.height)

    def _layout_classes(self, width, height):
        self.screen.set_class(width < 100, "narrow")
        self.screen.set_class(height < (34 if width < 100 else 20), "short")

    def _keys_text(self):
        text = Text()
        for action in self.ops:
            text.append(f"{action.key} ", style=f"bold {PURPLE}")
            text.append(f"{action.label.lower()}  ", style=DIM)
        text.append("│ ", style=FAINT)
        extra = (("c", "classic"),) if getattr(self.backend, "classic", False) else ()
        focus = (("p/b", "focus"),) if len(self.backend.instances) > 1 else ()
        tests = (("t", "tests"),) if not self.backend.demo and not getattr(self.backend, "replay", False) else ()
        for key, label in (*focus, *extra, *tests, (":", "shell"), ("f", "filter"), ("m", "motion"), ("v", "quality"),
                           ("?", "help"), ("q", "quit")):
            text.append(f"{key} ", style=f"bold {PURPLE}")
            text.append(f"{label}  ", style=DIM)
        return text

    # Actions ------------------------------------------------------------------------------------

    def select_instance(self, name, manual=False):
        if manual:
            self.follow = False
        if name in self.cards and name != self.selected:
            self.selected = name
            self.motion.startle()
        self._refresh_panels()

    def action_select(self, name):
        self.select_instance(name, manual=True)

    def action_help(self):
        self.push_screen(HelpScreen())

    def action_motion(self):
        self.motion.reduced_motion = not self.motion.reduced_motion
        self.eye_view.set_quality(self.eye_view.quality)
        self.notice("Reduced motion on: no drifting, blinking or flicker." if self.motion.reduced_motion
                    else "Full motion on.")
        self.top_bar.refresh()

    def action_quality(self):
        order = ("high", "medium", "low")
        self.eye_view.auto_quality = False
        self.eye_view.set_quality(order[(order.index(self.eye_view.quality) + 1) % 3])
        self.notice(f"Animation quality: {self.eye_view.quality}.")
        self.top_bar.refresh()

    def action_filter_log(self):
        order = tuple(LOG_FILTERS)
        self.log_filter = order[(order.index(self.log_filter) + 1) % len(order)]
        self.log_view.border_title = f"[{DIM}]LIVE LOG · {self.log_filter.upper()}[/]"
        self.log_view.clear()
        for line in self.log_history:
            self._show_log_line(line)

    def action_force(self, value):
        self.follow = False
        self.backend.force(self.selected, Mood(value))
        self.poll(refresh=True)

    def action_tour(self):
        self.follow = True
        self.backend.set_tour(True)
        self.log_history.clear()
        self.log_view.clear()
        self.notice("Demo tour restarted.")
        self.poll(refresh=True)

    def action_run(self, key):
        action = next((a for a in self.ops if a.key == key), None)
        if action is None or self.selected not in action.instances:
            return
        self.request_action(action, self.selected)

    def request_action(self, action, instance):
        """Keys and the shell both start actions here, so the typed word and the one-at-a-time rule hold."""
        if self.working:
            self.notice("Another action is still running.")
            return "Another action is still running; try again when it finishes."
        if action.needs_confirm(instance):
            def answered(ok):
                if ok:
                    self._start(action, instance)
                else:
                    self.notice(f"{action.label} cancelled; nothing changed.")
                    self.shell_write(Text(f"{action.label} cancelled; nothing changed.", style=DIM))
            self.push_screen(ConfirmScreen(action, instance), answered)
            return f"Type {action.confirm} in the box to {action.label.lower()} {instance}, or Esc to cancel."
        self._start(action, instance)
        return f"{action.label} · {instance} started; progress shows in the live log."

    def action_classic(self):
        if self.working:
            self.notice("Wait for the current action to finish.")
        else:
            self.exit("classic")

    def action_quit(self):
        if self.working:
            self.notice("Wait for the current action to finish.")
        else:
            if self.recorder is not None:
                self.shell_record("stop")
            self.shell.cancel()
            self.exit()

    def _start(self, action, instance):
        if self.working:
            self.notice("Another action is still running.")
            return
        self.working = True
        self.alerts.expect(instance)
        if action.terminal:
            self._in_terminal(action, instance)
        else:
            self._launch(action, instance)

    def _in_terminal(self, action, instance):
        """Hands the terminal to an existing interactive prompt, then comes back."""
        message = f"{action.label} finished."
        pause = action.pause
        try:
            with self.suspend():
                try:
                    print(f"\n{action.label} · {instance}\n")
                    result = action.run(instance, print)
                    if result:
                        print(result)
                except Back:
                    message = f"{action.label}: back without changes."
                    pause = False
                except (KeyboardInterrupt, EOFError, SystemExit):
                    message = f"{action.label} interrupted. Check its status before retrying."
                except Exception as error:
                    message = action_failure(action, error)
                    print(message)
                finally:
                    # Let Textual leave the context normally so it restores the terminal.
                    if pause:
                        try:
                            input("\nPress Enter to return to the control centre > ")
                        except (KeyboardInterrupt, EOFError):
                            pass
        except SuspendNotSupported:
            message = f"{action.label} needs a normal terminal. Press c for the classic menu."
        finally:
            self.eye_view.last_key = None
            self._finished(message)

    def _launch(self, action, instance):
        self.notice(f"{action.label} · {instance}…")
        self.run_worker(partial(self._perform, action, instance), thread=True, group="actions")

    def _perform(self, action, instance):
        def emit(text):
            self.call_from_thread(self.notice, f"{action.label} · {instance}: {text}")
            line = LogLine(time.strftime("%H:%M:%S"), "INFO", instance, str(text))
            self.call_from_thread(self.write_log, line)
        try:
            result = action.run(instance, emit)
            message = result or f"{action.label} finished."
        except (Exception, SystemExit) as error:
            message = action_failure(action, error)
        self.call_from_thread(self._finished, message)

    def _finished(self, message):
        self.working = False
        self.notice(message)
        if self.shell_panel.has_class("open"):
            self.shell_write(Text(message, style=DIM))
        self._refresh_panels()
        self.poll(refresh=True)

    # Shell --------------------------------------------------------------------------------------

    def action_open_shell(self):
        self.shell_panel.add_class("open")
        self.shell_input.focus()
        if not self.shell_greeted:
            self.shell_greeted = True
            self.shell_write(Text("Actualic shell. Type help for commands; they go to the bot the eye is on. "
                                  "Tab completes, Up recalls, Esc closes.", style=DIM))

    def close_shell(self):
        self.shell_panel.remove_class("open")
        self.set_focus(None)

    def shell_write(self, renderable):
        self.shell_log.write(renderable)

    @on(Input.Submitted, "#shell-in")
    def shell_submitted(self, event):
        line = event.value.strip()
        self.shell_input.value = ""
        self.shell_input.position = None
        self.submit_shell(line)

    def action_regression_tests(self):
        self.action_open_shell()
        self.submit_shell("tests")

    def submit_shell(self, line):
        if not line:
            return
        if self.shell_busy:
            if line == "cancel":
                stopped = self.shell.cancel()
                self.shell_write(Text("Stopping it…" if stopped else f"{self.shell_busy} can't be stopped "
                                      "midway; wait for it to finish.", style=DIM))
            else:
                self.shell_write(Text(f"Still running {self.shell_busy}. Type cancel to stop it.", style=AMBER_HEX))
            return
        prompt = Text(f"{self.selected} › ", style=PURPLE)
        prompt.append(line, style=TEXT)
        self.shell_write(prompt)
        self.shell_busy = line.split()[0]
        self.run_worker(partial(self._shell_run, line), thread=True, group="shell")

    def _shell_run(self, line):
        try:
            self.shell.execute(line)
        finally:
            self.call_from_thread(self._shell_done)

    def _shell_done(self):
        self.shell_busy = None

    def shell_record(self, mode):
        from core.paths import RUNTIME
        from management.control_centre.replay import Recorder

        if mode == "start":
            if getattr(self.backend, "replay", False) or self.backend.demo:
                return "Only live data is recorded."
            if self.recorder is None:
                self.recorder = Recorder(RUNTIME, self.backend.title)
            self.top_bar.refresh()
            return f"Recording to {self.recorder.path.name}. Type record stop to finish."
        if mode == "stop":
            recorder, self.recorder = self.recorder, None
            self.top_bar.refresh()
            if recorder is None:
                return "Not recording."
            return f"Saved {recorder.path.name} ({size(recorder.size)}). Replay it with --replay {recorder.path.name}."
        if mode == "status":
            if self.recorder is None:
                return "Not recording. Type record start."
            full = " It reached the size limit and stopped." if self.recorder.full else ""
            return f"Recording to {self.recorder.path.name}, {size(self.recorder.size)} so far.{full}"
        return "Use: record start, record stop or record status."

    def shell_alerts(self, mode):
        if mode in ("on", "off"):
            self.alerts.enabled = mode == "on"
            return f"Alerts {mode}." + (" You'll get a desktop notification when a bot needs attention, stops "
                                        "or recovers." if mode == "on" else "")
        if mode == "test":
            sent = self.alerts.notify("Actualic alert test", "Alerts from the control centre reach this desktop.")
            return "Test alert sent." if sent else "This system has no way to show desktop notifications."
        if mode == "status":
            return f"Alerts are {'on' if self.alerts.enabled else 'off'}."
        return "Use: alerts on, alerts off, alerts status or alerts test."


def action_failure(action, error):
    return failure_message(action.label, error)
