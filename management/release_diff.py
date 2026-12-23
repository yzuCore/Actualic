from __future__ import annotations

import hashlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from core.paths import ROOT

MANIFEST = "management/source-manifest.txt"
NOTES = "config/release_notes.json"
TIMEOUT = 20
LOCAL_SETTING = "config/control-centre.local.json"
NOT_A_CHECKOUT = ("This folder isn't a git checkout, so there's nothing to compare with. Put the checkout's folder "
                  f'in {LOCAL_SETTING} as {{"repository": "..."}}, or set ACTUALIC_REPOSITORY.')


def is_checkout(path):
    return (path / ".git").exists() and (path / MANIFEST).is_file()


def configured(root):
    try:
        return json.loads((Path(root) / LOCAL_SETTING).read_text(encoding="utf-8-sig")).get("repository")
    except (OSError, ValueError, AttributeError):
        return None


def neighbours(root):
    try:
        return sorted(path for path in Path(root).resolve().parent.iterdir() if path.is_dir() and is_checkout(path))
    except OSError:
        return []


def repository(root=ROOT):
    root = Path(root)
    for candidate in (root, configured(root), os.environ.get("ACTUALIC_REPOSITORY")):
        if candidate and (Path(candidate) / ".git").exists():
            return Path(candidate)
    found = neighbours(root)
    return found[0] if len(found) == 1 else None


def missing_checkout(root=ROOT):
    found = neighbours(root)
    if len(found) > 1:
        names = ", ".join(path.name for path in found)
        return (f"Several Actualic checkouts sit beside this folder ({names}). Choose one in {LOCAL_SETTING} "
                f'as {{"repository": "..."}}, or set ACTUALIC_REPOSITORY.')
    return NOT_A_CHECKOUT


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=TIMEOUT,
                            encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed")
    return result.stdout


def shipped(root):
    path = Path(root) / MANIFEST
    return {line.strip() for line in path.read_text(encoding="utf-8-sig").splitlines() if line.strip()} | {MANIFEST}


def commit_for(version, root=ROOT):
    needle = f'"version": "{version}"'
    for commit in git(root, "log", "--format=%H", "-S", needle, "--", NOTES).split():
        try:
            if needle in git(root, "show", f"{commit}:{NOTES}"):
                return commit
        except RuntimeError:
            continue
    return None


def blob_hash(data):
    data = data.replace(b"\r\n", b"\n")
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def folder_differences(folder, root=ROOT, names=None):
    names = names or shipped(root)
    tree = {}
    for row in git(root, "ls-tree", "-r", "HEAD").splitlines():
        meta, _, path = row.partition("\t")
        if path in names:
            tree[path] = meta.split()[2]
    missing, unsure = [], {}
    for name in sorted(names):
        path = Path(folder) / name
        if not path.is_file():
            if name in tree:
                missing.append(name)
            continue
        expected = tree.get(name)
        if expected is not None and (folded := blob_hash(path.read_bytes())) != expected:
            unsure[name] = (expected, folded)
    committed = normalised_blobs(root, {blob for blob, _ in unsure.values()})
    differ = [name for name, (blob, folded) in unsure.items() if committed.get(blob) != folded]
    return differ, missing


def normalised_blobs(root, blobs):
    if not blobs:
        return {}
    order = sorted(blobs)
    data = subprocess.run(["git", "cat-file", "--batch"], cwd=root, input="".join(f"{b}\n" for b in order).encode(),
                          capture_output=True, timeout=TIMEOUT, check=True).stdout
    out, at = {}, 0
    for blob in order:
        end = data.index(b"\n", at)
        header = data[at:end].split()
        length = int(header[2])
        out[blob] = blob_hash(data[end + 1:end + 1 + length])
        at = end + 1 + length + 1
    return out


@dataclass
class Diff:
    live: str | None
    target: str | None
    base: str | None = None
    commits: list = field(default_factory=list)
    files: list = field(default_factory=list)
    other_files: int = 0
    uncommitted: list = field(default_factory=list)
    folder: str | None = None
    folder_differs: list = field(default_factory=list)
    folder_missing: list = field(default_factory=list)
    folder_checked: bool = False
    notes_title: str | None = None
    problem: str | None = None


def build(live, root=ROOT, folder=None):
    diff = Diff(live=live, target=None, folder=str(folder) if folder else None)
    for source in (folder, root):
        try:
            notes = json.loads((Path(source) / NOTES).read_text(encoding="utf-8-sig"))
            diff.target, diff.notes_title = notes.get("version"), notes.get("title")
            break
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    found = repository(root)
    if found is None:
        diff.problem = missing_checkout(root)
        return diff
    root = found
    try:
        names = shipped(root)
        diff.base = commit_for(live, root) if live else None
        if diff.base:
            diff.commits = git(root, "log", "--format=%h %s", f"{diff.base}..HEAD").splitlines()
            for row in git(root, "diff", "--name-status", diff.base, "HEAD").splitlines():
                status, *paths = row.split("\t")
                if any(path in names for path in paths):
                    diff.files.append((status[0], paths[-1]))
                else:
                    diff.other_files += 1
        elif live:
            diff.problem = f"No commit here has release notes for {live}, so the commits since can't be listed."
        diff.uncommitted = [row[3:] for row in git(root, "status", "--porcelain").splitlines()
                            if row[3:].strip('"') in names]
        if folder and not Path(folder).is_dir():
            diff.problem = f"The upload folder doesn't exist: {folder}. Check the VPS console's settings."
        elif folder:
            diff.folder_differs, diff.folder_missing = folder_differences(folder, root, names)
            diff.folder_checked = True
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        diff.problem = f"Release diff unavailable ({error})."
    return diff


def describe(diff, limit=8):
    lines = [f"Live {diff.live or 'unknown'} → this release {diff.target or 'unknown'}"
             + (f" ({diff.notes_title})" if diff.notes_title else "")]
    if diff.problem:
        lines.append(diff.problem)
    if diff.base:
        lines.append(f"{len(diff.commits)} commit{'s' * (len(diff.commits) != 1)} since the live version; "
                     f"{len(diff.files)} shipped file{'s' * (len(diff.files) != 1)} changed"
                     + (f", {diff.other_files} other" if diff.other_files else "") + ".")
        for status, path in diff.files[:limit]:
            lines.append(f"  {status} {path}")
        if len(diff.files) > limit:
            lines.append(f"  … and {len(diff.files) - limit} more")
    if diff.uncommitted:
        lines.append(f"Uncommitted shipped files: {', '.join(diff.uncommitted[:5])}"
                     + (" …" if len(diff.uncommitted) > 5 else ""))
    if diff.folder and diff.folder_checked:
        if diff.folder_differs or diff.folder_missing:
            lines.append(f"The upload folder doesn't match the commits: {len(diff.folder_differs)} differ, "
                         f"{len(diff.folder_missing)} missing.")
            for path in (diff.folder_differs + diff.folder_missing)[:5]:
                lines.append(f"  ≠ {path}")
        else:
            lines.append("The upload folder matches the commits.")
    return lines
