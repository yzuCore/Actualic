"""The Museum's engine: old versions of the bot, read from folders, ZIP files and Git tags.

Nothing here runs, imports or unpacks an old version. Files are read in memory, only known source types
are listed, databases and settings files are only counted, and anything in the source that looks like a
token, password, email address or webhook is blanked before it is shown.
"""

import ast
from dataclasses import dataclass, field
from datetime import date, datetime
import functools
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

SOURCE = {".py", ".js", ".ts", ".css", ".html", ".md", ".bat", ".ps1", ".java"}
SKIP = {"runtime", "legacy", "node_modules", ".git", ".venv", "venv", "__pycache__", "site-packages",
        "actualic_backups", "backups", ".vscode", ".idea", "release notes"}
MAINS = ("bot.py", "corgi.py", "main.py")
PACKAGES = ("community", "core", "database", "lastfm", "moderation", "security", "utilities")
PRIVATE = re.compile(r"(^|/)\.env[^/]*$|\.(db|sqlite3?|pem|key|p12|pfx|log)(-wal|-shm|-journal)?$"
                     r"|(^|/)(runtime|legacy|backups|actualic_backups)/|\.json$", re.I)
PUBLIC_JSON = re.compile(r"(^|/)(release_notes|package|package-lock|settings|launch)\.json$", re.I)
MAX_FILE = 2 * 1024 * 1024
MAX_TOTAL = 64 * 1024 * 1024
MAX_ENTRIES = 20_000
HIDDEN = "[hidden]"
SECRETS = (
    re.compile(r"https?://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/[^\s\"']+", re.I),
    re.compile(r"\b[\w-]{23,30}\.[\w-]{6,7}\.[\w-]{27,}\b"),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]*\w\b"),
    re.compile(r"(?<=://)[^/\s:@\"']+:[^/\s@\"']+(?=@)"),
    # A named secret given a literal value, such as TOKEN = "…" or "password": "…".
    re.compile(r"(?i)(?<![a-z])(?:\w*(?:token|secret|passw(?:or)?d|api_?key|apikey)\w*)[\"']?\s*[:=]\s*[\"']"
               r"(?P<value>[^\"'\s]{6,})(?=[\"'])"),
    # Any other long run of letters and digits in quotes.
    re.compile(r"[\"'](?P<value>(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[\w-]{28,})(?=[\"'])"),
)


def redact(text):
    """Blank out anything that looks like a credential or an email address."""
    def blank(match):
        if "value" not in match.re.groupindex:
            return HIDDEN
        start = match.start("value") - match.start()
        return match.group()[:start] + HIDDEN

    for pattern in SECRETS:
        text = pattern.sub(blank, text)
    return text


# Commands ----------------------------------------------------------------------------------------


COMMANDS = {"command", "group", "hybrid_command", "hybrid_group"}
PLAIN_OWNERS = {"bot", "client", "commands", "self", "tree", "app_commands", "app", "corgi"}


