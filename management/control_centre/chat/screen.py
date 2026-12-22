"""The chat screen: messages with each person's picture, who's here, and a line to type on.

It opens in the global chat. Typed commands switch to a private chat and back: /private makes one, /join CODE
joins one, /global returns, /code shows the current private chat's code again.
"""

from datetime import datetime
import time

from rich.table import Table
from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal
from textual.screen import Screen
from textual.widgets import Input, RichLog, Static

from ..palette import AMBER, BG, CYAN, DIM, FAINT, GREEN, LINE, LINE_HI, PANEL, PURPLE, RAISED, RED, RULE, TEXT
from .avatars import render
from .protocol import GLOBAL, MAX_TEXT

COLOURS = {"purple": PURPLE, "amber": AMBER, "green": GREEN, "cyan": CYAN, "red": RED, "text": TEXT}
STATES = {"connected": (GREEN, "●"), "connecting": (AMBER, "◌"), "offline": (RED, "○"), "refused": (RED, "×"),
          "off": (FAINT, "○")}
GROUP_SECONDS = 180  # messages from one person this close together share a picture
HELP = ("/private  make a private chat and get its code to share\n"
        "/join CODE  join a private chat\n"
        "/global  back to the global chat\n"
        "/code  show this private chat's code again")


def colour(name):
    return COLOURS.get(name, PURPLE)


def message_block(message, follows=False):
    """One message: the picture and name, or just the text when it follows the same person's last one."""
    body = Text(message["text"], style=TEXT)
    grid = Table.grid(padding=(0, 1))
    grid.add_column(width=8, no_wrap=True)
    grid.add_column(ratio=1)
    if follows:
        grid.add_row("", body)
        return grid
    head = Text(message["name"], style=f"bold {colour(message['colour'])}")
    head.append(f"  {datetime.fromtimestamp(message['at']):%H:%M}", style=FAINT)
    head.append("\n")
    head.append_text(body)
    grid.add_row(render(message["avatar"], PANEL.lstrip("#")), head)
    return grid


