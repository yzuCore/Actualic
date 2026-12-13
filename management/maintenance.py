"""Turn maintenance mode on or off from outside Discord.

Writers (the VPS update step, the control centre, `actualic maintenance`) leave a small request in
the runtime folder; the running bot's monitor applies it within a few seconds and reports the result
in its heartbeat. A request left while the bot is stopped is applied when it next starts.

`only_if` lets an update turn off only the maintenance it turned on, so a manual ?panel or
?maintenance switch made in the meantime is kept.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

REQUEST_NAME = "maintenance-request.json"
REASONS = ("manual", "update", "work")
LABELS = {"manual": "turned on by the owner", "update": "updating", "work": "code is being changed"}


def request_path(runtime):
    return Path(runtime) / REQUEST_NAME


def write_request(runtime, on, reason="manual", only_if=None):
    if not isinstance(on, bool) or reason not in REASONS or only_if not in (None, *REASONS):
        raise ValueError("Invalid maintenance request")
    path = request_path(runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    data = json.dumps({"on": on, "reason": reason, "only_if": only_if, "at": int(time.time())})
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(data)
    os.replace(temporary, path)
    return path


def take_request(runtime):
    """The pending request, removed from disk; None when there is none or it is malformed."""
    path = request_path(runtime)
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError:
        return None
    path.unlink(missing_ok=True)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if (not isinstance(data, dict) or not isinstance(data.get("on"), bool)
            or data.get("reason") not in REASONS or data.get("only_if") not in (None, *REASONS)):
        return None
    return {"on": data["on"], "reason": data["reason"], "only_if": data["only_if"]}


def heartbeat_state(runtime, max_age=20):
    """(maintenance, reason) from a fresh heartbeat, or None when the bot isn't reporting."""
    try:
        beat = json.loads((Path(runtime) / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(beat, dict) or not 0 <= time.time() - float(beat.get("updated") or 0) < max_age:
        return None
    on = beat.get("maintenance") is True
    return on, (beat.get("maintenance_reason") if on else None)


def wait_for(runtime, on, timeout=8.0, interval=0.5):
    """Wait until the heartbeat shows the wanted state. Returns the last state seen (or None)."""
    deadline = time.monotonic() + timeout
    while True:
        state = heartbeat_state(runtime)
        if state is not None and state[0] == on or time.monotonic() >= deadline:
            return state
        time.sleep(interval)


def describe(state):
    if state is None:
        return "The bot isn't reporting; the change applies when it next starts."
    on, reason = state
    return f"Maintenance is on ({LABELS.get(reason, 'turned on by the owner')})." if on else "Maintenance is off."


def main(argv=None, runtime=None):
    """python -m management.maintenance on|off|status [reason] [--only-if reason] [--wait seconds]"""
    from core.paths import RUNTIME

    runtime = runtime or RUNTIME
    args = list(sys.argv[1:] if argv is None else argv)
    wait, only_if = 8.0, None
    if "--wait" in args:
        index = args.index("--wait")
        wait = min(max(float(args[index + 1]), 0.0), 30.0)
        del args[index:index + 2]
    if "--only-if" in args:
        index = args.index("--only-if")
        only_if = args[index + 1]
        del args[index:index + 2]
    if not args or args[0] not in ("on", "off", "status") or len(args) > 2:
        raise SystemExit("Use: on|off|status [manual|update|work] [--only-if reason] [--wait seconds]")
    if args[0] == "status":
        print(describe(heartbeat_state(runtime)))
        return 0
    on = args[0] == "on"
    reason = args[1] if len(args) == 2 else ("work" if on else "manual")
    write_request(runtime, on, reason, only_if)
    state = wait_for(runtime, on, timeout=wait) if wait else heartbeat_state(runtime)
    print(describe(state))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