@functools.lru_cache(maxsize=4096)
def _commands(digest, source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return frozenset()
    found, names = set(), {}
    functions = [node for node in ast.walk(tree) if isinstance(node, (ast.AsyncFunctionDef, ast.FunctionDef))]
    for node in sorted(functions, key=lambda node: node.lineno):
        for decorator in node.decorator_list:
            if not isinstance(decorator, ast.Call):
                continue
            target = decorator.func
            kind = target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
            if kind not in COMMANDS and kind != "register":
                continue
            named = next((item.value for item in decorator.keywords if item.arg == "name"), None)
            if named is None and kind == "register" and decorator.args:
                named = decorator.args[0]
            if kind == "register" and named is None:
                continue
            name = named.value if isinstance(named, ast.Constant) and isinstance(named.value, str) else node.name
            owner = ast.unparse(target.value) if isinstance(target, ast.Attribute) else ""
            if kind in COMMANDS and owner and owner not in PLAIN_OWNERS and "." not in owner:
                name = f"{names.get(owner, owner)} {name}"
            names[node.name] = name
            found.add(name)
            break
    return frozenset(found)


def commands_in(data):
    """Names of the commands a Python file defines, found by reading it."""
    return _commands(hashlib.sha256(data).hexdigest(), data.decode("utf-8-sig", errors="replace"))


# Places old versions are kept --------------------------------------------------------------------


class ZipShelf:
    """A ZIP file, or a function that makes one's bytes. Members are read in memory, never unpacked."""

    def __init__(self, source):
        self.source = source

    def open(self):
        return zipfile.ZipFile(BytesIO(self.source()) if callable(self.source) else self.source)

    def entries(self):
        with self.open() as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ENTRIES:
                raise ValueError("This archive has too many files.")
            return [(info.filename.replace("\\", "/"), info.file_size, date(*info.date_time[:3]))
                    for info in infos if not info.is_dir()]

    def read(self, names):
        """Each file's bytes, stopping at the size limits whatever the archive claims."""
        found, total = {}, 0
        with self.open() as archive:
            wanted = {info.filename.replace("\\", "/"): info for info in archive.infolist()}
            for name in names:
                with archive.open(wanted[name]) as stream:
                    data = stream.read(MAX_FILE + 1)
                total += len(data)
                if total > MAX_TOTAL:
                    raise ValueError("This archive is too large to read.")
                if len(data) <= MAX_FILE:
                    found[name] = data
        return found


class FolderShelf:
    def __init__(self, folder):
        self.folder = Path(folder)

    def entries(self):
        found = []
        for base, folders, files in os.walk(self.folder):
            folders[:] = sorted(name for name in folders if name not in SKIP or PRIVATE.search(f"{name}/"))
            folders[:] = [name for name in folders if name not in {".git", ".venv", "node_modules"}]
            for name in files:
                path = Path(base, name)
                if path.is_symlink():
                    continue
                stat = path.stat()
                found.append((path.relative_to(self.folder).as_posix(), stat.st_size,
                              datetime.fromtimestamp(stat.st_mtime).date()))
                if len(found) > MAX_ENTRIES:
                    raise ValueError("This folder has too many files.")
        return found

    def read(self, names):
        found = {}
        for name in names:
            with (self.folder / name).open("rb") as stream:
                data = stream.read(MAX_FILE + 1)
            if len(data) <= MAX_FILE:
                found[name] = data
        return found


# Versions ----------------------------------------------------------------------------------------


@dataclass
class Version:
    title: str
    place: str  # where it was found, in words
    when: date
    main: str
    files: dict  # shown name -> line count
    commands: frozenset
    private: int  # files kept out of sight
    partial: bool
    digest: str
    shelf: object = None
    prefix: str = ""
    also: list = field(default_factory=list)  # other places holding the same source

    @property
    def lines(self):
        return sum(self.files.values())

    @property
    def python(self):
        return sum(name.endswith(".py") for name in self.files)

    def text(self, name):
        """One source file's text with credentials blanked."""
        if name not in self.files:
            raise ValueError("That file isn't on show.")
        data = self.shelf.read([self.prefix + name]).get(self.prefix + name)
        if data is None:
            raise ValueError("That file is too large to show.")
        return redact(data.decode("utf-8-sig", errors="replace"))


def shown(name):
    path = PurePosixPath(name)
    if set(path.parts[:-1]) & SKIP or PRIVATE.search(name):
        return False
    return path.suffix.lower() in SOURCE or re.fullmatch(r"requirements[\w-]*\.txt", path.name) is not None


def read_version(shelf, place, title=None):
    """Describe the version of the bot on a shelf, or None when there isn't one."""
    entries = shelf.entries()
    mains = [name for name, _, _ in entries
             if PurePosixPath(name).name in MAINS and not set(PurePosixPath(name).parts[:-1]) & SKIP]
    mains.sort(key=lambda name: (name.count("/"), MAINS.index(PurePosixPath(name).name), name))
    prefix = mains[0].rpartition("/")[0] if mains else ""
    prefix = prefix + "/" if prefix else ""
    inside = [(name[len(prefix):], size, when) for name, size, when in entries if name.startswith(prefix)]
    visible = [name for name, size, _ in inside if shown(name) and size <= MAX_FILE]
    python = [name for name in visible if name.endswith(".py")]
    if not python or not mains and len(python) < 10:
        return None
    contents = shelf.read([prefix + name for name in visible])
    commands, files, digest = set(), {}, hashlib.sha256()
    for name in sorted(visible):
        data = contents.get(prefix + name)
        if data is None:
            continue
        files[name] = data.count(b"\n") + (not data.endswith(b"\n") and bool(data))
        if name.endswith(".py"):
            digest.update(name.encode() + b"\0" + hashlib.sha256(data.replace(b"\r\n", b"\n")).digest())
            if not name.startswith("tests/"):
                commands |= commands_in(data)
    main = PurePosixPath(mains[0]).name if mains else ""
    notes = prefix + "config/release_notes.json"
    if title is None and any(name == notes and size <= MAX_FILE for name, size, _ in entries):
        try:
            version = json.loads(shelf.read([notes])[notes].decode("utf-8-sig")).get("version")
            title = version if isinstance(version, str) and re.fullmatch(r"[\w.-]{1,40}", version) else None
        except (ValueError, AttributeError, KeyError):
            pass
    start = contents.get(mains[0], b"").decode("utf-8-sig", errors="replace") if mains else ""
    # A save of only some files still has a bot.py, but the packages it imports are missing.
    missing = any(re.search(rf"^\s*(?:from|import) {name}\b", start, re.M)
                  and not any(item.startswith((f"{name}/", f"{name}.py")) for item in files) for name in PACKAGES)
    dated = {name: when for name, _, when in inside}
    return Version(
        title=title or ("Corgi" if main == "corgi.py" else "Early Actualic"), place=place,
        when=max(dated[name] for name in python), main=main, files=files, commands=frozenset(commands),
        private=sum(bool(PRIVATE.search(name)) and not PUBLIC_JSON.search(name) for name, _, _ in inside),
        partial=not mains or missing, digest=digest.hexdigest(), shelf=shelf, prefix=prefix,
    )


def git(root, *args):
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=True, timeout=60, **flags).stdout


