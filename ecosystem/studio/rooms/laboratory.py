"""Laboratory: rehearse outages, interrupted writes and role checks against synthetic data."""

import asyncio
from functools import partial
import time

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, Label, OptionList, Static, Switch
from textual.widgets.option_list import Option

from ecosystem.simulation import hierarchy, laboratory
from management.control_centre.animator import AMBER, Animator
from management.control_centre.status import Mood

from ..parts import Box, Eye, Panel
from ..style import AMBER_HEX, DIM, FAINT, GREEN, RED, RULE, TEXT, bar, chip
from .base import Room

# Each rehearsal, what it checks and the outcome Actualic should reach.
SCENARIOS = (
    ("Permissions", "Member below moderator", "A moderator acts on a member with a lower top role.",
     ("Hierarchy check", "Within hierarchy")),
    ("Permissions", "Member with equal role", "A moderator acts on someone with the same top role.",
     ("Hierarchy check", "Blocked")),
    ("Permissions", "Server owner", "Anyone tries to act on the server owner.", ("Hierarchy check", "Blocked")),
    ("Availability", "Discord reconnect", "Discord drops ten seconds after a restart.",
     ("Console state", "starting")),
    ("Availability", "Discord still unavailable", "Discord is still down two minutes after starting.",
     ("Console state", "lost")),
    ("Availability", "Host unavailable", "The server stops answering status checks.", ("Console state", "lost")),
    ("Storage", "Interrupted SQLite write", "A write fails half-way through its transaction.",
     ("Reopened store", "True")),
    ("Storage", "Restore a database checkpoint", "A saved checkpoint is restored into a fresh store.",
     ("Integrity and schema", "Verified")),
)
NAMES = {name: (group, about, expected) for group, name, about, expected in SCENARIOS}


def outcome(name, rows):
    """True when the rehearsal reached the expected outcome."""
    label, value = NAMES[name][2]
    return dict(rows).get(label) == value


