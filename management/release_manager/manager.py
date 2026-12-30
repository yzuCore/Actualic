from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import tarfile
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from management import release_record
from management.release_diff import MANIFEST, NOTES
from management.control_centre.release_guard import version_key
from management.release_manager import checks, suite, wording
from management.release_manager.edits import (blobs, commit_of, fold, git, has_ref, look, shipped, text_of, version_at)

BY_ITSELF = "Updated through Release Manager"
COMMANDS = "web/site/data/commands.json"
EXPORTER = "web/site/tools/export_commands.py"
SETTINGS = "config/release-manager.local.json"
NEVER = re.compile(r"(^|/)(sessions|runtime|legacy)/|(^|/)\.env$|\.(key|pem|sqlite3?|log)$", re.I)


class Stop(RuntimeError):
    pass


def settings(root):
    try:
        data = json.loads((Path(root) / SETTINGS).read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise Stop(f"{SETTINGS} can't be read. Fix it or delete it.") from error
    if not isinstance(data, dict):
        raise Stop(f"{SETTINGS} should hold one set of {{ }}.")
    return data


def next_version(versions, now=None):
    today = (now or datetime.now(timezone.utc)).strftime("%Y.%m.%d")
    keys = [key for key in map(version_key, versions) if key]
    newest = max(keys, default=(0, 0, 0, 0))
    day = tuple(map(int, today.split(".")))
    if newest[:3] > day:
        return f"{newest[0]:04}.{newest[1]:02}.{newest[2]:02}.{newest[3] + 1}"
    return f"{today}.{newest[3] + 1 if newest[:3] == day else 1}"


def package(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        for name in sorted(files):
            entry = tarfile.TarInfo(name)
            entry.mode, entry.size = 0o600, len(files[name])
            bundle.addfile(entry, io.BytesIO(files[name]))
    return out.getvalue()


class Manager:
    def __init__(self, folder, root, server, runtime, *, remote="origin", tests=suite.run, now=None):
        self.folder, self.root, self.server = Path(folder), Path(root), server
        self.runtime = Path(runtime) / "release-manager"
        self.remote, self.tests, self.now = remote, tests, now
        self.options = settings(root)

    @property
    def state_path(self):
        return self.runtime / "state.json"

    def state(self):
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            data = {}
        except (OSError, ValueError) as error:
            raise Stop(f"{self.state_path} can't be read, so the last release isn't known.") from error
        return {"beta": None, "releases": [], **data}

    def save(self, state):
        self.runtime.mkdir(parents=True, exist_ok=True)
        state["releases"] = state["releases"][-50:]
        fresh = self.state_path.with_suffix(".new")
        fresh.write_text(json.dumps(state, indent=2), encoding="utf-8")
        fresh.replace(self.state_path)

    def last(self, state=None):
        releases = (state or self.state())["releases"]
        return releases[-1] if releases else None

    @property
    def backups(self):
        chosen = self.options.get("backups")
        beside = self.root.parent / "Actualic-checkpoints"
        return Path(chosen) if chosen else beside if beside.is_dir() else self.runtime / "backups"

    def folders(self):
        return [Path(path) for path in self.options.get("folders", [str(self.root)])]

    def look(self):
        found = look(self.folder, self.root, self.remote)
        return found, checks.judge(found) if not found.problem else []

    def used_versions(self):
        tags = text_of(self.root, "ls-remote", "--tags", self.remote).splitlines()
        tags += text_of(self.root, "tag", "--list", "v*").splitlines()
        public = self.public_folder()
        if public:
            tags += text_of(public, "ls-remote", "--tags", "origin").splitlines()
        return [tag.rsplit("/", 1)[-1].removesuffix("^{}").removeprefix("v") for tag in tags]

    def public_folder(self):
        chosen = self.options.get("public")
        path = Path(chosen) if chosen else self.root.parent / "Actualic-public"
        return path if (path / ".git").exists() else None

    def ready(self, found, live):
        if found.problem:
            raise Stop(found.problem)
        if not found.edits:
            raise Stop("There are no edits in the folder.")
        if not checks.allowed(checks.judge(found)):
            raise Stop("These edits need a proper look first. The reasons are listed under Checks.")
        if live["production"] != found.version:
            raise Stop(f"The folder holds {found.version}, but the main bot runs {live['production']}. "
                       "Bring the folder up to date first, so you aren't editing an old copy.")
        unfinished = self.last()
        if unfinished and self.missing(unfinished):
            raise Stop(f"{unfinished['version']} went out but wasn't finished. Press Finish first.")

    @contextlib.contextmanager
    def workspace(self, branch, start):
        with tempfile.TemporaryDirectory(prefix="actualic-edit-", ignore_cleanup_errors=True) as scratch:
            tree = Path(scratch) / "work"
            git(self.root, "worktree", "add", "--quiet", "-B", branch, str(tree), start)
            try:
                yield tree
            finally:
                release_record.git(self.root, "worktree", "remove", "--force", str(tree), check=False)

    def commit(self, tree, message, *, allow_empty=False):
        if not allow_empty and not text_of(tree, "status", "--porcelain", "--untracked-files=no"):
            return
        who = release_record.identity(self.root)
        git(tree, "add", "--update")
        git(tree, *who, "commit", "--quiet", "--message", message)

    def write_edits(self, tree, found, title, emit=lambda text: None):
        for edit in found.edits:
            path = tree / edit.name
            crlf = b"\r\n" in path.read_bytes()
            path.write_bytes(edit.new.replace(b"\n", b"\r\n") if crlf else edit.new)
        wording.follow(tree, found.edits, emit)
        self.commit(tree, title or f"{BY_ITSELF}: {', '.join(Path(edit.name).name for edit in found.edits)}"[:200])
        return text_of(tree, "rev-parse", "HEAD")

    def write_version(self, tree, version, title, description):
        path = tree / NOTES
        raw = path.read_bytes()
        notes = {"version": version, "title": (title or "Small update")[:256], "description": (description or f"{BY_ITSELF}.")[:3000],
                 "sections": []}
        mark = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
        path.write_bytes(mark + (json.dumps(notes, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        if (tree / EXPORTER).is_file():
            done = subprocess.run([suite.sys.executable, "-B", EXPORTER], cwd=tree, capture_output=True, timeout=120,
                                  stdin=subprocess.DEVNULL, **suite.quiet())
            if done.returncode:
                rows = done.stderr.decode("utf-8", "replace").strip().splitlines()
                raise Stop(f"The commands don't load with these edits: {rows[-1] if rows else 'no reason given'}")
        self.commit(tree, f"Version {version}")
        return text_of(tree, "rev-parse", "HEAD")

    def test(self, tree, name, emit):
        emit(f"Running every test on the {name} copy. This takes a minute or two.")
        ran, wrong = self.tests(tree, self.runtime / "times.json", emit)
        if wrong:
            raise Stop(f"{len(wrong)} test{'s' * (len(wrong) != 1)} failed on the {name} copy, so nothing was sent.\n"
                       + "\n".join(f"  {row}" for row in wrong[:8])
                       + "\nIf the edit is right and the test is out of date, it needs a proper look.")
        emit(f"All {ran:,} tests passed on the {name} copy.")
        return ran

    def build(self, bot, before, after):
        names = [name for name in text_of(self.root, "diff", "--name-only", "--no-renames", before, after).splitlines()
                 if name in shipped(self.root, after)]
        old, new = blobs(self.root, before, names), blobs(self.root, after, names)
        files = self.server.files(bot)
        for name in names:
            if name not in new:
                raise Stop(f"{name} would be removed, which the release manager doesn't do.")
            if (name in old) != (name in files) or (name in old and fold(files[name]) != fold(old[name])):
                raise Stop(f"{name} on the live {bot} bot isn't what Git says it should be. Nothing was sent.")
        backup = self.keep(files, f"{bot}-{json.loads(files[NOTES].decode('utf-8-sig'))['version']}-before-release-manager")
        files.update({name: fold(new[name]) for name in names})
        if any(NEVER.search(name) for name in files) or MANIFEST not in files:
            raise Stop("The package has a file in it that must never be sent. Nothing was sent.")
        return files, names, backup

    def keep(self, files, name):
        self.backups.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        path = self.backups / f"{name}-{stamp}.zip"
        with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as bundle:
            for item, data in files.items():
                bundle.writestr(item, data)
        with zipfile.ZipFile(path) as bundle:
            if bundle.testzip() is not None or len(bundle.namelist()) != len(files):
                raise Stop("The backup didn't check out. Nothing was sent.")
        return str(path)

    def send(self, bot, version, files, names, emit):
        emit(f"Sending {version} to the {bot} bot. The server runs the tests again before switching.")
        said = self.server.update(bot, package(files))
        live = self.server.versions()[bot]
        if live != version:
            raise Stop(f"The {bot} bot is on {live}, not {version}. The server said: {(said or 'nothing').strip()[-400:]}")
        now = self.server.files(bot)
        wrong = [name for name in names if fold(now.get(name, b"")) != files[name]]
        if wrong:
            raise Stop(f"{version} is live on {bot}, but {', '.join(wrong[:3])} doesn't match what was sent.")
        emit(f"{version} is live on the {bot} bot, and all {len(names)} changed files match.")

    def try_on_beta(self, title="", description="", emit=lambda text: None):
        found, _ = self.look()
        live = self.server.versions()
        self.ready(found, live)
        state = self.state()
        tried = state["beta"]
        again = tried and tried["version"] == live["beta"] and not tried.get("kept")
        running = commit_of(self.root, live["beta"], self.remote)
        if running is None:
            raise Stop(f"Git has no beta release called {live['beta']}, so the edit can't be added to it.")
        start = tried["start"] if again else running
        version = next_version([*live.values(), *self.used_versions()], self.now)
        emit(f"Preparing {version} from {len(found.edits)} edited file{'s' * (len(found.edits) != 1)}.")
        with self.workspace(f"release/{version}", found.base) as main_copy:
            edit = self.write_edits(main_copy, found, title, emit)
            main_commit = self.write_version(main_copy, version, title, description)
            with self.workspace(f"beta/{version}-dev", start) as beta_copy:
                who = release_record.identity(self.root)
                if release_record.git(beta_copy, *who, "cherry-pick", edit, check=False).returncode:
                    release_record.git(beta_copy, "cherry-pick", "--abort", check=False)
                    raise Stop("Beta's version of this code is different, so the edit can't be added there on its own. "
                               "It needs a proper look.")
                beta_commit = self.write_version(beta_copy, f"{version}-dev", title, description)
                counts = {"beta": self.test(beta_copy, "beta", emit), "production": self.test(main_copy, "main bot's", emit)}
        files, names, backup = self.build("beta", running, beta_commit)
        self.send("beta", f"{version}-dev", files, names, emit)
        before = {key: value for key, value in tried.items() if key != "before"} if tried and tried["version"] == live["beta"] else None
        state["beta"] = {"before": before, "version": f"{version}-dev", "start": start, "commit": beta_commit, "previous": live["beta"],
                         "fingerprint": found.fingerprint, "release": version, "release_commit": main_commit, "edit": edit,
                         "files": [item.name for item in found.edits], "title": title, "description": description,
                         "tests": counts, "backup": backup}
        self.save(state)
        return f"{version}-dev is on beta. Look at it in Discord, then release it to the main bot."

    def tried(self, found=None, live=None):
        state, live = self.state(), live or self.server.versions()
        beta = state["beta"]
        if not beta or beta.get("kept") or beta["version"] != live["beta"]:
            raise Stop("Try these edits on beta first.")
        if found is not None and beta["fingerprint"] != found.fingerprint:
            raise Stop("The folder has changed since this was tried on beta. Try it on beta again first.")
        return beta

    def release(self, emit=lambda text: None):
        found, _ = self.look()
        live = self.server.versions()
        self.ready(found, live)
        beta = self.tried(found, live)
        version = beta["release"]
        if version in self.used_versions() or version_key(version) <= version_key(live["production"]):
            raise Stop(f"{version} has been used since. Try the edit on beta again to give it a new number.")
        files, names, backup = self.build("production", found.base, beta["release_commit"])
        state = self.state()
        state["releases"].append({
            "version": version, "previous": live["production"], "commit": beta["release_commit"], "edit": beta["edit"],
            "base": found.base, "files": beta["files"], "title": beta["title"], "description": beta["description"],
            "backup": backup, "when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "done": ["sending"]})
        self.save(state)
        try:
            self.send("production", version, files, names, emit)
        except Exception:
            if self.server.versions()["production"] != version:
                state["releases"].pop()
                self.save(state)
            raise
        state["releases"][-1]["done"].append("live")
        state["beta"]["kept"] = True
        self.save(state)
        left = self.finish(emit)
        return f"{version} is on the main bot." + (f" Still to do: {left}" if left else " Everything is up to date.")

    STEPS = ("recorded", "folder", "copies")

    def missing(self, entry):
        return [step for step in self.STEPS if step not in entry["done"]] if not entry.get("undone") else []

    def finish(self, emit=lambda text: None):
        state = self.state()
        entry = self.last(state)
        if entry is None or not self.missing(entry):
            return ""
        live = self.server.versions()["production"]
        if live != entry["version"]:
            raise Stop(f"The main bot runs {live}, not {entry['version']}, so there's nothing to finish.")
        problems = []
        for step in self.missing(entry):
            try:
                note = getattr(self, f"_{step}")(entry, emit)
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                problems.append(str(error) or type(error).__name__)
                emit(f"Not finished: {problems[-1]}")
                continue
            entry["done"].append(step)
            self.save(state)
            if note:
                emit(note)
        return " ".join(problems)

    def _recorded(self, entry, emit):
        plan, root = release_record.plan(entry["version"], self.root, entry["commit"], self.remote)
        if plan.problem:
            raise Stop(plan.problem)
        branches = [f"refs/heads/{name}" for name in (f"release/{entry['version']}", f"beta/{entry['version']}-dev")
                    if has_ref(self.root, f"refs/heads/{name}")]
        if plan.steps:
            head = release_record.merge_and_tag(plan, root, self.remote, push=True)
            git(self.root, "fetch", "--quiet", self.remote, "--tags")
            emit(f"Saved to the private GitHub as {plan.tag} ({head[:7]}).")
        if branches:
            git(self.root, "push", "--quiet", self.remote, *branches)
        return None

    def _folder(self, entry, emit):
        return self.fill(entry["commit"], entry["base"], entry["commit"])

    def fill(self, commit, *known):
        listed = shipped(self.root, commit)
        names = [name for name in text_of(self.root, "diff", "--name-only", "--no-renames", known[0], known[-1]).splitlines()
                 if name in listed]
        copies = [blobs(self.root, each, names) for each in known]
        fresh = []
        for name in names:
            path = self.folder / name
            if name != NOTES and path.is_file() and fold(path.read_bytes()) not in [fold(copy.get(name, b"")) for copy in copies]:
                fresh.append(name)
        if fresh:
            raise Stop(f"You've edited {', '.join(fresh[:3])} since, so the folder was left alone. Undo that edit, then press Finish.")
        found = look(self.folder, self.root, self.remote, fetch=False)
        others = [edit.name for edit in found.edits if edit.name not in names]
        if others:
            raise Stop(f"You've edited {', '.join(others[:3])} since, so the folder was left alone. Undo that edit, then press Finish.")
        written, _, _ = release_record.fill_folder(self.root, commit, self.folder, self.backups)
        return f"The folder is up to date ({written} file{'s' * (written != 1)} written)."

    def _copies(self, entry, emit):
        return self.sync(entry["edit"], "cherry-pick", emit)

    def sync(self, edit, how, emit):
        skipped = []
        for folder in self.folders():
            name = folder.name
            busy = text_of(folder, "status", "--porcelain", "--untracked-files=no")
            branch = release_record.git(folder, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
            if busy or branch.returncode:
                skipped.append(f"{name} has unfinished work in it")
                continue
            who = release_record.identity(self.root)
            extra = ["--no-edit"] if how == "revert" else []
            if release_record.git(folder, *who, how, *extra, edit, check=False).returncode:
                empty = not text_of(folder, "status", "--porcelain", "--untracked-files=no")
                release_record.git(folder, how, "--skip" if empty else "--abort", check=False)
                if not empty:
                    skipped.append(f"{name} has different code there")
                    continue
            emit(f"{name} has the {'edit' if how == 'cherry-pick' else 'old version back'}.")
        if skipped:
            emit(f"Left alone: {'; '.join(skipped)}. The edit is in Git, on the main branch.")
        return None

    def undo_target(self, live=None):
        live, state = live or self.server.versions(), self.state()
        beta, entry = state["beta"], self.last(state)
        if beta and not beta.get("kept") and not beta.get("final") and beta["version"] == live["beta"]:
            return "beta", beta
        if entry and not entry.get("undone") and entry["version"] == live["production"]:
            return "production", entry
        return None, "Nothing released from here is live, so there's nothing to undo."

    def undo(self, emit=lambda text: None):
        bot, entry = self.undo_target()
        if bot is None:
            raise Stop(entry)
        emit(f"Putting {entry['previous']} back on the {bot} bot.")
        said = self.server.rollback(bot)
        live = self.server.versions()[bot]
        if live != entry["previous"]:
            raise Stop(f"The {bot} bot is on {live}, not {entry['previous']}. The server said: {(said or 'nothing').strip()[-400:]}")
        emit(f"The {bot} bot is back on {live}.")
        state = self.state()
        if bot == "beta":
            before = entry.get("before")
            state["beta"] = {**before, "final": True} if before else None
            self.save(state)
            return f"Beta is back on {live}. Your edits are still in the folder."
        state["releases"][-1]["undone"] = True
        if state["beta"]:
            state["beta"].pop("kept", None)
        self.save(state)
        problems = []
        steps = [lambda: self.revert_main(entry, emit)] if "recorded" in entry["done"] else []
        if "folder" in entry["done"]:
            steps.append(lambda: emit(self.fill(entry["base"], entry["base"], entry["commit"])))
        if "copies" in entry["done"]:
            steps.append(lambda: self.sync(entry["edit"], "revert", emit))
        for step in steps:
            try:
                step()
            except (RuntimeError, OSError, subprocess.SubprocessError) as error:
                problems.append(str(error) or type(error).__name__)
        return f"The main bot is back on {live}." + (f" But: {' '.join(problems)}" if problems else
                                                     " The folder and Git match it. Beta still has the edit.")

    def revert_main(self, entry, emit):
        git(self.root, "fetch", "--quiet", self.remote, "main")
        main = f"{self.remote}/main"
        if version_at(self.root, main) != entry["version"]:
            raise Stop("Main has moved on since, so the edit is still in Git's main branch.")
        with tempfile.TemporaryDirectory(prefix="actualic-undo-", ignore_cleanup_errors=True) as scratch:
            tree = Path(scratch) / "main"
            git(self.root, "worktree", "add", "--quiet", "--detach", str(tree), main)
            try:
                who = release_record.identity(self.root)
                merge = len(text_of(tree, "rev-list", "--parents", "-1", "HEAD").split()) > 2
                if not merge:
                    raise Stop("Main's last commit isn't this release, so it was left alone.")
                git(tree, *who, "revert", "--no-edit", "--mainline", "1", "HEAD")
                names = shipped(self.root, entry["base"])
                if blobs(tree, "HEAD", names) != blobs(self.root, entry["base"], names):
                    raise Stop("Main wouldn't match the old version, so it was left alone.")
                git(tree, "push", "--quiet", self.remote, "HEAD:refs/heads/main")
            finally:
                release_record.git(self.root, "worktree", "remove", "--force", str(tree), check=False)
        git(self.root, "fetch", "--quiet", self.remote, "main")
        emit("The private GitHub is back on the old version. The undone release stays in its history.")
