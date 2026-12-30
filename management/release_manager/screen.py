from __future__ import annotations

import subprocess
import time
from functools import partial

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, RichLog, Static

from management.control_centre.backend import Action
from management.control_centre.palette import AMBER, BG, CYAN, DIM, FAINT, GREEN, LINE, LINE_HI, PANEL, PURPLE, RAISED, RED, TEXT
from management.control_centre.widgets import ConfirmScreen
from management.release_manager import checks

SHOWN = 400


def words(error):
    if isinstance(error, subprocess.TimeoutExpired):
        return "That took too long. Check the bots before trying again."
    if isinstance(error, subprocess.CalledProcessError):
        return "The server or GitHub couldn't be reached. Check your connection and try again."
    if isinstance(error, (RuntimeError, OSError)) and str(error):
        return str(error)
    return f"Something went wrong ({type(error).__name__})."


def dedent(rows):
    out, block = [], []

    def flush():
        spare = min((len(row) - len(row.lstrip(" ")) for _, row in block if row.strip()), default=0)
        out.extend((kind, row[spare:]) for kind, row in block)
        block.clear()
    for kind, row in rows:
        if kind == "@":
            flush()
            out.append((kind, row))
        else:
            block.append((kind, row))
    flush()
    return out


def changes_text(look):
    out = Text()
    shown = 0
    for edit in look.edits:
        before, after = edit.changed() if edit.is_text else ([], [])
        out.append(f"{edit.name}", style=f"bold {PURPLE}")
        out.append(f"   {len(before)} before, {len(after)} after\n", style=FAINT)
        for kind, row in dedent(edit.lines()):
            shown += 1
            if shown > SHOWN:
                out.append("… and more. Open the file to see the rest.\n", style=AMBER)
                return out
            if kind == "@":
                out.append(f"  {row}\n", style=CYAN)
            else:
                out.append(f"  {kind} {row}\n", style={"-": RED, "+": GREEN}.get(kind, DIM))
        out.append("\n")
    if not look.edits:
        out.append("No edits. Change a file in the folder, save it, then press Check again.\n", style=DIM)
    return out


def checks_text(look, findings, tried):
    out = Text()
    if look.problem:
        out.append(f"✕ {look.problem}\n", style=RED)
        return out
    if not look.edits:
        return out
    for found in findings:
        out.append("✕ " if found.stop else "! ", style=RED if found.stop else AMBER)
        out.append(f"{found.name} " if found.name else "", style=TEXT)
        out.append(f"{found.text}\n", style=TEXT if found.stop else DIM)
    if not checks.allowed(findings):
        out.append("This needs a proper look, so it can't be released from here.\n", style=RED)
    elif not findings:
        out.append("✓ Only wording or numbers changed.\n", style=GREEN)
    if checks.allowed(findings):
        out.append("✓ This exact edit is on beta. Happy with it? Release it.\n" if tried
                   else "Next: try it on beta. The tests run first.\n", style=GREEN if tried else DIM)
    return out


