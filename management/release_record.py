from __future__ import annotations

import json
import re
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from management.release_diff import MANIFEST, NOTES, commit_for, repository

TIMEOUT = 120
PRODUCTION = re.compile(r"\d{4}\.\d{2}\.\d{2}\.\d{1,9}")
NEVER_SHIPPED = ("sessions", "actualic_sessions")


@dataclass
class Plan:
    version: str
    commit: str = ""
    tag: str = ""
    steps: list = field(default_factory=list)
    done: list = field(default_factory=list)
    problem: str = ""


def git(root, *args, check=True):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=TIMEOUT)
    if check and result.returncode:
        message = result.stderr.decode("utf-8", "replace").strip().splitlines()
        raise RuntimeError(f"git {args[0]} failed: {message[-1] if message else 'no output'}")
    return result.stdout.decode("utf-8", "replace") if check else result


def has_ref(root, ref):
    return git(root, "rev-parse", "--verify", "--quiet", ref, check=False).returncode == 0


def release_files(root, commit):
    names = git(root, "show", f"{commit}:{MANIFEST}").splitlines()
    return sorted({name.strip() for name in [*names, MANIFEST] if name.strip()
                   and name.split("/")[0] not in NEVER_SHIPPED})


def identity(root):
    email = git(root, "config", "--local", "--get", "user.email", check=False).stdout.decode().strip()
    if not email.casefold().endswith("@users.noreply.github.com"):
        raise RuntimeError("Set this checkout's Git user.email to your GitHub noreply address before publishing.")
    name = git(root, "config", "--get", "user.name").strip()
    return ["-c", f"user.name={name}", "-c", f"user.email={email}"]


def plan(version, root=None, commit=None, remote="origin"):
    root = Path(root) if root else repository()
    result = Plan(version, tag=f"v{version}")
    if root is None:
        result.problem = "No git checkout of Actualic was found."
        return result, None
    if not PRODUCTION.fullmatch(version):
        result.problem = f"{version} isn't a production version (development versions end in -dev)."
        return result, root
    commit = commit or commit_for(version, root)
    if not commit:
        result.problem = f"No commit's release notes say {version}."
        return result, root
    result.commit = git(root, "rev-parse", f"{commit}^{{commit}}").strip()
    try:
        notes = json.loads(git(root, "show", f"{result.commit}:{NOTES}"))
    except ValueError:
        notes = {}
    if notes.get("version") != version:
        result.problem = f"Commit {result.commit[:7]}'s release notes say {notes.get('version')}, not {version}."
        return result, root
    git(root, "fetch", "--quiet", remote, "main", "--tags", check=False)
    main = f"{remote}/main"
    if not has_ref(root, main):
        result.problem = f"{main} wasn't found. Check the remote's name."
        return result, root
    if has_ref(root, f"refs/tags/{result.tag}"):
        tagged = git(root, "rev-parse", f"{result.tag}^{{commit}}").strip()
        if git(root, "merge-base", "--is-ancestor", result.commit, tagged, check=False).returncode:
            result.problem = f"Tag {result.tag} already exists on a commit without this release."
            return result, root
        result.done.append(f"{result.tag} already exists.")
    if git(root, "merge-base", "--is-ancestor", result.commit, main, check=False).returncode:
        result.steps.append(f"Merge {result.commit[:7]} into main.")
    else:
        result.done.append("main already has this release.")
    if not has_ref(root, f"refs/tags/{result.tag}"):
        result.steps.append(f"Tag main as {result.tag}.")
    return result, root


def checked_out(root, branch="main"):
    return f"branch refs/heads/{branch}" in git(root, "worktree", "list", "--porcelain").splitlines()


def merge_and_tag(result, root, remote="origin", push=False):
    who = identity(root)
    if not push and checked_out(root):
        raise RuntimeError("main is checked out here, so it can't be moved underneath you. Add --push, or switch branch.")
    local = git(root, "rev-parse", "refs/heads/main").strip() if has_ref(root, "refs/heads/main") else ""
    if not push and local and git(root, "merge-base", "--is-ancestor", local, f"{remote}/main", check=False).returncode:
        raise RuntimeError(f"Local main has commits that aren't on {remote}/main, and moving it would drop them. "
                           "Nothing was changed. Push or move them to another branch first, or add --push, which leaves local main alone.")
    with tempfile.TemporaryDirectory(prefix="actualic-release-") as scratch:
        tree = Path(scratch) / "main"
        git(root, "worktree", "add", "--quiet", "--detach", str(tree), f"{remote}/main")
        try:
            if git(tree, "merge-base", "--is-ancestor", result.commit, "HEAD", check=False).returncode:
                merged = git(tree, *who, "merge", "--no-ff", "--quiet", "-m",
                             f"Merge production release {result.version} into main", result.commit, check=False)
                if merged.returncode:
                    git(tree, "merge", "--abort", check=False)
                    raise RuntimeError("The merge into main conflicts. Nothing was changed; merge it by hand.")
            files = release_files(tree, result.commit)
            changed = set(git(tree, "diff", "--name-only", result.commit, "HEAD", "--").splitlines())
            extra = sorted(changed & set(files))
            if extra:
                raise RuntimeError("main would differ from the release in " + ", ".join(extra[:5])
                                   + ". It may hold production fixes; nothing was pushed.")
            tagged = not has_ref(tree, f"refs/tags/{result.tag}")
            if tagged:
                git(tree, *who, "tag", "-a", result.tag, "-m", f"Production release {result.version}", "HEAD")
            head = git(tree, "rev-parse", "HEAD").strip()
            try:
                if push:
                    git(tree, "push", "--atomic", remote, "HEAD:refs/heads/main", f"refs/tags/{result.tag}")
                else:
                    git(root, "update-ref", "refs/heads/main", head, local or "0" * len(head))
            except (RuntimeError, subprocess.TimeoutExpired):
                if tagged:
                    git(root, "tag", "-d", result.tag, check=False)
                raise
            return head
        finally:
            git(root, "worktree", "remove", "--force", str(tree), check=False)


def fill_folder(root, commit, folder, backups, dry=False):
    folder, backups = Path(folder), Path(backups)
    if not folder.is_dir():
        raise RuntimeError(f"The folder doesn't exist: {folder}")
    fold = lambda data: data.replace(b"\r\n", b"\n")
    writes, replaced = {}, []
    for name in release_files(root, commit):
        data = git(root, "show", f"{commit}:{name}", check=False)
        if data.returncode:
            continue
        target = folder / name
        if not target.resolve().is_relative_to(folder.resolve()):
            raise RuntimeError(f"Unsafe path in the manifest: {name}")
        if target.is_file():
            if fold(target.read_bytes()) == fold(data.stdout):
                continue
            replaced.append(name)
        writes[name] = data.stdout
    if dry:
        return sorted(set(writes) - set(replaced)), replaced
    backup = None
    if replaced:
        backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        backup = backups / f"{folder.name}-before-{commit[:7]}-{stamp}.zip"
        with zipfile.ZipFile(backup, "x", zipfile.ZIP_DEFLATED) as bundle:
            for name in replaced:
                bundle.write(folder / name, name)
        with zipfile.ZipFile(backup) as bundle:
            if bundle.testzip() is not None or len(bundle.namelist()) != len(replaced):
                raise RuntimeError("The backup didn't check out, so nothing was written.")
    for name, data in writes.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return len(writes), len(replaced), backup
