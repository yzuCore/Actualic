from datetime import date, datetime
from pathlib import Path
import platform
import re
import sqlite3
import time

from rich.style import Style
from textual import on
from textual.app import App
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen, Screen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option as Row

from . import themes
from .films import FILMS
from .kit_names import LINES, NAMES
from .prefs import Prefs, look
from .sheet import Sheet, cut, wrap

SMALLEST = (60, 18)
FAILURES = (OSError, ValueError, LookupError, RuntimeError, TypeError, RecursionError, sqlite3.Error)


def plain(error):
    if isinstance(error, sqlite3.Error):
        return "That database couldn't be read. Check the file and its permissions."
    text = str(error.args[0] if isinstance(error, LookupError) and error.args else error).strip()
    return (text[:1].upper() + text[1:]) if text else type(error).__name__


class Board(Widget, can_focus=True):
    DEFAULT_CSS = "Board { width: 1fr; height: 1fr; }"

    def __init__(self, source, **kwargs):
        super().__init__(**kwargs)
        self.source, self.sheet, self.lines = source, None, []
        self.took = 0.0

    def paint(self):
        width, height = self.size
        if not width or not height or not self.is_mounted:
            return
        start = time.perf_counter()
        app = self.app
        self.sheet = Sheet(
            width, height, getattr(self.source, "colours", None) or app.ink, app.pref("borders"), app.pref("scanlines")
        )
        self.source.draw(self.sheet)
        self.lines = self.sheet.strips()
        self.took = time.perf_counter() - start
        self.refresh()

    def render_line(self, y):
        return self.lines[y] if y < len(self.lines) else Strip.blank(self.size.width, Style())

    def on_resize(self):
        self.paint()

    def on_mount(self):
        self.paint()

    def on_click(self, event):
        found = self.sheet.at(event.x, event.y) if self.sheet else None
        event.stop()
        if callable(found):
            found()
        elif found is not None:
            self.source.clicked(found, event)

    def on_mouse_scroll_down(self, event):
        event.stop()
        self.source.scrolled(1, event)

    def on_mouse_scroll_up(self, event):
        event.stop()
        self.source.scrolled(-1, event)


class Drawn:
    def draw(self, sheet):
        raise NotImplementedError

    def clicked(self, what, event):
        pass

    def scrolled(self, by, event):
        pass


class BootScreen(Drawn, Screen):
    def __init__(self, film, speed=1.0):
        super().__init__()
        self.film, self.speed, self.colours = film, speed, film.colours
        self.started, self.drawn = None, 0.0

    def compose(self):
        yield Board(self)

    def on_mount(self):
        self.started = time.monotonic()
        self.set_interval(1 / self.app.pref("fps"), self.step)

    @property
    def at(self):
        return (time.monotonic() - self.started) * self.speed if self.started else 0.0

    def step(self):
        board = self.query_one(Board)
        if self.at >= self.film.seconds:
            self.leave()
        elif time.monotonic() - self.drawn >= board.took * 1.5:
            board.paint()
            self.drawn = time.monotonic()

    def draw(self, sheet):
        sheet.picture(0, 0, self.film.frame(sheet.width, sheet.height, min(self.at, self.film.seconds)))
        sheet.hit(0, 0, sheet.width, sheet.height, self.leave)

    def on_key(self, event):
        event.stop()
        event.prevent_default()
        self.leave()

    def leave(self):
        if self.is_current:
            self.dismiss()


class Card(Drawn, ModalScreen):
    wide, tall, heading, note = 78, 30, "", "Esc closes"
    BINDINGS = [Binding("escape,q", "close", show=False)]

    def compose(self):
        yield Board(self)

    def on_mount(self):
        self.fit()

    def on_resize(self):
        self.fit()

    def fit(self):
        board = self.query_one(Board)
        width, height = self.app.size
        board.styles.width, board.styles.height = min(self.wide, width - 2), min(self.height_wanted(), height - 2)
        board.focus()

    def height_wanted(self):
        return self.tall

    def draw(self, sheet):
        ink = sheet.ink
        sheet.box(0, 0, sheet.width, sheet.height, self.heading, ink.edge, self.note, ink.panel)
        self.body(sheet)

    def body(self, sheet):
        raise NotImplementedError

    def paint(self):
        self.query_one(Board).paint()

    def action_close(self):
        self.dismiss(None)


