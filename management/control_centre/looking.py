import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

HIDDEN = "hidden"
BIG = 2_000_000
PAGE = 300
ROWS = 40
FOUND = 100
WIDEST = 120
PATIENCE = 12
SKIPPED = {"runtime", "backups", "sessions", "__pycache__", "node_modules"}
SECRET_FILE = re.compile(r"\.(key|pem|p12|pfx|log|zip|gz|db|sqlite3?)(-wal|-shm)?$|\.local\.json$|^application\.yml$|secret|token", re.I)
SECRET_NAME = re.compile(r"token|secret|password|passwd|session|credential|protected|cookie|api_?key|webhook_?url|(^|_)ip(_|$)", re.I)
PRIVATE_COLUMN = re.compile(r"^(content|sealed|evidence)$", re.I)
PRIVATE_KIND = re.compile(r"session|token|secret|auth|confession|transcript", re.I)
WRITER = {"value", "payload", "data", "actor", "author", "member"}


def refuse(text):
    raise LookupError(text)


def shown(name):
    return not (name.startswith(".") or name in SKIPPED or SECRET_FILE.search(name))


def inside(root, path):
    parts = [part for part in path.split("/") if part]
    found = root.joinpath(*parts)
    if any(part == ".." or "\\" in part or ":" in part or not shown(part) for part in parts) or not found.exists() \
            or not found.resolve().is_relative_to(root.resolve()):
        refuse(f"There's no {path or 'folder'} here, or it's private.")
    return found


def text_of(path):
    if path.stat().st_size > BIG:
        refuse(f"{path.name} is too big to open here.")
    data = path.read_bytes()
    if b"\0" in data[:4096]:
        refuse(f"{path.name} isn't text.")
    return data.decode("utf-8-sig", "replace").splitlines()


def databases(runtime):
    found = {}
    for base, folders, files in os.walk(runtime):
        folders[:] = [name for name in folders if not name.startswith(".") and "backup" not in name.lower()]
        for name in files:
            path = Path(base) / name
            try:
                with open(path, "rb") as file:
                    if file.read(16).startswith(b"SQLite format 3"):
                        found[path.name if path.name not in found else path.relative_to(runtime).as_posix().replace("/", "-")] = path
            except OSError:
                continue
    return found


def opened(runtime, name):
    path = databases(runtime).get(name) or refuse(f"There's no database called {name}.")
    base = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    base.execute("PRAGMA query_only = ON")
    until = time.monotonic() + PATIENCE
    base.set_progress_handler(lambda: time.monotonic() > until, 10000)
    return base


def tables(base):
    return [name for (name,) in base.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]


def quoted(name):
    return '"' + name.replace('"', '""') + '"'


def without_secrets(value):
    if isinstance(value, dict):
        return {key: HIDDEN if SECRET_NAME.search(key) or PRIVATE_COLUMN.search(key) else without_secrets(item)
                for key, item in value.items()}
    return [without_secrets(item) for item in value] if isinstance(value, list) else value


def safe_row(columns, row):
    labels = [str(value) for name, value in zip(columns, row) if name in ("collection", "kind", "record_key", "name", "key")]
    private = any(PRIVATE_KIND.search(label) for label in labels)
    cells = []
    for name, value in zip(columns, row):
        if SECRET_NAME.search(name) or PRIVATE_COLUMN.search(name) or (private and name.lower() in WRITER):
            cells.append(HIDDEN)
        elif value is None:
            cells.append("")
        elif isinstance(value, bytes):
            cells.append(f"({len(value):,} bytes)")
        else:
            text = str(value)
            if text[:1] in "{[":
                try:
                    text = json.dumps(without_secrets(json.loads(text)), ensure_ascii=False)
                except ValueError:
                    text = HIDDEN if SECRET_NAME.search(text) else text
            cells.append(text)
    return cells


def rows(base, table, words, start):
    if table not in tables(base):
        refuse(f"There's no table called {table}.")
    asked = f"SELECT * FROM {quoted(table)}"
    try:
        found = base.execute(asked + " ORDER BY rowid DESC")
    except sqlite3.OperationalError:
        found = base.execute(asked)
    columns, kept, seen = [column[0] for column in found.description], [], 0
    for row in found:
        cells = safe_row(columns, row)
        text = " ".join(cell for cell in cells if cell != HIDDEN).lower()
        if all(word in text for word in words):
            seen += 1
            if seen > start + ROWS:
                return columns, kept, True
            if seen > start:
                kept.append([cell if len(cell) <= WIDEST else cell[:WIDEST - 1] + "…" for cell in cells])
    return columns, kept, False


def search(folder, root, words):
    found, until = [], time.monotonic() + PATIENCE
    for base, folders, files in os.walk(folder):
        folders[:] = sorted(name for name in folders if shown(name))
        for name in sorted(filter(shown, files)):
            path = Path(base) / name
            where = path.relative_to(root).as_posix()
            if all(word in where.lower() for word in words):
                found.append([where, 0, ""])
            try:
                lines = text_of(path) if not path.is_symlink() else ()
            except (LookupError, OSError):
                lines = ()
            found += [[where, number, line.strip()[:WIDEST]] for number, line in enumerate(lines, 1)
                      if all(word in line.lower() for word in words)]
            if len(found) > FOUND or time.monotonic() > until:
                return {"found": found[:FOUND], "more": True}
    return {"found": found, "more": False}


def answer(root, runtime, request):
    kind, _, path = request["path"].partition("/")
    words, start = [word.lower() for word in request.get("words", ())], max(0, int(request.get("start", 0)))
    if kind == "files":
        place = inside(root, path)
        if request["do"] == "find":
            return search(place, root, words)
        if place.is_file():
            if request["do"] == "list":
                return {"file": place.stat().st_size}
            lines = text_of(place)
            return {"lines": lines[start:start + PAGE], "total": len(lines)}
        if request["do"] == "read":
            refuse(f"{path or 'That'} is a folder. Use ls to look in it.")
        inner = sorted((item for item in place.iterdir() if shown(item.name)), key=lambda item: (item.is_file(), item.name.lower()))
        return {"items": [[item.name + "/" * item.is_dir(), item.stat().st_size if item.is_file() else None] for item in inner]}
    if kind != "databases":
        refuse("Only files and databases can be looked through.")
    if not path:
        return {"items": [[name + "/", file.stat().st_size] for name, file in sorted(databases(runtime).items())]}
    name, _, table = path.strip("/").partition("/")
    base = opened(runtime, name)
    try:
        if not table:
            if request["do"] != "list":
                refuse("Pick a table. Use ls to see them.")
            return {"tables": [[one, base.execute(f"SELECT count(*) FROM {quoted(one)}").fetchone()[0]] for one in tables(base)]}
        columns, found, more = rows(base, table, words, start)
        return {"columns": columns, "rows": found, "more": more}
    except sqlite3.OperationalError as error:
        refuse("That took too long. Try fewer rows or another word." if "interrupted" in str(error)
               else "The database is busy. Try again in a moment.")
    finally:
        base.close()


if __name__ == "__main__":
    home = Path(sys.argv[1])
    try:
        print(json.dumps({"result": answer(home, home / "runtime", json.loads(REQUEST))}))  # noqa: F821
    except LookupError as problem:
        print(json.dumps({"refused": str(problem)}))
