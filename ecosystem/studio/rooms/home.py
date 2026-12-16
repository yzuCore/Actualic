"""The start screen: the eye and a map of the rooms."""

from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from management.control_centre.animator import Animator
from management.control_centre.eye_preferences import cycle, load_scene, load_theme
from management.control_centre.status import Mood

from ..parts import Eye, connection_lines
from ..style import DIM, FAINT, PURPLE, TEXT
from .base import Room


class Home(Room):
    key = "home"
    title = "Studio"
    accent = PURPLE
    summary = "Start here"
    about = ("Eight rooms for running and understanding Actualic. Rooms show live data, and say "
             "so when they can't reach it. The Laboratory's rehearsals are always made up, so nothing real breaks. Studio only ever reads.")
    HINTS = (("1-8", "rooms"), ("w", "eye theme"), ("i", "eye form"), ("u", "eye background"),
             ("h", "full-screen eye"))
    BINDINGS = [Binding("w", "eye('theme')", "Eye theme"), Binding("i", "eye('form')", "Eye form"),
                Binding("u", "eye('background')", "Eye background"), Binding("h", "full_eye", "Full-screen eye")]

    DEFAULT_CSS = """
    Home Horizontal { height: 1fr; }
    Home Eye { width: 1fr; height: 1fr; min-width: 30; }
    Home #welcome { width: 64; height: 1fr; padding: 1 2; overflow-y: auto; scrollbar-size-vertical: 1; }
    Home.narrow Eye { display: none; }
    Home.narrow Horizontal, Home.narrow #welcome { width: 1fr; height: auto; }
    """

    def __init__(self, rooms, *, reduced_motion=False):
        super().__init__(source="")
        self.rooms = rooms
        self.motion = Animator(seed=11)
        self.motion.reduced_motion = reduced_motion
        self.motion.set_mood(Mood.ONLINE)
        # The same eye you picked in the Control Centre.
        form, background = load_scene()
        self.motion.set_theme(load_theme(), immediately=True)
        self.motion.set_form(form, immediately=True)
        self.motion.set_background(background, immediately=True)

    def compose(self):
        with Horizontal():
            yield Eye(self.motion)
            with Vertical(id="welcome"):
                yield Static(self.welcome(), id="welcome-text")

    def welcome(self, compact=False):
        """The introduction and room list. Compact puts each room on one line for small terminals."""
        text = Text()
        text.append("Actualic Studio\n", style=f"bold {TEXT}")
        text.append(self.about + "\n\n", style=DIM)
        if not compact:
            text.append("At a glance\n\n", style=f"bold {TEXT}")
        for number, room in enumerate(self.rooms, 1):
            text.append(f"{number}  ", style=FAINT)
            text.append("● ", style=room.accent)
            text.append(f"{room.title:<13}", style=f"bold {TEXT}")
            if compact:
                text.append(f"{room.summary}\n", style=DIM)
                continue
            text.append(f"{room.audience}\n      ", style=FAINT)
            found = room.glance() if room.is_mounted else None
            text.append_text(found if found is not None else Text(room.summary, style=DIM))
            text.append("\n\n")
        if self.sources is not None:
            text.append("\nConnections\n", style=f"bold {TEXT}")
            text.append_text(connection_lines(self.sources, self.known()))
            text.append("\npress s to change where Studio looks\n\n", style=FAINT)
        else:
            text.append("\nShowing sample data everywhere (started with --sample).\n\n", style=FAINT)
        text.append("Press a number to open a room, or f to find anything.", style=FAINT)
        return text

    def action_full_eye(self):
        from management.control_centre.eye_screen import EyeScreen

        # Opened after this key press is over, or the same h would close it again.
        self.app.call_later(self.app.push_screen, EyeScreen(self.motion, resting=self.query_one(Eye)))

    def action_eye(self, kind):
        try:
            name = cycle(self.motion, kind)
        except OSError:
            self.notify("Couldn't save your choice of eye.", severity="error")
            return
        self.notify(f"Eye {kind}: {name.title()}", timeout=2)

    def known(self):
        """What the rooms have learnt about their sources since starting."""
        found = {}
        for room in self.rooms:
            if room.key == "frequencies" and room.reachable is not None:
                place = self.sources.lavalink_place()
                found["Lavalink"] = (room.reachable, place + (" · answering" if room.reachable else " · not answering"))
            if room.key == "timeline" and self.sources.bot() and room.reachable is not None:
                found["Bot database"] = (room.reachable, f"{self.sources.bot()} server"
                                         + (" · connected" if room.reachable else " · not answering"))
            if room.key == "atlas" and room.live:
                found["Discord"] = (True, room.source.removeprefix("Discord · "))
        return found

    def refresh_text(self):
        if self.is_mounted:
            self.query_one("#welcome-text", Static).update(self.welcome(compact=self.has_class("narrow")))

    def connect(self, sources):
        super().connect(sources)
        if self.is_mounted:
            self.query_one("#welcome-text", Static).update(self.welcome(compact=self.has_class("narrow")))

    def on_resize(self, event):
        self.query_one("#welcome-text", Static).update(self.welcome(compact=self.has_class("narrow")))
