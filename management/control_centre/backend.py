"""What the control centre needs from a console. Each console supplies one backend.

The UI only reads snapshots and logs and asks the backend to run actions, always from a worker
thread, so the bot's own processes never depend on the interface staying up.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from management.control_centre.status import Snapshot


@dataclass(frozen=True)
class LogLine:
    stamp: str  # HH:MM:SS
    level: str  # INFO, WARNING, ERROR, CRITICAL
    instance: str | None
    text: str
    significant: bool = False  # worth a glance from the eye


class Back(Exception):
    """Raised by a terminal action when the operator leaves without changing anything."""


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    run: Callable  # run(instance, emit) -> str | None; emit(text) streams progress lines
    confirm: str | None = None  # word the operator must type first, e.g. DEPLOY
    instances: tuple = ("production", "beta")
    warning: str | None = None  # shown on the confirmation screen
    terminal: bool = False  # runs with the interface suspended, for the existing interactive prompts
    pause: bool = True  # wait for Enter before returning from a terminal action
    confirm_on: tuple | None = None  # instances that need the typed word; None means all of them
    details: Callable | None = None  # details(instance) -> lines shown while confirming, e.g. what would change

    def needs_confirm(self, instance):
        return bool(self.confirm) and (self.confirm_on is None or instance in self.confirm_on)


def failure_message(label, error):
    import subprocess

    if isinstance(error, subprocess.TimeoutExpired):
        return f"{label} timed out. Check its status before retrying."
    if isinstance(error, subprocess.CalledProcessError) and error.returncode == 255:
        return f"{label} lost its SSH connection. Check its status before retrying."
    return f"{label} failed ({type(error).__name__}). Check diagnostics before retrying."


class Backend(Protocol):
    title: str
    demo: bool
    instances: tuple

    def snapshots(self) -> dict[str, Snapshot]: ...

    def logs(self) -> list[LogLine]: ...  # new lines since the previous call

    def actions(self) -> list[Action]: ...
