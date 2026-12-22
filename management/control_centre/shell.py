"""The control centre's shell: typed commands for the bots, releases and modules.
Pipes, variables, aliases and scripts are in shell_language.py, jobs in
shell_jobs.py, pkg in shell_packages.py and graph in shell_readings.py.

One registry serves two front ends: the panel inside the control centre (press :) and a plain
line-based shell for SSH sessions and scripts (python -m management.control_centre --shell).
Bot actions are the backend's own Actions, so typed confirmations (DEPLOY, ROLLBACK, STOP,
RESTART, MAINTENANCE on production) stay exactly where they are. Nothing here skips them.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from rich.text import Text
from core.diagnostic_events import describe_event, parse_event

from management.control_centre.backend import Back, LogLine, failure_message
from management.control_centre.palette import AMBER, CYAN, DIM, FAINT, GREEN, PURPLE, RED, TEXT
from management.control_centre.shell_jobs import Jobs
from management.control_centre.shell_language import Language
from management.control_centre.shell_packages import PACKAGES, Packages
from management.control_centre.shell_readings import Readings
from management.control_centre.status import LABELS, MAINTENANCE_MEANINGS, Mood, classify, duration, health_note, meaning, size

MOOD_COLOURS = {Mood.ONLINE: GREEN, Mood.STARTING: PURPLE, Mood.MAINTENANCE: AMBER, Mood.TESTING: CYAN,
                Mood.ERROR: RED, Mood.OFFLINE: DIM, Mood.LOST: RED}
ALIASES = {"prod": "production", "production": "production", "beta": "beta", "dev": "beta",
           "development": "beta", "local": "local", "pc": "local"}
LEVELS = {"all": None, "warnings": {"WARNING", "ERROR", "CRITICAL"}, "errors": {"ERROR", "CRITICAL"}}
TEST_TIMEOUT = 20 * 60

def problem_key(text):
    """One label per kind of problem: the command for command failures, else the message with numbers hidden."""
    event = parse_event(text)
    if event:
        return f"{event['code']}  {event['operation']}  {event['exception']}"
    found = re.match(r"(Slash command|Command) failed: (\S+) \((\w+)\)", text)
    if found:
        return f"{'/' if found[1] == 'Slash command' else '?'}{found[2]}  {found[3]}"
    return re.sub(r"\d+", "#", text)[:90]

SUMMARIES = {
    "start": "Start the bot", "stop": "Stop the bot", "restart": "Stop the bot and start it again",
    "backup": "Take a backup now", "maintenance": "Switch maintenance mode, or show it",
    "update": "Release the source folder to the bot", "deploy": "Release to the bot",
    "rollback": "Go back to the previous release", "diagnostics": "Read-only health checks",
    "servers": "List and manage servers", "export": "Export a source archive",
    "vps": "Open the VPS control centre", "release": "Release menu", "badges": "Custom badges on beta",
    "run-tests": "Run the regression tests",
}


def slug(label):
    return label.lower().replace(" ", "-")


@dataclass(frozen=True)
class Command:
    name: str
    summary: str
    run: Callable  # run(args) -> None; writes through the shell
    usage: str = ""
    group: str = "Bots"
    aliases: tuple = ()
    words: tuple = ()  # completions for the first argument
    reads: bool = False  # works on another command's output, after a |


class Shell(Language, Jobs, Packages, Readings):
    def __init__(self, backend, host, root=None, runtime=None):
        from core.paths import ROOT, RUNTIME

        self.backend = backend
        self.host = host
        self.root = Path(root or ROOT)
        self.runtime = Path(runtime or RUNTIME)
        self.history = []
        self.process = None
        self.lock = threading.Lock()
        self.commands = {}
        self.names = {}
        self.actions = {}
        self.start_language()
        self.start_jobs()
        self.start_readings()
        self._builtins()
        for action in host.actions():
            self._add_action(action)
        self.aliases = self.load_aliases()

    # Output ------------------------------------------------------------------------------------

    def lines(self, rows, style=TEXT):
        for row in rows:
            self.say(row, style)

    # Registry ----------------------------------------------------------------------------------

    def add(self, command):
        self.commands[command.name] = command
        for name in (command.name, *command.aliases):
            self.names[name] = command.name

    def _add_action(self, action):
        name = slug(action.label)
        self.actions[name] = action
        words = ("on", "off", "status") if name == "maintenance" else ()
        aliases = {"update": ("deploy",), "deploy": ("update",)}.get(name, ())
        aliases = tuple(alias for alias in aliases if alias not in self.names)
        extra = f"  (type {action.confirm}" + (f" on {', '.join(action.confirm_on)})" if action.confirm_on else ")") \
            if action.confirm else ""
        usage = f"{name} [on|off|status] [@bot]" if words else f"{name} [@bot]"
        self.add(Command(name, SUMMARIES.get(name, action.label) + extra,
                         lambda args, a=action: self.run_action(a, args), usage, "Bots", aliases, words))

    def resolve(self, word):
        return self.commands.get(self.names.get(word.lower()))

    # Running -----------------------------------------------------------------------------------

    def run_command(self, command, args):
        """Run one command. True if it worked; it has already explained itself if not."""
        before, self.failed = self.failed, False
        try:
            command.run(*args)
        except Back:
            self.note("Back without changes.")
        except (KeyboardInterrupt, EOFError):
            self.complain("Interrupted.")
        except LookupError as error:  # a missing prerequisite with its own explanation
            self.complain(str(error))
        except Exception as error:
            self.complain(failure_message(command.name.capitalize(), error), RED)
        worked, self.failed = not self.failed, before
        return worked

    def cancel(self):
        if self.following:
            return self.stop_job(self.following)
        self.cancelled = True
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
            return True
        return self.scripts > 0

    def complete(self, text):
        """Candidates for the last word of a partly typed line."""
        cut = max(text.rfind("|"), text.rfind(";")) + 1
        if cut:
            cut += len(text[cut:]) - len(text[cut:].lstrip())
            found = self.complete(text[cut:])
            if text[:cut].rstrip().endswith("|"):
                found = [word for word in found if " " in word or self.resolve(word).reads]
            return [text[:cut] + word for word in found]
        words = text.split(" ")
        if len(words) == 1:
            return sorted(name for name in (*self.names, *self.aliases) if name.startswith(words[0].lower()))
        command = self.resolve(words[0])
        if command is None:
            return []
        last = words[-1]
        options = list(command.words) if len(words) == 2 else []
        if command.name == "eye" and len(words) == 3:
            from .eye_preferences import KINDS, LOOKS, THEMES

            names = {"theme": THEMES, "look": tuple(LOOKS), **KINDS}.get(words[1])
            if names:
                options.extend((*names, "random") if words[1] == "look" else (*names, "random", "reset"))
        if (command.name == "preview" and len(words) == 2) or (
                command.name == "module" and len(words) >= 3 and words[1] in ("preview", "check")):
            options += self.module_names()
        if len(words) == 2 and command.name in ("cd", "ls"):
            options += self.places(last)
        if len(words) == 2 and command.name in ("cat", "run"):
            options += self.file_names(".ash" if command.name == "run" else "")
        if len(words) == 2 and command.name in ("man", "help"):
            options += self.names
        if command.name == "pkg" and len(words) == 3:
            options += PACKAGES
        if command.name == "pkg" and len(words) == 4:
            options += ["--stable", "--dev"]
        if command.group == "Bots" or command.name in ("diff", "inspect"):
            options += [f"@{name}" for name in self.backend.instances]
        prefix = " ".join(words[:-1]) + " "
        return sorted({prefix + option for option in options if option.startswith(last)})

    def module_names(self):
        try:
            from core.modules import discover

            return [module.name for module in discover()[0]]
        except Exception:
            return []

    def target(self, args):
        """The bot a command is for: @beta, a bare bot name, or the one the eye is on."""
        rest, chosen = [], None
        for word in args:
            name = ALIASES.get(word.lstrip("@").lower())
            if name in self.backend.instances and chosen is None and (word.startswith("@") or name == word.lower()):
                chosen = name
            else:
                rest.append(word)
        return chosen or self.host.selected(), rest

    # Bot commands ------------------------------------------------------------------------------

    def run_action(self, action, args):
        if self.buffers:
            self.complain(f"{action.label} changes a bot, so run it on its own, without |, > or $( ).")
            return
        instance, rest = self.target(args)
        if instance not in action.instances:
            self.complain(f"{action.label} isn't available for {instance}.")
            return
        if slug(action.label) == "maintenance" and rest:
            if rest[0] not in ("on", "off", "status") or len(rest) > 1:
                self.complain("Use: maintenance on, maintenance off or maintenance status.")
                return
            self.host.refresh()
            snap = self.host.snapshot(instance)
            on = bool(snap and snap.maintenance)
            if rest[0] == "status" or (rest[0] == "on") == on:
                if on:
                    reason = MAINTENANCE_MEANINGS.get(snap.maintenance_reason, "maintenance mode")
                    state = "on" + reason.removeprefix("maintenance mode")
                else:
                    state = "off"
                already = "already " if rest[0] != "status" else ""
                self.say(f"Maintenance on {instance} is {already}{state}.")
                return
        elif rest:
            self.complain(f"{action.label} takes no arguments here. Usage: {slug(action.label)} [@bot]")
            return
        if (self.scripts or self.in_job) and action.needs_confirm(instance):
            self.complain(f"{action.label} needs {action.confirm} typed by a person, so a script or job can't run it.")
            return
        if self.scripts or self.in_job:
            if getattr(action, "terminal", False):
                self.complain(f"{action.label} asks questions, so a script or job can't run it.")
            elif not self.host.script_action(action, instance):
                self.failed = True
            return
        message = self.host.start_action(action, instance)
        if message:
            self.say(message, DIM)

    def status(self, args):
        names = self.backend.instances if not args or args[0] == "all" else [self.target(args)[0]]
        self.host.refresh()
        for name in names:
            snap = self.host.snapshot(name)
            if snap is None:
                self.say(f"{name:<11} waiting for the first reading", DIM)
                continue
            mood = classify(snap)
            row = Text()
            row.append(f"{name:<11}", style=f"bold {PURPLE if name != 'beta' else AMBER}")
            row.append(f"{LABELS[mood][0]:<16}", style=f"bold {MOOD_COLOURS[mood]}")
            row.append(f"{meaning(snap, mood)}", style=TEXT)
            self.say(row)
            details = [f"release {snap.version or '-'}", f"up {duration(snap.uptime)}",
                       f"ping {snap.latency_ms:.0f} ms" if snap.latency_ms is not None else "ping -",
                       f"memory {size(snap.memory_bytes)}",
                       f"cpu {snap.cpu_percent:.1f}%" if snap.cpu_percent is not None else "cpu -"]
            self.say("           " + " · ".join(details), DIM)
            note = snap.deploy_step or health_note(snap)
            if note:
                self.say(f"           ▲ {note}", AMBER)

    def logs(self, args):
        # Piped or saved, it's every line held here, so a count isn't of the last 30 only.
        count, level, wanted, words = 500 if self.buffers else 30, None, None, []
        incidents = False
        for word in args:
            if word.isdigit():
                count = max(1, min(500, int(word)))
            elif word in LEVELS:
                level = LEVELS[word]
            elif word == "incidents":
                incidents = True
            elif ALIASES.get(word.lstrip("@").lower()) in self.backend.instances and word.startswith("@"):
                wanted = ALIASES[word.lstrip("@").lower()]
            else:
                words.append(word.lower())
        rows = [line for line in self.host.log_lines()
                if (level is None or line.level in level) and (wanted is None or line.instance in (None, wanted))
                and (not incidents or parse_event(line.text) is not None)
                and all(word in line.text.lower() for word in words)][-count:]
        if not rows:
            self.note("No matching log lines yet.")
        for line in rows:
            colour = {"WARNING": AMBER, "ERROR": RED, "CRITICAL": RED}.get(line.level, DIM)
            text = Text(f"{line.stamp} ", style=FAINT)
            text.append(f"{line.level:<9}" if self.buffers else f"{line.level[:4]:<5}", style=colour)
            if line.instance:
                text.append(f"{'prod' if line.instance == 'production' else line.instance:<6}",
                            style=AMBER if line.instance == "beta" else PURPLE)
            event = parse_event(line.text)
            text.append(describe_event(event) if event else line.text, style=TEXT if line.level == "INFO" else colour)
            self.say(text)

    def errors(self, args):
        """Warnings and errors seen so far, grouped by command where the log names one."""
        wanted = next((ALIASES[word.lstrip("@").lower()] for word in args
                       if word.startswith("@") and ALIASES.get(word.lstrip("@").lower()) in self.backend.instances), None)
        groups, latest = Counter(), {}
        for line in self.host.log_lines():
            if line.level not in LEVELS["warnings"] or (wanted and line.instance not in (None, wanted)):
                continue
            key = problem_key(line.text)
            groups[(line.instance, key)] += 1
            latest[(line.instance, key)] = line.stamp
        if not groups:
            self.note("No warnings or errors since the control centre opened.", GREEN)
            return
        self.note(f"{sum(groups.values())} warnings and errors since the control centre opened:")
        shown = len(groups) if self.buffers else 15
        for (instance, key), count in groups.most_common(shown):
            row = Text(f"{count:>5}  ", style=RED if count >= 5 else AMBER)
            if instance:
                row.append(f"{'prod' if instance == 'production' else instance:<6}",
                           style=AMBER if instance == "beta" else PURPLE)
            row.append(key, style=TEXT)
            row.append(f"   last {latest[(instance, key)]}", style=FAINT)
            self.say(row)
        if len(groups) > shown:
            self.note(f"…and {len(groups) - shown} more kinds. See them with logs warnings.", DIM)

    def use(self, args):
        if not args:
            self.say(f"The eye is on {self.host.selected()}. Bots: {', '.join(self.backend.instances)}.")
            return
        name = ALIASES.get(args[0].lstrip("@").lower())
        if name not in self.backend.instances:
            self.complain(f"No bot called {args[0]}. Bots: {', '.join(self.backend.instances)}.")
            return
        self.host.select(name)
        self.say(f"Commands now go to {name}.", DIM)

    # Releases ----------------------------------------------------------------------------------

    def doctor(self, args):
        from management import doctor

        self.say("Checking this machine…", DIM)
        colours = {doctor.OK: GREEN, doctor.INFO: DIM, doctor.WARN: AMBER, doctor.FAIL: RED}
        findings = doctor.run_checks()
        for item in findings:
            row = Text(f"{doctor.MARKS[item.level]} ", style=colours[item.level])
            row.append(f"{item.area:<9} ", style=DIM)
            row.append(item.message, style=TEXT)
            self.say(row)
            if item.fix and item.level != doctor.OK:
                self.say(f"            → {item.fix}", DIM)
        self.say(doctor.report(findings)[-1], DIM)

    def diff(self, args):
        from management import release_diff

        live, folder = None, None
        if args and args[0][:1].isdigit():
            live = args[0]
        else:
            instance, _ = self.target(args)
            self.host.refresh()
            snap = self.host.snapshot(instance)
            live = snap.version if snap else None
            source = getattr(self.backend, "source_folder", None)
            folder = source(instance) if source else None
            if not live:
                self.complain(f"{instance}'s live version isn't known yet. Try diff <version>, e.g. diff 2026.12.12.8.")
                return
        self.lines(release_diff.describe(release_diff.build(live, self.root, folder), limit=20))

    def notes(self, args):
        try:
            data = json.loads((self.root / "config/release_notes.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            self.complain("config/release_notes.json is missing or isn't valid JSON.", RED)
            return
        self.say(f"{data.get('version')} · {data.get('title')}", f"bold {TEXT}")
        if data.get("description"):
            self.say(data["description"], DIM)
        for section in data.get("sections", []):
            self.say(section.get("name", ""), f"bold {PURPLE}")
            self.say(f"  {section.get('value', '')}")

    def git_lines(self, *args):
        from management.release_diff import missing_checkout, repository

        root = repository(self.root)
        if root is None:
            raise LookupError(missing_checkout(self.root))
        result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=20,
                                encoding="utf-8", errors="replace")
        if result.returncode:
            raise RuntimeError("git failed")
        return result.stdout.splitlines()

    def changes(self, args):
        rows = self.git_lines("status", "--short", "--branch")
        self.say(rows[0] if rows else "", f"bold {TEXT}")
        for row in rows[1:41]:
            self.say(row, AMBER if row.startswith(" M") else DIM)
        if len(rows) > 41:
            self.say(f"… and {len(rows) - 41} more", DIM)
        if len(rows) == 1:
            self.say("No uncommitted changes.", DIM)

    def commits(self, args):
        count = int(args[0]) if args and args[0].isdigit() else 10
        for row in self.git_lines("log", "--format=%h %ad %s", "--date=short", f"-n{min(count, 100)}"):
            sha, _, rest = row.partition(" ")
            text = Text(sha + " ", style=PURPLE)
            text.append(rest)
            self.say(text)

    def tests(self, args):
        command = [sys.executable, "-B", "-u", "-m", "unittest"]
        command += (["-v", *(name if name.startswith("tests.") else f"tests.{name}" for name in args)]
                    if args else ["discover", "-v", "-s", "tests", "-t", "."])
        label = f"regression tests · {', '.join(args)}" if args else "the full regression suite"
        instance = self.host.selected()
        update = getattr(self.host, "test_status", None)
        self.say(f"Running {label} on this PC…", DIM)
        self.say(f"Source: {self.root}", DIM)
        if update:
            update(instance, "running", label)
        result = None
        try:
            result = self.run_test_process(command)
        finally:
            if update:
                update(instance, result, label)
        if result == "failed":
            self.failed = True  # so a script stops here

    def run_test_process(self, command):
        started = time.monotonic()
        with self.lock:
            self.process = subprocess.Popen(
                command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace",
                env={**os.environ, "PYTHON_DOTENV_DISABLED": "1"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        process = self.process
        keep = deque(maxlen=60)
        warnings = 0
        expired = threading.Event()

        def stop_at_deadline():
            if process.poll() is None:
                expired.set()
                try:
                    process.kill()
                except ProcessLookupError:
                    pass

        timeout = threading.Timer(TEST_TIMEOUT, stop_at_deadline)
        timeout.daemon = True
        timeout.start()
        try:
            for row in process.stdout:
                row = row.rstrip()
                if row.startswith(("FAIL:", "ERROR:")):
                    self.say(row, RED)
                elif re.search(r"^\s*(?:.*:\d+:\s+)?[A-Za-z]*Warning:|^WARNING\b", row, re.IGNORECASE):
                    warnings += 1
                    self.say(row, AMBER)
                elif row.startswith("test_") and " ... " in row:
                    self.say(row, DIM)
                keep.append(row)
            process.wait(timeout=TEST_TIMEOUT)
        finally:
            timeout.cancel()
            with self.lock:
                self.process = None
        elapsed = time.monotonic() - started
        if expired.is_set():
            self.say(f"The test run timed out after {elapsed:.0f}s.", RED)
            return "failed"
        summary = [row for row in keep if row.startswith(("Ran ", "OK", "FAILED"))]
        failed = process.returncode != 0
        if not summary:
            self.say(f"The test run stopped after {elapsed:.0f}s (exit {process.returncode}).",
                     RED if failed else AMBER)
            return "failed" if failed else "warning"
        for row in summary:
            colour = TEXT
            if row.startswith("FAILED"):
                colour = RED
            elif row.startswith("OK"):
                colour = AMBER if warnings else GREEN
            self.say(row, colour)
        if failed:
            return "failed"
        if warnings:
            self.say(f"Passed with {warnings} warning{'s' if warnings != 1 else ''}.", AMBER)
            return "warning"
        return "passed"

    # Modules -----------------------------------------------------------------------------------

    def module(self, args):
        if args[:1] == ["preview"]:
            return self.preview(args[1:])
        if not args or args[0] not in ("list", "check", "new"):
            self.complain("Use: module list, module check [name ...], module new <name> or module preview <name>.")
            return
        from management import cli

        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            try:
                cli.main(["module", *args], out)
            except SystemExit:
                pass
        for row in out.getvalue().splitlines():
            self.say(row, RED if row.startswith(("✗", "error")) else TEXT)

    def modules(self, args):
        self.module(["list"])

    def preview(self, args):
        from management import cli
        from management.embed_preview import problems, render, summary

        if not args:
            self.complain("Use: preview <module>. Type modules to list them.")
            return
        module = next((m for m in cli.registry().modules if m.name == args[0]), None)
        if module is None:
            self.complain(f"No module called {args[0]}. Type modules to list them.")
            return
        built = cli.build_previews(module)
        if isinstance(built, Exception):
            self.complain(f"{module.name}'s previews fail: {type(built).__name__}: {built}", RED)
            return
        if not built:
            self.say(f"{module.name} has no previews yet.", DIM)
            return
        width = max(40, min(100, self.host.width() - 4))
        for label, embed in built:
            self.say("")
            self.say(label, f"bold {PURPLE}")
            for row in render(embed, width=width, colour=True):
                self.say(Text.from_ansi(row))
            self.say(f"  {summary(embed)}", RED if problems(embed) else DIM)

    # Control centre ----------------------------------------------------------------------------

    def help(self, args):
        if args:
            command = self.resolve(args[0])
            if command is None:
                self.complain(f"No command called {args[0]}.")
                return
            self.say(command.usage or command.name, f"bold {PURPLE}")
            self.say(f"  {command.summary}")
            if command.aliases:
                self.say(f"  Also: {', '.join(command.aliases)}", DIM)
            return
        groups = {}
        for command in self.commands.values():
            groups.setdefault(command.group, []).append(command)
        for group in ("Bots", "Releases", "Modules", "Shell", "After a |", "Control centre"):
            if group not in groups:
                continue
            self.say(group, f"bold {TEXT}")
            for command in groups[group]:
                row = Text(f"  {command.name:<13}", style=PURPLE)
                row.append(command.summary, style=DIM)
                self.say(row)
        self.say("Commands go to the bot the eye is on; add @beta or @production to choose. Tab completes. "
                 "Type man <command> for examples.", DIM)

    def show_history(self, args):
        for number, line in enumerate(self.history[-30:], max(1, len(self.history) - 29)):
            self.say(f"{number:>4}  {line}", DIM)

    def recordings(self, args):
        from management.control_centre.replay import folder

        files = sorted(folder(self.runtime).glob("*.jsonl"), reverse=True)[:15]
        if not files:
            self.say("No recordings yet. Type record start in the control centre.", DIM)
            return
        for path in files:
            self.say(f"{path.name}  {size(path.stat().st_size)}")
        self.say("Play one: scripts\\control-centre.bat --replay <name>", DIM)

    def eye(self, args):
        from .eye_preferences import THEMES, load_theme, save_theme, select_theme

        host_theme = getattr(self.host, "eye_theme", None)
        current = host_theme(None) if host_theme else load_theme()
        if args not in ([], ["theme"], ["themes"]) and args[0] != "theme" or not args:
            self.eye_scene(args, current)
            return
        if args == ["themes"]:
            self.say("Eye themes · " + " · ".join(name.title() + (" (selected)" if current == name else "") for name in THEMES))
            return
        if args == ["theme"]:
            self.say(f"Eye theme · {current.title()}")
            return
        if len(args) != 2 or args[0] != "theme":
            self.say("Use `eye themes` or `eye theme <name|random|reset>`.", AMBER)
            return
        try:
            name = select_theme(args[1], current)
            if host_theme:
                host_theme(name)
            else:
                save_theme(name)
        except ValueError as error:
            self.say(str(error), AMBER)
            return
        except OSError:
            self.say("Could not save the eye theme.", RED)
            return
        self.say(f"Eye theme · {name.title()}")

    def eye_scene(self, args, theme):
        """The eye's form, background and named looks: everything but its colour theme."""
        from random import choice

        from .eye_preferences import KINDS, LOOKS, THEMES, load_scene, save_scene, save_theme, select

        host_scene, host_theme = getattr(self.host, "eye_scene", None), getattr(self.host, "eye_theme", None)
        scene = dict(zip(("form", "background"), host_scene() if host_scene else load_scene()))
        look = (theme, scene["form"], scene["background"])

        def listing(title, names, current):
            self.say(f"{title} · " + " · ".join(name.title() + (" (selected)" if name == current else "") for name in names))
        if not args:
            named = next((name.title() for name, parts in LOOKS.items() if parts == look), None)
            self.say("Eye · " + (f"{named} · " if named else "") + " · ".join(part.title() for part in look))
            self.say("Change it with eye look, theme, form or background. Add an s to list them, such as eye forms.", DIM)
            return
        kind = args[0]
        if args == ["looks"]:
            listing("Eye looks", LOOKS, next((name for name, parts in LOOKS.items() if parts == look), None))
            return
        if len(args) == 1 and kind.removesuffix("s") in KINDS:
            kind = kind.removesuffix("s")
            listing(f"Eye {kind}s", KINDS[kind], scene[kind])
            return
        try:
            if args == ["random"]:
                new = (choice(THEMES), select("form", "random", look[1]), select("background", "random", look[2]))
            elif args == ["reset"]:
                new = LOOKS["actualic"]
            elif len(args) == 2 and kind == "look":
                name = args[1].casefold()
                if name == "random":
                    name = choice([other for other, parts in LOOKS.items() if parts != look])
                if name not in LOOKS:
                    raise ValueError(f"Unknown eye look {name!r}. Run `eye looks` to see the options.")
                new = LOOKS[name]
            elif len(args) == 2 and kind in KINDS:
                scene[kind] = select(kind, args[1], scene[kind])
                new = (theme, scene["form"], scene["background"])
            else:
                self.say("Use `eye look`, `eye theme`, `eye form` or `eye background` with a name, or `eye random`.", AMBER)
                return
            if new[0] != theme:
                (host_theme or save_theme)(new[0])
            if host_scene:
                host_scene(*new[1:])
            else:
                save_scene(*new[1:])
        except ValueError as error:
            self.say(str(error), AMBER)
            return
        except OSError:
            self.say("Could not save the eye.", RED)
            return
        self.say("Eye · " + " · ".join(part.title() for part in new))

    def _builtins(self):
        add = self.add
        self.add_language(Command)
        self.add_jobs(Command)
        self.add_packages(Command)
        self.add_readings(Command)
        add(Command("eye", "Change the eye: its look, theme, form and background", self.eye,
                    "eye [look|theme|form|background] [name|random|reset] | eye looks | eye random", "Control centre",
                    words=("themes", "theme", "looks", "look", "forms", "form", "backgrounds", "background", "random", "reset")))
        add(Command("status", "Every bot's state, release, uptime and resources", self.status, "status [@bot|all]"))
        add(Command("logs", "Recent log lines; filter by level, bot or words", self.logs,
                    "logs [count] [warnings|errors|incidents] [@bot] [words]", words=(*LEVELS, "incidents")))
        add(Command("errors", "Warnings and errors so far, grouped by command or message", self.errors,
                    "errors [@bot]"))
        add(Command("use", "Point the eye and commands at a bot", self.use, "use <bot>", aliases=("focus",),
                    words=tuple(self.backend.instances)))
        add(Command("diff", "What a release would change compared with the live version", self.diff,
                    "diff [@bot|version]", "Releases"))
        add(Command("notes", "The release notes members will see", self.notes, "notes", "Releases"))
        add(Command("doctor", "Check this machine's setup, with fixes", self.doctor, "doctor", "Releases"))
        add(Command("tests", "Run the test suite on this PC (or named test files)", self.tests,
                    "tests [test_file ...]", "Releases"))
        add(Command("changes", "Uncommitted changes in this checkout", self.changes, "changes", "Releases"))
        add(Command("commits", "Recent commits", self.commits, "commits [count]", "Releases"))
        add(Command("modules", "Every module and whether it loads here", self.modules, "modules", "Modules"))
        add(Command("module", "List, check, create or preview modules", self.module,
                    "module list|check|new|preview ...", "Modules", words=("list", "check", "new", "preview")))
        add(Command("preview", "Draw a module's sample embeds", self.preview, "preview <module>", "Modules"))
        add(Command("record", "Record what the control centre shows, to replay later",
                    lambda args: self.say(self.host.record(args[0] if args else "status")),
                    "record start|stop|status", "Control centre", words=("start", "stop", "status")))
        add(Command("recordings", "List saved recordings", self.recordings, "recordings", "Control centre"))
        add(Command("alerts", "Desktop notifications when a bot needs attention",
                    lambda args: self.say(self.host.alerts(args[0] if args else "status")),
                    "alerts on|off|status|test", "Control centre", words=("on", "off", "status", "test")))
        add(Command("sign", "Forget this PC, so the next start asks for a password", self.sign_out, "sign out",
                    "Control centre", words=("out",)))
        add(Command("chat", "Open the chat", lambda args: self.open_page("chat"), "chat", "Control centre"))
        add(Command("settings", "Open the settings page", lambda args: self.open_page("settings"), "settings",
                    "Control centre", aliases=("preferences",)))
        add(Command("history", "Commands typed this session", self.show_history, "history", "Control centre"))
        add(Command("clear", "Clear the shell", lambda args: self.host.clear(), "clear", "Control centre",
                    aliases=("cls",)))
        add(Command("help", "List commands, or explain one", self.help, "help [command]", "Control centre",
                    aliases=("?",)))
        add(Command("exit", "Close the shell", lambda args: self.host.close(), "exit", "Control centre",
                    aliases=("quit",)))


    def open_page(self, page):
        opener = getattr(self.host, "open_page", None)
        if opener is None:
            self.say(f"The {page} page needs the full Control Centre, not the line shell.", AMBER)
            return
        self.say(opener(page))

    def sign_out(self, args):
        if args[:1] != ["out"]:
            self.say("Usage: sign out", AMBER)
            return
        forget = getattr(self.host, "sign_out", None)
        self.say(forget() if forget else "There's no sign-in here, so there's nothing to forget.")