class ChatScreen(Screen):
    BINDINGS = [Binding("escape", "leave", "Back"), Binding("f2", "settings", "Settings"),
                Binding("ctrl+r", "reconnect", "Reconnect")]
    DEFAULT_CSS = f"""
    ChatScreen {{ background: {BG}; }}
    ChatScreen #chat-top {{ height: 1; padding: 0 2; background: {BG}; }}
    ChatScreen #chat-body {{ height: 1fr; }}
    ChatScreen #messages {{ width: 1fr; border: round {LINE}; background: {PANEL}; padding: 0 1;
                            scrollbar-size-vertical: 1; scrollbar-color: {RULE}; scrollbar-background: {PANEL};
                            border-title-color: {DIM}; }}
    ChatScreen #people {{ width: 30; border: round {LINE}; background: {PANEL}; padding: 0 1;
                          border-title-color: {DIM}; overflow-y: auto; }}
    ChatScreen.narrow #people {{ display: none; }}
    ChatScreen #say {{ height: 3; background: {RAISED}; color: {TEXT}; border: tall {LINE}; }}
    ChatScreen #say:focus {{ border: tall {LINE_HI}; }}
    ChatScreen #chat-keys {{ height: 1; padding: 0 2; background: {BG}; }}
    """

    def __init__(self, hub):
        super().__init__()
        self.hub, self.unlisten, self.last = hub, None, None
        self.log_view = RichLog(id="messages", wrap=True, markup=False, highlight=False, min_width=20, max_lines=400)
        self.log_view.border_title = "CHAT"
        self.people_view = Static(id="people")
        self.people_view.border_title = "HERE"

    def compose(self):
        yield Static(id="chat-top")
        with Horizontal(id="chat-body"):
            yield self.log_view
            yield self.people_view
        yield Input(id="say", placeholder="Say something · /private for a private chat · Esc goes back",
                    max_length=MAX_TEXT)
        keys = Text()
        for key, words in (("enter", "send"), ("/private", "new private chat"), ("/join", "code"),
                           ("/global", "global"), ("f2", "settings"), ("esc", "back")):
            keys.append(f"{key} ", style=f"bold {PURPLE}")
            keys.append(f"{words}  ", style=DIM)
        yield Static(keys, id="chat-keys")

    def on_mount(self):
        self.hub.watching = True
        self.hub.seen()
        self.unlisten = self.hub.listen(self.heard)
        self.set_class(self.size.width < 80, "narrow")
        self.redraw()
        self.query_one("#say", Input).focus()

    def on_unmount(self):
        self.hub.watching = False
        if self.unlisten:
            self.unlisten()

    def on_resize(self, event):
        self.set_class(event.size.width < 80, "narrow")

    def redraw(self):
        self.log_view.clear()
        self.last = None
        if self.hub.code != GLOBAL:
            self.log_view.write(self.code_line(self.hub.code))
            self.log_view.write(Text(""))
        if not self.hub.messages:
            self.log_view.write(Text("No messages yet. Say hello.", style=FAINT))
        for message in self.hub.messages:
            self.add(message)
        self.show_people()
        self.show_status()

    def add(self, message):
        follows = (self.last is not None and self.last["name"] == message["name"]
                   and message["at"] - self.last["at"] < GROUP_SECONDS)
        if not follows and self.log_view.lines:
            self.log_view.write(Text(""))  # a gap before each new speaker, so pictures don't run together
        self.log_view.write(message_block(message, follows))
        self.last = message

    def show_people(self):
        text = Text()
        for face in self.hub.people:
            text.append_text(render(face["avatar"], PANEL.lstrip("#")))
            text.append("\n")
            text.append(face["name"], style=f"bold {colour(face['colour'])}")
            if self.hub.you and face["name"] == self.hub.you["name"]:
                text.append(" (you)", style=FAINT)
            text.append("\n\n")
        if not self.hub.people:
            text.append("Nobody here yet.", style=FAINT)
        self.people_view.update(text)
        self.people_view.border_title = f"HERE · {len(self.hub.people)}"

    def show_status(self):
        state = self.hub.status.get("state", "off")
        tint, mark = STATES.get(state, STATES["off"])
        line = Text()
        line.append(f"{mark} ", style=f"bold {tint}")
        line.append(self.hub.room or ("Private chat" if self.hub.code != GLOBAL else "Global"), style=f"bold {TEXT}")
        line.append(f"  {self.hub.status.get('words', '')}", style=DIM)
        self.query_one("#chat-top", Static).update(line)
        self.log_view.border_title = f"CHAT · {self.hub.room}" if self.hub.room else "CHAT"

    def heard(self, kind, data):
        if kind == "welcome":
            self.redraw()
        elif kind == "message":
            if self.last is None and len(self.hub.messages) == 1:
                self.redraw()  # replaces "No messages yet", keeping a private chat's code at the top
            else:
                self.add(data)
        elif kind in ("joined", "left"):
            self.show_people()
            note = Text(f"{data['name']} {'joined' if kind == 'joined' else 'left'}", style=FAINT)
            note.append(f"  {time.strftime('%H:%M')}", style=RULE)
            self.log_view.write(note)
            self.last = None
        elif kind == "notice":
            self.notify(data["words"], timeout=3)
        elif kind == "status":
            self.show_status()
            if data.get("state") in ("off", "refused", "offline"):
                self.show_people()

    def note(self, words, style=DIM):
        self.log_view.write(Text(words, style=style))
        self.last = None

    def command(self, text):
        """A /command typed in the chat. Returns whether it was one."""
        word, _, rest = text.partition(" ")
        word = word.lower()
        if word == "/private":
            code = self.hub.new_private()
            self.notify("Private chat made. " + ("Its code is copied, ready to paste." if self.copy(code)
                                                 else "Its code is at the top of the chat."), timeout=4)
        elif word == "/join":
            if not rest.strip():
                last = self.hub.last_private()
                if not last:
                    self.note("Type the code after /join, like /join Ab3dE-f9GhJ2kL.", AMBER)
                    return True
                rest = last
            try:
                self.notify(self.hub.join_private(rest), timeout=2)
            except ValueError as error:
                self.note(str(error), AMBER)
        elif word == "/global":
            self.notify(self.hub.go_global(), timeout=2)
        elif word == "/code":
            if self.hub.code == GLOBAL:
                self.note("This is the global chat; it has no code. /private makes a private one.", DIM)
            else:
                self.show_code(self.hub.code)
        elif word in ("/help", "/?"):
            self.note(HELP)
        else:
            return False
        return True

    def copy(self, code):
        try:
            self.app.copy_to_clipboard(code)
            return True
        except Exception:  # not every terminal lets an app set the clipboard
            return False

    @staticmethod
    def code_line(code):
        words = Text("🔒 Private chat · code ", style=GREEN)
        words.append(code, style=f"bold {TEXT}")
        words.append("\nAnyone with the code can join, so only give it to people you want in. /global goes back.",
                     style=DIM)
        return words

    def show_code(self, code):
        self.log_view.write(self.code_line(code))
        self.last = None
        if self.copy(code):
            self.notify("Code copied.", timeout=2)

    @on(Input.Submitted, "#say")
    async def send(self, event):
        text = event.value.strip()
        if not text:
            return
        if text.startswith("/") and self.command(text):
            event.input.value = ""
            return
        try:
            await self.hub.say(text)
        except (ConnectionError, OSError, ValueError) as error:
            self.notify(str(error) or "Couldn't send that.", severity="warning", timeout=3)
            return
        event.input.value = ""

    def action_leave(self):
        self.dismiss()

    def action_reconnect(self):
        self.notify(self.hub.start(), timeout=2)

    def action_settings(self):
        open_settings = getattr(self.app, "action_settings", None)
        if open_settings:
            open_settings()
