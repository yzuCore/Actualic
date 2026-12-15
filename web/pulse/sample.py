from pathlib import Path
import json
import os
import subprocess
import time
from urllib.request import Request, urlopen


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


def sample_windows(previous, slot, current):
    if not isinstance(previous, dict):
        previous = {}
    samples = {int(key): value for key, value in previous.items()
               if key.isascii() and key.isdecimal() and len(key) <= 12
               and type(value) is bool and slot - 30*86400 < int(key) <= slot}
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


def write(file, data):
    staged = file.with_suffix(".new")
    staged.write_text(json.dumps(data, separators=(",", ":")), encoding="utf8")
    staged.replace(file)


def main():
    os.umask(0o077)
    base = Path(os.environ["STATE_DIRECTORY"])
    service = os.environ.get("ACTUALIC_PULSE_SERVICE", "actualic-prod.service")
    heartbeat_path = Path(os.environ.get("ACTUALIC_PULSE_HEARTBEAT", "/srv/actualic-production/runtime/status.json"))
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
    current, latency = service_sample(state, pid, heartbeat, now)
    path = base / "samples.json"
    samples, windows = sample_windows(read_json(path, {}), slot, current)
    write(path, samples)
    notices = read_json(base / "notices.json", [])
    if not isinstance(notices, list):
        notices = []
    notices = [notice[:240] for notice in notices if isinstance(notice, str)][:10]
    snapshot = {"updated": now, "current": current, "latency": latency,
                "windows": windows, "notices": notices}
    write(base / "pulse.json", snapshot)
    token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "publish-token").read_text().strip()
    request = Request(
        "https://actualic-pulse-prod.actualic-pulse-cloud.workers.dev/publish",
        data=(base / "pulse.json").read_bytes(), method="PUT",
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json",
                 "User-Agent": "Actualic-Pulse/1.0 (production status publisher)"},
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