# Plain shell -------------------------------------------------------------------------------------


class ReplHost:
    """For the line-based shell: asks for confirmation words with input() and runs actions in place."""

    def __init__(self, backend, console, ask=input, interactive=True):
        self.backend = backend
        self.console = console
        self.ask = ask
        self.interactive = interactive
        self.current = backend.instances[0]
        self.snaps = {}
        self.history = deque(maxlen=500)
        self.open = True
        self.ops = backend.actions()

    def write(self, renderable):
        self.console.print(renderable, highlight=False, soft_wrap=True)

    def actions(self):
        return self.ops

    def refresh(self):
        try:
            self.snaps = self.backend.snapshots()
        except Exception as error:
            self.write(Text(f"Status check failed ({type(error).__name__}).", style=AMBER))

    def snapshot(self, name):
        if not self.snaps:
            self.refresh()
        snap = self.snaps.get(name)
        decorate = getattr(self.backend, "action_status", None)
        return decorate(snap) if decorate and snap is not None else snap

    def selected(self):
        return self.current

    def select(self, name):
        self.current = name

    def log_lines(self):
        try:
            self.history.extend(self.backend.logs())
        except Exception as error:
            self.write(Text(f"Log check failed ({type(error).__name__}).", style=AMBER))
        return list(self.history)

    def width(self):
        return self.console.width

    def script_action(self, action, instance):
        self.worked = True
        self.write(Text(self.start_action(action, instance), style=DIM))
        return self.worked

    def start_action(self, action, instance):
        if action.needs_confirm(instance):
            if not self.interactive:
                return f"{action.label} needs {action.confirm} typed by a person. Run it in the shell or the control centre."
            for line in (action.details(instance) if action.details else []):
                self.write(Text(line, style=DIM))
            if action.warning:
                self.write(Text(action.warning, style=DIM))
            answer = self.ask(f"Type {action.confirm} to {action.label.lower()} {instance}, or press Enter to cancel > ")
            if answer.strip() != action.confirm:
                return f"{action.label} cancelled; nothing changed."
        self.write(Text(f"{action.label} · {instance}…", style=DIM))
        try:
            result = action.run(instance, lambda line: self.write(Text(str(line), style=DIM)))
        except Back:
            return f"{action.label}: back without changes."
        except (Exception, SystemExit) as error:
            self.worked = False
            return failure_message(action.label, error)
        self.snaps = {}
        return result or f"{action.label} finished."

    def record(self, mode):
        return "Recording works in the control centre, where the screen is drawn."

    def alerts(self, mode):
        return "Alerts work in the control centre, which keeps watching while it's open."

    def clear(self):
        self.console.clear()

    def close(self):
        self.open = False


