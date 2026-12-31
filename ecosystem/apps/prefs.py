from dataclasses import dataclass
import json
import os
from pathlib import Path

from . import themes


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    choices: tuple
    about: str
    default: object = None

    @property
    def start(self):
        return self.choices[0][0] if self.default is None else self.default

    def name(self, value):
        return next((str(name) for known, name in self.choices if known == value), str(value))

    def step(self, value, by):
        values = [known for known, _ in self.choices]
        place = values.index(value) if value in values else values.index(self.start)
        return values[(place + by) % len(values)]


ON_OFF = ((True, "on"), (False, "off"))
OFF_ON = ((False, "off"), (True, "on"))


def numbers(*values, unit=""):
    return tuple((value, f"{value}{unit}") for value in values)


def look(app):
    return (
        Option("theme", "Theme", tuple(themes.names(app)), "The colours. The first is this app's own."),
        Option(
            "accent",
            "Accent",
            tuple((name, "the theme's own" if name == "theme" else name) for name in themes.ACCENTS),
            "Swap the main colour and keep the rest of the theme.",
        ),
        Option(
            "borders",
            "Borders",
            (("round", "round"), ("sharp", "sharp"), ("heavy", "heavy"), ("double", "double"), ("ascii", "plain ASCII")),
            "How boxes and wires are drawn.",
        ),
        Option("scanlines", "Scanlines", OFF_ON, "Shade every other row, like an old monitor."),
        Option("clock", "Clock", (("24", "24 hour"), ("12", "12 hour"), ("off", "off")), "The clock in the corner."),
        Option(
            "boot",
            "Start-up film",
            (("full", "every time"), ("fast", "every time, faster"), ("daily", "once a day"), ("off", "never")),
            "The ASCII film when the app opens. Any key skips it.",
        ),
        Option(
            "motion",
            "Motion",
            (("full", "full"), ("calm", "calm"), ("still", "still")),
            "Calm slows everything down. Still shows no animation at all.",
        ),
        Option("fps", "Smoothness", numbers(24, 30, 12, unit=" frames a second"), "Lower is easier on a slow connection."),
        Option("bell", "Sound", OFF_ON, "Ring the terminal's bell when something needs you."),
    )


class Prefs:
    def __init__(self, folder):
        self.path = Path(folder) / "apps.json" if folder else None
        self.saved = {}
        self.refresh()

    def refresh(self):
        if self.path is not None:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            if isinstance(data, dict):
                self.saved = {app: values for app, values in data.items() if isinstance(values, dict)}

    def get(self, app, option):
        value = self.saved.get(app, {}).get(option.key, option.start)
        known = [choice for choice, _ in option.choices]
        return next((choice for choice in known if choice == value and type(choice) is type(value)), option.start)

    def set(self, app, key, value):
        self.refresh()
        self.saved.setdefault(app, {})[key] = value
        self.write()

    def forget(self, app, keys):
        self.refresh()
        for key in keys:
            self.saved.get(app, {}).pop(key, None)
        self.write()

    def note(self, app, key, value=None):
        if value is None:
            return self.saved.get(app, {}).get(key)
        self.set(app, key, value)

    def write(self):
        if self.path is None:
            return
        temporary = self.path.with_suffix(f".{os.getpid()}.tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(json.dumps(self.saved, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.path)
        except OSError:
            temporary.unlink(missing_ok=True)
