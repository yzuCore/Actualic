"""Turn operational data into the control centre's moods. No I/O here."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Mood(str, Enum):
    OFFLINE = "offline"
    ONLINE = "online"
    STARTING = "starting"
    MAINTENANCE = "maintenance"
    TESTING = "testing"
    ERROR = "error"
    LOST = "lost"


LABELS = {
    Mood.OFFLINE: ("OFFLINE", "not running"),
    Mood.ONLINE: ("ONLINE", "healthy"),
    Mood.STARTING: ("STARTING", "starting up or deploying"),
    Mood.MAINTENANCE: ("MAINTENANCE", "maintenance mode"),
    Mood.TESTING: ("TESTING", "running regression tests"),
    Mood.ERROR: ("ERROR", "needs attention"),
    Mood.LOST: ("CONNECTION LOST", "no contact"),
}

# Lifecycle events from management.monitor.SafeEvents that mean the bot itself failed.
FATAL_EVENTS = frozenset({"Startup failed", "Dashboard bind failed", "Dashboard origin invalid"})
# Errors per window before a burst counts as an operational failure rather than noise.
ERROR_BURST = 5
# How long Discord may stay disconnected after start-up before it counts as lost contact.
CONNECT_GRACE = 90


@dataclass
class Snapshot:
    """One bot instance as the console last saw it. None means unknown."""

    name: str
    reachable: bool = True  # could the console reach the host or status file at all
    service: str | None = None  # active, inactive, failed, activating, deactivating
    discord: bool | None = None
    version: str | None = None
    uptime: float | None = None  # seconds
    latency_ms: float | None = None
    memory_bytes: int | None = None
    cpu_percent: float | None = None
    maintenance: bool = False
    maintenance_reason: str | None = None  # manual, update or work, from management.maintenance
    tests: str | None = None  # running, passed, warning, failed
    github_checks: str | None = None
    tests_label: str | None = None
    tests_done: int | None = None
    tests_total: int | None = None
    deploy_step: str | None = None
    deploy_progress: float | None = None  # 0 to 1
    recent_errors: int = 0
    recent_warnings: int = 0
    fatal_event: str | None = None
    notes: list = field(default_factory=list)


def classify(snap: Snapshot) -> Mood:
    """Pick one mood. Ordered by what the operator most needs to know."""
    if not snap.reachable:
        return Mood.LOST
    if snap.deploy_step is not None:
        return Mood.TESTING if snap.tests == "running" else Mood.STARTING
    if snap.tests == "failed" or snap.service == "failed" or snap.fatal_event:
        return Mood.ERROR
    if snap.service in ("activating", "deactivating"):
        return Mood.STARTING
    if snap.tests == "running":
        return Mood.TESTING
    if snap.service in (None, "inactive", "stopped") and not snap.discord:
        return Mood.OFFLINE
    if snap.discord is not True:
        young = snap.uptime is not None and snap.uptime < CONNECT_GRACE
        return Mood.STARTING if young else Mood.LOST
    # Failed GitHub checks are about the code, not the running bot: a note and a brief flash, not red.
    if snap.recent_errors >= ERROR_BURST:
        return Mood.ERROR
    if snap.maintenance:
        return Mood.MAINTENANCE
    return Mood.ONLINE


MAINTENANCE_MEANINGS = {
    "manual": "maintenance mode · turned on in Discord or here",
    "update": "maintenance mode · updating",
    "work": "maintenance mode · code is being changed",
}


def meaning(snap: Snapshot, mood: Mood) -> str:
    if snap.tests_label:
        if mood == Mood.TESTING:
            return f"running {snap.tests_label} on this PC"
        if mood == Mood.ERROR and snap.tests == "failed":
            return f"local tests failed · {snap.tests_label}"
    if mood == Mood.LOST and snap.reachable and snap.discord is None:
        return "Discord heartbeat unavailable"
    if mood == Mood.MAINTENANCE:
        return MAINTENANCE_MEANINGS.get(snap.maintenance_reason, LABELS[mood][1])
    return LABELS[mood][1]


def health_note(snap: Snapshot) -> str | None:
    """A short line for recoverable trouble that doesn't change the mood."""
    if snap.github_checks == "failed":
        return github_failure(snap)
    if snap.recent_errors and snap.recent_errors < ERROR_BURST:
        return f"{snap.recent_errors} recoverable error{'s' * (snap.recent_errors != 1)} recently"
    if snap.tests == "warning":
        return "Local regression tests passed with warnings"
    if snap.recent_warnings:
        return f"{snap.recent_warnings} warning{'s' * (snap.recent_warnings != 1)} recently"
    return None


# How long the status blinks amber after GitHub checks start failing, before it settles back.
CHECKS_FLASH = 8.0
CHECKS_LABEL = "CHECKS FAILED"


def checks_flashing(ends: float | None, mood: Mood, now: float) -> bool:
    """True while a new GitHub failure should blink amber over an otherwise calm status."""
    return ends is not None and now < ends and mood in (Mood.ONLINE, Mood.MAINTENANCE)


def github_failure(snap: Snapshot) -> str:
    branch = "main" if snap.name == "production" else "development"
    return f"GitHub tests failing on {branch}"


def duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "-"
    seconds = int(seconds)
    days, rest = divmod(seconds, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def size(value: int | None) -> str:
    if value is None:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return "-"
