from pathlib import Path
import os
from random import choice
from tempfile import NamedTemporaryFile


THEMES = ("original", "sentinel", "eclipse", "oracle", "fractured", "mechanical", "void", "binary", "crimson")


def preference_path():
    override = os.environ.get("ACTUALIC_EYE_PREFERENCES")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_CONFIG_HOME")
    return (Path(base) if base else Path.home() / ".config") / "actualic-control-centre" / "eye-theme"


def load_theme():
    try:
        with preference_path().open(encoding="utf-8") as file:
            name = file.read(32).strip()
    except (OSError, UnicodeError):
        return "original"
    return name if name in THEMES else "original"


def save_theme(name):
    if name not in THEMES:
        raise ValueError("Unknown eye theme.")
    path = preference_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            file.write(name + "\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def next_theme(current):
    return THEMES[(THEMES.index(current) + 1) % len(THEMES)]


def select_theme(name, current):
    name = name.casefold()
    if name == "random":
        return choice([theme for theme in THEMES if theme != current])
    if name == "reset":
        return "original"
    if name not in THEMES:
        raise ValueError(f"Unknown eye theme {name!r}. Run `eye themes` to see the options.")
    return name
