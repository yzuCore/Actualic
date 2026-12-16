"""Building blocks every Studio room shares: chrome, cards, the eye and dialogs."""

import time

from rich.text import Text
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Input, Label, OptionList, Static
from textual.widgets.option_list import Option

from management.control_centre.eye_widget import EyeView

from .rooms.base import NO_DATA
from .style import AMBER_HEX, BG, DIM, FAINT, GREEN, LINE, LINE_HI, PANEL, RAISED, RED, TEXT, badge, spark, tint

GLOBAL_KEYS = (("f", "find"), ("s", "settings"), ("?", "help"), ("q", "quit"))


class Masthead(Widget):
    """The Control Centre's top line: wordmark, room, where its data comes from, and the clock."""

    DEFAULT_CSS = f"Masthead {{ height: 1; background: {BG}; }}"

    def render(self):
        room = self.app.room
        left = Text()
        left.append(" ◢◤ ", style=f"bold {room.accent}")
        left.append("A C T U A L I C", style=f"bold {TEXT}")
        left.append("   studio", style=DIM)
        if room.key != "home":
            left.append(" · ", style=FAINT)
            left.append(room.title.lower(), style=room.accent)
        right = Text()
        if room.source == "sample data":
            if room.hint:
                right.append(room.hint + "  ", style=FAINT)
            right.append_text(badge("SAMPLE DATA", AMBER_HEX))
        elif room.source == NO_DATA:
            right.append(room.hint + "  ", style=DIM)
            right.append_text(badge("NOT CONNECTED", AMBER_HEX))
        elif room.live:
            right.append(room.source + "  ", style=DIM)
            right.append_text(badge("LIVE", GREEN))
        elif room.source:
            right.append(room.source, style=DIM)
        right.append("   " + time.strftime("%H:%M "), style=DIM)
        space = self.size.width - left.cell_len
        if right.cell_len >= space:
            right = right[-max(0, space - 1):]
        gap = max(1, self.size.width - left.cell_len - right.cell_len)
        return left + Text(" " * gap) + right


class KeyBar(Widget):
    """Key hints in the Control Centre style: a bold coloured key and a dim label."""

    DEFAULT_CSS = f"KeyBar {{ height: 1; background: {BG}; padding: 0 1; }}"

    def render(self):
        room = self.app.room
        text = Text()
        keys = [*room.HINTS, *((("o", "open file"),) if room.accepts else ()), *GLOBAL_KEYS]
        room_for = max(0, self.size.width - 2) or 10_000
        # On a narrow terminal, drop whole hints rather than cut one in half: the least needed go first.
        for spare in ("o", "s", "u", "i", "f", "?"):
            if sum(len(k) + len(l) + 4 for k, l in keys) <= room_for:
                break
            keys = [pair for pair in keys if pair[0] != spare]
        while len(keys) > 1 and sum(len(k) + len(l) + 4 for k, l in keys) > room_for:
            keys.pop(-2)  # keep "q quit" last
        for key, label in keys:
            text.append(f"{key} ", style=f"bold {room.accent}")
            text.append(f"{label}   ", style=DIM)
        return text


class Rail(OptionList):
    """The room list: each room's colour, name, what it's for, and how it's doing right now."""

    WIDTH = 32
    DEFAULT_CSS = f"""
    Rail {{ width: {WIDTH}; height: 1fr; background: {BG}; border: none; border-right: solid {LINE};
            padding: 1 0 0 0; scrollbar-size-vertical: 0; }}
    Rail:focus {{ border: none; border-right: solid {LINE_HI}; }}
    Rail > .option-list--option {{ padding: 0 1; }}
    Rail > .option-list--option-highlighted {{ background: {RAISED}; text-style: none; }}
    Rail:focus > .option-list--option-highlighted {{ background: {LINE}; }}
    Rail > .option-list--option-hover {{ background: {RAISED}; }}
    """

    def __init__(self, rooms, **kwargs):
        self.rooms = list(rooms)
        self.drawn = {}
        super().__init__(*(Option(self.prompt(n, room), id=room.key) for n, room in enumerate(self.rooms)),
                         **kwargs)

    def prompt(self, number, room):
        inner = self.WIDTH - 3
        head = Text()
        head.append("●  " if room.key != "home" else "◢◤ ", style=room.accent)
        head.append(room.title, style=f"bold {TEXT}")
        if number:
            head.append(f"  {number}", style=FAINT)
        status = room.status() if room.is_mounted else None
        if status is not None and head.cell_len + status.cell_len + 1 <= inner:
            head.append(" " * (inner - head.cell_len - status.cell_len))
            head.append_text(status)
        head.append(f"\n   {room.summary}", style=DIM)
        self.drawn[room.key] = head.plain
        return head

    def refresh_status(self):
        for number, room in enumerate(self.rooms):
            before = self.drawn.get(room.key)
            prompt = self.prompt(number, room)
            if prompt.plain != before:
                self.replace_option_prompt(room.key, prompt)