class HelpCard(Card):
    heading, wide = "Help", 80

    def __init__(self, sections, words):
        super().__init__()
        self.sections, self.words, self.top = sections, words, 0

    def rows(self, width):
        rows = [("text", line) for line in wrap(self.words, width)]
        for title, keys in self.sections:
            rows += [("", ""), ("title", title)]
            for key, about in keys:
                lines = wrap(about, width - 16)
                rows.append(("key", (key, lines[0])))
                rows += [("key", ("", line)) for line in lines[1:]]
        return rows

    def height_wanted(self):
        return len(self.rows(min(self.wide, self.app.size.width - 2) - 6)) + 4

    def body(self, sheet):
        ink, rows, room = sheet.ink, self.rows(sheet.width - 6), sheet.height - 4
        self.top = max(0, min(self.top, len(rows) - room))
        for i, (kind, row) in enumerate(rows[self.top : self.top + room]):
            if kind == "title":
                sheet.put(3, 2 + i, row, ink.accent, bold=True)
            elif kind == "key":
                sheet.put(3, 2 + i, row[0], ink.second, bold=True, limit=14)
                sheet.put(19, 2 + i, row[1], ink.text)
            else:
                sheet.put(3, 2 + i, row, ink.dim)
        if len(rows) > room:
            sheet.right(sheet.width - 3, sheet.height - 2, "↑ ↓ for more", ink.faint)

    def on_key(self, event):
        step = {"up": -1, "down": 1, "pageup": -10, "pagedown": 10, "k": -1, "j": 1}.get(event.key)
        if step:
            self.top += step
            self.paint()
        elif event.key in ("question_mark", "enter"):
            self.dismiss(None)

    def scrolled(self, by, event):
        self.top += by * 2
        self.paint()


class SettingsCard(Card):
    heading, wide = "Settings", 84
    note = "←→ change   a use this look everywhere   r reset   Esc done"

    def __init__(self):
        super().__init__()
        self.at, self.top = 0, 0

    def rows(self):
        app = self.app
        rows = [("This app", option) for option in app.OWN]
        rows += [("Look and feel", option) for option in look(app.key)]
        rows.append(("Look and feel", "custom"))
        if app.sources is not None:
            rows += [("Live data", name) for name in app.fields]
        return rows

    def height_wanted(self):
        rows = self.rows()
        return len(rows) + 2 * len({section for section, _ in rows}) + 7

    def body(self, sheet):
        ink, app, rows = sheet.ink, self.app, self.rows()
        room, lines, section = sheet.height - 7, [], None
        for i, (name, item) in enumerate(rows):
            if name != section:
                lines += [None] * bool(lines) + [name]
                section = name
            lines.append(i)
        line = lines.index(self.at)
        self.top = max(0, min(max(self.top, line - room + 1), line - 1, len(lines) - room))
        for y, entry in enumerate(lines[self.top : self.top + room], 2):
            if isinstance(entry, str):
                sheet.put(3, y, entry, ink.second, bold=True)
            elif entry is not None:
                item, chosen = rows[entry][1], entry == self.at
                if chosen:
                    sheet.fill(2, y, sheet.width - 4, 1, ink.tint(ink.accent, 0.25))
                label, value = self.words(item)
                sheet.put(4, y, label, ink.text, bold=chosen)
                right = sheet.width - 5
                shown = cut(value, sheet.width - 34)
                sheet.put(right - len(shown), y, shown, ink.accent if chosen else ink.dim)
                if chosen and not isinstance(item, str):
                    sheet.put(right - len(shown) - 2, y, "‹", ink.accent)
                    sheet.put(right + 1, y, "›", ink.accent)
                sheet.hit(2, y, sheet.width - 4, 1, lambda entry=entry: self.touch(entry))
        item = rows[self.at][1]
        sheet.across(2, sheet.height - 5, sheet.width - 4)
        about = (
            app.fields[item][1]
            if item in app.fields
            else ("Your own four colours: background, text, accent, second." if item == "custom" else item.about)
        )
        for i, line in enumerate(wrap(about, sheet.width - 8)[:2]):
            sheet.put(4, sheet.height - 4 + i, line, ink.dim)

    def words(self, item):
        if item == "custom":
            return "Custom colours", " ".join(self.app.custom)
        if isinstance(item, str):
            return self.app.fields[item][0], self.app.sources.settings.get(item) or "not set"
        return item.label, item.name(self.app.prefs.get(self.app.key, item))

    def touch(self, entry):
        if entry == self.at:
            self.change(1)
        self.at = entry
        self.paint()

    def change(self, by):
        item = self.rows()[self.at][1]
        if item == "custom":
            self.app.ask_custom(self.paint)
        elif isinstance(item, str):
            self.app.ask_field(item, self.paint)
        else:
            self.app.set_pref(item, item.step(self.app.prefs.get(self.app.key, item), by))
            self.paint()

    def on_key(self, event):
        count = len(self.rows())
        if event.key in ("up", "k", "shift+tab"):
            self.at = (self.at - 1) % count
        elif event.key in ("down", "j", "tab"):
            self.at = (self.at + 1) % count
        elif event.key in ("right", "enter", "space", "l"):
            self.change(1)
        elif event.key in ("left", "h"):
            self.change(-1)
        elif event.key == "a":
            self.app.share_look()
        elif event.key == "r":
            self.app.reset_prefs()
        else:
            return
        event.stop()
        self.paint()

    def scrolled(self, by, event):
        self.at = max(0, min(len(self.rows()) - 1, self.at + by))
        self.paint()


