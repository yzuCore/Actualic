"""Record what the control centre saw and play it back later, eye included.

A recording is JSON lines of status readings and log lines, kept in runtime/control-centre/recordings.
It holds what the screen showed (bot states and log text), never settings or keys.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path

from management.control_centre.backend import LogLine
from management.control_centre.status import Snapshot

LIMIT = 20 * 2**20  # a recording stops itself at 20 MB
SNAPSHOT_TYPES = {item.name: item.type for item in fields(Snapshot)}
LOG_TYPES = {item.name: item.type for item in fields(LogLine)}
FIELD_TYPES = {"str": str, "bool": bool, "int": int, "list": list}


def folder(runtime):
    return Path(runtime) / "control-centre" / "recordings"


class Recorder:
    def __init__(self, runtime, title="control centre", clock=time.monotonic):
        self.clock = clock
        label = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:30].strip("-")
        name = f"{datetime.now():%Y%m%d-%H%M%S-%f}-{label or 'session'}.jsonl"
        self.path = folder(runtime) / name
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.size = 0
        self.full = False

    def write(self, snaps, lines):
        """Called from the poll thread with what the screen is about to show."""
        if self.full or (snaps is None and not lines):
            return
        event = {"t": round(self.clock(), 3)}
        if snaps is not None:
            event["snaps"] = {name: asdict(snap) for name, snap in snaps.items()}
        if lines:
            event["logs"] = [asdict(line) for line in lines]
        data = (json.dumps(event, separators=(",", ":")) + "\n").encode("ascii")
        with self.lock:
            if self.full or self.size + len(data) > LIMIT:
                self.full = True
                return
            with self.path.open("ab") as stream:
                stream.write(data)
            self.size += len(data)


def finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def row_fields(data, types):
    """Validate known fields and ignore newer fields recordings may contain."""
    if not isinstance(data, dict):
        return None
    values = {}
    for name, value in data.items():
        if name not in types:
            continue
        kind, _, nullable = types[name].partition(" | ")
        if value is None and nullable == "None":
            values[name] = value
        elif kind == "float" and finite(value) or type(value) is FIELD_TYPES.get(kind):
            values[name] = value
        else:
            return None
    return values


def read(path):
    events = []
    path = Path(path)
    if path.stat().st_size > LIMIT:
        raise ValueError("That recording exceeds the 20 MiB replay limit.")
    remaining = LIMIT
    with path.open("rb") as stream:
        while row := stream.readline(remaining + 1):
            remaining -= len(row)
            if remaining < 0:
                raise ValueError("That recording exceeds the 20 MiB replay limit.")
            try:
                event = json.loads(row)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict) or not finite(event.get("t")):
                continue
            raw_snaps, raw_logs = event.get("snaps"), event.get("logs")
            snaps, logs = {}, []
            if isinstance(raw_snaps, dict):
                for name, raw in raw_snaps.items():
                    if values := row_fields(raw, SNAPSHOT_TYPES):
                        if values.get("name") == name:
                            snaps[name] = values
            if isinstance(raw_logs, list):
                for raw in raw_logs:
                    values = row_fields(raw, LOG_TYPES)
                    if values is not None and {"stamp", "level", "instance", "text"} <= values.keys():
                        logs.append(values)
            stamp = max(event["t"], events[-1]["t"]) if events else event["t"]
            if snaps or logs or raw_snaps == {}:
                reading = {"t": stamp, "logs": logs}
                if snaps or raw_snaps == {}:
                    reading["snaps"] = snaps
                events.append(reading)
    return events


def snapshot(data):
    return Snapshot(**data)


def log_line(data):
    return LogLine(**data)


class ReplayBackend:
    """Plays a recording at its own pace (or faster). Has no actions: nothing reaches a real bot."""

    demo = False
    replay = True
    poll_interval = 0.5

    def __init__(self, path, speed=1.0, clock=time.monotonic):
        self.events = read(path)
        if not self.events:
            raise ValueError("That recording has no readings.")
        self.title = f"replay · {Path(path).name}"
        speed = float(speed)
        if not finite(speed):
            raise ValueError("Use a finite replay speed, such as 2.")
        self.speed = max(0.1, speed)
        self.clock = clock
        self.begun = clock()
        self.first = self.events[0]["t"]
        self.next = 0
        self.current = {}
        self.pending = []  # log lines passed while reading status, handed out by the next logs()
        names = dict.fromkeys(name for event in self.events for name in event.get("snaps", {}))
        self.instances = tuple(names) or ("local",)

    def position(self):
        return self.first + (self.clock() - self.begun) * self.speed

    def finished(self):
        return self.next >= len(self.events)

    def _advance(self):
        now, lines = self.position(), []
        while self.next < len(self.events) and self.events[self.next]["t"] <= now:
            event = self.events[self.next]
            self.next += 1
            if "snaps" in event:
                self.current = {name: snapshot(data) for name, data in event["snaps"].items()}
            lines += [log_line(data) for data in event.get("logs", [])]
        return lines

    def snapshots(self):
        self.pending += self._advance()
        return {name: Snapshot(**vars(snap)) for name, snap in self.current.items()}

    def logs(self):
        lines, self.pending = self.pending + self._advance(), []
        return lines

    def actions(self):
        return []
