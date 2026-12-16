"""The shell's language: pipes, variables, aliases, $(...), saving to files, scripts and folders to move around.

    logs @beta | filter ERROR | count          errors > report.txt
    set TARGET=beta                            inspect $(instance current)
    alias st="status all"                      run maintenance.ash

Two rules keep this safe. Text that comes from a variable or $(...) is only ever a word, never read again
as a command, so a log line can't run anything. And a command that changes a bot runs on its own: it is
refused in a pipe, $(...) or a save, and one that needs a typed word (DEPLOY, STOP) is refused in scripts.
Saved files, scripts and aliases all live in one folder, runtime/shell.
"""

from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path

from rich.text import Text

from management.control_centre.palette import AMBER, DIM, PURPLE, TEXT
from management.control_centre.status import LABELS, classify, duration, health_note, meaning, size

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FILE_LIMIT = 1_000_000
SCRIPT_LINES = 200
DEPTH = 5
SPECIAL = " |;>$\"'\\"

EXAMPLES = {
    "logs": ("logs @beta | filter ERROR | count", "logs 100 warnings > warnings.txt"),
    "errors": ("errors > report.txt",),
    "set": ("set TARGET=beta", "logs @$TARGET"),
    "alias": ('alias st="status all"', "alias trouble='logs @$TARGET | filter ERROR'"),
    "cd": ("cd /instances/beta", "cd .."),
    "ls": ("ls", "ls /files"),
    "filter": ("logs | filter timeout", "logs | filter -v INFO"),
    "count": ("logs @beta | filter ERROR | count",),
    "inspect": ("inspect beta", "inspect $(instance current)"),
    "run": ("run maintenance.ash",),
    "cat": ("cat report.txt | head 20",),
    "deploy": ("deploy @beta",),
    "update": ("update @beta",),
    "diff": ("diff @production",),
    "tests": ("tests test_control_shell", "tests &"),
    "graph": ("graph", "graph ping @beta 6", "graph cpu 168"),
    "jobs": ("tests &", "jobs", "fg 1", "cancel 1"),
    "fg": ("fg", "fg 2"),
    "cancel": ("cancel 1",),
    "pkg": ("pkg install studio --stable", "pkg open studio", "pkg list"),
}


class ShellSyntax(ValueError):
    """A line that can't be read, with the reason in plain English."""


@dataclass
class Pipeline:
    stages: list = field(default_factory=lambda: [[]])  # each stage is a list of words
    target: list | None = None  # the word naming the file, for > and >>
    append: bool = False


def closing(line, start):
    """Where the $( that opens before start closes. Brackets inside quotes don't count."""
    depth, quote, at = 1, None, start
    while at < len(line):
        char = line[at]
        if char == "\\" and quote != "'":
            at += 1
        elif quote:
            quote = None if char == quote else quote
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if not depth:
                return at
        at += 1
    raise ShellSyntax("A $( isn't closed. Add ) to finish it.")


def dollar(line, at):
    """(part, next position) for what follows a $. A $ on its own is just a $."""
    if line.startswith("$(", at):
        end = closing(line, at + 2)
        return ("run", line[at + 2:end]), end + 1
    braces = line.startswith("${", at)
    found = NAME.match(line, at + 1 + braces)
    if braces:
        if not found or not line.startswith("}", found.end()):
            raise ShellSyntax("Write a variable as ${NAME}.")
        return ("var", found[0]), found.end() + 1
    return (("var", found[0]), found.end()) if found else (("text", "$"), at + 1)


def read_words(line):
    """Split a line into words and the operators | ; > >>. A word is a list of (kind, value) parts."""
    out, word, quote, at = [], None, None, 0

    def text(value):
        nonlocal word
        word = word or []
        if word and word[-1][0] == "text":
            word[-1] = ("text", word[-1][1] + value)
        else:
            word.append(("text", value))

    while at < len(line):
        char = line[at]
        if char == "\\" and quote != "'" and line[at + 1:at + 2] and line[at + 1] in SPECIAL:
            text(line[at + 1])
            at += 2
        elif quote and char == quote:
            quote = None
            at += 1
        elif not quote and char in "\"'":
            quote = char
            text("")
            at += 1
        elif char == "$" and quote != "'":
            part, at = dollar(line, at)
            if part[0] == "text":
                text(part[1])
            else:
                word = [*(word or []), part]
        elif not quote and (char.isspace() or char in "|;>"):
            if word is not None:
                out.append(word)
                word = None
            at += 1
            if char == ">" and line.startswith(">", at):
                char, at = ">>", at + 1
            if not char.isspace():
                out.append(char)
        else:
            text(char)
            at += 1
    if quote:
        raise ShellSyntax("Unbalanced quotes. Check the line and try again.")
    if word is not None:
        out.append(word)
    return out