class Laboratory(Room):
    key = "laboratory"
    title = "Laboratory"
    accent = AMBER_HEX
    summary = "Rehearse failures safely"
    audience = "for operators"
    about = ("Run Actualic's real permission, status and storage code against synthetic data: Discord "
             "outages, a write interrupted mid-transaction, a checkpoint restore and role hierarchy checks. "
             "Everything runs in a temporary folder that is deleted afterwards.")
    HINTS = (("r", "run all"), ("↑↓", "scenarios"), ("w", "eye theme"))
    BINDINGS = [Binding("r,ctrl+r", "rehearse", "Run all"), Binding("w,ctrl+w", "theme", "Eye theme")]

    DEFAULT_CSS = """
    Laboratory #bench { height: 1fr; }
    Laboratory #scenario-box { width: 38; }
    Laboratory #scenarios { border: none; background: transparent; height: 1fr; padding: 0; }
    Laboratory #lab-status { height: 3; padding: 1 0 0 0; }
    Laboratory #centre { width: 1fr; min-width: 30; max-width: 70; margin-left: 1; }
    Laboratory Eye { height: 1fr; }
    Laboratory #lab-result { width: 1fr; height: 1fr; margin-left: 1; }
    Laboratory #ladder-box { height: auto; margin-top: 1; }
    Laboratory #ladder-form { height: 1; margin-top: 1; }
    Laboratory #ladder-form Label { width: auto; padding: 0 1 0 3; color: $text-muted; }
    Laboratory #ladder-form Label:first-child { padding: 0 1 0 0; }
    Laboratory #ladder-form Input { width: 6; }
    Laboratory #ladder-form Switch { border: none; height: 1; width: auto; padding: 0;
                                     background: $foreground 7%; }
    Laboratory #ladder-form Switch:focus { background: $primary 18%; }
    Laboratory #ladder-form Switch > .switch--slider { color: $text-muted; background: transparent; }
    Laboratory #ladder-form Switch.-on > .switch--slider { color: $primary; }
    Laboratory #ladder-form #owner-state { padding: 0 0 0 1; }
    Laboratory #ladder-view { height: auto; padding: 1 0 0 0; }
    Laboratory.narrow #bench { layout: vertical; height: auto; }
    Laboratory.narrow #scenario-box { width: 1fr; height: 13; }
    Laboratory.narrow #lab-result { margin: 1 0 0 0; height: auto; min-height: 9; }
    """

    def __init__(self, *, reduced_motion=False):
        super().__init__(source="synthetic data")
        self.motion = Animator(seed=17)
        self.motion.reduced_motion = reduced_motion
        self.motion.set_mood(Mood.ONLINE, accent=AMBER)
        self.motion.set_theme("mechanical", immediately=True)
        self.motion.set_form("lens", immediately=True)
        self.motion.set_background("auto", immediately=True)
        self.results = {}
        self.running = False
        self.runs = 0  # completed runs, so a rerun can be told apart from the first
        self.took = None
        self.selected = SCENARIOS[0][1]

    def compose(self):
        with Horizontal(id="bench"):
            with Box("Rehearsals", id="scenario-box"):
                yield OptionList(*self.options(), id="scenarios")
                yield Static(id="lab-status")
            with Vertical(id="centre"):
                yield Eye(self.motion, on_failure=self.renderer_failed)
            yield Panel("Result", id="lab-result")
        with Box("Role hierarchy", id="ladder-box"):
            with Horizontal(id="ladder-form"):
                for ident, label, value in (("actor", "Moderator", "30"), ("target", "Member", "10"),
                                            ("bot", "Actualic", "60")):
                    yield Label(label)
                    yield Input(value, type="integer", max_length=3, compact=True, id=ident)
                yield Label("Member is the owner")
                yield Switch(False, id="owner")
                yield Label("no", id="owner-state")
            yield Static(id="ladder-view")

    def on_mount(self):
        self.query_one("#ladder-box").border_subtitle = "role positions 0–250 · higher outranks lower"
        self.show_status()
        self.show_result()
        self.check_hierarchy()

    def first_show(self):
        self.action_rehearse()

    def on_resize(self, event):
        # The eye needs room to read as an eye. Below that, the results get the space.
        self.query_one("#centre").display = event.size.width >= 110
        self.call_after_refresh(self.check_hierarchy)

    # Rehearsals ----------------------------------------------------------------------------------

    def options(self):
        options, group = [], None
        for section, name, _, _ in SCENARIOS:
            if section != group:
                group = section
                options.append(Option(Text(section.upper(), style=f"bold {FAINT}"), disabled=True))
            mark = Text("·  ", style=FAINT)
            if name in self.results:
                mark = Text("✓  ", style=GREEN) if outcome(name, self.results[name]) else Text("✗  ", style=RED)
            options.append(Option(mark + Text(name, style=TEXT), id=name))
        return options

    def refresh_options(self):
        listing = self.query_one("#scenarios", OptionList)
        highlighted = listing.highlighted
        listing.clear_options()
        listing.add_options(self.options())
        if highlighted is not None:
            listing.highlighted = highlighted

    @on(OptionList.OptionHighlighted, "#scenarios")
    def choose(self, event):
        if event.option.id:
            self.selected = event.option.id
            self.show_result()

    def action_rehearse(self):
        if self.running:
            return
        self.running = True
        self.motion.set_mood(Mood.TESTING, accent=AMBER)
        self.show_status()
        self.run_worker(self.rehearse(), exit_on_error=False, group="rehearse")

    async def rehearse(self):
        started = time.perf_counter()
        try:
            self.results = await asyncio.to_thread(laboratory)
            self.took = time.perf_counter() - started
        except Exception as error:  # the room must stay usable if a rehearsal breaks
            self.results = {}
            self.failure = type(error).__name__
            self.motion.set_mood(Mood.ERROR, accent=AMBER)
        else:
            self.failure = None
            self.runs += 1
            passed = all(outcome(name, rows) for name, rows in self.results.items())
            self.motion.set_mood(Mood.ONLINE if passed else Mood.ERROR, accent=AMBER)
        finally:
            self.running = False
            self.refresh_options()
            self.show_status()
            self.show_result()

    def show_status(self):
        status = self.query_one("#lab-status", Static)
        if self.running:
            status.update(Text.assemble(chip("RUNNING", AMBER_HEX), ("  8 rehearsals on synthetic data", DIM)))
        elif getattr(self, "failure", None):
            status.update(Text.assemble(chip("STOPPED", RED), (f"  a rehearsal raised {self.failure}", DIM)))
        elif not self.results:
            status.update(Text.assemble(chip("READY", FAINT), ("  press r to run every rehearsal", DIM)))
        else:
            good = sum(outcome(name, rows) for name, rows in self.results.items())
            colour = GREEN if good == len(self.results) else RED
            label = "ALL AS EXPECTED" if good == len(self.results) else f"{len(self.results) - good} UNEXPECTED"
            status.update(Text.assemble(chip(label, colour),
                                        (f"  {good} of {len(self.results)} behaved as expected", DIM),
                                        (f" · {self.took:.1f}s" if self.took is not None else "", FAINT)))
        self.announce()

    def status(self):
        if self.running:
            return Text("running", style=AMBER_HEX)
        if not self.results:
            return None
        good = sum(outcome(name, rows) for name, rows in self.results.items())
        if good == len(self.results):
            return Text(f"{good}/{len(self.results)} ✓", style=GREEN)
        return Text(f"{len(self.results) - good} ✗", style=RED)

    def show_result(self):
        group, about, (label, value) = NAMES[self.selected]
        text = Text(f"{self.selected}\n", style=f"bold {TEXT}")
        text.append(f"{group} · {about}\n\n", style=DIM)
        rows = self.results.get(self.selected)
        if rows is None:
            text.append("Not run yet. Press r to run the rehearsals.\n\n", style=DIM)
            text.append("Expect  ", style=DIM)
            text.append(f"{label}: {value}", style=TEXT)
        else:
            # The rehearsal as a sequence of steps, ending in the outcome it was meant to reach.
            width = max(len(name) for name, _ in rows) + 2
            for i, (name, result) in enumerate(rows):
                last = i == len(rows) - 1
                text.append("├─ " if not last else "└─ ", style=RULE)
                text.append(f"{name:<{width}}", style=f"bold {self.accent}" if name == label else DIM)
                text.append(f"{result}\n", style=f"bold {TEXT}" if name == label else TEXT)
            text.append("\n")
            if outcome(self.selected, rows):
                text.append_text(chip("As expected", GREEN))
                text.append(f"  {label.lower()} reached {value}", style=DIM)
            else:
                text.append_text(chip(f"Expected {label.lower()}: {value}", RED))
        self.query_one("#lab-result", Panel).update(text)

    def renderer_failed(self, name):
        self.notify(f"The eye couldn't draw ({name}). Rehearsals still work.", severity="warning")

    def action_theme(self):
        from management.control_centre.eye_preferences import next_theme

        self.motion.set_theme(next_theme(self.motion.theme))
        self.notify(f"Eye theme: {self.motion.theme.title()}", timeout=2)

    def glance(self):
        if self.running:
            return Text("Rehearsing failures now…", style=DIM)
        if not self.results:
            return Text(f"{len(SCENARIOS)} failures ready to rehearse", style=DIM)
        good = sum(outcome(name, rows) for name, rows in self.results.items())
        return Text(f"{good} of {len(self.results)} rehearsals ended as expected",
                    style=DIM if good == len(self.results) else RED)

    def find(self):
        def show(name):
            listing = self.query_one("#scenarios", OptionList)
            listing.highlighted = listing.get_option_index(name)
            listing.focus()
        return [(name, f"{section.lower()} rehearsal", partial(show, name)) for section, name, _, _ in SCENARIOS]

    # Hierarchy -----------------------------------------------------------------------------------

    @on(Input.Changed, "#ladder-form Input")
    @on(Switch.Changed, "#owner")
    def check_hierarchy(self):
        view = self.query_one("#ladder-view", Static)
        values = [self.query_one(f"#{name}", Input).value for name in ("actor", "target", "bot")]
        owner = self.query_one("#owner", Switch).value
        self.query_one("#owner-state", Label).update(Text("yes", style=self.accent) if owner else "no")
        if any(not value.isascii() or not value.isdecimal() or int(value) > 250 for value in values):
            view.update(Text("Enter role positions from 0 to 250.", style=AMBER_HEX))
            return
        actor, target, bot = (int(value) for value in values)
        verdict = hierarchy(actor, target, bot, target_owner=owner)[-1][1]
        ladder = sorted((("Moderator", actor), ("Member" + (" (owner)" if owner else ""), target),
                         ("Actualic", bot)), key=lambda item: -item[1])
        width = max(10, min(40, self.query_one("#ladder-view").content_size.width - 24))
        peak = max(actor, target, bot, 1)
        text = Text()
        for name, position in ladder:
            text.append(f"{position:>3}  ", style=DIM)
            text.append_text(bar(position, peak, width, self.accent))
            text.append(f"  {name}\n", style=TEXT)
        text.append("\n")
        if verdict == "Blocked":
            text.append_text(chip("Blocked", RED))
            reason = ("the server owner can't be moderated" if owner else
                      "Actualic's role must be above the member's" if bot <= target else
                      "the moderator must outrank the member")
            text.append(f"  {reason}", style=DIM)
        else:
            text.append_text(chip("Allowed", GREEN))
            text.append("  the moderator and Actualic both outrank the member", style=DIM)
        view.update(text)

    @property
    def status_text(self):
        return str(self.query_one("#lab-status", Static).content)