class Box(Vertical):
    """A titled card that holds widgets, with its border lit while focus is inside."""

    DEFAULT_CSS = f"""
    Box {{ border: round {LINE}; background: {PANEL}; padding: 0 1; height: 1fr;
           border-title-color: $primary; border-title-style: bold; border-subtitle-color: {DIM}; }}
    Box:focus-within {{ border: round $primary; }}
    """

    def __init__(self, title="", *children, **kwargs):
        super().__init__(*children, **kwargs)
        self.border_title = title


class Panel(Static):
    """A titled card that shows rendered text."""

    DEFAULT_CSS = f"""
    Panel {{ border: round {LINE}; background: {PANEL}; padding: 0 1; height: auto;
             border-title-color: $primary; border-title-style: bold; border-subtitle-color: {DIM}; }}
    """

    def __init__(self, title="", content="", **kwargs):
        super().__init__(content, **kwargs)
        self.border_title = title


class Stat(Static):
    """One headline figure with a label underneath, and a trend line when there is history."""

    DEFAULT_CSS = f"""
    Stat {{ border: round {LINE}; background: {PANEL}; padding: 0 1; height: 4; width: 1fr; min-width: 14; }}
    """

    def __init__(self, accent, **kwargs):
        super().__init__(**kwargs)
        self.accent = accent
        self.parts = ("", "", "", None)

    def show(self, figure, label, suffix="", trend=None):
        """`suffix` sits dimmed beside the figure, such as "/ 348" after a count. `trend` is a list of
        numbers drawn as a sparkline at the right of the card when there is room."""
        self.parts = (str(figure), label, suffix, list(trend) if trend else None)
        self.redraw()

    def redraw(self):
        figure, label, suffix, trend = self.parts
        text = Text(figure, style=f"bold {self.accent}", no_wrap=True, overflow="ellipsis")
        if suffix:
            text.append(f" {suffix}", style=DIM)
        width = self.content_size.width
        if trend and width:
            room = min(len(trend), 24, width - text.cell_len - 3)
            if room >= 6:
                text.append(" " * (width - text.cell_len - room))
                text.append_text(spark(trend, room, self.accent))
        text.append("\n")
        text.append(label, style=TEXT)
        self.update(text)

    def on_resize(self):
        self.redraw()


class Eye(EyeView):
    """The Control Centre eye, resting while its room is hidden instead of drawing at zero size."""

    def tick(self):
        if self.size.width < 4 or self.size.height < 2 or not self.is_on_screen:
            return
        super().tick()

    def on_mouse_move(self, event):
        if not self.motion.reduced_motion:
            gaze = self.gaze_towards(event.screen_x, event.screen_y)
            if gaze is not None:
                self.motion.point(*gaze)


class HelpScreen(ModalScreen):
    DEFAULT_CSS = f"""
    HelpScreen {{ align: center middle; background: {BG} 70%; }}
    #help {{ width: 76; max-height: 90%; height: auto; border: round $primary; background: {PANEL};
             padding: 1 2; }}
    """
    BINDINGS = [Binding("escape,question_mark,q", "app.pop_screen", "Close")]

    def compose(self):
        room = self.app.room
        text = Text()
        text.append(f"{room.title}\n", style=f"bold {room.accent}")
        text.append(f"{room.about}\n\n", style=TEXT)
        rows = list(room.HINTS)
        if room.accepts:
            rows.append(("o", f"Open {room.accepts}"))
        rows += [("f", "Find anything: rooms, commands, channels, artists, days and versions"),
                 ("0-8", "Go to a room (0 is the start screen)"), ("tab", "Move between controls"),
                 ("esc", "Back to the room list"), ("s", "Settings: your Last.fm name, the bot's database"),
                 ("?", "Show or hide this help"), ("q", "Quit")]
        for key, label in rows:
            text.append(f"  {key:<8}", style=room.accent)
            text.append(f"{label}\n", style=TEXT)
        text.append("\nStudio only reads. It never changes the bot's database, a server or the music node, "
                    "and keys from the bot's .env file are never shown.", style=DIM)
        yield Static(text, id="help")


