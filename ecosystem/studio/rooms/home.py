"""The start screen: the eye and a map of the rooms."""

from rich.text import Text
from textual.containers import Horizontal, Vertical
from textual.widgets import Static

from management.control_centre.animator import Animator
from management.control_centre.status import Mood

from ..parts import Eye, connection_lines
from ..style import DIM, FAINT, PURPLE, TEXT
from .base import Room


class Home(Room):
    key = "home"
    title = "Studio"
    accent = PURPLE
    summary = "Start here"
    about = ("Eight rooms for running and understanding Actualic. Rooms read live data where Studio can "
             "reach it, and fall back to sample data where it can't. Studio only ever reads.")
    HINTS = (("1-8", "rooms"),)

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
        for number, room in enumerate(self.rooms, 1):
            text.append(f"{number}  ", style=FAINT)
            text.append("● ", style=room.accent)
            text.append(f"{room.title:<13}", style=f"bold {TEXT}")
            if compact:
                text.append(f"{room.summary}\n", style=DIM)
            else:
                text.append(f"{room.audience}\n", style=FAINT)
                text.append(f"      {room.summary}\n\n", style=DIM)
        if self.sources is not None:
            text.append("\nConnections\n", style=f"bold {TEXT}")
            text.append_text(connection_lines(self.sources, self.known()))
            text.append("\npress s to change where Studio looks\n\n", style=FAINT)
        else:
            text.append("\nShowing sample data everywhere (started with --sample).\n\n", style=FAINT)
        text.append("Press a number to open a room." if compact else
                    "Press a number, or choose from the list on the left.", style=FAINT)
        return text

    def known(self):
        """What the rooms have learnt about their sources since starting."""
        found = {}
        for room in self.rooms:
            if room.key == "frequencies" and room.reachable is not None:
                url = self.sources.lavalink_url()
                found["Lavalink"] = (room.reachable, url + (" · answering" if room.reachable else " · not answering"))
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