class Boxed(ModalScreen):
    DEFAULT_CSS = """
    Boxed { align: center middle; background: $background 60%; }
    Boxed > Vertical { width: 72; max-width: 96%; height: auto; max-height: 90%; border: round $accent; background: $surface;
                       padding: 1 2; border-title-color: $accent; border-title-style: bold; }
    Boxed .hint { color: $text-muted; height: auto; }
    Boxed .wrong { color: $error; height: auto; }
    Boxed Input { border: none; height: 1; padding: 0 1; margin: 1 0; background: $panel; }
    Boxed Input:focus { border: none; }
    Boxed OptionList { border: none; height: auto; max-height: 18; background: $surface; padding: 0; }
    """
    BINDINGS = [Binding("escape", "cancel", show=False)]

    def action_cancel(self):
        self.dismiss(None)


class Ask(Boxed):
    def __init__(self, title, hint="", value="", check=None):
        super().__init__()
        self.name_, self.hint, self.value, self.check = title, hint, value, check

    def compose(self):
        with Vertical() as panel:
            panel.border_title = self.name_
            if self.hint:
                yield Static(self.hint, classes="hint", markup=False)
            yield Input(self.value, select_on_focus=False)
            yield Static("", classes="wrong", markup=False)
            yield Static("Enter to accept, Esc to cancel", classes="hint", markup=False)

    def on_mount(self):
        self.query_one(Input).focus()

    @on(Input.Submitted)
    def submitted(self, event):
        event.stop()
        wrong = self.check(event.value) if self.check else None
        if wrong:
            self.query_one(".wrong", Static).update(wrong)
        else:
            self.dismiss(event.value)


