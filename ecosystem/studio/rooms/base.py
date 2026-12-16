"""What every room has in common: identity, help text, a data source, live sources and loading."""

from textual.containers import Vertical

from ..style import PURPLE

NO_DATA = "no live data"  # the source of a room that is waiting for real data


class Room(Vertical):
    key = ""
    title = ""
    accent = PURPLE
    summary = ""
    audience = ""
    about = ""
    accepts = None  # what "open file" takes, in words; None when the room reads no files
    HINTS = ()

    DEFAULT_CSS = """
    Room { height: 1fr; padding: 0 1; }
    Room .row { height: auto; }
    Room .controls { height: 3; margin-bottom: 1; }
    Room .controls > * { width: 1fr; }
    Room.narrow { overflow-y: auto; scrollbar-size-vertical: 1; }
    """

    def __init__(self, *, source="sample data"):
        super().__init__(id=self.key)
        self.source = self.idle = source  # idle is what it goes back to when there is nothing to show
        self.shown = False
        self.live = False  # True while the room shows data read from a live source
        self.hint = ""  # how to connect this room, shown beside the sample-data badge
        self.sources = None

    FIRST = None  # a selector for the control to focus on entering, when it isn't the first one

    def focus_first(self):
        if self.FIRST:
            self.query_one(self.FIRST).focus()
            return
        for widget in self.query("*"):
            if widget.focusable and widget.display:
                widget.focus()
                return

    def first_show(self):
        """Called the first time the room is opened, for work worth deferring until then."""

    def status(self):
        """A short coloured note for the room list, such as "8/8 ✓", or None."""
        return None

    def glance(self):
        """One sentence for the start screen on what this room has found, or None."""
        return None

    def find(self):
        """What Studio's search can jump to here, as (name, what it is, function that shows it)."""
        return []

    def connect(self, sources):
        """Start reading from live sources. Rooms without any keep their data."""
        self.sources = sources

    def went_live(self, source):
        self.source, self.live = source, True
        self.announce()

    def wait_for_data(self):
        """Start empty instead of on samples, until something real arrives."""
        self.source = self.idle = NO_DATA
        self.hint = "connecting…"

    def announce(self):
        """Tell the masthead and room list that what this room shows has changed."""
        if self.is_mounted and self.app.room is self:
            self.app.chrome()

    def load(self, payload, source):
        """Replace the room's data with a parsed JSON file. Raise ValueError when it doesn't fit."""
        raise ValueError(f"{self.title} doesn't read files.")

    def load_path(self, path):
        """Open a file that isn't JSON (Archive databases). Return False to fall back to JSON."""
        return False


class DatabaseRoom(Room):
    """A room that can show data from the bot's database, read in the background."""

    reachable = None  # None until it has been tried

    def connect(self, sources):
        super().connect(sources)
        if sources.bot() is None and sources.database() is None:
            self.hint = "press s to point Studio at the bot's database"
            self.announce()
            return
        self.run_worker(self.read_database(), exclusive=True, group=f"{self.key}-database", exit_on_error=False)

    def place(self):
        return self.sources.bot() or "bot database"

    def unread(self, error):
        self.reachable = False
        self.hint = f"{error} · s for settings"
        self.notify(f"Couldn't read the bot's database: {error}", title=self.title, severity="error")
        self.announce()

    async def read_database(self):
        raise NotImplementedError
