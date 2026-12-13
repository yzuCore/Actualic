"""Record what the control centre saw and play it back later, eye included.

A recording is JSON lines of status readings and log lines, kept in runtime/control-centre/recordings.
It holds what the screen showed (bot states and log text), never settings or keys.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path

from management.control_centre.backend import LogLine
from management.control_centre.status import Snapshot

LIMIT = 20 * 2**20  # a recording stops itself at 20 MB
SNAPSHOT_FIELDS = {item.name for item in fields(Snapshot)}
LOG_FIELDS = {item.name for item in fields(LogLine)}


def folder(runtime):
    return Path(runtime) / "control-centre" / "recordings"


class Recorder:
    def __init__(self, runtime, title="control centre", clock=time.time):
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
        data = json.dumps(event, separators=(",", ":")) + "\n"
        with self.lock:
            if self.size + len(data) > LIMIT:
                self.full = True
                return
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(data)
            self.size += len(data)


def read(path):
    events = []
    path = Path(path)
    if path.stat().st_size > LIMIT:
        raise ValueError("That recording exceeds the 20 MiB replay limit.")
    with path.open(encoding="utf-8") as stream:
        for row in stream:
            try:
                event = json.loads(row)
            except ValueError:
                continue  # a recording cut off mid-line still plays up to there
            if isinstance(event, dict) and isinstance(event.get("t"), (int, float)):
                events.append(event)
    return events


def snapshot(data):
    return Snapshot(**{key: value for key, value in data.items() if key in SNAPSHOT_FIELDS})


def log_line(data):
    return LogLine(**{key: value for key, value in data.items() if key in LOG_FIELDS})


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
        self.speed = max(0.1, float(speed))
        self.clock = clock
        self.begun = clock()
        self.first = self.events[0]["t"]
        self.next = 0
        self.current = {}
        self.pending = []  # log lines passed while reading status, handed out by the next logs()
        names = []
        for event in self.events:
            for name in event.get("snaps", {}):
                if name not in names:
                    names.append(name)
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
