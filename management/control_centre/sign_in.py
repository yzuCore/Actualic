"""The Control Centre's sign-in. The eye wakes as you arrive, looks away while you type a password, and opens when you're in."""

from functools import partial

from textual import on
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Static

from .accounts import REMEMBER_DAYS, Refused
from .animator import Animator
from .animator import Style as EyeStyle
from .eye_preferences import load_scene, load_theme
from .eye_widget import EyeView
from .palette import AMBER, BG, DIM, LINE, LINE_HI, PANEL, PURPLE, RAISED, RED, TEXT
from .status import Mood

WELCOME_SECONDS = 1.5
WORDS = {  # mode: (title, what to do, button)
    "create": ("OWNER SETUP", "Nobody owns this Control Centre yet. Make the owner's account.\n"
                              "It guards this app. Your files are as safe as this computer.", "Create account"),
    "sign-in": ("SIGN IN", "F2 uses a recovery code. Esc leaves.", "Sign in"),
    "code": ("RECOVERY", "Enter your name and one recovery code. Each works once. F2 goes back.", "Use this code"),
    "renew": ("NEW PASSWORD", "Choose a new password. Your old recovery codes stop working.", "Save password"),
    "codes": ("RECOVERY CODES", "Keep these somewhere safe. Each one lets you in once if you forget your password, "
                                "and they won't be shown again.", "I've saved them"),
}


