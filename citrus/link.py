"""Sends scripts from the executor to a running Actualic, which loads them by itself within seconds.

The link is described by bot.json in the folder the executor runs from:

    {"name": "Actualic", "folder": "C:/actualic/citrus-scripts"}

for a bot on this computer, or, for one on a server you reach with an SSH key,

    {"name": "Actualic", "host": "me@example.com", "options": ["-i", "C:/keys/id"],
     "owner": "actualic", "folder": "/srv/actualic/citrus-scripts"}

owner is the account the bot runs as, when it isn't the one you sign in with. No passwords are kept here.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

CONFIG = "bot.json"
LOADED = ".loaded.json"  # What the bot says it has loaded, written by utilities/citrus_scripts.py.
WAIT = 12  # Seconds to wait for the bot to notice.
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}\.lua")
SEND = ('umask 077; cd "$1" || exit 3; cat > ".$2.new" && mv -f ".$2.new" "$2" || exit 4; i=0; '
        'while [ $i -lt "$4" ] && ! grep -qF "$3" .loaded.json 2>/dev/null; do sleep 0.5; i=$((i+1)); done; '
        'cat .loaded.json 2>/dev/null || true')
REMOVE = ('cd "$1" || exit 3; rm -f -- "$2" || exit 4; i=0; '
          'while [ $i -lt "$4" ] && grep -qF "$3" .loaded.json 2>/dev/null; do sleep 0.5; i=$((i+1)); done; '
          'cat .loaded.json 2>/dev/null || true')


class LinkError(Exception):
    """Something about reaching the bot, in words for the person using the executor."""


class Link:
    def __init__(self, folder, name="the bot", host=None, options=(), owner=None):
        self.folder, self.name, self.host = folder, name, host
        self.options, self.owner = list(options), owner

    @classmethod
    def load(cls, path=CONFIG):
        """The link in bot.json, or None when there isn't one."""
        path = Path(path)
        if not path.exists():
            return None
        try:
            kept = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raise LinkError(f"{path} couldn't be read as JSON, so scripts stay on this computer.") from None
        texts = ("folder", "name", "host", "owner")
        if (not isinstance(kept, dict) or not kept.get("folder")
                or any(not isinstance(kept[key], str) for key in texts if kept.get(key) is not None)
                or not isinstance(kept.get("options", []), list)
                or any(not isinstance(option, str) for option in kept.get("options", []))
                or str(kept.get("host") or "").startswith("-")):
            raise LinkError(f"{path} needs a folder, and a host if the bot is on a server. See citrus/GUIDE.md.")
        return cls(kept["folder"], kept.get("name") or "the bot", kept.get("host"), kept.get("options", ()),
                   kept.get("owner"))

    def send(self, name, text):
        """Put a script on the bot and wait until it's loaded. Returns its command names."""
        self._check(name)
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        loaded = self._change(SEND, name, f'"{name}": {{"sha256": "{digest}"', data).get(name)
        if loaded is None or loaded.get("sha256") != digest:
            raise LinkError(f"It's saved on {self.name}, but {self.name} hasn't loaded it. "
                            "Check that the bot is running and up to date.")
        if loaded.get("problems"):
            raise LinkError(f"{self.name} says: " + " ".join(loaded["problems"]))
        return loaded.get("commands", [])

    def remove(self, name):
        """Take a script off the bot. The copy on this computer stays."""
        self._check(name)
        if name in self._change(REMOVE, name, f'"{name}": {{', b""):
            raise LinkError(f"It's deleted from {self.name}, but its commands are still loaded.")

    @staticmethod
    def _check(name):
        if not FILE_NAME.fullmatch(name):
            raise LinkError("Name the file with letters, numbers, - and _ only, like my-script.lua.")

    def _change(self, action, name, marker, data):
        text = (self._remote if self.host else self._local)(action, name, marker, data)
        try:
            files = json.loads(text or "{}").get("files", {})
        except (ValueError, AttributeError):
            files = {}
        return files if isinstance(files, dict) else {}

    def _local(self, action, name, marker, data):
        folder = Path(self.folder).expanduser()
        report = folder / LOADED
        try:
            if action is SEND:
                fresh = folder / f".{name}.new"
                fresh.write_bytes(data)
                os.replace(fresh, folder / name)
            else:
                (folder / name).unlink(missing_ok=True)
        except OSError as error:
            raise LinkError(f"Couldn't change {folder}: {error.strerror or type(error).__name__}.") from None
        end = time.monotonic() + WAIT
        while True:
            try:
                text = report.read_text(encoding="utf-8")
            except OSError:
                text = ""
            if (marker in text) == (action is SEND) or time.monotonic() > end:
                return text
            time.sleep(0.2)

    def _remote(self, action, name, marker, data):
        command = shlex.join(["sh", "-c", action, "sh", self.folder, name, marker, str(WAIT * 2)])
        if self.owner:
            command = f"cd / && sudo -n -u {shlex.quote(self.owner)} {command}"
        try:
            done = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", *self.options, self.host, command],
                input=data, capture_output=True, timeout=WAIT + 25,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise LinkError("This computer doesn't have ssh, which reaches the bot's server.") from None
        except subprocess.TimeoutExpired:
            raise LinkError(f"{self.name}'s server didn't answer in time.") from None
        if done.returncode == 255:
            raise LinkError(f"Couldn't sign in to {self.name}'s server.")
        if done.returncode:
            raise LinkError(f"{self.name}'s server wouldn't change its scripts folder (exit {done.returncode}).")
        return done.stdout.decode("utf-8", errors="replace")
