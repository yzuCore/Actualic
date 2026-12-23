from pathlib import Path
import json
import os
import re
import subprocess
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

DAY = 86400
AGENT = "Actualic-Pulse/1.0 (production status publisher)"
# Public addresses only. Verification answers 404 at its root, so any answer below 500 means it's working.
SERVICES = {
    "dashboard": ("https://dashboard.actualic.net/", 399),
    "verification": ("https://verify.actualic.net/", 499),
}
DISCORD_STATUS = "https://discordstatus.com/api/v2/status.json"


def read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def service_sample(state, pid, heartbeat, now):
    if state in {"inactive", "failed", "deactivating"}:
        return "down", None
    if state != "active" or pid <= 0 or not isinstance(heartbeat, dict):
        return "unknown", None
    updated = heartbeat.get("updated")
    ready = heartbeat.get("ready")
    if (heartbeat.get("pid") != pid or type(ready) is not bool
            or type(updated) not in {int, float} or not 0 <= now - updated <= 45):
        return "unknown", None
    latency = heartbeat.get("latency")
    return ("up", latency if type(latency) is int and 0 <= latency <= 10_000 else None) if ready else ("down", None)


def kept(previous, slot, kind=bool, seconds=30 * DAY):
    """The saved samples that are still well formed and recent enough to use."""
    if not isinstance(previous, dict):
        return {}
    return {int(key): value for key, value in previous.items()
            if key.isascii() and key.isdecimal() and len(key) <= 12
            and type(value) is kind and slot - seconds < int(key) <= slot}


