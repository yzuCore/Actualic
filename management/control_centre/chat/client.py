"""Joining the chat from the Control Centre. It reconnects by itself, waiting longer after each failure.

Server addresses are "host", "host:port", or "tls://host:port" for one behind TLS. `room` is GLOBAL or a
private chat's code.
"""

import asyncio
import ssl as ssl_module

from .protocol import GLOBAL, MAX_LINE, PORT, ProtocolError, chat_line, clean_text, decode, encode, person

BACKOFF = (1, 2, 4, 8, 15, 30)
PING_SECONDS = 25


def parse_address(address):
    """(host, port, use_tls) from what someone typed; ValueError for nonsense."""
    text = (address or "").strip()
    secure = text.lower().startswith("tls://")
    text = text[6:] if secure else text
    if not text or "/" in text or " " in text:
        raise ValueError("That chat server address isn't right; it looks like chat.example.com:8770.")
    if text.startswith("["):  # [IPv6]:port
        host, _, rest = text[1:].partition("]")
        port = rest.removeprefix(":") or str(PORT)
    elif text.count(":") == 1:
        host, port = text.split(":")
    else:
        host, port = text, str(PORT)
    if not host or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError("That port isn't a number from 1 to 65535.")
    return host, int(port), secure


class ChatClient:
    """`on_event(kind, data)` is called on the event loop with: status, welcome, message, joined, left, notice."""

    def __init__(self, address, room, face, on_event, connect=asyncio.open_connection, sleep=asyncio.sleep):
        self.host, self.port, self.secure = parse_address(address)
        self.room, self.face, self.on_event = room or GLOBAL, face, on_event
        self.connect, self.sleep = connect, sleep
        self.writer, self.stopped, self.refused = None, False, False

    @property
    def connected(self):
        return self.writer is not None

    async def run(self):
        failures = 0
        while not self.stopped and not self.refused:
            self.on_event("status", {"state": "connecting", "words": "Connecting…"})
            try:
                context = ssl_module.create_default_context() if self.secure else None
                reader, writer = await asyncio.wait_for(
                    self.connect(self.host, self.port, ssl=context, limit=MAX_LINE), 10)
            except (OSError, asyncio.TimeoutError) as error:
                words = "The chat didn't answer." if isinstance(error, asyncio.TimeoutError) else \
                    f"Couldn't reach the chat ({error.strerror or type(error).__name__})."
                self.on_event("status", {"state": "offline", "words": words})
            else:
                failures = 0 if await self._talk(reader, writer) else failures
            if self.stopped or self.refused:
                break
            wait = BACKOFF[min(failures, len(BACKOFF) - 1)]
            failures += 1
            self.on_event("status", {"state": "offline", "words": f"Offline. Trying again in {wait}s."})
            await self.sleep(wait)

    async def _talk(self, reader, writer):
        """One connection. Returns whether it got in, so the wait before retrying starts short again."""
        welcomed = False
        pinger = None
        try:
            writer.write(encode({"type": "hello", "room": self.room, **self.face}))
            await writer.drain()
            while not self.stopped:
                line = await reader.readline()
                if not line:
                    break
                try:
                    message = decode(line)
                except ProtocolError:
                    continue
                kind = message["type"]
                if kind == "refused":
                    self.refused = True
                    self.on_event("status", {"state": "refused",
                                             "words": clean_text(message.get("words"), 200) or "The chat said no."})
                    break
                if kind == "welcome":
                    welcomed, self.writer = True, writer
                    pinger = asyncio.create_task(self._ping(writer))
                    history = [m for m in (chat_line(item) for item in message.get("history") or []
                                           if isinstance(item, dict)) if m]
                    people = [person(p) for p in message.get("people") or [] if isinstance(p, dict)][:50]
                    you = person(message.get("you") or {})
                    self.on_event("welcome", {"room": clean_text(message.get("room"), 40, lines=False) or "Chat",
                                              "private": message.get("private") is True, "you": you,
                                              "people": people, "history": history[-100:]})
                    self.on_event("status", {"state": "connected", "words": f"Connected as {you['name']}."})
                elif kind == "message" and welcomed:
                    found = chat_line(message)
                    if found:
                        self.on_event("message", found)
                elif kind in ("joined", "left") and welcomed:
                    people = [person(p) for p in message.get("people") or [] if isinstance(p, dict)][:50]
                    self.on_event(kind, {**person(message), "people": people})
                elif kind == "notice":
                    self.on_event("notice", {"words": clean_text(message.get("words"), 200)})
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            pass
        finally:
            if pinger:
                pinger.cancel()
            self.writer = None
            writer.close()
        return welcomed

    async def _ping(self, writer):
        try:
            while True:
                await asyncio.sleep(PING_SECONDS)
                writer.write(encode({"type": "ping"}))
                await writer.drain()
        except (OSError, asyncio.CancelledError):
            pass

    async def say(self, text):
        text = clean_text(text)
        if not text:
            return False
        if self.writer is None:
            raise ConnectionError("Not connected to the chat.")
        self.writer.write(encode({"type": "say", "text": text}))
        await self.writer.drain()
        return True

    def stop(self):
        self.stopped = True
        if self.writer is not None:
            self.writer.close()