def parse(line):
    """The pipelines in a line, separated by semicolons."""
    pipelines, current = [], Pipeline()

    def finish():
        if current.target == []:
            raise ShellSyntax("Say which file to save to, such as > report.txt.")
        if current.stages == [[]] and current.target is None:
            return
        if not all(current.stages):
            raise ShellSyntax("A command is missing next to | or >.")
        pipelines.append(current)

    for item in read_words(line):
        if item == ";":
            finish()
            current = Pipeline()
        elif current.target:
            raise ShellSyntax("Put > and the file name last.")
        elif current.target == []:
            if isinstance(item, str):
                raise ShellSyntax("Say which file to save to, such as > report.txt.")
            current.target = item
        elif item == "|":
            current.stages.append([])
        elif item in (">", ">>"):
            current.target, current.append = [], item == ">>"
        else:
            current.stages[-1].append(item)
    finish()
    return pipelines


class Language:
    """Runs lines for the shell. Shell adds the commands and the host."""

    def start_language(self):
        self.variables, self.buffers, self.in_bot, self.place = {}, [], False, "/"
        self.depth, self.scripts, self.failed, self.cancelled = 0, 0, False, False
        self.home = self.runtime / "shell"
        self.aliases = {}  # loaded once every command name is known

    # Output ------------------------------------------------------------------------------------

    def say(self, text="", style=TEXT):
        row = text if isinstance(text, Text) else Text(str(text), style=style)
        if self.buffers:
            self.buffers[-1].extend(row.split("\n") if "\n" in row.plain else [row])
        else:
            self.host.write(row)

    def note(self, text, style=DIM):
        """For the person reading, so it's never piped or saved."""
        self.host.write(text if isinstance(text, Text) else Text(str(text), style=style))

    def complain(self, text, style=AMBER):
        self.failed = True
        self.note(text, style)

    # Running -----------------------------------------------------------------------------------

    def execute(self, line):
        """Run a line. True if every part of it worked."""
        line = line.strip()
        if not line:
            return True
        if not self.scripts:
            self.history.append(line)
            self.cancelled = False
        return self.run_line(line)

    def run_line(self, line):
        if line.endswith(" &") and self.reads_cleanly(line[:-2]):
            return self.start_job(line[:-2].strip())
        try:
            pipelines = [self.with_aliases(pipeline) for pipeline in parse(line)]
        except ShellSyntax as error:
            self.complain(str(error))
            return False
        worked = True
        for pipeline in pipelines:
            worked = self.run_pipeline(pipeline) and worked
        return worked

    @staticmethod
    def reads_cleanly(line):
        """Whether a line is complete, so an & after it isn't inside quotes."""
        try:
            return bool(parse(line))
        except ShellSyntax:
            return False

    def with_aliases(self, pipeline):
        stages = []
        for stage in pipeline.stages:
            seen, before = set(), []
            while len(stage[0]) == 1 and stage[0][0][0] == "text" and stage[0][0][1] in self.aliases:
                name = stage[0][0][1]
                if name in seen:
                    raise ShellSyntax(f"The alias {name} refers to itself.")
                seen.add(name)
                body = parse(self.aliases[name])[0].stages
                before += body[:-1]
                stage = body[-1] + stage[1:]
            stages += [*before, stage]
        return Pipeline(stages, pipeline.target, pipeline.append)

    def expand(self, word):
        out = []
        for kind, value in word:
            if kind == "var":
                if value not in self.variables:
                    raise LookupError(f"{value} isn't set. Set it with set {value}=…")
                value = self.variables[value]
            elif kind == "run":
                value = self.capture(value)
            out.append(value)
        return "".join(out)

    def capture(self, line):
        """What a $(...) prints, on one line."""
        if self.depth >= DEPTH:
            raise LookupError("That has too many $( ) inside each other.")
        self.depth += 1
        self.buffers.append([])
        try:
            worked = self.run_line(line)
        finally:
            rows = self.buffers.pop()
            self.depth -= 1
        if not worked:
            raise LookupError(f"$({line}) didn't work, so nothing else was run.")
        return " ".join(row.plain.strip() for row in rows).strip()

    def run_pipeline(self, pipeline):
        try:
            stages = [[self.expand(word) for word in stage] for stage in pipeline.stages]
            target = self.file_path(self.expand(pipeline.target)) if pipeline.target else None
        except LookupError as error:
            self.complain(str(error))
            return False
        commands = []
        for at, words in enumerate(stages):
            command = self.resolve(words[0])
            if command is None:
                self.complain(f"No command called {words[0]}. Type help to list them.")
                return False
            if command.reads != (at > 0):
                self.complain(f"{command.name} works on another command's output. Try: logs | {command.name}"
                              if command.reads else f"{command.name} can't take input from |.")
                return False
            commands.append(command)
        rows = []
        for at, (command, words) in enumerate(zip(commands, stages)):
            keep = at < len(stages) - 1 or target is not None
            if keep:
                self.buffers.append([])
            try:
                worked = self.run_command(command, [words[1:], rows] if command.reads else [words[1:]])
            finally:
                rows = self.buffers.pop() if keep else []
            if not worked:
                return False
        return target is None or self.save(target, rows, pipeline.append)

    def save(self, path, rows, append):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a" if append else "w", encoding="utf-8", newline="\n") as file:
                file.writelines(row.plain.rstrip() + "\n" for row in rows)
        except OSError:
            self.complain(f"{path.name} couldn't be saved.")
            return False
        self.note(f"{'Added' if append else 'Saved'} {len(rows)} line{'s' if len(rows) != 1 else ''} to {path}")
        return True

    # Files and scripts ---------------------------------------------------------------------------

    def file_path(self, name):
        """A file in the shell's own folder. Nothing outside it can be read or written."""
        name = name.removeprefix("/files/")
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9 ._-]{0,79}", name) or name.endswith((".", " ")):
            raise LookupError(f"Use a plain file name, such as report.txt. Files are kept in {self.home}.")
        path = self.home / name
        if path.is_symlink() or path.is_dir():
            raise LookupError(f"{name} isn't an ordinary file.")
        return path

    def read_file(self, name):
        path = self.file_path(name)
        if not path.is_file():
            raise LookupError(f"There's no {path.name} in {self.home}.")
        if path.stat().st_size > FILE_LIMIT:
            raise LookupError(f"{path.name} is too big to open here.")
        return path.read_text(encoding="utf-8-sig", errors="replace").splitlines()

    def cat(self, args):
        if len(args) != 1:
            return self.complain("Use: cat <file>. Type ls /files to see them.")
        self.lines(self.read_file(args[0]))

    def run_script(self, args):
        if len(args) != 1:
            return self.complain(f"Use: run <script.ash>. Scripts are kept in {self.home}.")
        if not args[0].endswith(".ash"):
            return self.complain("Scripts end in .ash, such as maintenance.ash.")
        if self.scripts >= DEPTH:
            return self.complain("That has too many scripts inside each other.")
        steps = [(number, line.strip()) for number, line in enumerate(self.read_file(args[0]), 1)
                 if line.strip() and not line.strip().startswith("#")]
        if len(steps) > SCRIPT_LINES:
            return self.complain(f"A script can have up to {SCRIPT_LINES} commands.")
        self.scripts += 1
        try:
            for number, line in steps:
                if self.cancelled:
                    return self.complain(f"{args[0]} stopped before line {number}.")
                self.note(f"› {line}", PURPLE)
                if not self.run_line(line):
                    return self.complain(f"{args[0]} stopped at line {number}. The lines after it weren't run.")
        finally:
            self.scripts -= 1

    # Variables and aliases -------------------------------------------------------------------------

    def set_variable(self, args):
        if not args:
            for name, value in sorted(self.variables.items()):
                self.say(f"{name}={value}")
            if not self.variables:
                self.note("No variables yet. Try: set TARGET=beta")
            return
        name, equals, value = " ".join(args).partition("=")
        if not equals or not NAME.fullmatch(name):
            return self.complain("Use: set NAME=value. Names use letters, numbers and _.")
        self.variables[name] = value[:2000]

    def unset(self, args):
        for name in args:
            if self.variables.pop(name, None) is None:
                self.complain(f"{name} isn't set.")

    @property
    def alias_file(self):
        return self.home / ".aliases.json"

    def load_aliases(self):
        try:
            saved = json.loads(self.alias_file.read_text(encoding="utf-8"))
            return {name: line for name, line in saved.items() if isinstance(line, str) and self.alias_problem(name, line) is None}
        except (OSError, ValueError, AttributeError):
            return {}

    def alias_problem(self, name, line):
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,30}", name):
            return "An alias is a short name with letters, numbers, - and _."
        if name.lower() in self.names:
            return f"{name} is already a command, so it can't be an alias."
        try:
            found = parse(line)
        except ShellSyntax as error:
            return str(error)
        if len(found) != 1 or found[0].target is not None:
            return "An alias is one command, or several joined with |. Use a script for more."
        return None

    def save_aliases(self):
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            self.alias_file.write_text(json.dumps(self.aliases, indent=2, sort_keys=True), encoding="utf-8")
        except OSError:
            self.complain("The alias works now but couldn't be saved for next time.")

    def alias(self, args):
        if not args:
            for name, line in sorted(self.aliases.items()):
                self.say(f"{name} = {line}")
            if not self.aliases:
                self.note('No aliases yet. Try: alias st="status all"')
            return
        name, equals, line = " ".join(args).partition("=")
        if not equals:
            return self.complain('Use: alias name="command".')
        if problem := self.alias_problem(name, line):
            return self.complain(problem)
        self.aliases[name] = line
        self.save_aliases()
        self.note(f"{name} now runs: {line}")

    def unalias(self, args):
        if len(args) != 1 or self.aliases.pop(args[0], None) is None:
            return self.complain("Use: unalias <name>. Type alias to list them.")
        self.save_aliases()

    # Working on another command's output ---------------------------------------------------------

    def filter_rows(self, args, rows):
        hide = args[:1] == ["-v"]
        words = [word.lower() for word in args[hide:]]
        if not words:
            return self.complain("Use: filter <words>, or filter -v <words> to hide them.")
        for row in rows:
            if all(word in row.plain.lower() for word in words) != hide:
                self.say(row)

    def count_rows(self, args, rows):
        self.say(str(len(rows)))

    def some_rows(self, args, rows, last=False):
        if args and not args[0].isdigit():
            return self.complain("Use a number of lines, such as 10.")
        count = int(args[0]) if args else 10
        for row in (rows[max(0, len(rows) - count):] if last else rows[:count]):
            self.say(row)

    def sort_rows(self, args, rows):
        for row in sorted(rows, key=lambda row: row.plain.lower(), reverse=args[:1] == ["-r"]):
            self.say(row)

    def unique_rows(self, args, rows):
        seen = set()
        for row in rows:
            if row.plain not in seen:
                seen.add(row.plain)
                self.say(row)

    # Places ------------------------------------------------------------------------------------

    @property
    def cwd(self):
        # The eye can be moved with a key too, so a bot's folder always names the bot it's really on.
        return f"/instances/{self.host.selected()}" if self.in_bot else self.place

    def go_to(self, path):
        return posixpath.normpath(posixpath.join(self.cwd, path)).replace("//", "/")

    def cd(self, args):
        path = self.go_to(args[0] if args else "/")
        bot = path.removeprefix("/instances/")
        if bot in self.backend.instances and path != bot:
            self.host.select(bot)
            self.in_bot = True
        elif path in ("/", "/instances", "/modules", "/files", "/recordings"):
            self.in_bot, self.place = False, path
        else:
            return self.complain(f"There's no folder called {path}. Type ls / to look around.")
        self.note(self.cwd)

    def ls(self, args):
        path = self.go_to(args[0] if args else ".")
        if path == "/":
            self.lines(["instances/", "modules/", "files/", "recordings/"], PURPLE)
        elif path == "/instances":
            for name in self.backend.instances:
                snap = self.host.snapshot(name)
                self.say(f"{name + '/':<13} {LABELS[classify(snap)][0] if snap else 'no reading yet'}")
        elif path.removeprefix("/instances/") in self.backend.instances and path.startswith("/instances/"):
            bot = path.removeprefix("/instances/")
            self.lines(["status", "logs", "errors", "diff", "inspect",
                        *(name for name, action in self.actions.items() if bot in action.instances)])
        elif path == "/modules":
            self.lines(self.module_names())
        elif path == "/files":
            files = [file for file in sorted(self.home.glob("*")) if file.is_file() and not file.name.startswith(".")]
            for file in files:
                self.say(f"{file.name:<28} {size(file.stat().st_size)}")
            if not files:
                self.note("No files yet. Save one with: errors > report.txt")
        elif path == "/recordings":
            self.recordings([])
        else:
            self.complain(f"There's nothing at {path}. Type ls / to look around.")

    def instance(self, args):
        if args in ([], ["current"]):
            self.say(self.host.selected())
        elif args == ["list"]:
            self.lines(self.backend.instances)
        else:
            self.complain("Use: instance current or instance list.")

    def inspect(self, args):
        name, rest = self.target(args)
        if rest:
            return self.complain(f"No bot called {rest[0]}. Bots: {', '.join(self.backend.instances)}.")
        self.host.refresh()
        snap = self.host.snapshot(name)
        if snap is None:
            return self.complain(f"{name} has no reading yet.")
        mood = classify(snap)
        facts = {"bot": name, "state": LABELS[mood][0], "meaning": meaning(snap, mood), "release": snap.version or "-",
                 "uptime": duration(snap.uptime), "memory": size(snap.memory_bytes),
                 "ping": f"{snap.latency_ms:.0f} ms" if snap.latency_ms is not None else "-",
                 "cpu": f"{snap.cpu_percent:.1f}%" if snap.cpu_percent is not None else "-",
                 "maintenance": "on" if snap.maintenance else "off", "attention": health_note(snap) or "none"}
        for label, value in facts.items():
            row = Text(f"{label:<12} ", style=DIM)
            row.append(str(value), style=TEXT)
            self.say(row)

    def man(self, args):
        command = self.resolve(args[0]) if args else None
        if command is None:
            return self.complain(f"No manual for {args[0]}." if args else "Use: man <command>, such as man deploy.")
        self.help([command.name])
        action = self.actions.get(command.name)
        if action is not None:
            where = ", ".join(action.instances)
            self.say(f"  Works on: {where}", DIM)
            if action.confirm:
                self.say(f"  Asks you to type {action.confirm}" + (f" on {', '.join(action.confirm_on)}" if action.confirm_on else "")
                         + " first. Scripts and pipes can't answer that.", DIM)
        examples = [*EXAMPLES.get(args[0], ()), *(() if args[0] == command.name else EXAMPLES.get(command.name, ()))]
        for number, example in enumerate(examples):
            self.say(f"  {'Try:' if not number else '    '} {example}", DIM)

    def echo(self, args):
        self.say(" ".join(args))

    def places(self, last):
        """Paths that complete a partly typed one, for Tab."""
        known = ["/", "/instances", "/modules", "/files", "/recordings",
                 *(f"/instances/{name}" for name in self.backend.instances)]
        return [path for path in known if path.startswith(last)]

    def file_names(self, ending=""):
        return [file.name for file in self.home.glob("*") if file.is_file() and not file.name.startswith(".")
                and file.name.endswith(ending)]

    def add_language(self, Command):
        add = self.add
        for name, summary, run, usage, aliases in (
            ("cd", "Move to a folder; a bot's folder also selects that bot", self.cd, "cd <path>", ()),
            ("ls", "List what's in a folder", self.ls, "ls [path]", ("dir",)),
            ("pwd", "Show the folder you're in", lambda args: self.say(self.cwd), "pwd", ()),
            ("instance", "Name the selected bot, or list them all", self.instance, "instance current|list", ()),
            ("inspect", "One bot's details, a line each", self.inspect, "inspect [bot]", ()),
            ("set", "Save a value to use later as $NAME", self.set_variable, "set NAME=value", ("vars",)),
            ("unset", "Forget a variable", self.unset, "unset NAME", ()),
            ("alias", "Give a command a short name, kept for next time", self.alias, 'alias name="command"', ()),
            ("unalias", "Remove an alias", self.unalias, "unalias <name>", ()),
            ("echo", "Print some text", self.echo, "echo <text>", ()),
            ("cat", "Show a saved file", self.cat, "cat <file>", ()),
            ("run", "Run a script of commands; it stops at the first one that fails", self.run_script, "run <script.ash>", ()),
            ("man", "How to use a command, with examples", self.man, "man <command>", ()),
        ):
            add(Command(name, summary, run, usage, "Shell", aliases,
                        {"instance": ("current", "list")}.get(name, ())))
        for name, summary, run, usage in (
            ("filter", "Keep lines with every word; -v hides them instead", self.filter_rows, "… | filter [-v] <words>"),
            ("count", "How many lines there are", self.count_rows, "… | count"),
            ("head", "The first lines", self.some_rows, "… | head [number]"),
            ("tail", "The last lines", lambda args, rows: self.some_rows(args, rows, last=True), "… | tail [number]"),
            ("sort", "Put lines in order; -r reverses it", self.sort_rows, "… | sort [-r]"),
            ("unique", "Drop repeated lines", self.unique_rows, "… | unique"),
        ):
            add(Command(name, summary, run, usage, "After a |", reads=True))


__all__ = ["Language", "Path", "Pipeline", "ShellSyntax", "parse"]
