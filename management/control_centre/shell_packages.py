"""pkg: keep a released copy of Studio, the Museum or the Control Centre beside the one being worked on.

    pkg install studio --stable     the newest production release
    pkg install studio --dev        this checkout's latest commit
    pkg open studio

Copies come from this computer's own Git history, so nothing is downloaded. Each lives in
runtime/shell/packages. Updating or removing one keeps its runtime folder, where an app saves its data.
"""

from __future__ import annotations

import io
import json
import re
import shutil
import subprocess
import sys
import zipfile
from importlib.util import find_spec
from pathlib import Path

PACKAGES = {
    "studio": ("Actualic Studio, all eight rooms", ("ecosystem",), "ecosystem/__main__.py"),
    "museum": ("The Museum of old versions", ("ecosystem", "museum"), "ecosystem/museum.py"),
    "control-centre": ("The animated Control Centre for the VPS bots", ("management.control_centre", "--vps"),
                       "management/control_centre/__main__.py"),
}
NEEDS = ("discord", "dotenv", "numpy", "psutil", "rich", "textual")
TAG = re.compile(r"v(\d+(?:\.\d+)+)")
DETAILS = ".package.json"
LOCAL_SETTING = "config/control-centre.local.json"  # paths on this computer; it holds no keys


class Packages:
    """The shell's pkg command. Shell supplies the rest."""

    def package_folder(self, name):
        return self.home / "packages" / name

    def installed(self, name):
        try:
            return json.loads((self.package_folder(name) / DETAILS).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def release(self, name, channel):
        """(version, commit) to install."""
        if channel == "dev":
            commit = self.git_lines("rev-parse", "HEAD")[0]
            return f"dev {commit[:7]}", commit
        wanted = PACKAGES[name][2]
        tags = [tag for tag in self.git_lines("tag", "--list", "v*") if TAG.fullmatch(tag)]
        for tag in sorted(tags, key=lambda tag: [int(part) for part in tag[1:].split(".")], reverse=True):
            if self.git_lines("ls-tree", "--name-only", tag, "--", wanted):
                return tag[1:], self.git_lines("rev-parse", f"{tag}^{{commit}}")[0]
        raise LookupError(f"No production release has {name} yet. Try pkg install {name} --dev.")

    def package(self, args):
        choices = {"list": self.package_list, "info": self.package_info, "install": self.package_install,
                   "update": self.package_install, "remove": self.package_remove, "open": self.package_open}
        if not args or args[0] not in choices:
            return self.complain("Use: pkg list, pkg info, pkg install, pkg update, pkg open or pkg remove.")
        names = [word for word in args[1:] if not word.startswith("--")]
        flags = {word[2:] for word in args[1:] if word.startswith("--")}
        if args[0] == "list":
            return self.package_list()
        if len(names) != 1 or names[0] not in PACKAGES:
            return self.complain(f"Choose one of: {', '.join(PACKAGES)}.")
        if flags - {"stable", "dev"} or len(flags) > 1 or (flags and args[0] not in ("install", "update")):
            return self.complain("Choose --stable for the newest release or --dev for the latest commit.")
        name = names[0]
        if args[0] in ("info", "remove", "open"):
            return choices[args[0]](name)
        kept = self.installed(name)
        if args[0] == "update" and kept is None:
            return self.complain(f"{name} isn't installed. Try pkg install {name}.")
        self.package_install(name, flags.pop() if flags else kept["channel"] if kept else "stable")

    def package_list(self):
        for name, (summary, _, _) in PACKAGES.items():
            kept = self.installed(name)
            self.say(f"{name:<15} {kept['version'] if kept else 'not installed':<18} {summary}")

    def package_info(self, name):
        kept = self.installed(name)
        self.say(f"{name}: {PACKAGES[name][0]}")
        self.say(f"  Installed: {kept['version'] + ' (' + kept['channel'] + ')' if kept else 'no'}")
        self.say(f"  Newest release: {self.release(name, 'stable')[0]}")
        if kept:
            self.say(f"  Folder: {self.package_folder(name)}")
        if missing := [need for need in NEEDS if find_spec(need) is None]:
            self.say(f"  Needs Python packages that aren't here: {', '.join(missing)}")

    def clear_package(self, folder):
        """Remove a copy's program files. Its runtime folder stays."""
        if folder.parent != self.home / "packages" or folder.is_symlink():
            raise LookupError("That isn't a package folder, so nothing was removed.")
        for item in folder.iterdir() if folder.is_dir() else ():
            if item.name == "runtime":
                continue
            shutil.rmtree(item) if item.is_dir() and not item.is_symlink() else item.unlink()

    def package_install(self, name, channel):
        from management.release_diff import repository

        version, commit = self.release(name, channel)
        kept = self.installed(name)
        if kept and kept["commit"] == commit:
            return self.note(f"{name} {version} is already installed. Open it with pkg open {name}.")
        done = subprocess.run(["git", "archive", "--format=zip", commit], cwd=repository(self.root), capture_output=True, timeout=120)
        if done.returncode:
            return self.complain(f"Git couldn't read {version}, so nothing was installed.")
        folder = self.package_folder(name)
        new = folder.with_name(f"{name}.new")
        self.clear_package(new)
        new.mkdir(parents=True, exist_ok=True)
        # Unpacked beside the old copy first, so a full disk or a bad archive leaves the old one working.
        with zipfile.ZipFile(io.BytesIO(done.stdout)) as bundle:
            bundle.extractall(new)
        local = self.root / LOCAL_SETTING
        if local.is_file():
            shutil.copyfile(local, new / LOCAL_SETTING)
        (new / DETAILS).write_text(json.dumps({"version": version, "commit": commit, "channel": channel}), encoding="utf-8")
        self.clear_package(folder)
        folder.mkdir(parents=True, exist_ok=True)
        for item in new.iterdir():
            if not (folder / item.name).exists():
                item.replace(folder / item.name)
        shutil.rmtree(new)
        self.say(f"{'Updated' if kept else 'Installed'} {name} {version}. Open it with pkg open {name}.")

    def package_remove(self, name):
        if self.installed(name) is None:
            return self.complain(f"{name} isn't installed.")
        folder = self.package_folder(name)
        self.clear_package(folder)
        if any(folder.iterdir()):
            return self.say(f"Removed {name}. The data it saved is still in {folder / 'runtime'}.")
        folder.rmdir()
        self.say(f"Removed {name}.")

    def package_open(self, name):
        if self.installed(name) is None:
            return self.complain(f"{name} isn't installed. Try pkg install {name}.")
        if missing := [need for need in NEEDS if find_spec(need) is None]:
            return self.complain(f"{name} needs Python packages that aren't installed: {', '.join(missing)}.")
        folder, module = self.package_folder(name), PACKAGES[name][1]
        console = getattr(subprocess, "CREATE_NEW_CONSOLE", None)
        if console is None:
            return self.note(f"Open it in another terminal: cd '{folder}' && python3 -B -m {' '.join(module)}")
        python = Path(sys.executable)
        if python.stem.lower() == "pythonw":
            python = python.with_name("python.exe")
        subprocess.Popen([str(python), "-B", "-m", *module], cwd=folder, creationflags=console)
        self.note(f"{name} is opening in its own window.")

    def add_packages(self, Command):
        self.add(Command("pkg", "Released copies of Studio, the Museum and the Control Centre", self.package,
                         "pkg list|info|install|update|open|remove [name] [--stable|--dev]", "Shell", ("package",),
                         ("list", "info", "install", "update", "open", "remove")))
