from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol

from management.control_centre.status import Snapshot


@dataclass(frozen=True)
class LogLine:
    stamp: str
    level: str
    instance: str | None
    text: str
    significant: bool = False


class Back(Exception):
    pass


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    run: Callable
    confirm: str | None = None
    instances: tuple = ("production", "beta")
    warning: str | None = None
    terminal: bool = False
    pause: bool = True
    confirm_on: tuple | None = None
    details: Callable | None = None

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

    def logs(self) -> list[LogLine]: ...

    def actions(self) -> list[Action]: ...
