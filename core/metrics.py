"""Bounded, process-local operational counters with fixed labels."""

import asyncio
from collections import deque
from threading import Lock
from time import monotonic, perf_counter, time_ns

_TIMINGS = {name: deque(maxlen=256) for name in ("command", "first_reply", "sqlite")}
_TIMINGS["loop_delay"] = deque(maxlen=2400)  # 20 minutes at two samples a second
_RECENT = {}  # name: (when, milliseconds), so an old spike can be told from a current one
RECENT_SECONDS = 600
_MEMORY = {}
_EVENTS = dict.fromkeys(
    (
        "lastfm_hit",
        "lastfm_miss",
        "lastfm_error",
        "lastfm_429",
        "lastfm_success",
        "database_maintenance_success",
        "database_maintenance_error",
        "moderation_recovery_success",
        "moderation_recovery_error",
        "starboard_retries_success",
        "starboard_retries_error",
        "clownboard_retries_success",
        "clownboard_retries_error",
        "message_recovery_success",
        "message_recovery_error",
        "message_capture_busy",
        "newyear_worker_success",
        "newyear_worker_error",
    ),
    0,
)
_LAST_SEEN = {}
_SEQUENCE = 0
_ORDER = {}
_lock = Lock()


def observe(name, seconds):
    taken = round(seconds * 1000, 2)
    with _lock:
        _TIMINGS[name].append(taken)
        if name != "loop_delay":  # Its samples are evenly spaced, so they already have a time limit.
            _RECENT.setdefault(name, deque(maxlen=2048)).append((monotonic(), taken))


def p95(ordered):
    return ordered[(95 * len(ordered) + 99) // 100 - 1]


def event(name):
    global _SEQUENCE
    with _lock:
        _EVENTS[name] += 1
        _LAST_SEEN[name] = time_ns() // 1_000_000_000
        _SEQUENCE += 1
        _ORDER[name] = _SEQUENCE


def memory(used):
    """Record the process's memory in bytes: the first reading, the latest and the highest."""
    with _lock:
        _MEMORY.setdefault("first", used)
        _MEMORY.update(now=used, peak=max(used, _MEMORY.get("peak", 0)))


async def measure_loop_delay(seconds, step=0.5):
    """Sleep, and record how late the event loop woke up. Anything that blocks the bot shows up here."""
    end = perf_counter() + seconds
    while (left := end - perf_counter()) > 0:
        wanted, started = min(step, left), perf_counter()
        await asyncio.sleep(wanted)
        observe("loop_delay", max(0, perf_counter() - started - wanted))


def snapshot():
    with _lock:
        result = dict(_EVENTS, last_seen=dict(_LAST_SEEN), event_order=dict(_ORDER), memory=dict(_MEMORY))
        for name, entries in _TIMINGS.items():
            if entries:
                ordered = sorted(entries)
                result[name] = {
                    "samples": len(ordered),
                    "p95_ms": p95(ordered),
                    "max_ms": ordered[-1],
                }
                recent = sorted(taken for when, taken in _RECENT.get(name, ()) if monotonic() - when <= RECENT_SECONDS)
                if recent:
                    result[name].update(recent_p95_ms=p95(recent), recent_max_ms=recent[-1])
        return result
