"""The bot on the server, read over the SSH connection the Control Centre already uses.

Only a PC set up as an operator has config/vps-console.local.json, and it names where the connection's
settings live. Nothing is installed or changed on the server: reader.py is sent each time, runs as the bot's
own user and answers in JSON.
"""

import importlib.util
import json
from pathlib import Path
import subprocess

BOTS = {"production": "actualic-prod", "beta": "actualic-dev"}
READER = Path(__file__).with_name("reader.py")
# The service itself says which user and folder to use, so neither is written down here.
COMMAND = ('u=$(systemctl show {unit} -p User --value); d=$(systemctl show {unit} -p WorkingDirectory --value); '
           'cd / && exec sudo -n -u "$u" "$d/.venv/bin/python" -I -B - {what} "$d"')


def connection(root):
    """The PC's SSH settings for the server, or None when this isn't an operator's PC."""
    try:
        named = json.loads((Path(root) / "config" / "vps-console.local.json").read_text(encoding="utf-8-sig"))
        path = Path(named["entrypoint"]).parent / "vps_common.py"
        if not path.is_file():
            return None
        spec = importlib.util.spec_from_file_location("actualic_studio_ssh", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return [*module.OPTS, module.HOST]
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        return None


class Server:
    def __init__(self, options, run=subprocess.run):
        self.options, self.run = options, run

    def read(self, bot, what):
        """One reading from a bot: its events, rules or music node."""
        from .sources import RemoteError

        if what not in ("events", "rules", "node"):
            raise ValueError("Studio can't read that from the server.")
        command = COMMAND.format(unit=BOTS[bot], what=what)
        try:
            done = self.run(["ssh", *self.options, command], input=READER.read_bytes(), capture_output=True,
                            timeout=25, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise RemoteError("the server took too long to answer") from None
        except OSError:
            raise RemoteError("SSH isn't available on this PC") from None
        if done.returncode == 255:
            raise RemoteError("couldn't reach the server over SSH")
        try:
            answer = json.loads(done.stdout)
        except ValueError:
            raise RemoteError("the server couldn't run Studio's reader") from None
        if "error" in answer:
            raise RemoteError(str(answer["error"]))
        return answer["data"]