class ReleaseScreen(ModalScreen):
    BINDINGS = [Binding("escape", "leave", "Back"), Binding("f5", "check", "Check again")]
    DEFAULT_CSS = f"""
    ReleaseScreen {{ background: {BG}; align: center middle; }}
    ReleaseScreen #page {{ width: 100%; height: 100%; border: round {LINE_HI}; background: {PANEL}; padding: 0 1;
                           border-title-color: {PURPLE}; border-title-style: bold; }}
    ReleaseScreen #where {{ height: auto; color: {DIM}; margin-bottom: 1; }}
    ReleaseScreen #middle {{ height: 1fr; }}
    ReleaseScreen #middle * {{ border-title-color: {DIM}; scrollbar-size-vertical: 1; scrollbar-background: {PANEL};
                               scrollbar-color: {LINE_HI}; scrollbar-background-hover: {PANEL}; }}
    ReleaseScreen #changes-box {{ width: 3fr; border: round {LINE}; padding: 0 1; }}
    ReleaseScreen #side {{ width: 2fr; }}
    ReleaseScreen #checks-box {{ height: 1fr; border: round {LINE}; padding: 0 1; }}
    ReleaseScreen #said {{ height: 1fr; border: round {LINE}; background: {PANEL}; padding: 0 1; }}
    ReleaseScreen #notes {{ height: 3; }}
    ReleaseScreen Input {{ background: {RAISED}; color: {TEXT}; border: tall {LINE}; width: 1fr; }}
    ReleaseScreen Input:focus {{ border: tall {PURPLE}; }}
    ReleaseScreen #buttons {{ height: 3; }}
    ReleaseScreen Button {{ background: {RAISED}; color: {TEXT}; border: none; margin-right: 1; min-width: 10; width: auto; }}
    ReleaseScreen Button:focus {{ background: {PURPLE}; color: {BG}; }}
    ReleaseScreen Button:disabled {{ opacity: 45%; }}
    """

    def __init__(self, manager):
        super().__init__()
        self.manager = manager
        self.found, self.findings, self.live = None, [], {}
        self.tried = False
        self.undoing = self.unfinished = None
        self.busy = False

    def compose(self):
        with Vertical(id="page") as page:
            page.border_title = "RELEASE MANAGER"
            yield Static("Looking for edits…", id="where")
            with Horizontal(id="middle"):
                with VerticalScroll(id="changes-box") as box:
                    box.border_title = "YOUR EDITS"
                    yield Static(id="changes")
                with Vertical(id="side"):
                    with VerticalScroll(id="checks-box") as box:
                        box.border_title = "CHECKS"
                        yield Static(id="checks")
                    log = RichLog(id="said", wrap=True, markup=False, highlight=False, min_width=10, max_lines=500)
                    log.border_title = "PROGRESS"
                    yield log
            with Horizontal(id="notes"):
                yield Input(id="title", placeholder="Title (optional)", max_length=200)
                yield Input(id="description", placeholder="Description (optional): Updated through Release Manager", max_length=2000)
            with Horizontal(id="buttons"):
                yield Button("Check again", id="check")
                yield Button("Try on beta", id="beta")
                yield Button("Release", id="release")
                yield Button("Undo", id="undo")
                yield Button("Finish", id="finish")
                yield Button("Back", id="leave")

    def on_mount(self):
        self.query_one("#finish").display = False
        self.set_buttons()
        self.action_check()

    @on(Button.Pressed, "#check")
    def action_check(self):
        if not self.busy:
            self.start("Checking", self.read, quiet=True)

    def read(self, emit):
        manager = self.manager
        self.live = manager.server.versions()
        self.found, self.findings = manager.look()
        try:
            manager.tried(self.found, self.live)
            self.tried = bool(self.found.edits)
        except RuntimeError:
            self.tried = False
        state = manager.state()
        self.undoing = manager.undo_target(self.live)
        last = manager.last(state)
        self.unfinished = last if last and manager.missing(last) and last["version"] == self.live["production"] else None

    def show(self):
        if self.found is None:
            self.query_one("#where", Static).update(Text("Couldn't check. The reason is under Progress.", style=AMBER))
            return
        where = Text()
        for label, value in (("folder", f"{self.found.folder} ({self.found.version or 'unknown'})"),
                             ("main bot", self.live.get("production", "-")), ("beta", self.live.get("beta", "-"))):
            where.append(f"{label} ", style=FAINT)
            where.append(f"{value}   ", style=TEXT)
        self.query_one("#where", Static).update(where)
        self.query_one("#changes", Static).update(changes_text(self.found))
        self.query_one("#checks", Static).update(checks_text(self.found, self.findings, self.tried))

    def set_buttons(self):
        ready = not self.busy and self.found is not None and not self.found.problem and bool(self.found.edits) \
            and checks.allowed(self.findings) and self.unfinished is None
        state = {
            "check": not self.busy, "leave": not self.busy, "beta": ready, "release": ready and self.tried,
            "undo": not self.busy and bool(self.undoing and self.undoing[0]),
            "finish": not self.busy and self.unfinished is not None,
        }
        for name, on_ in state.items():
            self.query_one(f"#{name}", Button).disabled = not on_
        self.query_one("#finish").display = self.unfinished is not None

    def tell(self, text, style=TEXT):
        self.query_one("#said", RichLog).write(Text(f"{time.strftime('%H:%M')}  {text}", style=style))

    def start(self, label, work, quiet=False):
        if self.busy or (getattr(self.app, "working", False)):
            self.tell("Something else is still running. Wait for it to finish.", AMBER)
            return
        self.busy = self.app.working = True
        self.set_buttons()
        if not quiet:
            self.tell(f"{label}…", PURPLE)
        self.run_worker(partial(self.work, work, quiet), thread=True, group="release-manager")

    def work(self, work, quiet):
        emit = lambda text: self.app.call_from_thread(self.tell, text, DIM)  # noqa: E731
        said, style = None, GREEN
        try:
            said = work(emit)
        except Exception as error:
            said, style = words(error), RED
        if not quiet:
            try:
                self.read(emit)
            except Exception as error:
                self.app.call_from_thread(self.tell, f"Couldn't check again: {words(error)}", AMBER)
        self.app.call_from_thread(self.finished, said, style)

    def finished(self, said, style):
        self.busy = self.app.working = False
        if said:
            self.tell(said, style)
        self.show()
        self.set_buttons()

    def confirm(self, label, target, word, warning, work):
        action = Action("", label, None, confirm=word, warning=warning)

        def answered(yes):
            if yes:
                self.start(label, work)
            else:
                self.tell(f"{label} cancelled. Nothing changed.", DIM)
        self.app.push_screen(ConfirmScreen(action, target), answered)

    def notes(self):
        return self.query_one("#title", Input).value.strip(), self.query_one("#description", Input).value.strip()

    @on(Button.Pressed, "#beta")
    def beta(self):
        title, description = self.notes()
        self.confirm("Try on beta", "beta", "DEPLOY",
                     "Runs every test, then puts these edits on the beta bot and restarts it. The main bot isn't touched.",
                     lambda emit: self.manager.try_on_beta(title, description, emit))

    @on(Button.Pressed, "#release")
    def release(self):
        self.confirm("Release", "main bot", "DEPLOY",
                     "Puts the edits you tried on beta on the main bot and restarts it, which stops any music. Then it saves them to "
                     "the private GitHub and updates the folder and the other copies on this PC. You can undo it.",
                     self.manager.release)

    @on(Button.Pressed, "#undo")
    def undo(self):
        bot, entry = self.undoing
        name = "main bot" if bot == "production" else "beta"
        self.confirm("Undo", name, "ROLLBACK",
                     f"Puts {entry['previous']} back on the {name} and restarts it."
                     + (" The folder, the private GitHub and the other copies go back too." if bot == "production" else ""),
                     self.manager.undo)

    @on(Button.Pressed, "#finish")
    def finish(self):
        def work(emit):
            left = self.manager.finish(emit)
            return f"Still to do: {left}" if left else "Finished. Everything is up to date."
        self.start("Finishing the last release", work)

    @on(Button.Pressed, "#leave")
    def action_leave(self):
        if self.busy:
            self.tell("Wait for this to finish first.", AMBER)
        else:
            self.dismiss(None)
