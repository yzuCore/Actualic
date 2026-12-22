"""The chat server: one open global room that everyone joins, plus private chats reached by a code.

A private chat is made the first time someone joins with a new code, and it vanishes, history and all, when the
last person leaves. The server only keeps a fingerprint of each code, never the code itself. Messages live in
memory only. Every line is capped and checked, someone who talks too fast is asked to slow down, and one
address can't hold more than a few connections.
"""

import asyncio
from collections import Counter, deque
import hashlib
import itertools
import logging
import secrets
import time

from .protocol import GLOBAL, HISTORY, MAX_LINE, MAX_TEXT, ProtocolError, clean_code, clean_text, decode, encode, \
    person

log = logging.getLogger("actualic.chat")
HELLO_SECONDS = 10
MAX_GLOBAL = 200
MAX_PRIVATE = 50
MAX_ROOMS = 500
MAX_PER_ADDRESS = 4
BURST, WINDOW = 5, 5.0  # at most five messages in any five seconds
SEND_SECONDS = 5


def new_code():
    """A code for a new private chat: long enough that nobody stumbles into it."""
    return secrets.token_urlsafe(12)


class Refused(Exception):
    pass


class Member:
    def __init__(self, writer, face):
        self.writer, self.face, self.sent = writer, face, deque(maxlen=BURST)


class Room:
    def __init__(self, name, limit, clock=time.time):
        self.name, self.limit, self.clock = name, limit, clock
        self.members, self.history, self.ids = [], deque(maxlen=HISTORY), itertools.count(1)

    def people(self):
        return [member.face for member in self.members]

    def unique(self, name):
        taken = {member.face["name"].casefold() for member in self.members}
        if name.casefold() not in taken:
            return name
        return next(f"{name[:21]} {n}" for n in itertools.count(2) if f"{name[:21]} {n}".casefold() not in taken)

    async def send(self, member, message):
        try:
            member.writer.write(encode(message))
            await asyncio.wait_for(member.writer.drain(), SEND_SECONDS)
            return True
        except (OSError, asyncio.TimeoutError, ProtocolError):
            return False

    async def broadcast(self, message, skip=None):
        gone = [m for m in list(self.members) if m is not skip and not await self.send(m, message)]
        for member in gone:  # too slow or vanished: let them go rather than hold everyone up
            await self.leave(member)

    async def leave(self, member):
        if member in self.members:
            self.members.remove(member)
            member.writer.close()
            await self.broadcast({"type": "left", **member.face, "people": self.people()})

    def too_fast(self, member):
        now = self.clock()
        if len(member.sent) == BURST and now - member.sent[0] < WINDOW:
            return True
        member.sent.append(now)
        return False

    async def talk(self, member, reader):
        """Everything one person says until they go."""
        while member in self.members:
            line = await reader.readline()
            if not line:
                break
            try:
                message = decode(line)
            except ProtocolError:
                continue
            if message["type"] == "ping":
                await self.send(member, {"type": "pong"})
            elif message["type"] == "say":
                text = clean_text(message.get("text"), MAX_TEXT)
                if not text:
                    continue
                if self.too_fast(member):
                    await self.send(member, {"type": "notice", "words": "Slow down a little."})
                    continue
                said = {"type": "message", "id": next(self.ids), "at": self.clock(), **member.face, "text": text}
                self.history.append(said)
                await self.broadcast(said)


class Lobby:
    """Every room on this server. `rooms` is keyed by GLOBAL or by a private code's fingerprint."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.rooms = {GLOBAL: Room("Global", MAX_GLOBAL, clock)}
        self.addresses = Counter()

    @property
    def global_room(self):
        return self.rooms[GLOBAL]

    def room_for(self, code):
        if not code or code == GLOBAL:
            return GLOBAL, self.global_room
        found = clean_code(code)
        if not found:
            raise Refused("That private chat code isn't right. Codes are 8 to 64 letters, numbers, - or _.")
        name = hashlib.sha256(found.encode()).hexdigest()
        if name not in self.rooms:
            if len(self.rooms) > MAX_ROOMS:
                raise Refused("There are too many private chats open right now. Try again later.")
            self.rooms[name] = Room("Private chat", MAX_PRIVATE, self.clock)
        return name, self.rooms[name]

    async def refuse(self, writer, words):
        writer.write(encode({"type": "refused", "words": words}))
        await writer.drain()

    async def handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        address = peer[0] if peer else "unknown"
        member = name = room = None
        self.addresses[address] += 1
        try:
            if self.addresses[address] > MAX_PER_ADDRESS:
                raise Refused("Too many chat windows are open from your connection.")
            hello = decode(await asyncio.wait_for(reader.readline(), HELLO_SECONDS))
            if hello["type"] != "hello":
                raise Refused("That isn't how to join.")
            code = hello.get("room") if isinstance(hello.get("room"), str) else GLOBAL
            name, room = self.room_for(code)
            if len(room.members) >= room.limit:
                raise Refused("This chat is full.")
            face = person(hello)
            face["name"] = room.unique(face["name"])
            member = Member(writer, face)
            room.members.append(member)
            await room.send(member, {"type": "welcome", "room": room.name, "private": name != GLOBAL, "you": face,
                                     "people": room.people(), "history": list(room.history)})
            await room.broadcast({"type": "joined", **face, "people": room.people()}, skip=member)
            await room.talk(member, reader)
        except Refused as refused:
            try:
                await self.refuse(writer, str(refused))
            except OSError:
                pass
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError,
                ProtocolError, OSError):
            pass
        finally:
            if member is not None:
                await room.leave(member)
            if name not in (None, GLOBAL) and room is not None and not room.members:
                self.rooms.pop(name, None)  # an empty private chat is forgotten, history and all
            self.addresses[address] -= 1
            if self.addresses[address] <= 0:
                del self.addresses[address]
            writer.close()


async def serve(lobby, host="127.0.0.1", port=8770, ssl=None, ready=None):
    """Run the chat until cancelled. `ready(server)` is called once it's listening."""
    server = await asyncio.start_server(lobby.handle, host, port, limit=MAX_LINE, ssl=ssl)
    if ready:
        ready(server)
    async with server:
        await server.serve_forever()