class SignInScreen(ModalScreen):
    """Returns (name, role), or None if the operator left. Modal, so none of the app's keys work behind it."""

    BINDINGS = [Binding("escape", "back", "Back"), Binding("f2", "swap", "Recovery code"), Binding("ctrl+q", "leave", "Quit")]
    DEFAULT_CSS = f"""
    SignInScreen {{ background: {BG}; align: center middle; }}
    SignInScreen Horizontal {{ width: 100%; height: 100%; align: center middle; }}
    SignInScreen #place {{ width: 58; height: 100%; align: center middle; }}
    SignInScreen #card {{ width: 54; max-width: 98%; height: auto; max-height: 100%; padding: 1 3;
                          background: {PANEL}; border: round {LINE_HI}; border-title-color: {PURPLE}; border-title-style: bold; }}
    SignInScreen #fields {{ height: auto; }}
    SignInScreen #words {{ color: {TEXT}; }}
    SignInScreen Label {{ color: {DIM}; margin-top: 1; }}
    SignInScreen Input {{ background: {RAISED}; color: {TEXT}; border: tall {LINE}; }}
    SignInScreen Input:focus {{ border: tall {PURPLE}; }}
    SignInScreen #remember {{ background: {PANEL}; color: {DIM}; border: none; margin-top: 1; padding: 0; }}
    SignInScreen #remember:focus {{ color: {TEXT}; }}
    SignInScreen #codes {{ color: {AMBER}; text-align: center; text-style: bold; margin-top: 1; }}
    SignInScreen #said {{ color: {RED}; min-height: 1; margin-top: 1; }}
    SignInScreen #go {{ width: 100%; background: {PURPLE}; color: {BG}; text-style: bold; border: none; height: 3; }}
    SignInScreen #go:focus {{ background: {TEXT}; }}
    SignInScreen.small EyeView {{ display: none; }}
    SignInScreen.small #place {{ width: 100%; }}
    SignInScreen.in #place {{ display: none; }}
    SignInScreen #hello {{ dock: bottom; height: 3; text-align: center; color: {TEXT}; text-style: bold; display: none; }}
    SignInScreen.in #hello {{ display: block; }}
    """

    def __init__(self, accounts, reduced_motion=False, quality=None):
        super().__init__()
        self.accounts, self.person, self.busy, self.mode = accounts, None, False, "sign-in"
        self.motion = Animator()
        self.motion.reduced_motion = reduced_motion
        self.motion.style = EyeStyle((0.58, 0.57, 0.64), 0.0, 1.4)  # starts shut, then wakes
        form, background = load_scene()
        self.motion.set_theme(load_theme(), immediately=True)
        self.motion.set_form(form, immediately=True)
        self.motion.set_background(background, immediately=True)
        self.eye = EyeView(self.motion)
        if quality:
            self.eye.quality, self.eye.auto_quality = quality, False

    def compose(self):
        with Horizontal():
            yield self.eye
            with Vertical(id="place"):
                with VerticalScroll(id="card", can_focus=False):
                    yield Static(id="words")
                    with Vertical(id="fields"):
                        yield Label("Name", id="name-label")
                        yield Input(id="name", max_length=32)
                        yield Label("Password", id="secret-label")
                        yield Input(id="secret", password=True, max_length=256)
                        yield Label("Password again", id="again-label")
                        yield Input(id="again", password=True, max_length=256)
                        yield Checkbox(f"Remember this PC for {REMEMBER_DAYS} days", id="remember")
                    yield Static(id="codes")
                    yield Static(id="said")
                    yield Button("Sign in", id="go")
        yield Static(id="hello")

    def on_mount(self):
        self.motion.set_mood(Mood.STARTING)
        self.size_up(self.app.size.width)
        try:
            self.show("create" if self.accounts.empty() else "sign-in")
        except Refused as refused:  # a damaged file: say so, and let nobody in
            self.show("sign-in")
            self.say(str(refused))

    def on_resize(self, event):
        self.size_up(event.size.width)

    def size_up(self, width):
        self.set_class(width < 100, "small")

    def show(self, mode):
        self.mode = mode
        title, words, button = WORDS[mode]
        self.query_one("#card").border_title = f"ACTUALIC · {title}"
        self.query_one("#words", Static).update(words)
        self.query_one("#go", Button).label = button
        self.query_one("#fields").display = mode != "codes"
        self.query_one("#codes").display = mode == "codes"
        for name in ("#name", "#name-label"):
            self.query_one(name).display = mode != "renew"
        for name in ("#again", "#again-label"):
            self.query_one(name).display = mode in ("create", "renew")
        self.query_one("#remember").display = mode in ("sign-in", "create") and self.accounts.can_remember
        self.query_one("#secret-label", Label).update("Recovery code" if mode == "code" else "Password")
        secret = self.query_one("#secret", Input)
        secret.password = mode != "code"
        secret.value = self.query_one("#again", Input).value = ""
        self.say("")
        named = self.query_one("#name", Input).value
        self.query_one("#go" if mode == "codes" else "#secret" if mode == "renew" or named else "#name").focus()

    def say(self, words):
        self.query_one("#said", Static).update(words)

    def on_descendant_focus(self, event):
        if not self.has_class("in"):
            away = getattr(event.widget, "password", False)
            self.motion.set_mood(Mood.OFFLINE if away else Mood.STARTING)

    # Keys ----------------------------------------------------------------------------------------

    def action_swap(self):
        if self.mode in ("sign-in", "code") and not self.busy:
            self.show("code" if self.mode == "sign-in" else "sign-in")

    def action_back(self):
        if self.mode == "code":
            self.show("sign-in")
        elif self.mode in ("sign-in", "create"):
            self.dismiss(None)

    def action_leave(self):
        self.dismiss(None)

    @on(Input.Submitted)
    def next_field(self, event):
        fields = [field for field in self.query(Input) if field.display]
        here = fields.index(event.input)
        if here + 1 < len(fields):
            fields[here + 1].focus()
        else:
            self.go()

    @on(Button.Pressed, "#go")
    def go(self):
        if self.busy or self.has_class("in"):
            return
        if self.mode == "codes":
            self.welcome()
            return
        name, secret, again = (self.query_one(name, Input).value for name in ("#name", "#secret", "#again"))
        if self.mode in ("create", "renew") and secret != again:
            self.refuse("Those passwords don't match.")
            return
        self.busy = True
        self.say("")
        # Checking a password is slow on purpose, so it's done off the screen's thread.
        remember = self.query_one("#remember", Checkbox).value and self.accounts.can_remember
        self.run_worker(partial(self.check, self.mode, name, secret, remember), thread=True, exit_on_error=False)

    def check(self, mode, name, secret, remember=False):
        try:
            if mode == "create":
                name, role, codes = self.accounts.create(name, secret)
                then = partial(self.keep, (name, role), codes)
            elif mode == "renew":
                then = partial(self.keep, self.person, self.accounts.set_password(self.person[0], secret))
            else:
                person = self.accounts.sign_in(name, secret, code=mode == "code")
                then = partial(self.recovered if mode == "code" else self.welcome, person)
            if remember and mode in ("sign-in", "create"):
                self.accounts.remember(name)
        except Refused as refused:
            then = partial(self.refuse, str(refused))
        except Exception as error:
            then = partial(self.refuse, f"That didn't work ({type(error).__name__}).")
        self.app.call_from_thread(self.settle, then)

    def settle(self, then):
        self.busy = False
        then()

    def refuse(self, words):
        self.say(words)
        self.motion.set_mood(Mood.ERROR)
        self.motion.startle()

    def recovered(self, person):
        self.person = person
        self.show("renew")

    def keep(self, person, codes):
        self.person = person
        self.query_one("#codes", Static).update("\n".join("   ".join(codes[i:i + 2]) for i in range(0, len(codes), 2)))
        self.show("codes")

    def welcome(self, person=None):
        """The eye opens wide on its own for a moment, then the Control Centre takes over."""
        self.person = person or self.person
        if self.motion.reduced_motion:
            self.dismiss(self.person)
            return
        self.query_one("#hello", Static).update(f"W E L C O M E\n{self.person[0]}")
        self.add_class("in")
        self.motion.set_mood(Mood.ONLINE)
        self.motion.startle()
        self.set_timer(WELCOME_SECONDS, self.finish)

    def finish(self):
        self.dismiss(self.person)
