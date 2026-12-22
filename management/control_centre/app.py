"""The Actualic control centre: a Textual front end shared by the management and VPS consoles."""

from __future__ import annotations

import os
import time
from collections import deque
from dataclasses import replace
from functools import partial

from rich.text import Text
from textual import events, on
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import Input, RichLog, Static

from management.control_centre.animator import AMBER, STYLES, Animator
from .eye_preferences import following, load_scene, load_theme, next_theme, save_scene, save_theme
from .eye_widget import EyeView
from management.control_centre.animator import Style as EyeStyle
from management.control_centre.accounts import ViewOnly
from management.control_centre.alerts import Alerts
from .chat.hub import ChatHub
from .settings_screen import load_app_settings
from core.diagnostic_events import describe_event, parse_event
from management.control_centre.backend import Back, LogLine, failure_message
from management.control_centre.shell import Shell
from management.control_centre.signal_lost.story import PupilHold, is_phrase, signal_lines
from management.control_centre.status import CHECKS_FLASH, Mood, classify, size
from management.control_centre.widgets import (
    BG,
    PANEL,
    LINE,
    LINE_HI,
    TEXT,
    DIM,
    FAINT,
    RULE,
    PURPLE,
    AMBER_HEX,
    RED,
    LOG_FILTERS,
    TopBar,
    MoodLine,
    Card,
    ConfirmScreen,
    HelpScreen,
    ShellInput,
)


# Panels ------------------------------------------------------------------------------------------


# Shell -------------------------------------------------------------------------------------------


class AppHost:
    """The shell's view of the control centre. Commands run on a worker thread, so every change to
    the screen goes back through call_from_thread."""

    def __init__(self, app):
        self.app = app

    def write(self, renderable):
        self.app.call_from_thread(self.app.shell_write, renderable)

    def eye_theme(self, name):
        if name is None:
            return self.app.motion.theme
        self.app.call_from_thread(self.app.choose_theme, name)

    def eye_scene(self, form=None, background=None):
        """The eye's (form, background), after changing either."""
        if form or background:
            self.app.call_from_thread(self.app.choose_scene, form, background)
        return self.app.motion.next_form, self.app.motion.background

    def test_status(self, instance, state, label):
        self.app.call_from_thread(self.app.set_test_status, instance, state, label)

    def actions(self):
        return self.app.ops

    def sign_out(self):
        accounts = self.app.accounts
        if accounts is None:
            return "There's no sign-in here, so there's nothing to forget."
        return ("This PC is forgotten. The next start asks for your password." if accounts.forget()
                else "This PC wasn't remembered. The next start asks for your password anyway.")

    def refresh(self):
        pass  # the control centre polls on its own

    def snapshot(self, name):
        return self.app.display_snapshot(name)

    def selected(self):
        return self.app.selected

    def select(self, name):
        self.app.call_from_thread(self.app.select_instance, name, True)

    def log_lines(self):
        return list(self.app.log_history)

    def width(self):
        return self.app.shell_log.size.width or 80

    def start_action(self, action, instance):
        return self.app.call_from_thread(self.app.request_action, action, instance)

    def script_action(self, action, instance):
        """Run one action for a script and wait for it. True if it worked."""
        if self.app.working:
            self.write(Text("Another action is still running.", style=AMBER_HEX))
            return False
        self.app.call_from_thread(self.app._start, action, instance)
        while self.app.working:
            if not self.app.is_running:
                return False
            time.sleep(0.1)
        return self.app.action_worked

    def record(self, mode):
        return self.app.call_from_thread(self.app.shell_record, mode)

    def alerts(self, mode):
        return self.app.call_from_thread(self.app.shell_alerts, mode)

    def clear(self):
        self.app.call_from_thread(self.app.shell_log.clear)

    def close(self):
        self.app.call_from_thread(self.app.close_shell)

    def open_page(self, page):
        """Open the chat or the settings page from the shell."""
        self.app.call_from_thread(self.app.close_shell)
        self.app.call_from_thread(getattr(self.app, f"action_{page}"))
        return f"Opening {page}."


def profile_autoconnect():
    from .chat import profile

    return profile.load()["autoconnect"]


def profile_notify():
    from .chat import profile

    return profile.load()["notify"]


# App ---------------------------------------------------------------------------------------------


