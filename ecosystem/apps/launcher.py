import os
from pathlib import Path
import subprocess
import sys

from textual.binding import Binding

from . import themes
from .films import FILMS
from .kit import StudioApp
from .kit_names import LINES, NAMES
from .prefs import Option

KEYS = tuple(NAMES)
WINDOWS = os.name == "nt"


CODE = Path(__file__).resolve().parents[2]


def command(key, sample=False, still=False):
    return [
        sys.executable,
        "-B",
        "-m",
        "ecosystem",
        key,
        *(["--sample"] if sample else []),
        *(["--reduced-motion"] if still else []),
    ]


class Launcher(StudioApp):
    key = "studio"
    USES = ("lastfm_user", "bot", "database", "lavalink", "guild", "env_file")
    ABOUT = (
        "Eight separate apps. Each has its own window, look and settings, and you can have several open at once. "
        "This one only starts them, and sets where they find their data."
    )
    OWN = (
        Option(
            "where",
            "Open apps",
            (("window", "in a new window"), ("here", "in this window")) if WINDOWS else (("here", "in this window"),),
            "In this window, quitting the app brings you back here.",
        ),
        Option(
            "preview",
            "Preview",
            (("film", "the app's film"), ("still", "a still picture"), ("off", "off")),
            "What's shown beside the list.",
        ),
        Option("rows", "List", (("roomy", "roomy"), ("tight", "tight")), "How much room each app gets."),
        Option("after", "After opening", (("stay", "stay here"), ("close", "close this")), "For apps in a new window."),
    )
    GUIDE = (
        (
            "Opening",
            (
                ("1 to 8", "Open that app"),
                ("↑ ↓", "Look at another one"),
                ("Enter", "Open it"),
                ("w", "In a new window or in this one"),
                ("m", "Open it with made-up data"),
            ),
        ),
        ("More", (("r", "Check the connections again"), ("h", "The eye, full screen"))),
    )
    BINDINGS = [
        *(Binding(str(i + 1), f"open({i})", show=False) for i in range(8)),
        Binding("up,k", "move(-1)", show=False),
        Binding("down,j", "move(1)", show=False),
        Binding("enter,space", "open", show=False),
        Binding("w", "where", show=False),
        Binding("m", "sample", show=False),
        Binding("r", "check", show=False),
        Binding("h", "eye", show=False),
    ]

    def __init__(self, root=None, **kwargs):
        super().__init__(**kwargs)
        self.root = Path(root or Path.cwd())
        self.title = "Actualic Studio"
        self.at, self.since, self.films, self.links, self.running = 0, 0.0, {}, [], {}
        self.moving = True
        self.state, self.source = "file", ""

    def film(self):
        colours = self.ink if self.ink.dark else themes.ink("studio")
        return FILMS["studio"](
            colours, "Actualic", LINES["studio"], self.film_facts, streams=[themes.HOUSE[key][3] for key in KEYS]
        )

    def facts(self):
        ready = [name.casefold() for name, good, _ in self.links if good]
        return [
            ("ok", "eight apps ready"),
            ("ok" if ready else "off", ", ".join(ready) + " set up" if ready else "no live data set up yet"),
        ]

    def start(self):
        self.action_check()

    def action_check(self):
        if self.sources is not None:
            self.fetch("", self.sources.connections, self.checked)

    def checked(self, links):
        self.links = links

    def action_move(self, by):
        self.at, self.since = (self.at + by) % 8, self.clock_run
        self.changed()

    def pick(self, i):
        if i == self.at:
            return self.action_open()
        self.action_move(i - self.at)

    def action_where(self):
        option = self.option["where"]
        self.set_pref(option, option.step(self.pref("where"), 1))
        self.say(f"Apps open {option.name(self.pref('where'))}.", seconds=3)

    def action_sample(self):
        self.action_open(sample=True)

    def action_open(self, i=None, sample=False):
        self.at = self.at if i is None else i
        key = KEYS[self.at]
        start = command(key, sample or self.sources is None, self.still)
        place = {"cwd": CODE, "env": {**os.environ, "ACTUALIC_STUDIO_FOLDER": str(self.root)}}
        try:
            if self.pref("where") == "window":
                self.running[key] = subprocess.Popen(start, **place, creationflags=subprocess.CREATE_NEW_CONSOLE)
                self.say(f"{NAMES[key]} is opening in its own window.")
                if self.pref("after") == "close":
                    self.exit()
            else:
                with self.suspend():
                    subprocess.run(start, **place, check=False)
                self.prefs.refresh()
                self.dress()
        except OSError as error:
            self.say(f"{NAMES[key]} couldn't be opened ({error.strerror or 'unknown error'}).", "bad")
        self.changed()

    def action_eye(self):
        from management.control_centre.eye_screen import EyeApp, EyeScreen

        self.push_screen(EyeScreen(EyeApp(reduced_motion=self.still or self.pref("motion") == "still").motion))

    def things(self):
        return [(NAMES[key], LINES[key], lambda i=i: self.action_open(i)) for i, key in enumerate(KEYS)]

    def draw(self, sheet):
        if self.too_small(sheet, 50, 18):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        x = sheet.put(2, 1, "ACTUALIC ", ink.text, bold=True)
        sheet.put(x, 1, "STUDIO", ink.accent, bold=True)
        sheet.right(w - 2, 1, self.time_now(), ink.dim)
        for i in range(w - 4):
            sheet.put(2 + i, 2, "▔", themes.HOUSE[KEYS[i * 8 // (w - 4)]][3])
        side = w - 46 if w >= 96 and self.pref("preview") != "off" else 0
        width = w - side - (4 if side else 2)
        foot = 6 if h >= 26 else 0
        tall = 3 if self.pref("rows") == "roomy" and h - foot - 5 >= 24 else 2 if h - foot - 5 >= 16 else 1
        for i, key in enumerate(KEYS):
            self.entry(sheet, i, key, 2, 4 + i * tall, width - 1, tall)
        if side:
            self.preview(sheet, w - side - 1, 4, side, h - 6 - foot)
        if foot:
            self.connections(sheet, 2, h - 1 - foot, w - 4, foot - 1)
        self.keys(
            sheet,
            2,
            h - 1,
            (
                ("Enter", "open", "open"),
                ("w", "window" if self.pref("where") == "here" else "here", "where"),
                ("m", "try with samples", "sample"),
                ("t", "theme", "next_theme"),
                ("s", "settings", "settings"),
                ("h", "the eye", "eye"),
                ("?", "help", "help"),
                ("q", "quit", "quit"),
            ),
        )

    def entry(self, sheet, i, key, x, y, width, tall):
        ink, chosen = sheet.ink, i == self.at
        tone = themes.readable(themes.HOUSE[key][3], ink.raised)
        process = self.running.get(key)
        if chosen:
            sheet.fill(x, y, width, max(1, tall - (tall == 3)), ink.tint(tone, 0.20))
            for r in range(max(1, tall - (tall == 3))):
                sheet.put(x, y + r, "▌", tone)
        sheet.put(x + 2, y, i + 1, tone, bold=True)
        sheet.put(x + 5, y, NAMES[key], ink.text if chosen else ink.dim, bold=chosen)
        if process is not None and process.poll() is None:
            sheet.right(x + width - 1, y, "● open", ink.ok)
        if tall > 1:
            sheet.put(x + 5, y + 1, LINES[key], ink.dim if chosen else ink.faint, limit=width - 6)
        sheet.hit(x, y, width, tall, lambda: self.pick(i))

    def preview(self, sheet, x, y, width, height):
        key = KEYS[self.at]
        theme = self.prefs.saved.get(key, {}).get("theme", "house")
        colours = themes.ink(key, theme if theme in themes.SHARED else "house")
        colours = colours if colours.dark else themes.ink(key)
        if (key, colours) not in self.films:
            self.films = {(key, colours): FILMS[key](colours, NAMES[key], LINES[key])}
            self.films[key, colours].skips = False
        film = self.films[key, colours]
        moving = self.pref("preview") == "film" and not self.still and self.pref("motion") != "still"
        at = (self.clock_run - self.since) % (film.seconds + 2.5) if moving else film.seconds * 0.8
        sheet.box(x, y, width, height, NAMES[key], colours.accent, back=colours.bg)
        sheet.fill(x + 1, y + 1, width - 2, height - 2, colours.bg, " ")
        page, sheet.ink = sheet.ink, colours
        try:
            sheet.picture(x + 1, y + 1, film.frame(width - 2, height - 2, min(at, film.seconds * 0.97)))
        finally:
            sheet.ink = page
        sheet.hit(x, y, width, height, self.action_open)

    def connections(self, sheet, x, y, width, height):
        ink = sheet.ink
        sheet.across(x, y, width, ink.line)
        sheet.put(x + 1, y, " Live data ", ink.dim)
        sheet.hit(x, y, width, height, self.action_settings)
        if self.sources is None:
            sheet.put(
                x,
                y + 1,
                "Apps opened from here show made-up data, because Studio was started with --sample.",
                ink.dim,
                limit=width,
            )
            return
        for i, (name, good, detail) in enumerate(self.links[: (height - 1)]):
            sheet.put(x, y + 1 + i, "●" if good else "○", ink.ok if good else ink.faint)
            sheet.put(x + 2, y + 1 + i, name, ink.text)
            sheet.put(x + 18, y + 1 + i, detail, ink.dim, limit=width - 19)

    def scrolled(self, by, event):
        self.action_move(by)


__all__ = ["Launcher", "command"]
