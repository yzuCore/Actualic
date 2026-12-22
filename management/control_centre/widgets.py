"""The Control Centre's colours, cards, log lines and dialogs."""

import os
import time
from collections import deque

from rich.text import Text
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Static

from management.control_centre.animator import STYLES
from management.control_centre.palette import AMBER as AMBER_HEX
from management.control_centre.palette import BG, DIM, FAINT, LINE, LINE_HI, PANEL, PURPLE, RED, RULE, TEXT
from management.control_centre.status import (
    CHECKS_LABEL, LABELS, Mood, checks_flashing, classify, duration, health_note, meaning, size,
)


SPARK = "▁▂▃▄▅▆▇█"
PING_SCALE = 200  # ms at the top of the ping graph unless a reading goes higher
LOG_FILTERS = {
    "all": None,
    "warnings": {"WARNING", "ERROR", "CRITICAL"},
    "errors": {"ERROR", "CRITICAL"},
    "incidents": None,
}


def hex_colour(rgb):
    return "#{:02x}{:02x}{:02x}".format(*(int(max(0, min(1, c)) * 255) for c in rgb))


def mood_colour(mood):
    return hex_colour(STYLES[mood].iris)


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
        if app.motion.theme != "original" or app.theme_showcase is not None:
            right.append(f"{app.motion.theme.title()} · ", style=PURPLE)
        right.append(f"{motion} · {app.eye_view.quality} quality  ", style=FAINT)
        right.append(time.strftime("%H:%M:%S "), style=DIM)
        gap = max(1, self.size.width - left.cell_len - right.cell_len)
        return left + Text(" " * gap) + right


def flashing(app, instance, mood):
    return checks_flashing(getattr(app, "checks_flash", {}).get(instance), mood, time.monotonic())


def blink_dot():
    return "● " if int(time.monotonic() * 2) % 2 == 0 else "○ "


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
        if flashing(app, app.selected, mood):
            label, colour = CHECKS_LABEL, AMBER_HEX
            line.append(blink_dot(), style=colour)
        else:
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
    text = Text("▕", style=RULE)
    text.append("█" * full, style=colour)
    if full < width:
        partial_cell = " ▏▎▍▌▋▊▉"[int((fraction * width - full) * 8)]
        text.append(partial_cell, style=colour)
        text.append("░" * (width - full - 1), style=RULE)
    text.append("▏", style=RULE)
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
        dot = "● "
        if flashing(self.app, self.instance, mood):
            label, colour, dot = CHECKS_LABEL, AMBER_HEX, blink_dot()
        accent = AMBER_HEX if self.instance == "beta" else PURPLE
        self.border_title = f"[b {accent}]{self.instance.upper()}[/]"
        self.border_subtitle = f"[{colour}]{dot}{label}[/]" + (" [dim]◀ eye[/]" if selected else "")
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
                 ("j", "Chat with people in your room"), (",", "Settings: profile, picture, room, eye, motion"),
                 ("p / b", "Point the eye at production / beta"), ("tab", "Move between cards"),
                 ("f", "Log filter: all / warnings / errors"), ("m", "Reduced motion on or off"),
                 ("v", "Animation quality"), ("w", "Cycle eye theme"),
                 ("i / u", "Cycle the eye's form / its background"),
                 ("h", "Full-screen eye (or double-click it)"), ("q", "Quit")]
        if app.backend.demo:
            rows += [("1-7", "Demo: offline, online, starting, maintenance, testing, error, lost"),
                     ("a", "Demo: replay the guided tour"), ("y", "Demo: start or stop the theme showcase")]
        for key, label in rows:
            text.append(f"  {key:<8}", style=PURPLE)
            text.append(f"{label}\n", style=TEXT)
        text.append("\nColours: green online · purple starting · amber maintenance · cyan testing\n"
                    "red error · grey offline · flickering grey and red: connection lost", style=DIM)
        yield Static(text, id="help")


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
