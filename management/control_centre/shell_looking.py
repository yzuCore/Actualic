from __future__ import annotations

import json
import subprocess
from pathlib import Path

from rich.text import Text

from management.control_centre import looking
from management.control_centre.palette import DIM, PURPLE, TEXT
from management.control_centre.status import size

UNITS = {"production": "actualic-prod", "beta": "actualic-dev"}
TIMEOUT = 40
CELL = 32
PLACES = ("files", "databases")


def tidy(name):
    return "".join(char if char.isprintable() else " " for char in str(name)).strip()


def ask_vps(ssh, instance, request):
    command = (f'u=$(systemctl show {UNITS[instance]} -p User --value); d=$(systemctl show {UNITS[instance]} -p WorkingDirectory --value); '
               'cd / && exec sudo -n -u "$u" "$d/.venv/bin/python" -I -B - "$d"')
    script = f"REQUEST = {json.dumps(request)!r}\n" + Path(looking.__file__).read_text(encoding="utf-8")
    try:
        reply = ssh(command, data=script.encode(), timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise LookupError("The VPS didn't answer in time.") from None
    try:
        answer = json.loads(reply.stdout)
    except ValueError:
        raise LookupError("The VPS couldn't be reached. Try status.") from None
    if "refused" in answer:
        raise LookupError(answer["refused"])
    return answer["result"]


class Looking:
    def start_looking(self):
        self.inner = ""
        self.listed = {}

    def bot_path(self, path):
        parts = path.strip("/").split("/")
        if len(parts) >= 3 and parts[0] == "instances" and parts[1] in self.backend.instances and parts[2] in PLACES \
                and hasattr(self.backend, "look"):
            return parts[1], "/".join(parts[2:])
        return None

    def look(self, instance, do, path, **more):
        return self.backend.look(instance, {"do": do, "path": path, **more})

    def list_inside(self, path):
        bot, inner = self.bot_path(path)
        found = self.look(bot, "list", inner)
        if "file" in found:
            self.say(f"{inner.rpartition('/')[2]:<34} {size(found['file'])}")
        elif "columns" in found:
            self.lines(found["columns"])
            self.note(f"Columns. For the rows: cat {path}")
        elif "tables" in found:
            self.listed[path] = [name for name, _ in found["tables"]]
            for name, count in found["tables"]:
                self.say(f"{tidy(name):<34} {count:,} row{'s' * (count != 1)}")
        else:
            self.listed[path] = [name for name, _ in found["items"]]
            for name, length in found["items"]:
                self.say(f"{tidy(name):<34} {size(length) if length is not None else ''}".rstrip(), PURPLE if name.endswith("/") else TEXT)
            if not found["items"]:
                self.note("Nothing here.")

    def enter(self, path):
        bot, inner = self.bot_path(path)
        found = self.look(bot, "list", inner)
        if "file" in found:
            raise LookupError(f"{inner.rpartition('/')[2]} is a file. Read it with cat.")
        self.listed[path] = [name for name, _ in found.get("items") or found.get("tables") or ()]
        self.host.select(bot)
        self.in_bot, self.inner = True, inner

    def show_inside(self, path, start):
        bot, inner = self.bot_path(path)
        found = self.look(bot, "read", inner, start=max(0, start - 1))
        if "lines" in found:
            for line in found["lines"]:
                self.say("".join(char if char.isprintable() or char == "\t" else " " for char in line).expandtabs(4))
            last = max(0, start - 1) + len(found["lines"])
            if last < found["total"]:
                self.note(f"Lines {start:,} to {last:,} of {found['total']:,}. Carry on with: cat {path} {last + 1}")
            return
        self.table(found, start)
        if found["more"]:
            self.note(f"Carry on with: cat {path} {start + len(found['rows'])}")

    def table(self, found, start=1):
        rows = [[tidy(cell) for cell in row] for row in found["rows"]]
        if not rows:
            self.note("No rows.")
            return
        cut = [[cell if len(cell) <= CELL else cell[:CELL - 1] + "…" for cell in row] for row in (found["columns"], *rows)]
        widths = [max(len(row[place]) for row in cut) for place in range(len(cut[0]))]
        for number, row in enumerate(cut):
            line = "  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
            self.say(Text(line, style=TEXT if number else DIM))

    def find(self, args):
        path, words = self.cwd, list(args)
        if len(words) > 1 and self.bot_path(self.go_to(words[-1])):
            path = self.go_to(words.pop())
        if self.bot_path(path) is None:
            path = f"/instances/{self.host.selected()}/files"
        if not words or self.bot_path(path) is None:
            return self.complain("Use: find <words> [path], such as find radio files/community.")
        bot, inner = self.bot_path(path)
        found = self.look(bot, "find", inner, words=words)
        if "columns" in found:
            self.table(found)
            more = found["more"]
        else:
            for name, number, line in found["found"]:
                row = Text(name if not number else f"{name}:{number}", style=PURPLE)
                row.append(f"  {tidy(line)}" if number else "", style=TEXT)
                self.say(row)
            more = found["more"]
            if not found["found"]:
                self.note(f"Nothing in {inner} has {' '.join(words)}.")
        if more:
            self.note("There's more. Add another word to narrow it down.")

    def inside_names(self, last):
        folder, _, _ = last.rpartition("/")
        lead = f"{folder}/" if folder or last.startswith("/") else ""
        here = self.go_to(folder or ("/" if last.startswith("/") else "."))
        names = [f"{place}/" for place in PLACES] if here.removeprefix("/instances/") in self.backend.instances and \
            hasattr(self.backend, "look") else self.listed.get(here, ())
        return [lead + name for name in names]