def repl(backend, commands=None, console=None, ask=input, interactive=None):
    """Run commands from a list, or read them until exit. Returns 0."""
    from rich.console import Console

    console = console or Console(highlight=False)
    # Scripted commands never answer a confirmation, whatever stdin is: Windows reports NUL as a terminal.
    if interactive is None:
        interactive = commands is None and sys.stdin.isatty()
    host = ReplHost(backend, console, ask, interactive)
    shell = Shell(backend, host)
    if commands is not None:
        for line in commands:
            shell.execute(line)
        shell.wait_for_jobs()
        return 0
    console.print(Text(f"Actualic shell · {backend.title}. Type help for commands, exit to leave.", style=DIM))
    shell.execute("status")
    while host.open:
        try:
            line = ask(f"{host.current if shell.cwd == '/' else shell.cwd} > ")
        except EOFError:
            break
        except KeyboardInterrupt:
            console.print()
            continue
        shell.execute(line)
    shell.stop_jobs()
    return 0


def split_commands(text):
    """'status; logs 5' -> ['status', 'logs 5'], keeping semicolons inside quotes."""
    out, current, quote = [], [], None
    for char in text:
        if quote:
            quote = None if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == ";":
            out.append("".join(current))
            current = []
            continue
        current.append(char)
    out.append("".join(current))
    return [part.strip() for part in out if part.strip()]


__all__ = ["Command", "LogLine", "ReplHost", "Shell", "repl", "split_commands"]
