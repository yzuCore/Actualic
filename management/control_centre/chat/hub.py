"""The app's side of the chat: one connection that keeps going while the chat screen is closed.

It starts in the global chat, can switch to a private chat by its code and back, holds the recent messages and
who's here, counts what arrived unseen, and tells whoever is listening (the chat screen, the notice line) when
anything changes.
"""

import asyncio
from collections import deque

from . import profile
from .client import ChatClient
from .protocol import GLOBAL, clean_code, server_address
from .server import new_code

KEPT = 200


class ChatHub:
    def __init__(self, display_name=None, home=None, client=ChatClient):
        self.home, self.client_class, self.display_name = home, client, display_name
        self.messages, self.people, self.listeners = deque(maxlen=KEPT), [], []
        self.room, self.you, self.client, self.task = None, None, None, None
        self.code, self.private = GLOBAL, False
        self.status = {"state": "off", "words": "Not connected."}
        self.unread, self.watching = 0, False

    def face(self):
        mine = profile.load(self.home)
        return {"name": mine["name"] or self.display_name or "someone", "avatar": mine["avatar"],
                "colour": mine["colour"]}

    def ready(self):
        """The chat server's address, or "" when there's nowhere to connect."""
        return server_address(profile.load(self.home)["address"])

    def start(self):
        """Connect (again) to the current chat. Returns words for the notice line."""
        self.stop()
        address = self.ready()
        if not address:
            self._status("off", "The global chat isn't online yet.")
            return self.status["words"]
        try:
            self.client = self.client_class(address, self.code, self.face(), self._event)
        except ValueError as error:
            self._status("off", str(error))
            return self.status["words"]
        self.task = asyncio.get_running_loop().create_task(self.client.run())
        return "Joining the private chat…" if self.code != GLOBAL else "Joining the global chat…"

    def go_global(self):
        self.code = GLOBAL
        return self.start()

    def join_private(self, code):
        """Join a private chat by its code; ValueError if it can't be one."""
        found = clean_code(code)
        if not found:
            raise ValueError("A private chat code is 8 to 64 letters, numbers, - or _.")
        self.code = found
        profile.save_key(found, self.home)
        return self.start()

    def new_private(self):
        """Make a private chat and join it. Returns its code, to share."""
        code = new_code()
        self.join_private(code)
        return code

    def last_private(self):
        return profile.load_key(self.home)

    def stop(self):
        if self.client:
            self.client.stop()
        if self.task:
            self.task.cancel()
        self.client = self.task = None
        self.people = []
        self._status("off", "Not connected.")

    async def say(self, text):
        if not self.client or not self.client.connected:
            raise ConnectionError("Not connected to the chat yet.")
        return await self.client.say(text)

    def listen(self, callback):
        self.listeners.append(callback)
        return lambda: self.listeners.remove(callback) if callback in self.listeners else None

    def seen(self):
        self.unread = 0

    def _status(self, state, words):
        self.status = {"state": state, "words": words}
        self._tell("status", self.status)

    def _event(self, kind, data):
        if kind == "status":
            self.status = data
        elif kind == "welcome":
            self.room, self.you, self.people = data["room"], data["you"], data["people"]
            self.private = data.get("private", False)
            self.messages.clear()
            self.messages.extend(data["history"])
        elif kind == "message":
            self.messages.append(data)
            if not self.watching and (not self.you or data["name"] != self.you["name"]):
                self.unread += 1
        elif kind in ("joined", "left"):
            self.people = data["people"]
        self._tell(kind, data)

    def _tell(self, kind, data):
        for callback in list(self.listeners):
            try:
                callback(kind, data)
            except Exception:  # one broken listener mustn't stop the chat
                pass