class AskScreen(ModalScreen):
    """Ask for one line of text. Returns it, or None when cancelled."""

    DEFAULT_CSS = f"""
    AskScreen {{ align: center middle; background: {BG} 70%; }}
    #ask {{ width: 72; height: auto; border: round $primary; background: {PANEL}; padding: 1 2; }}
    #ask Input {{ margin-top: 1; background: {BG}; }}
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title, note, placeholder="", value=""):
        super().__init__()
        self.title_text, self.note, self.placeholder, self.value = title, note, placeholder, value

    def compose(self):
        with Vertical(id="ask"):
            text = Text(f"{self.title_text}\n", style=f"bold {TEXT}")
            text.append(self.note, style=DIM)
            text.append("\nEnter to confirm, Esc to cancel.", style=FAINT)
            yield Static(text)
            yield Input(self.value, placeholder=self.placeholder)

    def on_input_submitted(self, event):
        event.stop()
        self.dismiss(event.value.strip().strip('"') or None)

    def action_cancel(self):
        self.dismiss(None)


class PathScreen(AskScreen):
    """Ask for a file path. Returns the path, or None when cancelled."""

    def __init__(self, title, note, placeholder="path/to/file.json"):
        super().__init__(title, note, placeholder)


class SourceScreen(ModalScreen):
    """Read one file. Nothing in it can be edited or run."""

    DEFAULT_CSS = f"""
    SourceScreen {{ align: center middle; background: {BG} 70%; }}
    #source {{ width: 92%; height: 90%; border: round $primary; background: {BG}; padding: 0 1;
               border-title-color: $primary; border-title-style: bold; border-subtitle-color: {DIM};
               scrollbar-size-vertical: 1; }}
    """
    BINDINGS = [Binding("escape,q", "app.pop_screen", "Close")]

    def __init__(self, title, content):
        super().__init__()
        self.title_text, self.content = title, content

    def compose(self):
        with VerticalScroll(id="source") as box:
            box.border_title = self.title_text
            box.border_subtitle = "esc to close"
            yield Static(self.content)


class ChoiceScreen(ModalScreen):
    """Pick one item from a list. Returns its id, or None when cancelled."""

    DEFAULT_CSS = f"""
    ChoiceScreen {{ align: center middle; background: {BG} 70%; }}
    #choose {{ width: 64; height: auto; max-height: 80%; border: round $primary; background: {PANEL};
               padding: 1 2; }}
    #choose OptionList {{ margin-top: 1; height: auto; max-height: 20; border: none; background: {BG}; }}
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title, note, choices):
        super().__init__()
        self.title_text, self.note, self.choices = title, note, choices

    def compose(self):
        with Vertical(id="choose"):
            text = Text(f"{self.title_text}\n", style=f"bold {TEXT}")
            text.append(self.note, style=DIM)
            yield Static(text)
            yield OptionList(*(Option(Text(label, style=TEXT), id=ident) for ident, label in self.choices))

    def on_option_list_option_selected(self, event):
        event.stop()
        self.dismiss(event.option.id)

    def action_cancel(self):
        self.dismiss(None)


