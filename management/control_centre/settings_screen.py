"""The Control Centre's settings page: your chat profile and picture, the chat, the eye, motion and sound.

Nothing changes until Save.
"""

import json
from pathlib import Path

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, Label, Select, Static, Switch

from .chat import profile
from .chat.avatars import PRESETS, clean_avatar, from_image, render
from .chat.protocol import COLOURS, MAX_NAME
from .eye_preferences import BACKGROUNDS, FORMS, THEMES, _write, load_scene, load_theme, preference_path
from .palette import AMBER, BG, DIM, FAINT, GREEN, LINE, LINE_HI, PANEL, PURPLE, RAISED, RED, TEXT

QUALITIES = ("auto", "high", "medium", "low")
APP_DEFAULTS = {"reduced_motion": False, "quality": "auto", "strange_sounds": True}


def app_settings_path(home=None):
    return Path(home or preference_path().parent) / "settings.json"


def load_app_settings(home=None):
    try:
        data = json.loads(app_settings_path(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data = data if isinstance(data, dict) else {}
    return {"reduced_motion": data.get("reduced_motion") is True,
            "quality": data.get("quality") if data.get("quality") in QUALITIES else "auto",
            "strange_sounds": data.get("strange_sounds") is not False}


def save_app_settings(values, home=None):
    clean = {**APP_DEFAULTS, **load_app_settings(home), **{k: v for k, v in values.items() if k in APP_DEFAULTS}}
    clean = {"reduced_motion": clean["reduced_motion"] is True,
             "quality": clean["quality"] if clean["quality"] in QUALITIES else "auto",
             "strange_sounds": clean["strange_sounds"] is not False}
    _write(app_settings_path(home), json.dumps(clean, indent=2))
    return clean


class AvatarTile(Widget, can_focus=True):
    """One picture to choose: click it or press Enter or Space."""

    DEFAULT_CSS = f"""
    AvatarTile {{ width: 12; height: 6; padding: 0 1; border: round {LINE}; background: {PANEL}; }}
    AvatarTile:focus {{ border: round {LINE_HI}; }}
    AvatarTile.chosen {{ border: round {AMBER}; }}
    """
    BINDINGS = [Binding("enter,space", "pick", "Choose", show=False)]

    def __init__(self, avatar, words):
        super().__init__()
        self.avatar, self.words = avatar, words

    def render(self):
        text = render(self.avatar, PANEL.lstrip("#"))
        text.append("\n")
        text.append(self.words[:8].center(8), style=TEXT if self.has_class("chosen") else DIM)
        return text

    def on_click(self):
        self.action_pick()

    def action_pick(self):
        self.screen.choose_avatar(self.avatar)


class SettingsScreen(ModalScreen):
    """Returns a dict of what to change, or None if nothing was saved."""

    BINDINGS = [Binding("escape", "cancel", "Cancel"), Binding("ctrl+s", "save", "Save")]
    DEFAULT_CSS = f"""
    SettingsScreen {{ background: {BG} 85%; align: center middle; }}
    SettingsScreen #sheet {{ width: 92; max-width: 98%; height: 94%; border: round {LINE_HI}; background: {PANEL};
                             padding: 0 2; border-title-color: {PURPLE}; border-title-style: bold; }}
    SettingsScreen .section {{ color: {PURPLE}; text-style: bold; margin-top: 1; }}
    SettingsScreen .rule {{ color: {LINE}; height: 1; }}
    SettingsScreen Label {{ color: {DIM}; margin-top: 1; }}
    SettingsScreen .hint {{ color: {FAINT}; }}
    SettingsScreen Input {{ background: {RAISED}; color: {TEXT}; border: tall {LINE}; }}
    SettingsScreen Input:focus {{ border: tall {PURPLE}; }}
    SettingsScreen Select {{ width: 32; }}
    SettingsScreen .row {{ height: auto; }}
    SettingsScreen .switch-row {{ height: 3; margin-top: 1; }}
    SettingsScreen .switch-row Static {{ width: 1fr; padding: 1 0 0 1; color: {TEXT}; }}
    SettingsScreen #tiles {{ height: auto; layout: grid; grid-size: 5; grid-gutter: 0 1; margin-top: 1; }}
    SettingsScreen #picture-row Input {{ width: 1fr; }}
    SettingsScreen #picture-row Button {{ margin-left: 1; }}
    SettingsScreen #picture-said {{ min-height: 1; }}
    SettingsScreen #buttons {{ height: 3; margin: 1 0; align: right middle; }}
    SettingsScreen #buttons Button {{ margin-left: 2; }}
    SettingsScreen #save {{ background: {PURPLE}; color: {BG}; text-style: bold; border: none; }}
    SettingsScreen #save:focus {{ background: {TEXT}; }}
    SettingsScreen #cancel {{ background: {RAISED}; color: {TEXT}; border: none; }}
    """

    def __init__(self, display_name=None, home=None, motion=None, quality=None):
        super().__init__()
        self.home = home
        self.chat = profile.load(home)
        self.app_values = load_app_settings(home)
        if motion is not None:
            self.app_values["reduced_motion"] = motion
        if quality:
            self.app_values["quality"] = quality
        self.avatar = self.chat["avatar"]
        self.display_name = display_name or ""

    def compose(self):
        theme, (form, background) = load_theme(), load_scene()
        with VerticalScroll(id="sheet") as sheet:
            sheet.border_title = "SETTINGS"
            yield Static("PROFILE", classes="section")
            yield Label("Name in the chat")
            yield Input(self.chat["name"], id="name", max_length=MAX_NAME,
                        placeholder=self.display_name or "How others see you")
            yield Label("Name colour")
            yield Select([(name.title(), name) for name in COLOURS], value=self.chat["colour"], id="colour",
                         allow_blank=False)
            yield Label("Picture")
            with Horizontal(id="tiles"):
                for name, (words, _, _) in PRESETS.items():
                    yield AvatarTile(name, words)
                if isinstance(self.avatar, dict):
                    yield AvatarTile(self.avatar, "Yours")
            yield Label("Or use your own picture (any image file; it's shrunk to 8×8)")
            with Horizontal(id="picture-row", classes="row"):
                yield Input(id="picture", placeholder=r"C:\Users\you\Pictures\me.png")
                yield Button("Use picture", id="use-picture")
            yield Static(id="picture-said", classes="hint")

            yield Static("CHAT", classes="section")
            with Horizontal(classes="switch-row"):
                yield Switch(self.chat["autoconnect"], id="autoconnect")
                yield Static("Join the chat when the Control Centre opens")
            with Horizontal(classes="switch-row"):
                yield Switch(self.chat["notify"], id="notify")
                yield Static("Show new messages on the main screen")
            yield Static("Everyone using the Control Centre shares the global chat. For a private one, type "
                         "/private in the chat and give its code to the people you want in.", classes="hint")

            yield Static("EYE", classes="section")
            yield Label("Theme")
            yield Select([(n.title(), n) for n in THEMES], value=theme, id="theme", allow_blank=False)
            yield Label("Form")
            yield Select([(n.title(), n) for n in FORMS], value=form, id="form", allow_blank=False)
            yield Label("Background")
            yield Select([(n.title(), n) for n in BACKGROUNDS], value=background, id="background", allow_blank=False)

            yield Static("MOTION AND SOUND", classes="section")
            with Horizontal(classes="switch-row"):
                yield Switch(self.app_values["reduced_motion"], id="reduced-motion")
                yield Static("Reduced motion: no drifting, blinking or flicker")
            yield Label("Animation quality")
            yield Select([(n.title(), n) for n in QUALITIES], value=self.app_values["quality"], id="quality",
                         allow_blank=False)
            with Horizontal(classes="switch-row"):
                yield Switch(self.app_values["strange_sounds"], id="strange-sounds")
                yield Static("Strange sounds")
            with Horizontal(id="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Save", id="save")

    def on_mount(self):
        self.mark_chosen()
        self.query_one("#name", Input).focus()

    def mark_chosen(self):
        for tile in self.query(AvatarTile):
            tile.set_class(clean_avatar(tile.avatar) == clean_avatar(self.avatar), "chosen")
            tile.refresh()

    def choose_avatar(self, avatar):
        self.avatar = clean_avatar(avatar)
        self.mark_chosen()

    @on(Button.Pressed, "#use-picture")
    @on(Input.Submitted, "#picture")
    def use_picture(self):
        said = self.query_one("#picture-said", Static)
        path = self.query_one("#picture", Input).value.strip().strip('"')
        if not path:
            said.update(Text("Type the path of a picture first.", style=AMBER))
            return
        try:
            picture = from_image(path)
        except ValueError as error:
            said.update(Text(str(error), style=RED))
            return
        for tile in self.query(AvatarTile):
            if tile.words == "Yours":
                tile.remove()
        self.query_one("#tiles").mount(AvatarTile(picture, "Yours"))
        self.avatar = picture
        self.call_after_refresh(self.mark_chosen)
        said.update(Text("Done. Save to keep it.", style=GREEN))

    @on(Button.Pressed, "#cancel")
    def action_cancel(self):
        self.dismiss(None)

    @on(Button.Pressed, "#save")
    def action_save(self):
        value = lambda selector, kind=Input: self.query_one(selector, kind).value  # noqa: E731
        result = {
            "chat": {"name": value("#name"), "colour": value("#colour", Select), "avatar": self.avatar,
                     "autoconnect": value("#autoconnect", Switch), "notify": value("#notify", Switch)},
            "eye": (value("#theme", Select), value("#form", Select), value("#background", Select)),
            "app": {"reduced_motion": value("#reduced-motion", Switch), "quality": value("#quality", Select),
                    "strange_sounds": value("#strange-sounds", Switch)},
        }
        try:
            result["chat"] = profile.save(result["chat"], self.home)
            result["app"] = save_app_settings(result["app"], self.home)
        except OSError as error:
            self.notify(f"Couldn't save the settings ({error.strerror or type(error).__name__}).", severity="error")
            return
        result["chat_changed"] = any(result["chat"][k] != self.chat[k] for k in ("name", "colour", "avatar"))
        self.dismiss(result)
