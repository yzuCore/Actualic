"""Blueprint: find your way around Actualic's source by module, command, table and test."""

import asyncio
from functools import partial

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Input, OptionList, Static
from textual.widgets.option_list import Option

from ecosystem.blueprint import blueprint

from ..parts import Box
from ..style import AMBER_HEX, DIM, FAINT, PURPLE, TEXT, chip, plural
from .base import Room

SECTIONS = (("imports", "Imports"), ("usedBy", "Imported by"), ("tests", "Tests"),
            ("tables", "Tables it creates"), ("tablesUsed", "Tables it uses"))


def import_cycle(modules, origin):
    """The shortest import path that leads from a module back to itself, or ()."""
    from collections import deque

    if origin not in modules:
        return ()
    queue, seen = deque([(origin, (origin,))]), {origin}
    while queue:
        name, path = queue.popleft()
        for dependency in modules[name]["imports"]:
            if dependency == origin:
                return (*path, origin)
            if dependency in modules and dependency not in seen:
                seen.add(dependency)
                queue.append((dependency, (*path, dependency)))
    return ()


class Blueprint(Room):
    key = "blueprint"
    title = "Blueprint"
    accent = PURPLE
    summary = "Explore the source"
    audience = "for contributors"
    about = ("Search Actualic's source by module, command or database table. Follow imports, the modules "
             "that use them and their tests, and spot import cycles. It reads the code without running it, "
             "so commands registered at runtime may be missing.")
    HINTS = (("/", "search"), ("enter", "follow"), ("b", "back"))
    FIRST = "#modules"
    BINDINGS = [Binding("slash", "search", "Search"), Binding("b,backspace", "back", "Back")]

    DEFAULT_CSS = """
    Blueprint #search { margin-bottom: 1; }
    Blueprint #bp-summary { height: 1; padding: 0 1; margin-bottom: 1; }
    Blueprint #bp-main { height: 1fr; }
    Blueprint #module-box { width: 48; }
    Blueprint #card-box { width: 1fr; margin-left: 1; }
    Blueprint #module-head { height: auto; padding-bottom: 1; }
    Blueprint #links { height: 1fr; background: transparent; border: none; }
    Blueprint.narrow #bp-main { layout: vertical; height: auto; }
    Blueprint.narrow #module-box { width: 1fr; height: 14; }
    Blueprint.narrow #card-box { height: 18; }
    Blueprint.narrow #card-box { margin: 1 0 0 0; }
    """

    def __init__(self, root, compare=None):
        super().__init__(source="this checkout")
        self.root, self.compare = root, compare
        self.index = None
        self.history = []
        self.current = None

    def compose(self):
        yield Input(placeholder="/  Find a module, command or table", compact=True, id="search")
        yield Static(Text("Reading the source…", style=DIM), id="bp-summary")
        with Horizontal(id="bp-main"):
            with Box("Modules", id="module-box"):
                yield DataTable(id="modules", cursor_type="row", zebra_stripes=True)
            with Box("Module", id="card-box"):
                yield Static(id="module-head")
                yield OptionList(id="links")

    def on_mount(self):
        table = self.query_one("#modules", DataTable)
        table.add_column("Module", width=24)
        table.add_columns("Cmds", "Tests")

    def first_show(self):
        self.run_worker(self.build(), exit_on_error=False, group="blueprint")

    async def build(self):
        try:
            self.index = await asyncio.to_thread(blueprint, self.root, self.compare)
        except (OSError, ValueError, SyntaxError) as error:
            self.query_one("#bp-summary", Static).update(Text(f"Couldn't read the source: {error}", style=AMBER_HEX))
            return
        modules = self.index["modules"]
        commands = sum(len(module["commands"]) for module in modules.values())
        tables = {table for module in modules.values() for table in module["tables"]}
        tests = sum(name.startswith("tests.") for name in modules)
        summary = Text(plural(len(modules) - tests, "module"), style=f"bold {TEXT}")
        summary.append(f" · {plural(commands, 'command')} · {plural(len(tables), 'table')} · "
                       f"{plural(tests, 'test file')}", style=DIM)
        if self.index["changes"]:
            summary.append(f"   {plural(len(self.index['changes']), 'file')} changed since {self.compare}",
                           style=f"bold {self.accent}")
        self.query_one("#bp-summary", Static).update(summary)
        self.filter("")
        self.open_module("bot", remember=False)

    def changed(self, module):
        path = module["path"]
        return any(row.split("\t")[-1] == path for row in self.index["changes"])

    # Searching -----------------------------------------------------------------------------------

    def status(self):
        if self.index is None:
            return None
        return Text(plural(self.source_count(), "module"), style=DIM)

    def source_count(self):
        return sum(not name.startswith("tests.") for name in self.index["modules"])

    def glance(self):
        if self.index is None:
            return Text("Modules, commands and tables, read when you open it", style=DIM)
        modules = self.index["modules"]
        return Text(f"{plural(self.source_count(), 'module')}, "
                    f"{plural(sum(len(module['commands']) for module in modules.values()), 'command')}", style=DIM)

    def find(self):
        def show(name):
            self.query_one("#search", Input).value = ""
            self.filter("")
            table = self.query_one("#modules", DataTable)
            table.move_cursor(row=table.get_row_index(name))
            self.open_module(name)
            self.query_one("#links", OptionList).focus()
        modules = self.index["modules"] if self.index else {}
        found = [(f"?{command}", f"command in {module['path']}, line {line}", partial(show, name))
                 for name, module in modules.items() for command, line in module["commands"].items()]
        return found + [(name, "module", partial(show, name)) for name in modules]

    def action_search(self):
        self.query_one("#search", Input).focus()

    @on(Input.Changed, "#search")
    def searched(self, event):
        if self.index is not None:
            self.filter(event.value.casefold().strip())

    def filter(self, query):
        table = self.query_one("#modules", DataTable)
        table.clear()
        shown = 0
        for name, module in self.index["modules"].items():
            haystack = " ".join((name, *module["commands"], *module["tables"])).casefold()
            if query and query not in haystack:
                continue
            label = Text(name if len(name) <= 24 else name[:23] + "…", style=TEXT)
            if self.changed(module):
                label = Text("~ ", style=self.accent) + label
            table.add_row(label, *(Text(str(len(module[key])), style=FAINT if not module[key] else TEXT)
                                   for key in ("commands", "tests")), key=name)
            shown += 1
        box = self.query_one("#module-box")
        box.border_subtitle = f"{shown:,} shown" if query else ""
        if query and not shown:
            box.border_subtitle = "nothing matches"

    @on(DataTable.RowSelected, "#modules")
    def row_chosen(self, event):
        self.open_module(event.row_key.value)
        self.query_one("#links", OptionList).focus()

    # The module card -----------------------------------------------------------------------------

    def open_module(self, name, remember=True):
        modules = self.index["modules"] if self.index else {}
        if name not in modules:
            return
        if remember and self.current and self.current != name:
            self.history.append(self.current)
        self.current = name
        module = modules[name]
        head = Text(module["path"], style=f"bold {TEXT}")
        head.append(f"\n{plural(len(module['commands']), 'command')} · {plural(len(module['imports']), 'import')}"
                    f" · used by {len(module['usedBy'])} · {plural(len(module['tests']), 'test file')}", style=DIM)
        if self.changed(module):
            head.append("\n")
            head.append_text(chip(f"changed since {self.compare}", self.accent))
        cycle = import_cycle(modules, name)
        if cycle:
            head.append("\n")
            head.append_text(chip("import cycle", AMBER_HEX))
            head.append("  " + " → ".join(cycle), style=DIM)
        self.query_one("#module-head", Static).update(head)
        self.query_one("#card-box").border_title = name.rsplit(".", 1)[-1]
        self.query_one("#card-box").border_subtitle = f"b back · {len(self.history)} visited" if self.history else ""
        links = self.query_one("#links", OptionList)
        links.clear_options()
        if module["commands"]:
            links.add_option(Option(Text("COMMANDS", style=f"bold {FAINT}"), disabled=True))
            for command, line in module["commands"].items():
                prompt = Text(f"?{command}", style=TEXT)
                prompt.append(f"  line {line}", style=FAINT)
                links.add_option(Option(prompt, disabled=True))
        for key, heading in SECTIONS:
            if not module[key]:
                continue
            links.add_option(Option(Text(heading.upper(), style=f"bold {FAINT}"), disabled=True))
            for item in module[key]:
                if key.startswith("tables"):
                    links.add_option(Option(Text(item, style=DIM), disabled=True))
                else:
                    prompt = Text("→ ", style=self.accent)
                    prompt.append(item, style=TEXT)
                    links.add_option(Option(prompt, id=item))
        if not links.option_count:
            links.add_option(Option(Text("No links found for this module.", style=DIM), disabled=True))

    @on(OptionList.OptionSelected, "#links")
    def follow(self, event):
        if event.option.id:
            self.open_module(event.option.id)

    def action_back(self):
        if self.history:
            self.open_module(self.history.pop(), remember=False)
