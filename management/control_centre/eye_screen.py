"""The eye on its own: a full-screen view for the Control Centre and Studio, and an app that shows nothing else.

It draws the same eye as the screen it was opened from, so a bot going wrong still changes it here.
"""

import time
from random import choice

from rich.text import Text
from textual.app import App
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Static

from .animator import Animator
from .eye_preferences import LOOKS, cycle, load_scene, load_theme, save_scene, save_theme
from .eye_widget import EyeView
from .palette import BG, DIM, FAINT, PURPLE, TEXT
from .status import LABELS, Mood

CAPTION_SECONDS = 4
SHOW_SECONDS = 12  # how long each look stays up in the slideshow
MOODS = (Mood.ONLINE, Mood.STARTING, Mood.MAINTENANCE, Mood.TESTING, Mood.ERROR, Mood.LOST, Mood.OFFLINE)
KEYS = (("l", "next look"), ("w", "theme"), ("i", "form"), ("u", "background"), ("space", "blink"),
        ("a", "slideshow"), ("F11", "whole display"), ("esc", "back"))


class EyeScreen(ModalScreen):
    """The eye fills the terminal. Captions fade, and come back when you move the mouse or press a key."""

    DEFAULT_CSS = f"""
    EyeScreen {{ background: {BG}; layers: eye words; }}
    EyeScreen Container {{ layer: eye; width: 100%; height: 100%; }}
    EyeScreen Static {{ layer: words; width: 100%; height: 1; content-align: center middle; background: {BG}; }}
    EyeScreen #eye-keys {{ dock: bottom; }}
    EyeScreen #eye-name {{ dock: top; }}
    EyeScreen .gone {{ display: none; }}
    """
    BINDINGS = [
        Binding("escape,q,h", "leave", "Back"),
        Binding("l", "look", "Next look"),
        Binding("w", "change('theme')", "Theme"),
        Binding("i", "change('form')", "Form"),
        Binding("u", "change('background')", "Background"),
        Binding("space", "blink", "Blink"),
        Binding("a", "slideshow", "Slideshow"),
    ]

    def __init__(self, motion, resting=None, label=None):
        super().__init__()
        self.motion = motion
        self.resting = resting  # the smaller view of the same eye, which must not move it too
        self.label = label  # what the eye is watching, such as "production"
        self.view = EyeView(motion)
        if resting is not None:
            self.view.quality, self.view.auto_quality = resting.quality, resting.auto_quality
        self.said = ""
        self.shown_at = time.monotonic()
        self.slides = None
        self.before = None  # the eye that was saved, to return to after a slideshow

    def compose(self):
        yield Container(self.view)
        yield Static(id="eye-name")
        yield Static(id="eye-keys")

    def on_mount(self):
        if self.resting is not None and self.resting.timer is not None:
            self.resting.timer.pause()
        self.set_interval(0.25, self.captions)
        self.captions()

    def on_unmount(self):
        if self.resting is not None and self.resting.timer is not None:
            self.resting.last_key = None
            self.resting.timer.resume()

    # Captions ------------------------------------------------------------------------------------

    def say(self, words=""):
        self.said = words
        self.shown_at = time.monotonic()
        self.captions()

    def captions(self):
        gone = time.monotonic() - self.shown_at > CAPTION_SECONDS
        name, keys = self.query_one("#eye-name", Static), self.query_one("#eye-keys", Static)
        name.set_class(gone, "gone")
        keys.set_class(gone, "gone")
        if gone:
            return
        label = LABELS[self.motion.mood][0].lower()
        title = Text("A C T U A L I C", style=f"bold {TEXT}")
        for part in (self.said, f"{self.label} {label}" if self.label else ""):
            if part:
                title.append(" · ", style=FAINT)
                title.append(part, style=DIM)
        name.update(title)
        row = Text()
        for key, words in KEYS:
            if row.cell_len + len(key) + len(words) + 4 > self.size.width:
                break
            row.append(f"{key} ", style=f"bold {PURPLE}")
            row.append(f"{words}  ", style=DIM)
        keys.update(row)

    def on_mouse_move(self, event):
        event.stop()  # the screen behind would aim the eye from its own, smaller view
        if not self.motion.reduced_motion and (gaze := self.view.gaze_towards(event.screen_x, event.screen_y)):
            self.motion.point(*gaze)
        if time.monotonic() - self.shown_at > CAPTION_SECONDS:
            self.say()
        self.shown_at = time.monotonic()

    def on_click(self):
        self.action_blink()

    # Keys ----------------------------------------------------------------------------------------

    def action_leave(self):
        self.stop_slides()
        self.dismiss()

    def action_blink(self):
        if not self.motion.reduced_motion:
            self.motion.blink_at, self.motion.double_blink = self.motion.t, False
            self.motion.startle()
        self.say()

    def action_change(self, kind):
        self.stop_slides()
        try:
            self.say(f"{kind}: {cycle(self.motion, kind)}")
        except OSError:
            self.say("couldn't save your choice")

    def wear(self, name):
        theme, form, background = LOOKS[name]
        self.motion.set_theme(theme)
        self.motion.set_form(form)
        self.motion.set_background(background)

    def worn(self):
        now = (self.motion.theme, self.motion.next_form, self.motion.background)
        return next((name for name, look in LOOKS.items() if look == now), None)

    def action_look(self):
        self.stop_slides()
        names = list(LOOKS)
        now = self.worn()
        name = names[(names.index(now) + 1) % len(names)] if now else names[0]
        theme, form, background = LOOKS[name]
        try:
            save_theme(theme)
            save_scene(form, background)
        except OSError:
            self.say("couldn't save your choice")
            return
        self.wear(name)
        self.say(f"look: {name}")

    def action_slideshow(self):
        if self.slides is not None:
            self.stop_slides()
            self.say("slideshow off")
            return
        self.before = self.motion.theme, self.motion.next_form, self.motion.background
        self.slides = self.set_interval(SHOW_SECONDS, self.next_slide)
        self.next_slide()
        self.say("slideshow on")

    def next_slide(self):
        self.wear(choice([name for name in LOOKS if name != self.worn()]))

    def stop_slides(self):
        """End the slideshow and put back the eye that was chosen. Slides are never saved."""
        if self.slides is None:
            return
        self.slides.stop()
        self.slides = None
        theme, form, background = self.before
        self.motion.set_theme(theme)
        self.motion.set_form(form)
        self.motion.set_background(background)


class EyeApp(App):
    """Actualic Eye by itself. Number keys try each mood, since it isn't watching a bot."""

    TITLE = "Actualic Eye"
    ENABLE_COMMAND_PALETTE = False
    CSS = f"Screen {{ background: {BG}; }}"

    def __init__(self, reduced_motion=False, quality=None):
        super().__init__()
        self.motion = Animator()
        self.motion.reduced_motion = reduced_motion
        self.motion.set_mood(Mood.ONLINE)
        form, background = load_scene()
        self.motion.set_theme(load_theme(), immediately=True)
        self.motion.set_form(form, immediately=True)
        self.motion.set_background(background, immediately=True)
        self.eye = EyeScreen(self.motion)
        if quality:
            self.eye.view.quality, self.eye.view.auto_quality = quality, False

    def on_mount(self):
        self.push_screen(self.eye, lambda _: self.exit())

    def on_key(self, event):
        if event.key.isdecimal() and 1 <= int(event.key) <= len(MOODS):
            mood = MOODS[int(event.key) - 1]
            self.motion.set_mood(mood)
            self.eye.say(f"mood: {LABELS[mood][0].lower()}")