def sample_windows(previous, slot, current):
    samples = kept(previous, slot)
    if current != "unknown":
        samples[slot] = current == "up"
    windows = []
    end = slot + 300
    for label, seconds in (("24 hours", 86400), ("7 days", 604800), ("30 days", 2592000)):
        start = end - seconds
        entries = [(key, value) for key, value in samples.items() if start <= key < end]
        buckets = [[] for _ in range(12)]
        for key, value in entries:
            buckets[(key - start) // (seconds // 12)].append(value)
        windows.append({"label": label, "up": sum(value for _, value in entries), "total": len(entries),
                        "buckets": ["unknown" if not values else "up" if all(values) else "down"
                                    for values in buckets]})
    return samples, windows


def daily(samples, slot):
    """[checks online, checks made] for each of the last 30 UTC days, today last."""
    days = [[0, 0] for _ in range(30)]
    for key, value in samples.items():
        index = 29 - (slot // DAY - key // DAY)
        if 0 <= index < 30:
            days[index][0] += value
            days[index][1] += 1
    return days


def interruptions(samples, limit=5):
    """The newest runs of failed checks: when each began, and the first good check after it."""
    runs, start = [], None
    for key in sorted(samples):
        if not samples[key]:
            start = key if start is None else start
        elif start is not None:
            runs.append({"start": start, "end": key})
            start = None
    if start is not None:
        runs.append({"start": start, "end": None})
    return runs[::-1][:limit]


def hourly_latency(latencies, slot):
    """The average response time in each of the last 24 hours, or None for an hour without one."""
    start = slot + 300 - DAY
    hours = [[] for _ in range(24)]
    for key, value in latencies.items():
        if start <= key <= slot:
            hours[(key - start) // 3600].append(value)
    return [round(sum(values) / len(values)) if values else None for values in hours]


def answer(url, highest, timeout=5):
    """Whether a public address answers: "up", "down", or "unknown" when the reply proves neither."""
    try:
        with urlopen(Request(url, headers={"User-Agent": AGENT}), timeout=timeout) as response:
            code = response.status
    except HTTPError as error:
        code = error.code
    except (OSError, ValueError):
        return "down"
    return "up" if code <= highest else "down" if code >= 500 else "unknown"


def discord_state(timeout=5):
    """What Discord's own status page says."""
    try:
        with urlopen(Request(DISCORD_STATUS, headers={"User-Agent": AGENT}), timeout=timeout) as response:
            indicator = json.loads(response.read(20_000))["status"]["indicator"]
        return {"none": "up", "minor": "degraded", "major": "degraded", "critical": "down"}[indicator]
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


def check_services(checks, seconds=7):
    """Run every check at once. One that hasn't finished in time is unknown, and can't hold up the rest."""
    results = dict.fromkeys(checks, "unknown")

    def run(name, check):
        results[name] = check()

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in checks.items()]
    for thread in threads:
        thread.start()
    end = time.monotonic() + seconds
    for thread in threads:
        thread.join(max(0, end - time.monotonic()))
    return dict(results)


def without_local_faults(states):
    """If nothing outside answered at all, the server's own connection is the likely cause, so blame no service."""
    if any(state in {"up", "degraded"} for state in states.values()):
        return states
    return dict.fromkeys(states, "unknown")


def service_history(previous, slot, states):
    """Add this check to each service's saved history, and total up what has been measured."""
    previous = previous if isinstance(previous, dict) else {}
    history, report = {}, []
    for name, state in states.items():
        samples = kept(previous.get(name), slot)
        if state != "unknown":
            samples[slot] = state != "down"
        history[name] = samples
        report.append({"id": name, "state": state, "up": sum(samples.values()), "total": len(samples)})
    return history, report


def running_details(heartbeat, current, notes, now):
    """When the bot started, whether it's in maintenance, and its version. Only from a trusted heartbeat."""
    live = current == "up"
    created = heartbeat.get("created") if live else None
    version = notes.get("version") if isinstance(notes, dict) else None
    return {
        "started": int(created) if type(created) in {int, float} and 0 < created <= now else None,
        "maintenance": live and heartbeat.get("maintenance") is True,
        "release": version if isinstance(version, str) and re.fullmatch(r"\d{4}(\.\d{1,3}){3}", version) else None,
    }


def write(file, data):
    staged = file.with_suffix(".new")
    staged.write_text(json.dumps(data, separators=(",", ":")), encoding="utf8")
    staged.replace(file)


def main():
    os.umask(0o077)
    base = Path(os.environ["STATE_DIRECTORY"])
    service = os.environ.get("ACTUALIC_PULSE_SERVICE", "actualic-prod.service")
    heartbeat_path = Path(os.environ.get("ACTUALIC_PULSE_HEARTBEAT", "/srv/actualic-production/runtime/status.json"))
    notes_path = Path(os.environ.get("ACTUALIC_PULSE_RELEASE",
                                     "/srv/actualic-production/config/release_notes.json"))
    now = int(time.time())
    slot = now // 300 * 300
    try:
        output = subprocess.check_output(["systemctl", "show", "-p", "ActiveState", "-p", "MainPID",
                                          service], text=True, timeout=5)
        values = dict(line.split("=", 1) for line in output.splitlines())
        state, pid = values["ActiveState"], int(values["MainPID"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        state, pid = "", 0
    heartbeat = read_json(heartbeat_path, {})
    # The bot reports in every couple of seconds, so compare with the exact time, read after its report.
    current, latency = service_sample(state, pid, heartbeat, time.time())
    path = base / "samples.json"
    samples, windows = sample_windows(read_json(path, {}), slot, current)
    write(path, samples)
    latencies = kept(read_json(base / "latency.json", {}), slot, int, DAY)
    if latency is not None:
        latencies[slot] = latency
    write(base / "latency.json", latencies)
    checks = {name: lambda url=url, highest=highest: answer(url, highest)
              for name, (url, highest) in SERVICES.items()}
    states = without_local_faults(check_services({**checks, "discord": discord_state}))
    history, services = service_history(read_json(base / "services.json", {}), slot, states)
    write(base / "services.json", history)
    notices = read_json(base / "notices.json", [])
    if not isinstance(notices, list):
        notices = []
    notices = [notice[:240] for notice in notices if isinstance(notice, str)][:10]
    snapshot = {"updated": now, "current": current, "latency": latency,
                "windows": windows, "notices": notices,
                "detail": {**running_details(heartbeat, current, read_json(notes_path, {}), now),
                           "days": daily(samples, slot), "speed": hourly_latency(latencies, slot),
                           "interruptions": interruptions(samples), "services": services}}
    write(base / "pulse.json", snapshot)
    token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "publish-token").read_text().strip()
    request = Request(
        "https://actualic-pulse-prod.actualic-pulse-cloud.workers.dev/publish",
        data=(base / "pulse.json").read_bytes(), method="PUT",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "User-Agent": AGENT},
    )
    try:
        with urlopen(request, timeout=12) as response:
            if response.status != 204:
                raise OSError("Publish rejected")
    except OSError:
        raise SystemExit("Production Pulse could not publish. The timer will retry.") from None
    print("Production Pulse snapshot published.")


if __name__ == "__main__":
    main()
