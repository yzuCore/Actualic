import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import time

CONFIG = "bot.json"
LOADED = ".loaded.json"
WAIT = 12
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}\.lua")
SEND = ('umask 077; cd "$1" || exit 3; cat > ".$2.new" && mv -f ".$2.new" "$2" || exit 4; i=0; '
        'while [ $i -lt "$4" ] && ! grep -qF "$3" .loaded.json 2>/dev/null; do sleep 0.5; i=$((i+1)); done; '
        'cat .loaded.json 2>/dev/null || true')
REMOVE = ('cd "$1" || exit 3; rm -f -- "$2" || exit 4; i=0; '
          'while [ $i -lt "$4" ] && { [ ! -s .loaded.json ] || grep -qF "$3" .loaded.json 2>/dev/null; }; '
          'do sleep 0.5; i=$((i+1)); done; '
          'cat .loaded.json 2>/dev/null || true')


class LinkError(Exception):
    pass


class Link:
    def __init__(self, folder, name="the bot", host=None, options=(), owner=None):
        self.folder, self.name, self.host = folder, name, host
        self.options, self.owner = list(options), owner

    @classmethod
    def load(cls, path=CONFIG):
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
        self._check(name)
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        loaded = (self._change(SEND, name, f'"{name}": {{"sha256": "{digest}"', data) or {}).get(name)
        if not isinstance(loaded, dict) or loaded.get("sha256") != digest:
            raise LinkError(f"It's saved on {self.name}, but {self.name} hasn't loaded it. "
                            "Check that the bot is running and up to date.")
        if loaded.get("problems"):
            raise LinkError(f"{self.name} says: " + " ".join(loaded["problems"]))
        return loaded.get("commands", [])

    def remove(self, name):
        self._check(name)
        files = self._change(REMOVE, name, f'"{name}": {{', b"")
        if files is None:
            raise LinkError(f"It's deleted from {self.name}, but {self.name} hasn't confirmed that its commands are gone. "
                            "Check that the bot is running and up to date.")
        if name in files:
            raise LinkError(f"It's deleted from {self.name}, but its commands are still loaded.")

    @staticmethod
    def _check(name):
        if not FILE_NAME.fullmatch(name):
            raise LinkError("Name the file with letters, numbers, - and _ only, like my-script.lua.")

    def _change(self, action, name, marker, data):
        return self._files((self._remote if self.host else self._local)(action, name, marker, data))

    @staticmethod
    def _files(text):
        try:
            files = json.loads(text).get("files")
        except (ValueError, AttributeError):
            return None
        return files if isinstance(files, dict) else None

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
            settled = marker in text if action is SEND else marker not in text and self._files(text) is not None
            if settled or time.monotonic() > end:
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
