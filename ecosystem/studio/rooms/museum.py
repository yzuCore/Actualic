"""Museum: walk through every old version of Actualic, from Corgi onwards, without running any of it."""

from functools import partial
import asyncio

from rich.syntax import Syntax
from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import DataTable, Input, OptionList, Static, TabbedContent, TabPane
from textual.widgets.option_list import Option

from ecosystem import museum

from ..parts import Box, ChoiceScreen, SourceScreen
from ..style import AMBER_HEX, BG, DIM, FAINT, GREEN, RED, TEXT, bar, chip, pairs, plural, short_number
from .base import Room

ROSE = "#e58fb0"
LANGUAGES = {".py": "python", ".js": "javascript", ".ts": "typescript", ".css": "css", ".html": "html",
             ".md": "markdown", ".bat": "bat", ".ps1": "powershell", ".java": "java"}


def word_list(names, colour, mark, limit=60):
    text = Text()
    for name in names[:limit]:
        text.append(f"{mark} ", style=colour)
        text.append(f"{name}\n", style=TEXT)
    if len(names) > limit:
        text.append(f"…and {len(names) - limit:,} more\n", style=DIM)
    return text


class Museum(Room):
    key = "museum"
    title = "Museum"
    accent = ROSE
    summary = "Explore old versions"
    audience = "for everyone"
    about = ("Walk through the old versions of Actualic kept near this checkout: folders, ZIP files and Git "
             "tags, oldest first. See what each version added, when a command first appeared and how the code "
             "looked. Old versions are only read, never run or unpacked. Databases and settings files stay "
             "hidden, and tokens or passwords left in old code are blanked.")
    accepts = "an old version (.zip)"
    HINTS = (("/", "find a command"), ("c", "compare"), ("enter", "open a file"))
    FIRST = "#versions"
    BINDINGS = [Binding("slash", "search", "Find"), Binding("c", "compare", "Compare")]

    DEFAULT_CSS = """
    Museum #museum-search { margin-bottom: 1; }
    Museum #museum-summary { height: 1; padding: 0 1; margin-bottom: 1; }
    Museum #museum-main { height: 1fr; }
    Museum #versions-box { width: 52; }
    Museum #version-box { width: 1fr; margin-left: 1; }
    Museum #museum-head { height: auto; padding-bottom: 1; }
    Museum #version-tabs { height: 1fr; }
    Museum VerticalScroll { scrollbar-size-vertical: 1; }
    Museum #museum-files { height: 1fr; background: transparent; border: none; }
    Museum.narrow #museum-main { layout: vertical; height: auto; }
    Museum.narrow #versions-box { width: 1fr; height: 14; }
    Museum.narrow #version-box { height: 24; margin: 1 0 0 0; }
    """

    def __init__(self, versions):
        super().__init__()
        self.versions = list(versions)
        self.current = self.versions[-1] if self.versions else None
        self.against = None  # a version chosen with c, instead of the one before
        self.query_text = ""
        self.unreadable = []

    def compose(self):
        yield Input(placeholder="/  Find a command and see when it first appeared", compact=True, id="museum-search")
        yield Static(id="museum-summary")
        with Horizontal(id="museum-main"):
            with Box("Versions", id="versions-box"):
                yield DataTable(id="versions", cursor_type="row", zebra_stripes=True)
            with Box("Version", id="version-box"):
                yield Static(id="museum-head")
                with TabbedContent(id="version-tabs"):
                    with TabPane("What changed", id="tab-changes"), VerticalScroll():
                        yield Static(id="museum-changes")
                    with TabPane("Commands", id="tab-commands"), VerticalScroll():
                        yield Static(id="museum-commands")
                    with TabPane("Files", id="tab-files"):
                        yield OptionList(id="museum-files")

    def on_mount(self):
        table = self.query_one("#versions", DataTable)
        table.add_column("Date", width=10)
        table.add_column("Version", width=19)
        table.add_columns("Cmds", "Lines")
        self.redraw()

    # Finding versions ------------------------------------------------------------------------------

    def connect(self, sources):
        super().connect(sources)
        if self.shown and not self.live:
            self.first_show()

    def first_show(self):
        # Reading every old version takes a few seconds, so it waits until someone visits.
        if self.sources is not None:
            self.run_worker(self.look(self.sources), exclusive=True, group="museum", exit_on_error=False)

    async def look(self, sources):
        self.say("Looking for old versions…")

        def report(number, total, place):
            self.app.call_from_thread(self.say, f"Reading {number} of {total} · {place}")

        versions, unreadable = await asyncio.to_thread(
            lambda: museum.collect(museum.shelves(sources.root), report))
        self.unreadable = unreadable
        if not versions:
            self.hint = "press o to open an old version (.zip)"
            self.redraw()
            self.announce()
            return
        self.versions, self.current, self.against = versions, versions[-1], None
        self.redraw()
        self.went_live("old versions on this PC")

    def load(self, payload, source):
        raise ValueError("Choose a ZIP file with an old version of the bot in it.")

    def load_path(self, path):
        if path.suffix.lower() != ".zip":
            return False
        found, unreadable = museum.collect([(path.name, museum.ZipShelf(path), None)])
        if not found:
            raise ValueError(f"Couldn't read {path.name}." if unreadable else
                             f"There's no version of the bot in {path.name}.")
        kept = next((item for item in self.versions if item.digest == found[0].digest), None)
        if kept is None:
            kept = found[0]
            self.versions = sorted([*self.versions, kept],
                                   key=lambda item: (item.when, museum.version_key(item.title)))
        self.current, self.against = kept, None
        self.redraw()
        return True

    def status(self):
        return Text(plural(len(self.versions), "version"), style=DIM) if self.versions else None

    def glance(self):
        if not self.versions:
            return None
        return Text(f"{plural(len(self.versions), 'version')}, back to {self.versions[0].title}", style=DIM)

    def find(self):
        def show(item):
            self.query_one("#museum-search", Input).value = ""
            self.query_text, self.current, self.against = "", item, None
            self.redraw()
            self.query_one("#versions", DataTable).focus()
        return [(item.title, f"old version, {item.when.isoformat()}", partial(show, item))
                for item in reversed(self.versions)]

    # Drawing ---------------------------------------------------------------------------------------

    def say(self, message):
        self.query_one("#museum-summary", Static).update(Text(message, style=DIM))

    def redraw(self):
        table = self.query_one("#versions", DataTable)
        table.clear()
        query = self.query_text
        rows = [item for item in self.versions
                if not query or any(query in name.casefold() for name in item.commands)]
        for item in rows:
            title = Text(item.title[:19], style=TEXT if not item.partial else DIM)
            table.add_row(Text(item.when.isoformat(), style=DIM), title,
                          Text(str(len(item.commands)), style=TEXT), Text(short_number(item.lines), style=DIM),
                          key=item.digest)
        self.query_one("#versions-box").border_subtitle = (
            f"{len(rows)} of {len(self.versions)}" if query else f"{len(self.versions)}")
        self.summarise(rows)
        if self.current in rows:
            table.move_cursor(row=rows.index(self.current))
        elif rows:
            self.current = rows[0]
        self.show()

    def summarise(self, rows):
        summary = Text()
        if self.query_text:
            exact = museum.first_seen(self.versions, self.query_text)
            first = exact or (rows[0] if rows else None)
            if first is None:
                summary.append(f"No version has a command matching “{self.query_text}”.", style=AMBER_HEX)
            else:
                names = sorted(name for name in first.commands if self.query_text in name.casefold())
                summary.append(f"?{self.query_text if exact else names[0]}", style=f"bold {self.accent}")
                summary.append(f" first appeared in {first.title}, {first.when:%d %B %Y}".replace(" 0", " "),
                               style=TEXT)
        elif self.versions:
            complete = [item for item in self.versions if not item.partial] or self.versions
            first, last = complete[0], complete[-1]
            summary.append(f"{first.title} → {last.title}", style=f"bold {TEXT}")
            summary.append(f" · {len(first.commands)} to {len(last.commands)} commands · "
                           f"{first.lines:,} to {last.lines:,} lines", style=DIM)
            if self.unreadable:
                summary.append(f"   couldn't read {', '.join(self.unreadable)[:60]}", style=AMBER_HEX)
        self.query_one("#museum-summary", Static).update(summary)

    @on(DataTable.RowHighlighted, "#versions")
    def version_chosen(self, event):
        found = next((item for item in self.versions if event.row_key and item.digest == event.row_key.value), None)
        if found is not None and found is not self.current:
            self.current, self.against = found, None
            self.show()

    def show(self):
        version = self.current
        if version is None:
            return
        self.query_one("#version-box").border_title = version.title
        most = max(len(item.commands) for item in self.versions)
        size = bar(len(version.commands), most, 18, self.accent)
        size.append(f"  {len(version.commands)}", style=f"bold {TEXT}")
        rows = [("Found in", version.place + (f" and {plural(len(version.also), 'copy', 'copies')}"
                                              if version.also else "")),
                ("Commands", size),
                ("Code", f"{plural(version.python, 'Python file')} · {version.lines:,} lines in all")]
        if version.private:
            rows.append(("Kept private", f"{plural(version.private, 'database or settings file')}, not shown"))
        head = pairs(rows)
        if version.partial:
            head.append("\n")
            head.append_text(chip("only part of this version was saved", AMBER_HEX))
        self.query_one("#museum-head", Static).update(head)
        self.changes()
        listing = Text()
        for name in sorted(version.commands):
            match = self.query_text and self.query_text in name.casefold()
            listing.append("?", style=FAINT)
            listing.append(f"{name}\n", style=f"bold {self.accent}" if match else TEXT)
        self.query_one("#museum-commands", Static).update(listing or Text("No commands found.", style=DIM))
        files = self.query_one("#museum-files", OptionList)
        files.clear_options()
        files.add_options(self.file_option(name, lines) for name, lines in version.files.items())

    @staticmethod
    def file_option(name, lines):
        prompt = Text(name, style=TEXT)
        prompt.append(f"  {lines:,}", style=FAINT)
        return Option(prompt, id=name)

    def changes(self):
        version = self.current
        old = self.against or museum.previous(self.versions, version)
        text = Text()
        if old is None:
            text.append("This is the oldest complete version here: where it all started.", style=DIM)
        else:
            found = museum.compare(old, version)
            text.append("Compared with ", style=DIM)
            text.append(f"{old.title}", style=f"bold {TEXT}")
            text.append(f" ({old.when.isoformat()}) · {found['lines']:+,} lines\n\n", style=DIM)
            for names, heading, colour, mark in (
                    (found["added"], "New commands", GREEN, "+"), (found["removed"], "Commands gone", RED, "−"),
                    (found["files_added"], "New files", GREEN, "+"), (found["files_removed"], "Files gone", RED, "−")):
                if names:
                    text.append(f"{heading} · {len(names):,}\n", style=f"bold {FAINT}")
                    text.append_text(word_list(names, colour, mark))
                    text.append("\n")
            if not any(found[key] for key in ("added", "removed", "files_added", "files_removed")):
                text.append("The same commands and files. Only the code inside them changed.", style=DIM)
            if version.partial:
                text.append("Only part of this version was saved, so some of these may not really be gone.",
                            style=AMBER_HEX)
        self.query_one("#museum-changes", Static).update(text)

    # Keys ------------------------------------------------------------------------------------------

    def action_search(self):
        self.query_one("#museum-search", Input).focus()

    @on(Input.Changed, "#museum-search")
    def searched(self, event):
        self.query_text = event.value.casefold().strip().lstrip("?.!")
        self.redraw()

    def action_compare(self):
        def chosen(digest):
            if digest:
                self.against = next(item for item in self.versions if item.digest == digest)
                self.query_one("#version-tabs", TabbedContent).active = "tab-changes"
                self.changes()

        others = [item for item in self.versions if item is not self.current]
        if not others or self.current is None:
            self.notify("There's only one version here.", timeout=3)
            return
        self.app.push_screen(ChoiceScreen(
            f"Compare {self.current.title} with", "Choose another version.",
            [(item.digest, f"{item.when.isoformat()}  {item.title} · {item.place}"[:56]) for item in others]), chosen)

    @on(OptionList.OptionSelected, "#museum-files")
    def open_file(self, event):
        event.stop()
        self.run_worker(self.read(self.current, event.option.id), exclusive=True, group="museum-file",
                        exit_on_error=False)

    async def read(self, version, name):
        try:
            source = await asyncio.to_thread(version.text, name)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            self.notify(str(error) if isinstance(error, ValueError) else "Couldn't read that file.", severity="error")
            return
        language = LANGUAGES.get("." + name.rpartition(".")[2].lower(), "text")
        code = Syntax(source, language, theme="ansi_dark", line_numbers=True, word_wrap=True, background_color=BG)
        self.app.push_screen(SourceScreen(f"{version.title} · {name}", code))
