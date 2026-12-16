"""Which eye to draw: its colour theme, its form, what's behind it, and named looks that set all three."""

from pathlib import Path
import os
from random import choice
from tempfile import NamedTemporaryFile


THEMES = ("original", "sentinel", "eclipse", "oracle", "fractured", "mechanical", "void", "binary", "crimson")
FORMS = ("human", "feline", "dragon", "orb", "lens", "insect", "planet", "hologram", "classic")
# "auto" follows the bot: calm stars when it's online, a storm when it breaks.
BACKGROUNDS = ("auto", "none", "stars", "warp", "nebula", "aurora", "rain", "embers", "grid", "tunnel", "storm", "ripples")
LOOKS = {  # name: (theme, form, background)
    "actualic": ("original", "human", "auto"),
    "classic": ("original", "classic", "none"),
    "familiar": ("original", "feline", "rain"),
    "wyrm": ("crimson", "dragon", "embers"),
    "abyss": ("void", "orb", "nebula"),
    "reactor": ("mechanical", "lens", "grid"),
    "hive": ("binary", "insect", "tunnel"),
    "saturn": ("oracle", "planet", "stars"),
    "ghost": ("sentinel", "hologram", "ripples"),
    "tempest": ("fractured", "human", "storm"),
    "voyager": ("eclipse", "planet", "warp"),
    "northern": ("original", "dragon", "aurora"),
}
KINDS = {"form": FORMS, "background": BACKGROUNDS}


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


def scene_path():
    """The form and background sit beside the theme, in a file of their own, so older versions still read theirs."""
    path = preference_path()
    return path.with_name(path.name + "-scene")


def load_scene():
    """The saved (form, background)."""
    try:
        with scene_path().open(encoding="utf-8") as file:
            form, background = (file.read(64).split() + ["", ""])[:2]
    except (OSError, UnicodeError):
        form = background = ""
    return form if form in FORMS else "human", background if background in BACKGROUNDS else "auto"


def save_scene(form, background):
    if form not in FORMS or background not in BACKGROUNDS:
        raise ValueError("Unknown eye form or background.")
    _write(scene_path(), f"{form} {background}")


def save_theme(name):
    if name not in THEMES:
        raise ValueError("Unknown eye theme.")
    _write(preference_path(), name)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            file.write(text + "\n")
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def next_theme(current):
    return THEMES[(THEMES.index(current) + 1) % len(THEMES)]


def following(kind, current):
    """The next form or background in the list."""
    names = KINDS[kind]
    return names[(names.index(current) + 1) % len(names)]


def select(kind, name, current):
    """A form or background by name, or `random` or `reset`."""
    name, names = name.casefold(), KINDS[kind]
    if name == "random":
        return choice([other for other in names if other not in (current, "none")])
    if name == "reset":
        return names[0]
    if name not in names:
        raise ValueError(f"Unknown eye {kind} {name!r}. Run `eye {kind}s` to see the options.")
    return name


def cycle(motion, kind):
    """Show and save the next theme, form or background. Returns its name. Raises OSError if it can't be saved."""
    if kind == "theme":
        name = next_theme(motion.theme)
        save_theme(name)
        motion.set_theme(name)
        return name
    form, background = motion.next_form, motion.background
    name = following(kind, form if kind == "form" else background)
    form, background = (name, background) if kind == "form" else (form, name)
    save_scene(form, background)
    motion.set_form(form)
    motion.set_background(background)
    return name


def select_theme(name, current):
    name = name.casefold()
    if name == "random":
        return choice([theme for theme in THEMES if theme != current])
    if name == "reset":
        return "original"
    if name not in THEMES:
        raise ValueError(f"Unknown eye theme {name!r}. Run `eye themes` to see the options.")
    return name
