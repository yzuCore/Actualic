"""Actualic Studio: one terminal app with a room for each tool, on live data or samples."""

from pathlib import Path

from rich.text import Text
from textual import events, on
from textual.app import App
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import ContentSwitcher, DataTable, OptionList

from management.control_centre.eye_screen import EyeScreen

from .parts import AskScreen, ChoiceScreen, FindScreen, HelpScreen, KeyBar, Masthead, Rail, SettingsScreen, SourceScreen
from .style import BG, TEXT, theme

ORDER = ("laboratory", "atlas", "blueprint", "archive", "frequencies", "composer", "timeline", "museum")
NARROW = 100
DIALOGS = (AskScreen, ChoiceScreen, EyeScreen, FindScreen, HelpScreen, SettingsScreen, SourceScreen)


class Studio(App):
    TITLE = "Actualic Studio"
    ENABLE_COMMAND_PALETTE = False  # Textual's own one changes themes, which would undo the room colours; f finds things
    CSS = f"""
    Screen {{ background: {BG}; color: {TEXT}; }}
    #body {{ height: 1fr; }}
    #rooms {{ width: 1fr; height: 1fr; padding-top: 1; }}
    .narrow Rail {{ display: none; }}
    TabPane, TabbedContent > ContentSwitcher {{ background: {BG}; }}
    Input.-textual-compact {{ background: $foreground 7%; }}
    Input.-textual-compact:focus {{ background: $primary 18%; }}
    Input.-textual-compact.-invalid {{ background: $error 18%; }}
    Select.-textual-compact > SelectCurrent {{ background: $foreground 7%; }}
    Select.-textual-compact:focus > SelectCurrent {{ background: $primary 18%; }}
    """
    BINDINGS = [
        Binding("q,ctrl+q", "quit", "Quit"),
        Binding("question_mark", "help", "Help"),
        Binding("o", "open", "Open file"),
        Binding("s", "settings", "Settings"),
        Binding("f,ctrl+p", "find", "Find"),
        Binding("escape", "rail", "Room list", show=False),
        *(Binding(str(n), f"room({n})", show=False) for n in range(9)),
    ]

    def __init__(self, rooms, home, start="home", sources=None):
        super().__init__()
        self.home = home
        self.sources = sources
        self.rooms = {"home": home, **{room.key: room for room in rooms}}
        self.room = self.rooms[start]
        self.ready = False
        for room in self.rooms.values():
            self.register_theme(theme(room.key, room.accent))

    def compose(self):
        yield Masthead()
        with Horizontal(id="body"):
            yield Rail(list(self.rooms.values()), id="rail")
            yield ContentSwitcher(*self.rooms.values(), initial=self.room.key, id="rooms")
        yield KeyBar()

    def on_mount(self):
        self.set_interval(30, self.query_one(Masthead).refresh)
        self.set_interval(2, self.query_one(Rail).refresh_status)
        self.set_interval(2, lambda: self.room is self.home and self.home.refresh_text())
        for table in self.query(DataTable):
            table.cursor_foreground_priority = "renderable"  # coloured cells stay coloured when selected
        self.ready = True
        self.switch(self.room.key)
        if self.sources is not None:
            for room in self.rooms.values():
                room.connect(self.sources)

    def on_resize(self, event: events.Resize):
        narrow = event.size.width < NARROW
        self.screen.set_class(narrow, "narrow")
        for room in self.rooms.values():
            room.set_class(narrow, "narrow")

    def switch(self, key):
        room = self.rooms[key]
        self.room = room
        self.theme = f"studio-{key}"
        self.query_one("#rooms", ContentSwitcher).current = key
        rail = self.query_one(Rail)
        index = rail.get_option_index(key)
        if rail.highlighted != index:
            rail.highlighted = index
        if not room.shown:
            room.shown = True
            room.first_show()
        self.chrome()

    def chrome(self):
        """Redraw the top line, key bar and room list after a room's data or source changes."""
        self.query_one(Masthead).refresh()
        self.query_one(KeyBar).refresh()
        self.query_one(Rail).refresh_status()

    @on(OptionList.OptionSelected, "#rail")
    def enter_room(self, event):
        if not self.ready:
            return
        self.switch(event.option.id)
        self.room.focus_first()

    async def on_key(self, event: events.Key):
        # The key bar always shows the current room's keys, so they work from the room list too.
        focused = self.focused
        if focused is not None and self.room in focused.ancestors_with_self:
            return
        if isinstance(self.screen, DIALOGS):
            return
        for binding in self.room.BINDINGS:
            if event.key in (key.strip() for key in binding.key.split(",")):
                event.stop()
                await self.room.run_action(binding.action)
                return

    def action_room(self, number):
        # Number keys keep focus on the room list, so you can hop between rooms; Enter or Tab goes in.
        # With the list hidden on a narrow terminal, focus moves into the room instead.
        keys = ("home", *ORDER)
        if number < len(keys) and keys[number] in self.rooms:
            self.switch(keys[number])
            if not self.screen.has_class("narrow"):
                self.query_one(Rail).focus()
            elif keys[number] != "home":
                self.room.focus_first()

    def action_rail(self):
        if isinstance(self.screen, DIALOGS):
            return
        if self.screen.has_class("narrow"):
            self.action_room(0)
        else:
            self.query_one(Rail).focus()

    def action_find(self):
        if isinstance(self.screen, DIALOGS):
            return
        blueprint = self.rooms.get("blueprint")
        if blueprint is not None and not blueprint.shown:
            blueprint.shown = True
            blueprint.first_show()

        def chosen(answer):
            if answer:
                key, show = answer
                self.switch(key)
                if show is None:
                    self.room.focus_first()
                else:
                    self.call_after_refresh(show)

        self.push_screen(FindScreen(self.rooms.values()), chosen)

    def action_help(self):
        self.push_screen(HelpScreen())

    def action_open(self):
        room = self.room
        if not room.accepts:
            self.notify(f"{room.title} doesn't read files.", severity="warning")
            return

        def opened(answer):
            if answer:
                self.open_file(room, Path(answer).expanduser())

        self.push_screen(AskScreen(f"Open a file in {room.title}", f"Choose {room.accepts}.",
                                   "path/to/file.json"), opened)

    def action_settings(self):
        if self.sources is None:
            self.notify("Studio was started with --sample, so it only shows sample data.", severity="warning")
            return

        def saved(values):
            if values is None:
                return
            try:
                self.sources.save(**values)
            except OSError:
                self.notify("Couldn't save the settings. Check the runtime folder.", severity="error")
                return
            self.notify("Settings saved. Reconnecting.", title="Studio", timeout=3)
            for room in self.rooms.values():
                room.connect(self.sources)
            self.chrome()

        self.push_screen(SettingsScreen(self.sources), saved)

    def open_file(self, room, path):
        from ecosystem.__main__ import load_input

        try:
            if not room.load_path(path):
                room.load(load_input(path), path.name)
        except (OSError, ValueError, RecursionError) as error:
            message = str(error) if isinstance(error, ValueError) else f"Couldn't read {path.name}."
            self.notify(message, title="Not opened", severity="error")
            return
        room.source, room.live = path.name, False
        self.chrome()
        self.notify(Text(f"Showing {path.name}"), title=room.title)
