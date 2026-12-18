"""The terminal side of Signal Lost: the prompt in the log, and the screen the story plays on."""
import asyncio
import time
from collections import deque

from rich.text import Text
from textual.binding import Binding
from textual.screen import ModalScreen, Screen
from textual.widgets import Input, Static

from . import art
from .sound import Player
from .story import Beat, Game

STYLES = {"sys": "#6a6a6a", "ru": "#9a9a9a", "loud": "bold #ff2030", "faint": "#3a3a3a",
          "voice": "#c8b070", "you": "#505050", "warn": "#b08a3a"}
ANSWER_SECONDS = 20


class SignalPrompt(ModalScreen):
    """The question at the foot of the log. Y or N; anything slower counts as no."""

    DEFAULT_CSS = """
    SignalPrompt { align: left bottom; background: #000000 0%; }
    #sl-ask { width: 100%; height: 1; background: #000000; padding: 0 2; }
    """
    BINDINGS = [Binding("y", "answer(True)", show=False), Binding("n", "answer(False)", show=False),
                Binding("escape", "answer(False)", show=False)]

    def compose(self):
        yield Static(id="sl-ask")

    def on_mount(self):
        self.shown = time.monotonic()
        self.set_interval(0.5, self._draw)
        self.set_timer(ANSWER_SECONDS, lambda: self.action_answer(False))
        self._draw()

    def _draw(self):
        cursor = "█" if int((time.monotonic() - self.shown) * 2) % 2 == 0 else " "
        self.query_one("#sl-ask", Static).update(Text(f"[?] Establish connection? [Y/N] {cursor}", style="#b08a3a"))

    def action_answer(self, yes):
        if self.is_current:
            self.dismiss(yes)


class SignalLostScreen(Screen):
    DEFAULT_CSS = """
    SignalLostScreen { background: #000000; layout: vertical; }
    #sl-scene { height: 1fr; background: #000000; }
    #sl-out { height: 10; background: #000000; padding: 0 2; }
    #sl-in { height: 1; border: none; background: #000000; color: #7a7a7a; padding: 0 2; }
    """
    BINDINGS = [Binding("escape", "leave", show=False), Binding("tab", "complete", show=False, priority=True)]

    def __init__(self, *, reduced_motion=False, on_leave=None, game=None, player=None):
        super().__init__()
        self.motion = not reduced_motion
        self.on_leave = on_leave
        self.game = game or Game()
        self.player = player or Player()
        self.lines = deque(maxlen=60)
        self.queue = asyncio.Queue()
        self.scene = "connect"
        self.started = time.monotonic()
        self.scare_until = 0.0
        self.bell_at = -99.0
        self.chew_until = 0.0
        self.frame = 0
        self.busy = False
        self.left = False

    def compose(self):
        yield Static(id="sl-scene")
        yield Static(id="sl-out")
        yield Input(id="sl-in")

    def on_mount(self):
        self.query_one("#sl-in", Input).focus()
        self._say("⚠  loud sounds · flashing · Esc leaves", "warn")
        self.set_interval(1 / (12 if self.motion else 4), self._draw)
        self.set_interval(2.0, self._idle)
        self.set_interval(1.0, self.player.tick)
        self.run_worker(self._begin(), exclusive=True, group="signal-lost")

    async def _begin(self):
        await asyncio.to_thread(self.player.prepare)
        await asyncio.sleep(2.5)
        self.lines.clear()
        self._show()
        for beat in self.game.start():
            self.queue.put_nowait(beat)
        await self._play()

    async def _play(self):
        while not self.left:
            beat = await self.queue.get()
            self.busy = True
            await self._beat(beat)
            if self.queue.empty():
                self.busy = False
                self.game.beats_done()

    async def _beat(self, beat: Beat):
        if beat.kind == "say":
            await self._type(beat.text, beat.style)
            if beat.seconds:
                await asyncio.sleep(beat.seconds)
        elif beat.kind == "sound":
            self.player.play(beat.text)
            if beat.text.startswith("bell"):
                self.bell_at = time.monotonic()
            if beat.text == "chew":
                self.chew_until = time.monotonic() + 3.0
        elif beat.kind == "loop":
            self.player.loop(beat.text, "slbg")
        elif beat.kind == "hush":
            self.player.end_loop("slbg")
        elif beat.kind == "wait":
            await asyncio.sleep(beat.seconds)
        elif beat.kind == "scene":
            self.scene = beat.text
        elif beat.kind == "scare":
            self.player.play(beat.text)
            self.scare_until = time.monotonic() + 0.35
        elif beat.kind == "end":
            await asyncio.sleep(2.0)
            self.action_leave(finished=True)
        elif beat.kind == "quit":
            self.action_leave()

    async def _type(self, text, style):
        """Types a line out. Station text comes out evenly; the deeper you go the less even it gets."""
        if style in ("sys", "warn") or not self.motion:
            self._say(text, style)
            return
        self._say("", style)
        for i in range(len(text)):
            self.lines[-1] = (text[: i + 1], style)
            self._show()
            pause = 0.022 if style != "voice" else 0.07
            await asyncio.sleep(pause * (3 if self.game.place == "feeding" and i % 7 == 0 else 1))

    def _say(self, text, style):
        for part in text.split("\n"):
            self.lines.append((part, style))
        self._show()

    def _show(self):
        out = Text()
        for text, style in list(self.lines)[-10:]:
            out.append(text + "\n", style=STYLES.get(style, STYLES["sys"]))
        self.query_one("#sl-out", Static).update(out)

    def _draw(self):
        self.frame += 1
        widget = self.query_one("#sl-scene", Static)
        width, height = widget.size.width, widget.size.height
        if not width or not height:
            return
        now = time.monotonic()
        rows = art.draw(self.scene, width, height, now - self.started, motion=self.motion,
                        scare=now < self.scare_until, level=len(self.game.fed), chewing=now < self.chew_until,
                        since_bell=now - self.bell_at, frame=self.frame)
        picture = Text()
        for y, runs in enumerate(rows):
            for text, style in runs:
                picture.append(text, style=style)
            if y < len(rows) - 1:
                picture.append("\n")
        widget.update(picture)

    def _idle(self):
        if self.busy or self.left or self.game.place == "end":
            return
        for beat in self.game.idle():
            self.queue.put_nowait(beat)

    def on_input_submitted(self, event: Input.Submitted):
        text = event.value
        event.input.value = ""
        if not text.strip() or self.game.finished:
            return
        self._say("> " + self.game.echo(text.strip()), "you")
        for beat in self.game.send(text):
            self.queue.put_nowait(beat)

    def action_complete(self):
        box = self.query_one("#sl-in", Input)
        box.value = self.game.complete(box.value)
        box.cursor_position = len(box.value)

    def action_leave(self, finished=False):
        if self.left:
            return
        self.left = True
        self.player.stop_all()
        self.app.pop_screen()
        if self.on_leave is not None:
            self.on_leave(finished)
