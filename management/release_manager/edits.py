from __future__ import annotations

import difflib
import hashlib
import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from management.release_diff import MANIFEST, NOTES

TIMEOUT = 120
LARGEST = 4 * 1024 * 1024


def git(root, *args, data=None):
    result = subprocess.run(["git", *args], cwd=root, input=data, capture_output=True, timeout=TIMEOUT)
    if result.returncode:
        words = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"git {args[0]} failed: {words[-1] if words else 'no output'}")
    return result.stdout


def text_of(root, *args):
    return git(root, *args).decode("utf-8", "replace").strip()


def fold(data):
    return data.replace(b"\r\n", b"\n")


def has_ref(root, ref):
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], cwd=root,
                          capture_output=True, timeout=TIMEOUT).returncode == 0


def version_at(root, commit):
    try:
        return json.loads(git(root, "show", f"{commit}:{NOTES}").decode("utf-8-sig")).get("version")
    except (RuntimeError, ValueError, AttributeError):
        return None


def commit_of(root, version, remote="origin"):
    names = [f"refs/remotes/{remote}/main", f"refs/tags/v{version}"]
    for kind in ("release", "beta"):
        names += [f"refs/heads/{kind}/{version}", f"refs/remotes/{remote}/{kind}/{version}"]
    for name in names:
        if has_ref(root, name) and version_at(root, name) == version:
            return text_of(root, "rev-parse", f"{name}^{{commit}}")
    return None


def blobs(root, commit, names):
    names = sorted(names)
    reply = git(root, "cat-file", "--batch", data="".join(f"{commit}:{name}\n" for name in names).encode())
    out, at = {}, 0
    for name in names:
        end = reply.index(b"\n", at)
        header = reply[at:end].split()
        if header[-1] == b"missing":
            at = end + 1
            continue
        size = int(header[-1])
        out[name] = reply[end + 1:end + 1 + size]
        at = end + 1 + size + 1
    return out


def shipped(root, commit):
    names = git(root, "show", f"{commit}:{MANIFEST}").decode("utf-8-sig").splitlines()
    return {name.strip() for name in names if name.strip()} | {MANIFEST}


@dataclass(frozen=True)
class Edit:
    name: str
    old: bytes
    new: bytes

    @property
    def is_text(self):
        try:
            self.old.decode("utf-8"), self.new.decode("utf-8")
        except UnicodeDecodeError:
            return False
        return b"\0" not in self.old + self.new

    def lines(self, context=2):
        if not self.is_text:
            return [("@", "Not a text file, so there's nothing to show.")]
        old, new = (data.decode("utf-8").splitlines() for data in (self.old, self.new))
        rows = []
        for row in list(difflib.unified_diff(old, new, lineterm="", n=context))[2:]:
            if row.startswith("@@"):
                rows.append(("@", f"line {row.split('+')[1].split(',')[0].split(' ')[0]}"))
            else:
                rows.append((row[0], row[1:]))
        if not rows:
            rows.append(("@", "Only the end of the file changed."))
        return rows

    def changed(self):
        rows = self.lines(0)
        return [text for kind, text in rows if kind == "-"], [text for kind, text in rows if kind == "+"]


@dataclass
class Look:
    folder: Path
    version: str | None = None
    base: str | None = None
    edits: list = field(default_factory=list)
    missing: list = field(default_factory=list)
    unlisted: list = field(default_factory=list)
    problem: str | None = None

    @property
    def fingerprint(self):
        mark = hashlib.sha256((self.base or "").encode())
        for edit in self.edits:
            mark.update(f"\0{edit.name}\0{len(edit.new)}\0".encode() + edit.new)
        return mark.hexdigest()


def look(folder, root, remote="origin", fetch=True):
    found = Look(Path(folder))
    if not found.folder.is_dir():
        found.problem = f"The folder doesn't exist: {folder}"
        return found
    try:
        found.version = json.loads((found.folder / NOTES).read_text(encoding="utf-8-sig")).get("version")
    except (OSError, ValueError, AttributeError):
        found.version = None
    if not isinstance(found.version, str):
        found.version = None
        found.problem = f"{NOTES} in the folder can't be read, so the release it holds isn't known."
        return found
    if fetch:
        subprocess.run(["git", "fetch", "--quiet", remote, "--tags"], cwd=root, capture_output=True, timeout=TIMEOUT)
    found.base = commit_of(root, found.version, remote)
    if found.base is None:
        found.problem = f"Git has no release called {found.version}, so there's nothing to compare the folder with."
        return found
    names = shipped(root, found.base)
    committed = blobs(root, found.base, names)
    inside = found.folder.resolve()
    for name in sorted(committed):
        path = found.folder / name
        if not path.resolve().is_relative_to(inside):
            found.problem = f"{name} points outside the folder."
            return found
        if not path.is_file():
            found.missing.append(name)
            continue
        if name == NOTES:
            continue
        if path.stat().st_size > LARGEST:
            found.problem = f"{name} is too big to check."
            return found
        old, new = fold(committed[name]), fold(path.read_bytes())
        if old != new:
            found.edits.append(Edit(name, old, new))
    known = names | set(git(root, "ls-tree", "-r", "--name-only", found.base).decode("utf-8", "replace").splitlines())
    places = {name.split("/")[0] for name in names if "/" in name and name.endswith(".py")} - {"tests"}
    for place in sorted(places):
        for path in sorted((found.folder / place).rglob("*.py")):
            name = path.relative_to(found.folder).as_posix()
            if name not in known and "__pycache__" not in name:
                found.unlisted.append(name)
    return found