class FindScreen(ModalScreen):
    """Search every room at once. Returns (room key, function that shows the result), or None."""

    LIMIT = 60
    DEFAULT_CSS = f"""
    FindScreen {{ align: center top; background: {BG} 70%; }}
    #find {{ width: 84; max-width: 96%; height: auto; max-height: 80%; margin-top: 3; border: round $primary;
             background: {PANEL}; padding: 0 1; border-title-color: $primary; border-title-style: bold;
             border-subtitle-color: {DIM}; }}
    #find Input {{ background: {BG}; margin: 1 0; }}
    #find OptionList {{ height: auto; max-height: 22; border: none; background: transparent;
                        scrollbar-size-vertical: 1; }}
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("down", "move(1)", show=False, priority=True),
                Binding("up", "move(-1)", show=False, priority=True)]

    def __init__(self, rooms):
        super().__init__()
        self.rooms = list(rooms)
        self.found = []
        self.total = None

    def compose(self):
        with Vertical(id="find") as box:
            box.border_title = "Find"
            box.border_subtitle = "↑↓ choose · enter open · esc close"
            yield Input(placeholder="A room, command, channel, artist, day or version", compact=True)
            yield OptionList()

    def on_mount(self):
        self.search("")
        self.set_interval(0.5, self.still_loading)

    def everything(self):
        places = [(room, room.title, room.summary, None) for room in self.rooms]
        return places + [(room, *entry) for room in self.rooms for entry in room.find()]

    def still_loading(self):
        """Blueprint reads the source in the background, so its results can arrive after this opens."""
        if self.total != sum(len(room.find()) for room in self.rooms):
            self.search(self.query_one(Input).value)

    def search(self, words):
        """Matches that start with what was typed come first, then those that contain every word."""
        everything = self.everything()
        self.total = len(everything) - len(self.rooms)
        words = [word for word in (part.lstrip("?#") for part in words.casefold().split()) if word]
        ranked = []
        for order, entry in enumerate(everything):
            room, name, detail, _ = entry
            plain = name.casefold().lstrip("?#◖ ")
            if not words:
                if entry[3] is None:
                    ranked.append((0, order, entry))
            elif all(word in f"{plain} {detail} {room.title}".casefold() for word in words):
                typed = " ".join(words)
                ranked.append((0 if plain == typed else 1 if plain.startswith(typed) else
                               2 if typed in plain else 3, order, entry))
        ranked.sort(key=lambda item: item[:2])
        self.found = [entry for _, _, entry in ranked[:self.LIMIT]]
        listing = self.query_one(OptionList)
        listing.clear_options()
        for number, (room, name, detail, _) in enumerate(self.found):
            line = Text("● ", style=room.accent, no_wrap=True, overflow="ellipsis")
            line.append(name, style=f"bold {TEXT}")
            line.append(f"   {detail}", style=DIM)
            listing.add_option(Option(line, id=str(number)))
        if self.found:
            listing.highlighted = 0
        else:
            listing.add_option(Option(Text("Nothing matches. Try fewer letters.", style=DIM), disabled=True))

    def on_input_changed(self, event):
        event.stop()
        self.search(event.value)

    def on_input_submitted(self, event):
        event.stop()
        self.choose(self.query_one(OptionList).highlighted)

    def on_option_list_option_selected(self, event):
        event.stop()
        self.choose(event.option_index)

    def choose(self, index):
        if index is not None and index < len(self.found):
            room, _, _, show = self.found[index]
            self.dismiss((room.key, show))

    def action_move(self, step):
        listing = self.query_one(OptionList)
        if self.found:
            listing.highlighted = ((listing.highlighted or 0) + step) % len(self.found)

    def action_cancel(self):
        self.dismiss(None)


def connection_lines(sources, known=None, width=44):
    """A dot, a name and a detail for each live source. `known` replaces entries with what a room has
    found out since, such as a node that doesn't answer."""
    text = Text()
    for i, (name, ok, detail) in enumerate(sources.connections()):
        ok, detail = (known or {}).get(name, (ok, detail))
        detail = detail if len(detail) <= width else "…" + detail[-(width - 1):]
        text.append("● " if ok else "○ ", style=GREEN if ok else FAINT)
        text.append(f"{name:<14}", style=TEXT if ok else DIM)
        text.append(detail, style=DIM if ok else FAINT)
        if i < 3:
            text.append("\n")
    return text


class SettingsScreen(ModalScreen):
    """Where Studio finds live data. Saving returns the new values; Esc keeps the old ones."""

    FIELDS = (("bot", "Bot to read", "production; or beta, or this pc"),
              ("lastfm_user", "Last.fm user", "your Last.fm username, for Archive"),
              ("database", "Bot database", "runtime/actualic.sqlite3 in this checkout"),
              ("env_file", "Keys file", "config/.env in this checkout"),
              ("lavalink", "Lavalink", "127.0.0.1:2333"))

    DEFAULT_CSS = f"""
    SettingsScreen {{ align: center middle; background: {BG} 70%; }}
    #settings {{ width: 92; height: auto; border: round $primary; background: {PANEL}; padding: 1 2; }}
    #settings .setting {{ height: 1; margin-top: 1; }}
    #settings .setting Label {{ width: 16; color: {DIM}; }}
    #settings .setting Input {{ width: 1fr; background: {tint(LINE, 0.6)}; }}
    #settings .setting Input:focus {{ background: {tint(LINE_HI, 0.5)}; }}
    #state {{ margin-top: 1; }}
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("ctrl+s", "save", "Save")]

    def __init__(self, sources):
        super().__init__()
        self.sources = sources

    def compose(self):
        with Vertical(id="settings"):
            text = Text("Settings\n", style=f"bold {TEXT}")
            text.append("Where Studio reads live data. Leave a line empty to use the default shown in it. "
                        "Keys stay in the bot's .env file and are never shown.", style=DIM)
            yield Static(text)
            for key, label, hint in self.FIELDS:
                yield Horizontal(Label(label), Input(self.sources.settings.get(key, ""), placeholder=hint,
                                                     compact=True, id=f"set-{key}"), classes="setting")
            yield Static(connection_lines(self.sources), id="state")
            yield Static(Text("Enter or ctrl+s to save · Esc to cancel", style=FAINT))

    def on_input_submitted(self, event):
        event.stop()
        self.action_save()

    def action_save(self):
        self.dismiss({key: self.query_one(f"#set-{key}", Input).value for key, _, _ in self.FIELDS})

    def action_cancel(self):
        self.dismiss(None)


def problem(text):
    return Text(text, style=RED)