class Find(Boxed):
    SHOWN = 200

    def __init__(self, title, rows, hint=""):
        super().__init__()
        self.name_, self.rows, self.hint, self.matches = title, rows, hint, []

    def compose(self):
        with Vertical() as panel:
            panel.border_title = self.name_
            if self.hint:
                yield Static(self.hint, classes="hint", markup=False)
            yield Input(placeholder="type to search")
            yield OptionList()

    def on_mount(self):
        self.query_one(OptionList).can_focus = False
        self.query_one(Input).focus()
        self.narrow("")

    @on(Input.Changed)
    def changed(self, event):
        self.narrow(event.value)

    def narrow(self, text):
        words = text.casefold().split()
        found = [row for row in self.rows if all(word in f"{row[0]} {row[1]}".casefold() for word in words)]
        if words:
            found.sort(key=lambda row: not str(row[0]).casefold().startswith(words[0]))
        self.matches = found[: self.SHOWN]
        rows = self.query_one(OptionList)
        rows.clear_options()
        width = max(20, min(66, self.app.size.width - 10))
        options = []
        for name, detail, _ in self.matches:
            detail = cut(detail, width // 2)
            name = cut(name, width - len(detail) - 2)
            options.append(Row(f"{name}{' ' * max(1, width - len(name) - len(detail))}{detail}"))
        rows.add_options(options)
        if options:
            rows.highlighted = 0

    def on_key(self, event):
        rows = self.query_one(OptionList)
        step = {"up": -1, "down": 1, "pageup": -10, "pagedown": 10}.get(event.key)
        if step and self.matches:
            rows.highlighted = max(0, min(len(self.matches) - 1, (rows.highlighted or 0) + step))
            event.stop()
            event.prevent_default()

    @on(Input.Submitted)
    def submitted(self, event):
        event.stop()
        place = self.query_one(OptionList).highlighted
        if self.matches:
            self.dismiss(self.matches[place or 0][2])

    @on(OptionList.OptionSelected)
    def selected(self, event):
        event.stop()
        self.dismiss(self.matches[event.option_index][2])


def coloured(text, name, ink):
    from pygments.lexers import get_lexer_for_filename
    from pygments.token import Token
    from pygments.util import ClassNotFound

    tones = (
        (Token.Comment, ink.faint),
        (Token.Literal.String.Doc, ink.faint),
        (Token.Literal.String, ink.ok),
        (Token.Literal.Number, ink.warn),
        (Token.Keyword, ink.accent),
        (Token.Name.Decorator, ink.warn),
        (Token.Name.Function, ink.second),
        (Token.Name.Class, ink.second),
        (Token.Name.Tag, ink.accent),
        (Token.Generic.Inserted, ink.ok),
        (Token.Generic.Deleted, ink.bad),
        (Token.Generic.Subheading, ink.second),
    )
    text = text.expandtabs(4)
    try:
        tokens = get_lexer_for_filename(name, stripnl=False).get_tokens(text)
    except ClassNotFound:
        tokens = [(Token.Text, text)]
    lines = [[]]
    for kind, words in tokens:
        tone = next((colour for known, colour in tones if kind in known), ink.text)
        for i, part in enumerate(words.split("\n")):
            if i:
                lines.append([])
            if part:
                lines[-1].append((part, tone))
    return lines


class Viewer(Card):
    wide, tall = 400, 200
    note = "/ search   n next   g line   Esc closes"

    def __init__(self, title, text, name="page.txt", line=1, numbers=True):
        super().__init__()
        self.heading, self.text, self.name_, self.numbers = title, text, name, numbers
        self.top, self.left, self.mark, self.looking, self.pages = max(0, line - 4), 0, line - 1, "", None

    def body(self, sheet):
        ink = sheet.ink
        if self.pages is None or self.pages[0] != ink:
            self.pages = (ink, coloured(self.text, self.name_, ink))
        lines, room = self.pages[1], sheet.height - 2
        self.top = max(0, min(self.top, len(lines) - room))
        gutter = len(str(len(lines))) + 2 if self.numbers else 0
        for y in range(min(room, len(lines) - self.top)):
            number = self.top + y
            if number == self.mark and self.numbers:
                sheet.fill(1, y + 1, sheet.width - 2, 1, ink.tint(ink.accent, 0.22))
            if gutter:
                sheet.right(1 + gutter, y + 1, number + 1, ink.faint)
            x, skip = gutter + 2, self.left
            for words, colour in lines[number]:
                if skip:
                    words, skip = words[skip:], max(0, skip - len(words))
                x = sheet.put(x, y + 1, words, colour, limit=max(0, sheet.width - 2 - x))
        place = f"{self.top + 1}–{min(len(lines), self.top + room)} of {len(lines):,}"
        sheet.right(sheet.width - 3, 0, f" {place} ", ink.dim)

    def look_for(self, text, start):
        lines = self.text.split("\n")
        self.looking = text
        for step in range(len(lines)):
            line = (start + step) % len(lines)
            if text.casefold() in lines[line].casefold():
                self.mark, self.top = line, max(0, line - 5)
                return self.paint()
        self.app.say(f"“{text}” isn't here.", "warn")

    def on_key(self, event):
        steps = {"up": -1, "down": 1, "k": -1, "j": 1, "pageup": -20, "pagedown": 20, "space": 20, "home": -(10**9), "end": 10**9}
        if event.key in steps:
            self.top = max(0, self.top) + steps[event.key]
        elif event.key in ("left", "right"):
            self.left = max(0, self.left + (8 if event.key == "right" else -8))
        elif event.key == "slash":
            self.app.push_screen(
                Ask("Search this page", value=self.looking), lambda text: text and self.look_for(text, self.mark + 1)
            )
        elif event.key == "n" and self.looking:
            self.look_for(self.looking, self.mark + 1)
        elif event.key == "g":
            self.app.push_screen(Ask("Go to line", check=lambda text: None if text.isdecimal() else "Type a number."), self.jump)
        else:
            return
        event.stop()
        self.paint()

    def jump(self, line):
        if line:
            self.mark = int(line) - 1
            self.top = max(0, self.mark - 5)
            self.paint()

    def scrolled(self, by, event):
        self.top += by * 3
        self.paint()


FIELDS = {
    "lastfm_user": ("Last.fm username", "Whose listening to show. The API key stays in the bot's .env file."),
    "bot": ("Bot to read", "production, beta, or this pc. The first two are read on the server, over SSH."),
    "database": ("Bot database", "Where actualic.sqlite3 is on this PC. Leave empty for the usual place."),
    "lavalink": ("Music node", "Its address, such as http://127.0.0.1:2333. Leave empty for the bot's own."),
    "guild": ("Discord server", "The ID of the server to map."),
    "env_file": ("Keys file", "The .env file holding the bot's keys. Leave empty for config/.env."),
}


class StudioApp(Drawn, App):
    key = "studio"
    OWN = ()
    GUIDE = ()
    USES = ()
    ABOUT = ""
    READS = ""
    moving = False
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: $background; }
    ModalScreen { align: center middle; background: $background 45%; }
    """
    BINDINGS = [
        Binding("question_mark", "help", show=False),
        Binding("s", "settings", show=False),
        Binding("t", "next_theme", show=False),
        Binding("T", "last_theme", show=False),
        Binding("f,ctrl+p,slash", "find", show=False),
        Binding("o", "open_file", show=False),
        Binding("b", "film", show=False),
        Binding("q", "quit", show=False),
    ]
    SHARED_GUIDE = (
        "Everywhere",
        (
            ("f", "Find anything in this app"),
            ("s", "Settings: themes, borders, motion and more"),
            ("t  T", "Next or last theme"),
            ("b", "Play the start-up film again"),
            ("o", "Open a file"),
            ("?", "This help"),
            ("q", "Quit"),
        ),
    )

    def __init__(self, *, prefs=None, sources=None, source="sample data", still=False, home=None):
        super().__init__()
        self.prefs = prefs or Prefs(None)
        self.sources, self.still = sources, still
        self.home = Path(home) if home else None
        self.state, self.source = (
            ("waiting", "not loaded yet") if sources else ("sample" if source == "sample data" else "file", source)
        )
        self.fields = {name: FIELDS[name] for name in self.USES}
        self.message, self.clock_run, self.busy = None, 0.0, ""
        self.board = Board(self)
        self.last_step = self.drawn = time.monotonic()
        self.option = {option.key: option for option in (*look(self.key), *self.OWN)}
        self.title = NAMES.get(self.key, "Actualic Studio")
        self.dress()

    def pref(self, key):
        return self.prefs.get(self.key, self.option[key])

    @property
    def custom(self):
        kept = self.prefs.note(self.key, "custom")
        good = (
            isinstance(kept, list)
            and len(kept) == 4
            and all(isinstance(colour, str) and re.fullmatch(r"#[0-9a-f]{6}", colour) for colour in kept)
        )
        return kept if good else list(themes.HOUSE[self.key][1:])

    def dress(self):
        self.ink = themes.ink(self.key, self.pref("theme"), self.pref("accent"), tuple(self.custom))
        name = f"studio-{abs(hash(self.ink)):x}"
        self.register_theme(themes.textual_theme(name, self.ink))
        self.theme = name

    def set_pref(self, option, value):
        self.prefs.set(self.key, option.key, value)
        self.preferred(option.key)

    def preferred(self, key):
        if key in ("theme", "accent", "custom"):
            self.dress()
        self.changed()

    def share_look(self):
        self.prefs.refresh()
        for app in themes.HOUSE:
            if app != self.key:
                for option in look(self.key):
                    self.prefs.saved.setdefault(app, {})[option.key] = self.pref(option.key)
                self.prefs.saved[app]["custom"] = self.custom
        self.prefs.write()
        self.say(
            "Every app now uses these looks."
            if self.pref("theme") != "house"
            else "Every app now uses these looks, each with its own house colours."
        )

    def reset_prefs(self):
        self.prefs.forget(self.key, [*self.option, "custom"])
        self.dress()
        self.preferred("theme")
        self.say("Back to how it came.")

    def ask_custom(self, after=lambda: None):
        def check(text):
            colours = text.casefold().split()
            good = len(colours) == 4 and all(re.fullmatch(r"#[0-9a-f]{6}", colour) for colour in colours)
            return None if good else "Four colours like #0c0b12, with spaces between them."

        def done(text):
            if text:
                self.prefs.set(self.key, "custom", text.casefold().split())
                self.prefs.set(self.key, "theme", "custom")
                self.preferred("theme")
            after()

        self.push_screen(
            Ask(
                "Custom colours",
                "Background, text, accent and second colour. Text is adjusted if it would be hard to read.",
                " ".join(self.custom),
                check,
            ),
            done,
        )

    def ask_field(self, name, after=lambda: None):
        label, about = self.fields[name]

        def done(value):
            if value is not None:
                try:
                    self.sources.save(**{name: value})
                except OSError as error:
                    self.say(plain(error), "bad")
                else:
                    self.reload()
            after()

        self.push_screen(Ask(label, about, self.sources.settings.get(name, "")), done)

    def compose(self):
        yield self.board

    def on_mount(self):
        self.board.focus()
        self.set_interval(1 / 24, self.step)
        self.set_interval(1, self.each_second)
        self.start()
        if self.film_wanted():
            self.play_film()

    def film_wanted(self):
        choice, today = self.pref("boot"), date.today().isoformat()
        if self.still or choice == "off" or self.pref("motion") == "still":
            return False
        if self.size.width < SMALLEST[0] or self.size.height < SMALLEST[1]:
            return False
        if choice == "daily":
            if self.prefs.note(self.key, "film") == today:
                return False
            self.prefs.note(self.key, "film", today)
        return True

    def film(self):
        colours = self.ink if self.ink.dark else themes.ink(self.key, "house", self.pref("accent"))
        return FILMS[self.key](colours, NAMES.get(self.key, "Studio"), LINES[self.key], self.film_facts)

    def film_facts(self):
        return [("ok", f"python {platform.python_version()} on {platform.system().casefold()}"), *self.facts()]

    def facts(self):
        if self.state == "waiting":
            return [("off", self.busy or "looking for live data")]
        return [("ok", f"{self.source} loaded")]

    def play_film(self):
        self.push_screen(BootScreen(self.film(), 2.0 if self.pref("boot") == "fast" else 1.0))

    def step(self):
        now = time.monotonic()
        passed, self.last_step = min(0.25, now - self.last_step), now
        pace = 0 if self.still else {"full": 1.0, "calm": 0.35, "still": 0}[self.pref("motion")]
        self.clock_run += passed * pace
        if pace and self.moving and len(self.screen_stack) == 1:
            wait = 1 / min(self.pref("fps"), 12 if pace < 1 else 24)
            if now - self.drawn >= max(wait * 0.9, self.board.took * 2):
                self.changed()

    def each_second(self):
        if self.message and time.monotonic() > self.message[2]:
            self.message = None
        self.changed()

    def changed(self):
        self.drawn = time.monotonic()
        self.board.paint()

    def say(self, words, kind="ok", seconds=5):
        self.message = (words, kind, time.monotonic() + seconds)
        if kind == "bad" and self.pref("bell"):
            self.bell()
        if self.is_running:
            self.changed()

    def keys(self, sheet, x, y, pairs, width=None):
        ink, edge = sheet.ink, x + (width or sheet.width - x)
        if self.message:
            words, kind, _ = self.message
            tone = {"ok": ink.ok, "warn": ink.warn, "bad": ink.bad}[kind]
            sheet.put(x, y, "● ", tone)
            sheet.put(x + 2, y, words, ink.text, limit=edge - x - 2)
            return
        for key, words, action in pairs:
            size = len(key) + len(words) + 1
            if x + size > edge:
                break
            sheet.put(x, y, key, ink.accent, bold=True)
            sheet.put(x + len(key) + 1, y, words, ink.dim)
            sheet.hit(x, y, size, 1, lambda action=action: self.run_named(action))
            x += size + 3

    def run_named(self, action):
        self.call_later(self.run_action, action)

    def badge(self):
        ink = self.ink
        if self.busy:
            return self.busy, ink.warn
        if self.state == "live":
            return f"LIVE · {self.source}", ink.ok
        if self.state == "sample":
            return "SAMPLE DATA · made up", ink.warn
        if self.state == "waiting":
            return f"NOT CONNECTED · {self.source}", ink.bad
        return f"FILE · {self.source}", ink.second

    def time_now(self):
        style = self.pref("clock")
        return (
            ""
            if style == "off"
            else datetime.now().strftime("%H:%M" if style == "24" else "%I:%M %p").lstrip("0" if style == "12" else "")
        )

    def too_small(self, sheet, width, height):
        if sheet.width >= width and sheet.height >= height:
            return False
        sheet.middle(
            0,
            sheet.width,
            sheet.height // 2 - 1,
            f"{self.title} needs a window of {width} by {height}",
            sheet.ink.accent,
            bold=True,
        )
        sheet.middle(
            0,
            sheet.width,
            sheet.height // 2 + 1,
            f"This one is {sheet.width} by {sheet.height}. Make it bigger, or the text smaller.",
            sheet.ink.dim,
        )
        return True

    def start(self):
        pass

    def reload(self):
        self.start()

    def fetch(self, words, work, done, failed=None):
        self.busy = words
        self.fetching = ticket = object()

        def finish(answer, error):
            if self.fetching is not ticket:
                return
            self.busy = ""
            if error is None:
                try:
                    done(answer)
                except FAILURES as problem:
                    error = problem
            if error is None:
                pass
            elif failed:
                failed(error)
            else:
                self.offline(error)
            self.changed()

        def run():
            try:
                answer, error = work(), None
            except FAILURES as problem:
                answer, error = None, problem
            except Exception as problem:
                answer, error = None, problem
            if self.is_running:
                self.call_from_thread(finish, answer, error)

        self.run_worker(run, thread=True, group="fetch", exit_on_error=False)
        self.changed()

    def from_bot(self, read):
        def work():
            if self.sources.bot() is None and self.sources.database() is None:
                raise LookupError("there's no bot database on this PC. Press s to choose a server or say where it is")
            return read()

        return work

    def tell(self, words):
        self.busy = words

    def offline(self, error):
        if self.state != "live":
            self.state, self.source = "waiting", plain(error)
        self.say(plain(error), "bad", 8)

    def opened(self, path):
        raise ValueError("This app doesn't open files.")

    def action_open_file(self):
        if not self.READS:
            return self.say(f"{self.title} doesn't open files.", "warn")

        def check(text):
            path = Path(text.strip().strip('"')).expanduser()
            if not path.is_file():
                return "There's no file there."
            try:
                self.opened(path)
            except FAILURES as error:
                return plain(error)
            except Exception as error:
                return f"That file couldn't be read ({type(error).__name__})."

        def done(text):
            if text:
                self.fetching = None
                self.busy, self.state, self.source = "", "file", Path(text.strip().strip('"')).name
                self.say(f"Opened {self.source}.")

        self.push_screen(Ask("Open a file", self.READS, check=check), done)

    def save_text(self, name, text, what="It"):
        folder = self.home / "exports" if self.home else Path.cwd()

        def check(value):
            path = Path(value.strip().strip('"')).expanduser()
            path = path if path.is_absolute() else folder / path
            if path.exists():
                return "There's already a file with that name."
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8", newline="") as stream:
                    stream.write(text)
            except OSError as error:
                return f"It couldn't be saved ({error.strerror or 'unknown error'})."
            self.saved_to = path

        self.push_screen(
            Ask("Save as", f"In {folder}, or give a full path.", name, check),
            lambda value: value and self.say(f"{what} is saved in {self.saved_to}.", seconds=9),
        )

    def check_action(self, action, parameters):
        mine = any(f"action_{action}" in vars(kind) for kind in type(self).__mro__ if issubclass(kind, StudioApp))
        return False if mine and len(self.screen_stack) > 1 else super().check_action(action, parameters)

    def action_help(self):
        name, keys = self.SHARED_GUIDE
        keys = [(key, self.READS if key == "o" else words) for key, words in keys if key != "o" or self.READS]
        self.push_screen(HelpCard((*self.GUIDE, (name, keys)), self.ABOUT))

    def action_settings(self):
        self.push_screen(SettingsCard())

    def turn_theme(self, by):
        option = self.option["theme"]
        self.set_pref(option, option.step(self.pref("theme"), by))
        self.say(f"Theme: {option.name(self.pref('theme'))}", seconds=2)

    def action_next_theme(self):
        self.turn_theme(1)

    def action_last_theme(self):
        self.turn_theme(-1)

    def action_film(self):
        self.play_film()

    def things(self):
        return []

    def action_find(self):
        rows = self.things()
        if not rows:
            return self.say("There's nothing to search yet.", "warn")
        self.push_screen(Find(f"Find in {self.title}", rows), lambda go: go and (go(), self.changed()))
