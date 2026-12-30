from __future__ import annotations

import io
import json
import zipfile

HOMES = {"production": "/srv/actualic-production", "beta": "/home/ubuntu/Actualic-development"}
PYTHON = "sudo -n /opt/actualic-management/venv/bin/python -I -B -"
READ_CODE = """
import sys
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
root = Path(ROOT)
names = (root / "management/source-manifest.txt").read_text(encoding="utf-8-sig").splitlines()
with ZipFile(sys.stdout.buffer, "w", ZIP_DEFLATED, strict_timestamps=False) as out:
    for name in dict.fromkeys([*filter(None, names), "management/source-manifest.txt"]):
        path = PurePosixPath(name)
        file = root / name
        if (path.as_posix() != name or path.is_absolute() or any(part.startswith(".") for part in path.parts)
                or set(path.parts) & {"runtime", "legacy", "sessions"}
                or path.suffix in {".key", ".pem", ".sqlite", ".sqlite3", ".log"} or name == "audio/application.yml"):
            continue
        if file.is_file() and file.resolve() == file:
            out.write(file, name)
"""


class Server:
    def __init__(self, backend, ssh):
        self.backend, self.ssh = backend, ssh

    def names(self, bot):
        from management.control_centre.live import REMOTE

        return REMOTE[bot]

    def versions(self):
        bots = json.loads(self.backend.remote("development", "status"))["bots"]
        found = {bot: bots[self.names(bot)].get("version") for bot in HOMES}
        if not all(isinstance(version, str) for version in found.values()):
            raise RuntimeError("One of the bots didn't say which version it runs. Check that both are online.")
        return found

    def files(self, bot):
        reply = self.ssh(f"cd / && {PYTHON}", data=READ_CODE.replace("ROOT)", f"{HOMES[bot]!r})", 1).encode(), timeout=90, check=False)
        if reply.returncode:
            raise RuntimeError(f"The {bot} bot's code couldn't be read, so nothing was sent.")
        with zipfile.ZipFile(io.BytesIO(reply.stdout)) as bundle:
            return {name: bundle.read(name) for name in bundle.namelist()}

    def change(self, bot, action, step, data=b""):
        command = f"cd / && sudo -n {self.backend.vps.COMMAND} {self.names(bot)} {action}"
        reply = self.backend.jobs.run(bot, step, lambda: self.ssh(command, data=data, timeout=None, check=False), True)
        said = (reply.stdout + b"\n" + reply.stderr).decode("utf-8", "replace")
        if reply.returncode:
            rows = [row for row in said.splitlines() if row.strip()]
            raise RuntimeError(f"The server refused it: {' '.join(rows[-3:])[-400:] or 'no reason given'}")
        return said

    def update(self, bot, package):
        return self.change(bot, "update", "Deploying release", package)

    def rollback(self, bot):
        return self.change(bot, "rollback", "Rolling back")
