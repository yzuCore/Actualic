from textual.containers import Vertical

from ..style import PURPLE

NO_DATA = "no live data"


class Room(Vertical):
    key = ""
    title = ""
    accent = PURPLE
    summary = ""
    audience = ""
    about = ""
    accepts = None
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
        self.source = self.idle = source
        self.shown = False
        self.live = False
        self.hint = ""
        self.sources = None

    FIRST = None

    def focus_first(self):
        if self.FIRST:
            self.query_one(self.FIRST).focus()
            return
        for widget in self.query("*"):
            if widget.focusable and widget.display:
                widget.focus()
                return

    def first_show(self):
        pass

    def status(self):
        return None

    def glance(self):
        return None

    def find(self):
        return []

    def connect(self, sources):
        self.sources = sources

    def went_live(self, source):
        self.source, self.live = source, True
        self.announce()

    def wait_for_data(self):
        self.source = self.idle = NO_DATA
        self.hint = "connecting…"

    def announce(self):
        if self.is_mounted and self.app.room is self:
            self.app.chrome()

    def load(self, payload, source):
        raise ValueError(f"{self.title} doesn't read files.")

    def load_path(self, path):
        return False


class DatabaseRoom(Room):
    reachable = None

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