def tagged(root):
    """(tag, shelf) for each version tag in this checkout."""
    try:
        tags = git(root, "tag", "--list", "v[0-9]*").decode().split()
    except (OSError, subprocess.SubprocessError):
        return []
    return [(tag, ZipShelf(functools.partial(git, root, "archive", "--format=zip", tag))) for tag in tags]


def shelves(root):
    """Everywhere near this checkout that might hold an old version: (place, shelf, title)."""
    found = [(f"Git tag {tag}", shelf, tag[1:]) for tag, shelf in tagged(root)]
    near = Path(root).resolve().parent
    try:
        around = sorted(near.iterdir())
    except OSError:
        return found
    folders = [item for item in around if item.is_dir() and not item.is_symlink()]
    for folder in folders:
        # Git checkouts are the present, not history; their releases are in the tags above.
        if not (folder / ".git").exists() and any((folder / main).is_file() for main in MAINS):
            found.append((folder.name, FolderShelf(folder), None))
    zips = [item for item in around if item.suffix.lower() == ".zip"]
    for folder in folders:
        if "checkpoint" not in folder.name.casefold() and not (folder / ".git").exists():
            zips += sorted(folder.glob("*.zip"))
    found += [(item.name, ZipShelf(item), None) for item in zips]
    return found


def collect(places, report=None):
    """Read every place, merge identical copies and sort oldest first. Returns (versions, unreadable)."""
    versions, unreadable = {}, []
    for number, (place, shelf, title) in enumerate(places, 1):
        if report:
            report(number, len(places), place)
        try:
            version = read_version(shelf, place, title)
        except (OSError, ValueError, RuntimeError, KeyError, NotImplementedError, EOFError,
                zipfile.BadZipFile, subprocess.SubprocessError):
            unreadable.append(place)
            continue
        if version is None:
            continue
        kept = versions.setdefault(version.digest, version)
        if kept is not version:
            kept.also.append(version.place)
            kept.when = min(kept.when, version.when)
    return sorted(versions.values(), key=lambda item: (item.when, version_key(item.title))), unreadable


def version_key(title):
    return tuple(int(part) for part in re.findall(r"\d+", title))


def previous(versions, version):
    """The last complete version before this one."""
    earlier = versions[:versions.index(version)]
    return next((item for item in reversed(earlier) if not item.partial), None)


def compare(old, new):
    """Commands and files that arrived or left between two versions."""
    return {
        "added": sorted(new.commands - old.commands), "removed": sorted(old.commands - new.commands),
        "files_added": sorted(new.files.keys() - old.files.keys()),
        "files_removed": sorted(old.files.keys() - new.files.keys()),
        "lines": new.lines - old.lines,
    }


def first_seen(versions, command):
    return next((version for version in versions if command in version.commands), None)