class ControlCentre(App):
    CSS = f"""
    Screen {{ background: {BG}; color: {TEXT}; }}
    #body {{ height: 1fr; }}
    #stage {{ width: 1fr; }}
    #side {{ width: 46; padding: 0 1 0 0; }}
    #cards {{ height: auto; }}
    #log {{ height: 1fr; border: round {LINE}; background: {PANEL}; scrollbar-size-vertical: 1; overflow-x: hidden;
            scrollbar-color: {RULE}; scrollbar-background: {PANEL}; }}
    #keys {{ height: 1; background: {BG}; padding: 0 1; }}
    #notice {{ height: 1; background: {BG}; padding: 0 2; color: {DIM}; }}
    Screen.narrow #body {{ layout: vertical; }}
    Screen.narrow #side {{ width: 1fr; height: auto; padding: 0 1; }}
    Screen.narrow #cards {{ layout: horizontal; }}
    Screen.narrow Card {{ width: 1fr; }}
    Screen.narrow #log {{ height: 8; }}
    Screen.short #stage EyeView {{ display: none; }}
    #shell {{ height: 45%; display: none; border: round {LINE_HI}; background: {PANEL}; padding: 0 1; }}
    #shell.open {{ display: block; }}
    Screen.narrow #shell {{ height: 60%; }}
    #shell-out {{ height: 1fr; background: {PANEL}; scrollbar-size-vertical: 1; overflow-x: hidden;
                  scrollbar-color: {RULE}; scrollbar-background: {PANEL}; }}
    #shell-in {{ height: 1; border: none; background: {PANEL}; padding: 0; }}
    """
    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("question_mark", "help", "Help"),
        Binding("p", "select('production')", "Production", show=False),
        Binding("b", "select('beta')", "Beta", show=False),
        Binding("m", "motion", "Motion", show=False),
        Binding("v", "quality", "Quality", show=False),
        Binding("w", "cycle_theme", "Eye theme", show=False),
        Binding("i", "cycle_scene('form')", "Eye form", show=False),
        Binding("u", "cycle_scene('background')", "Eye background", show=False),
        Binding("h", "full_eye", "Full-screen eye", show=False),
        Binding("f", "filter_log", "Filter log", show=False),
        Binding("colon,grave_accent", "open_shell", "Shell", show=False),
        Binding("j", "chat", "Chat", show=False),
        Binding("comma", "settings", "Settings", show=False),
    ]

    def __init__(self, backend, reduced_motion=False, quality=None, record=False, accounts=None):
        super().__init__()
        self.accounts = accounts  # who may sign in; None where no sign-in is needed
        self.person = None
        self.backend = backend
        self.ops = backend.actions()
        self.motion = Animator()
        self.pupil_hold = PupilHold()
        self.signal_via = None
        self.signal_waiting = False
        self.motion.style = EyeStyle(STYLES[Mood.OFFLINE].iris, 0.0, 1.4)  # starts shut, then wakes
        saved = load_app_settings()  # what the settings page saved; flags given at start win
        self.strange_sounds = saved["strange_sounds"]
        self.motion.reduced_motion = reduced_motion or saved["reduced_motion"]
        if quality is None and saved["quality"] != "auto":
            quality = saved["quality"]
        self.motion.set_theme(load_theme(), immediately=True)
        form, background = load_scene()
        self.motion.set_form(form, immediately=True)
        self.motion.set_background(background, immediately=True)
        self.theme_showcase = None
        self.eye_view = EyeView(
            self.motion,
            on_failure=self.renderer_failed,
            on_quality=self.animation_quality_changed,
        )
        if quality:
            self.eye_view.quality, self.eye_view.auto_quality = quality, False
        elif os.environ.get("SSH_CONNECTION"):
            self.eye_view.quality = "medium"
        self.selected = backend.instances[0]
        self.follow = backend.demo  # the demo tour moves the eye to whatever changed
        self.snaps = {}
        self.github_states = {}
        self.checks_flash = {}  # instance -> monotonic time the amber flash ends
        self.local_tests = {}
        self.cards = {name: Card(name) for name in backend.instances}
        self.working = False
        self.polling = False
        self.poll_again = False
        self.log_filter = "all"
        self.log_history = deque(maxlen=500)
        self.log_view = RichLog(id="log", max_lines=500, wrap=True, markup=False, highlight=False, min_width=20)
        self.log_view.border_title = f"[{DIM}]LIVE LOG[/]"
        self.mood_line = MoodLine()
        self.top_bar = TopBar()
        self.notice_view = Static(id="notice")
        self.shell_log = RichLog(id="shell-out", max_lines=2000, wrap=True, markup=False, highlight=False,
                                 min_width=20)
        self.shell_input = ShellInput(id="shell-in", placeholder="type a command · help lists them · Esc closes")
        self.shell_panel = Vertical(self.shell_log, self.shell_input, id="shell")
        self.shell_panel.border_title = f"[{DIM}]SHELL[/]"
        self.shell = Shell(backend, AppHost(self))
        self.shell_busy = None
        self.shell_greeted = False
        replaying = getattr(backend, "replay", False)
        self.alerts = Alerts(enabled=not (backend.demo or replaying))
        self.recorder = None
        self.record_at_start = record and not (backend.demo or replaying)
        self.replay_done = False
        self.chat_hub = ChatHub()
        self.chat_hub.listen(self._chat_heard)

    def compose(self) -> ComposeResult:
        yield self.top_bar
        with Horizontal(id="body"):
            with Vertical(id="stage"):
                yield self.eye_view
                yield self.mood_line
            with Vertical(id="side"):
                with Vertical(id="cards"):
                    yield from self.cards.values()
                # min_width defaults to 78, which wraps wider than the panel and cuts the middle off each line.
                yield self.log_view
        yield self.shell_panel
        yield self.notice_view
        yield Static(self._keys_text(), id="keys")

    def on_mount(self):
        self._layout_classes(self.size.width, self.size.height)
        if self.accounts is None:
            self.begin()
            return
        remembered = self._recall()
        if remembered:
            self.signed_in(remembered, remembered=True)
            return
        from .sign_in import SignInScreen

        fixed = None if self.eye_view.auto_quality else self.eye_view.quality
        self.push_screen(SignInScreen(self.accounts, self.motion.reduced_motion, fixed), self.signed_in)

    def _recall(self):
        try:
            return self.accounts.recall()
        except Exception:  # a broken remembered file only means signing in as usual
            return None

    def signed_in(self, person, remembered=False):
        if person is None:
            self.exit()
            return
        self.person = person
        if person[1] != "owner":
            self.backend = ViewOnly(self.backend)
            self.ops = []
            self.shell = Shell(self.backend, AppHost(self))
        self.begin()
        self.query_one("#keys", Static).update(self._keys_text())
        if remembered:
            self.notice(f"Signed in as {person[0]} (this PC is remembered; sign out forgets it).")
            return
        self.notice(f"Signed in as {person[0]}. Press ? for keys." if person[1] == "owner"
                    else f"Signed in as {person[0]}. You can look at everything, but not change it.")

    def begin(self):
        """Start watching. Nothing is read from a bot, and no action key works, before this."""
        for action in self.ops:
            self.bind(action.key, f"run('{action.key}')", description=action.label, show=False)
        if self.backend.demo:
            for number, mood in enumerate(
                (Mood.OFFLINE, Mood.ONLINE, Mood.STARTING, Mood.MAINTENANCE, Mood.TESTING, Mood.ERROR, Mood.LOST), 1
            ):
                self.bind(str(number), f"force('{mood.value}')", show=False)
            self.bind("a", "tour", show=False)
            self.bind("y", "theme_showcase", show=False)
            self.notice("Demo data: nothing here touches a real bot. Press ? for keys.")
        else:
            self.notice("Live data. Press ? for keys.")
        if getattr(self.backend, "classic", False):
            self.bind("c", "classic", show=False)
        if self.record_at_start:
            self.notice(self.shell_record("start"))
        self.chat_hub.display_name = self.person[0] if self.person else None
        if profile_autoconnect() and self.chat_hub.ready():
            self.chat_hub.start()
        self.set_interval(getattr(self.backend, "poll_interval", 2.0), self.poll)
        self.set_interval(1.0, self._clock)
        self.set_interval(0.25, self._blink)
        self.set_interval(0.1, self._pupil_tick)
        if not self.backend.demo and not getattr(self.backend, "replay", False):
            self.bind("t", "regression_tests", show=False)
        if getattr(self.backend, "github_checks", None) is not None:
            self.set_interval(120, self.poll_github)
            self.poll_github()
        self.poll()

    # Polling ------------------------------------------------------------------------------------

    def poll(self, refresh=False):
        # Cancelling a Textual worker does not stop its running thread.
        if self.polling:
            self.poll_again |= refresh
            return
        self.polling = True
        self.run_worker(self._fetch, thread=True, group="poll")

    def poll_github(self):
        self.run_worker(self._fetch_github, thread=True, group="github")

    def _fetch_github(self):
        states = self.backend.github_checks()
        self.call_from_thread(self._github_polled, states)

    def _github_polled(self, states):
        for name, state in states.items():
            if state == "failed" and self.github_states.get(name) != "failed":
                branch = "main" if name == "production" else "development"
                self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", name,
                                       f"GitHub tests failed on {branch}.", True))
                self.checks_flash[name] = time.monotonic() + CHECKS_FLASH
            elif state != "failed":
                self.checks_flash.pop(name, None)
        self.github_states.update(states)
        self._refresh_panels()

    def _fetch(self):
        lines, snaps, failure = [], None, None
        def read_logs():
            nonlocal lines, failure
            try:
                lines = self.backend.logs()
            except Exception as error:
                failure = f"Log check failed ({type(error).__name__}). Retrying."

        if not self.backend.demo:
            read_logs()
        try:
            snaps = self.backend.snapshots()
        except Exception as error:
            failure = f"Status check failed ({type(error).__name__}). Retrying."
        if self.backend.demo:
            read_logs()
        recorder = self.recorder
        if recorder is not None:
            try:
                recorder.write(snaps, lines)
            except OSError:
                self.recorder = None
                failure = "Recording stopped: the file couldn't be written."
        self.call_from_thread(self._polled, snaps, lines, failure)

    def _polled(self, snaps, lines, failure):
        refresh = self.poll_again
        self.polling = self.poll_again = False
        self.apply(None if refresh else snaps, lines)
        if refresh:
            self.poll()
        elif failure and not self.working:
            self.notice(failure)

    def apply(self, snaps, lines):
        if snaps is not None:
            self.snaps = snaps
            if getattr(self.backend, "keeps_readings", False):
                self.shell.remember(snaps.values())
            for name, snap in snaps.items():
                if name in self.cards and snap.reachable:
                    self.cards[name].record(snap)
            hint = getattr(self.backend, "focus_hint", None)
            if self.follow and getattr(self.backend, "tour", False) and hint in snaps:
                self.select_instance(hint)
        for line in lines:
            self.write_log(line)
            if line.significant and (line.instance in (None, self.selected)):
                self._glance_at_log()
        if snaps is not None:
            shown = {name: self.display_snapshot(name) for name in snaps}
            for title, body in self.alerts.observe(shown):
                self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", None, f"{title}. {body}", True))
                self.bell()
            if getattr(self.backend, "replay", False) and self.backend.finished() and not self.replay_done:
                self.replay_done = True
                self.notice("Replay finished. Press q to leave.")
        self._refresh_panels()

    def _refresh_panels(self):
        selected = None
        for name, card in self.cards.items():
            snap = self.display_snapshot(name)
            if snap is not None:
                card.show(snap, name == self.selected)
                if name == self.selected:
                    selected = snap
        if selected is not None:
            self.motion.set_mood(classify(selected), accent=AMBER if self.selected == "beta" else None)
        self.mood_line.refresh()

    def display_snapshot(self, name):
        snap = self.snaps.get(name)
        decorate = getattr(self.backend, "action_status", None)
        if snap is None:
            return None
        if name in self.github_states:
            snap = replace(snap, github_checks=self.github_states[name])
        if name in self.local_tests:
            state, label = self.local_tests[name]
            if state == "running" or snap.tests != "running":
                snap = replace(snap, tests=state, tests_label=label, tests_done=None, tests_total=None)
        return decorate(snap) if decorate is not None else snap

    def set_test_status(self, instance, state, label):
        if state in ("running", "failed", "warning"):
            self.local_tests[instance] = (state, label)
        else:
            self.local_tests.pop(instance, None)
        self._refresh_panels()

    def _blink(self):
        now = time.monotonic()
        if any(ends > now - 1 for ends in self.checks_flash.values()):  # one more redraw settles it back
            self._refresh_panels()

    def _clock(self):
        self.top_bar.refresh()
        self._refresh_panels()

    def write_log(self, line):
        self.log_history.append(line)
        self._show_log_line(line)

    def _show_log_line(self, line):
        levels = LOG_FILTERS[self.log_filter]
        if levels is not None and line.level not in levels:
            return
        event = parse_event(line.text)
        if self.log_filter == "incidents" and event is None:
            return
        colour = {"WARNING": AMBER_HEX, "ERROR": RED, "CRITICAL": RED}.get(line.level, DIM)
        text = Text(f"{line.stamp} ", style=FAINT)
        text.append(f"{line.level[:4]:<4} ", style=colour)
        if line.instance:
            tag = "prod" if line.instance == "production" else line.instance
            text.append(f"{tag:<4} ", style=AMBER_HEX if line.instance == "beta" else PURPLE)
        text.append(describe_event(event) if event else line.text, style=TEXT if line.level == "INFO" else colour)
        self.log_view.write(text)

    def notice(self, message):
        self.notice_view.update(Text(message, style=DIM))

    def renderer_failed(self, name):
        self.notice(f"The eye stopped drawing ({name}). Status, logs and actions still work.")

    def animation_quality_changed(self, quality):
        self.notice(f"Animation quality lowered to {quality} to keep the console responsive.")

    # Eye direction ------------------------------------------------------------------------------

    def _towards(self, x, y):
        return self.eye_view.gaze_towards(x, y)

    def on_mouse_move(self, event: events.MouseMove):
        gaze = self._towards(event.screen_x, event.screen_y)
        if gaze:
            self.motion.point(*gaze)
        if self.pupil_hold.strayed(event.screen_x, event.screen_y):
            self.pupil_hold.release()

    def _glance_at_log(self):
        log = self.log_view.region
        gaze = self._towards(log.x + log.width / 2, log.y + log.height / 2)
        if gaze:
            self.motion.look_at(*gaze)

    # Layout -------------------------------------------------------------------------------------

    def on_resize(self, event: events.Resize):
        self._layout_classes(event.size.width, event.size.height)

    def _layout_classes(self, width, height):
        self.screen.set_class(width < 100, "narrow")
        self.screen.set_class(height < (34 if width < 100 else 20), "short")

    def _keys_text(self):
        text = Text()
        for action in self.ops:
            text.append(f"{action.key} ", style=f"bold {PURPLE}")
            text.append(f"{action.label.lower()}  ", style=DIM)
        text.append("│ ", style=RULE)
        extra = (("c", "classic"),) if getattr(self.backend, "classic", False) else ()
        focus = (("p/b", "focus"),) if len(self.backend.instances) > 1 else ()
        tests = (("t", "tests"),) if not self.backend.demo and not getattr(self.backend, "replay", False) else ()
        unread = getattr(getattr(self, "chat_hub", None), "unread", 0)
        chat = ("j/,", f"chat ({unread})/settings" if unread else "chat/settings")
        for key, label in (*focus, *extra, *tests, (":", "shell"), chat, ("f", "filter"),
                           ("m", "motion"), ("v", "quality"), ("w/i/u", "eye"), ("h", "full-screen eye"),
                           ("?", "help"), ("q", "quit")):
            text.append(f"{key} ", style=f"bold {PURPLE}")
            text.append(f"{label}  ", style=DIM)
        return text

    # Actions ------------------------------------------------------------------------------------

    def select_instance(self, name, manual=False):
        if manual:
            self.follow = False
        if name in self.cards and name != self.selected:
            self.selected = name
            self.motion.startle()
        self._refresh_panels()

    def action_select(self, name):
        self.select_instance(name, manual=True)

    def action_full_eye(self):
        from .eye_screen import EyeScreen

        self._stop_theme_showcase()
        self.push_screen(EyeScreen(self.motion, resting=self.eye_view, label=self.selected))

    @on(events.Click, "EyeView")
    def eye_clicked(self, event):
        if event.chain == 2 and len(self.screen_stack) == 1:
            self.action_full_eye()

    @on(events.MouseDown, "EyeView")
    def eye_pressed(self, event):
        if self._on_pupil(event.screen_x, event.screen_y):
            self.pupil_hold.press((event.screen_x, event.screen_y))

    def on_mouse_up(self, event: events.MouseUp):
        self.pupil_hold.release()

    def _pupil_tick(self):
        held = self.pupil_hold.progress()
        if held is None:
            return
        self.motion.constrict(held)
        if self.pupil_hold.woke():
            self.signal_detected("pupil")

    def _on_pupil(self, x, y):
        return self.eye_view.pupil_at(x, y, reach=2)  # a hand is less exact than a pixel

    def signal_detected(self, via="shell"):
        if self.signal_waiting or len(self.screen_stack) > 1:
            return
        self.signal_waiting = True
        self.signal_via = via
        for delay, level, text in zip((0.0, 0.9, 1.8, 3.0), ("WARNING", "WARNING", "CRITICAL", "WARNING"),
                                      signal_lines()):
            show = partial(self.write_log, LogLine(time.strftime("%H:%M:%S"), level, None, text, True))
            if delay:
                self.set_timer(delay, show)
            else:
                show()  # Textual's timers can't take a zero delay.
        self.set_timer(3.3, self._ask_signal)

    def _ask_signal(self):
        from .signal_lost.screen import SignalPrompt

        if len(self.screen_stack) > 1:
            self.signal_waiting = False
            return
        self.push_screen(SignalPrompt(), self._signal_answered)

    def _signal_answered(self, yes):
        from .signal_lost.screen import SignalLostScreen

        if not yes:
            self.signal_waiting = False
            self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", None, "[!] connection refused"))
            return
        from .signal_lost.sound import Player

        quiet = None if self.strange_sounds else Player(muted=True)  # None: the screen makes its usual player
        self.push_screen(SignalLostScreen(reduced_motion=self.motion.reduced_motion, on_leave=self._signal_left,
                                          player=quiet))

    def _signal_left(self, finished):
        self.signal_waiting = False
        if finished:
            self.write_log(LogLine(time.strftime("%H:%M:%S"), "WARNING", None, "[?] they can see you now", True))
            self.motion.look_at(-0.9, 0.7, seconds=6)

    def action_help(self):
        self.push_screen(HelpScreen())

    # Chat and settings ----------------------------------------------------------------------------

    def action_chat(self):
        from .chat.screen import ChatScreen

        if isinstance(self.screen, ChatScreen):
            return
        if self.chat_hub.client is None:  # says so itself when the global chat isn't online
            self.chat_hub.start()
        self.push_screen(ChatScreen(self.chat_hub), lambda _: self._keys_refresh())

    def action_settings(self):
        from .settings_screen import SettingsScreen

        if isinstance(self.screen, SettingsScreen):
            return
        quality = None if self.eye_view.auto_quality else self.eye_view.quality
        self.push_screen(SettingsScreen(self.person[0] if self.person else None, motion=self.motion.reduced_motion,
                                        quality=quality), self.settings_saved)

    def settings_saved(self, result):
        if not result:
            return
        theme, form, background = result["eye"]
        try:
            if theme != self.motion.theme:
                self.choose_theme(theme)
            self.choose_scene(form, background)
        except (OSError, ValueError):
            self.notice("Could not save the eye.")
        values = result["app"]
        self.strange_sounds = values["strange_sounds"]
        if values["reduced_motion"] != self.motion.reduced_motion:
            self.motion.reduced_motion = values["reduced_motion"]
        if values["quality"] == "auto":
            self.eye_view.auto_quality = True
        else:
            self.eye_view.auto_quality = False
        self.eye_view.set_quality(self.eye_view.quality if values["quality"] == "auto" else values["quality"])
        self.top_bar.refresh()
        if result["chat_changed"] and (self.chat_hub.client is not None or result["chat"]["autoconnect"]):
            self.notice(self.chat_hub.start())
        else:
            self.notice("Settings saved.")

    def _chat_heard(self, kind, data):
        if kind == "message" and not self.chat_hub.watching and self.chat_hub.unread:
            if profile_notify():
                self.notice(f"💬 {data['name']}: {data['text'][:80]}  (j opens the chat)")
            self._keys_refresh()
        elif kind == "status" and data.get("state") == "refused" and not self.chat_hub.watching:
            self.notice(f"Chat: {data['words']}")

    def _keys_refresh(self):
        try:
            self.query_one("#keys", Static).update(self._keys_text())
        except Exception:  # not mounted yet, or a screen without the keys line
            pass

    def action_motion(self):
        self.motion.reduced_motion = not self.motion.reduced_motion
        self.eye_view.set_quality(self.eye_view.quality)
        self.notice("Reduced motion on: no drifting, blinking or flicker." if self.motion.reduced_motion
                    else "Full motion on.")
        self.top_bar.refresh()

    def action_quality(self):
        order = ("high", "medium", "low")
        self.eye_view.auto_quality = False
        self.eye_view.set_quality(order[(order.index(self.eye_view.quality) + 1) % 3])
        self.notice(f"Animation quality: {self.eye_view.quality}.")
        self.top_bar.refresh()

    def choose_theme(self, name):
        save_theme(name)
        self._stop_theme_showcase()
        self._show_theme(name)

    def _show_theme(self, name):
        self.motion.set_theme(name)
        self.notice(f"Eye theme · {name.title()}")
        self.top_bar.refresh()

    def action_cycle_theme(self):
        try:
            self.choose_theme(next_theme(self.motion.theme))
        except OSError:
            self.notice("Could not save the eye theme.")

    def choose_scene(self, form=None, background=None):
        form, background = form or self.motion.next_form, background or self.motion.background
        save_scene(form, background)
        changed = [name for name, now in ((form, self.motion.next_form), (background, self.motion.background)) if name != now]
        self.motion.set_form(form)
        self.motion.set_background(background)
        if changed:
            self.notice("Eye · " + " · ".join(name.title() for name in changed))
        self.top_bar.refresh()

    def action_cycle_scene(self, kind):
        current = self.motion.next_form if kind == "form" else self.motion.background
        try:
            self.choose_scene(**{kind: following(kind, current)})
        except OSError:
            self.notice("Could not save the eye.")

    def _stop_theme_showcase(self):
        if self.theme_showcase is not None:
            self.theme_showcase.stop()
            self.theme_showcase = None

    def action_theme_showcase(self):
        if not self.backend.demo:
            return
        if self.theme_showcase is not None:
            self._stop_theme_showcase()
            self._show_theme(load_theme())
            return
        self._show_theme("original")
        self.theme_showcase = self.set_interval(4.0, lambda: self._show_theme(next_theme(self.motion.theme)))

    def action_filter_log(self):
        order = tuple(LOG_FILTERS)
        self.log_filter = order[(order.index(self.log_filter) + 1) % len(order)]
        self.log_view.border_title = f"[{DIM}]LIVE LOG · {self.log_filter.upper()}[/]"
        self.log_view.clear()
        for line in self.log_history:
            self._show_log_line(line)

    def action_force(self, value):
        self.follow = False
        self.backend.force(self.selected, Mood(value))
        self.poll(refresh=True)

    def action_tour(self):
        self.follow = True
        self.backend.set_tour(True)
        self.log_history.clear()
        self.log_view.clear()
        self.notice("Demo tour restarted.")
        self.poll(refresh=True)

    def action_run(self, key):
        action = next((a for a in self.ops if a.key == key), None)
        if action is None or self.selected not in action.instances:
            return
        self.request_action(action, self.selected)

    def request_action(self, action, instance):
        """Keys and the shell both start actions here, so the typed word and the one-at-a-time rule hold."""
        if self.working:
            self.notice("Another action is still running.")
            return "Another action is still running; try again when it finishes."
        if action.needs_confirm(instance):
            def answered(ok):
                if ok:
                    self._start(action, instance)
                else:
                    self.notice(f"{action.label} cancelled; nothing changed.")
                    self.shell_write(Text(f"{action.label} cancelled; nothing changed.", style=DIM))
            self.push_screen(ConfirmScreen(action, instance), answered)
            return f"Type {action.confirm} in the box to {action.label.lower()} {instance}, or Esc to cancel."
        self._start(action, instance)
        return f"{action.label} · {instance} started; progress shows in the live log."

    def action_classic(self):
        if self.working:
            self.notice("Wait for the current action to finish.")
        else:
            self.exit("classic")

    def action_quit(self):
        if self.working:
            self.notice("Wait for the current action to finish.")
        else:
            if self.recorder is not None:
                self.shell_record("stop")
            self.shell.cancel()
            self.shell.stop_jobs()
            self.exit()

    def _start(self, action, instance):
        if self.working:
            self.notice("Another action is still running.")
            return
        self.working = self.action_worked = True
        self.alerts.expect(instance)
        if action.terminal:
            self._in_terminal(action, instance)
        else:
            self._launch(action, instance)

    def _in_terminal(self, action, instance):
        """Hands the terminal to an existing interactive prompt, then comes back."""
        message = f"{action.label} finished."
        pause = action.pause
        try:
            with self.suspend():
                try:
                    print(f"\n{action.label} · {instance}\n")
                    result = action.run(instance, print)
                    if result:
                        print(result)
                except Back:
                    message = f"{action.label}: back without changes."
                    pause = False
                except (KeyboardInterrupt, EOFError, SystemExit):
                    message = f"{action.label} interrupted. Check its status before retrying."
                except Exception as error:
                    self.action_worked = False
                    message = action_failure(action, error)
                    print(message)
                finally:
                    # Let Textual leave the context normally so it restores the terminal.
                    if pause:
                        try:
                            input("\nPress Enter to return to the control centre > ")
                        except (KeyboardInterrupt, EOFError):
                            pass
        except SuspendNotSupported:
            message = f"{action.label} needs a normal terminal. Press c for the classic menu."
        finally:
            self.eye_view.last_key = None
            self._finished(message)

    def _launch(self, action, instance):
        self.notice(f"{action.label} · {instance}…")
        self.run_worker(partial(self._perform, action, instance), thread=True, group="actions")

    def _perform(self, action, instance):
        def emit(text):
            self.call_from_thread(self.notice, f"{action.label} · {instance}: {text}")
            line = LogLine(time.strftime("%H:%M:%S"), "INFO", instance, str(text))
            self.call_from_thread(self.write_log, line)
        try:
            result = action.run(instance, emit)
            message = result or f"{action.label} finished."
        except (Exception, SystemExit) as error:
            self.action_worked = False
            message = action_failure(action, error)
        self.call_from_thread(self._finished, message)

    def _finished(self, message):
        self.working = False
        self.notice(message)
        if self.shell_panel.has_class("open"):
            self.shell_write(Text(message, style=DIM))
        self._refresh_panels()
        self.poll(refresh=True)

    # Shell --------------------------------------------------------------------------------------

    def action_open_shell(self):
        self.shell_panel.add_class("open")
        self.shell_input.focus()
        if not self.shell_greeted:
            self.shell_greeted = True
            self.shell_write(Text("Actualic shell. Type help for commands; they go to the bot the eye is on. "
                                  "Tab completes, Up recalls, Esc closes.", style=DIM))

    def close_shell(self):
        self.shell_panel.remove_class("open")
        self.set_focus(None)

    def shell_write(self, renderable):
        self.shell_log.write(renderable)

    @on(Input.Submitted, "#shell-in")
    def shell_submitted(self, event):
        line = event.value.strip()
        self.shell_input.value = ""
        self.shell_input.position = None
        self.submit_shell(line)

    def action_regression_tests(self):
        self.action_open_shell()
        self.submit_shell("tests")

    def submit_shell(self, line):
        if not line:
            return
        if is_phrase(line) and not self.shell_busy:
            self.shell_write(Text(f"{self.selected} › {line}", style=PURPLE))
            self.close_shell()
            self.signal_detected("shell")
            return
        if self.shell_busy:
            if line == "cancel":
                stopped = self.shell.cancel()
                self.shell_write(Text("Stopping it…" if stopped else f"{self.shell_busy} can't be stopped "
                                      "midway; wait for it to finish.", style=DIM))
            else:
                self.shell_write(Text(f"Still running {self.shell_busy}. Type cancel to stop it.", style=AMBER_HEX))
            return
        prompt = Text(f"{self.selected} › ", style=PURPLE)
        prompt.append(line, style=TEXT)
        self.shell_write(prompt)
        self.shell_busy = line.split()[0]
        self.run_worker(partial(self._shell_run, line), thread=True, group="shell")

    def _shell_run(self, line):
        try:
            self.shell.execute(line)
        finally:
            self.call_from_thread(self._shell_done)

    def _shell_done(self):
        self.shell_busy = None

    def shell_record(self, mode):
        from core.paths import RUNTIME
        from management.control_centre.replay import Recorder

        if mode == "start":
            if getattr(self.backend, "replay", False) or self.backend.demo:
                return "Only live data is recorded."
            if self.recorder is None:
                self.recorder = Recorder(RUNTIME, self.backend.title)
            self.top_bar.refresh()
            return f"Recording to {self.recorder.path.name}. Type record stop to finish."
        if mode == "stop":
            recorder, self.recorder = self.recorder, None
            self.top_bar.refresh()
            if recorder is None:
                return "Not recording."
            return f"Saved {recorder.path.name} ({size(recorder.size)}). Replay it with --replay {recorder.path.name}."
        if mode == "status":
            if self.recorder is None:
                return "Not recording. Type record start."
            full = " It reached the size limit and stopped." if self.recorder.full else ""
            return f"Recording to {self.recorder.path.name}, {size(self.recorder.size)} so far.{full}"
        return "Use: record start, record stop or record status."

    def shell_alerts(self, mode):
        if mode in ("on", "off"):
            self.alerts.enabled = mode == "on"
            return f"Alerts {mode}." + (" You'll get a desktop notification when a bot needs attention, stops "
                                        "or recovers." if mode == "on" else "")
        if mode == "test":
            sent = self.alerts.notify("Actualic alert test", "Alerts from the control centre reach this desktop.")
            return "Test alert sent." if sent else "This system has no way to show desktop notifications."
        if mode == "status":
            return f"Alerts are {'on' if self.alerts.enabled else 'off'}."
        return "Use: alerts on, alerts off, alerts status or alerts test."


def action_failure(action, error):
    return failure_message(action.label, error)
