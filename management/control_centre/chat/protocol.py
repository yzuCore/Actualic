"""What travels between a chat room and the people in it: one JSON object per line, checked on both ends.

Everything from the network is untrusted. Text is cleaned of control characters, every size is capped, and
anything unexpected is dropped rather than shown.
"""

import json
import os
import re
import unicodedata

from .avatars import clean_avatar

PORT = 8770
GLOBAL = "global"
# Where the global chat lives. Empty until it's hosted; ACTUALIC_CHAT_SERVER points a PC at another server.
SERVER = ""
CODE = re.compile(r"[A-Za-z0-9_-]{8,64}")
MAX_LINE = 16 * 1024  # bytes in one line; a custom picture is about 450
MAX_TEXT = 500
MAX_NAME = 24
HISTORY = 100
COLOURS = ("purple", "amber", "green", "cyan", "red", "text")
# Bidirectional overrides and zero-width characters can disguise a name or reverse a message.
HIDDEN = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")


class ProtocolError(ValueError):
    pass


def clean_text(value, limit=MAX_TEXT, lines=True):
    """Printable text only, at most `limit` characters. Newlines survive when `lines` is true."""
    if not isinstance(value, str):
        return ""
    value = HIDDEN.sub("", unicodedata.normalize("NFC", value))
    kept = []
    for char in value:
        if char == "\n" and lines:
            kept.append(char)
        elif char in "\t\r\n":
            kept.append(" ")
        elif unicodedata.category(char)[0] != "C":
            kept.append(char)
    text = "".join(kept)
    if lines:
        text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:limit].strip()


def clean_name(value):
    return " ".join(clean_text(value, MAX_NAME * 2, lines=False).split())[:MAX_NAME].strip()


def clean_colour(value):
    return value if value in COLOURS else "purple"


def clean_code(value):
    """A private chat code as typed (spaces and a pasted quote or two forgiven), or "" if it can't be one."""
    code = value.strip().strip("'\"").strip() if isinstance(value, str) else ""
    return code if CODE.fullmatch(code) else ""


def server_address(saved=""):
    """The chat server to use: this PC's own choice if it has one, else the global one."""
    return (os.environ.get("ACTUALIC_CHAT_SERVER") or saved or SERVER).strip()


def encode(message):
    data = (json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_LINE:
        raise ProtocolError("That message is too big to send.")
    return data


def decode(line):
    """One line from the network as a dict with a string "type", or ProtocolError."""
    if len(line) > MAX_LINE:
        raise ProtocolError("line too long")
    try:
        message = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise ProtocolError("not JSON") from None
    if not isinstance(message, dict) or not isinstance(message.get("type"), str):
        raise ProtocolError("not a message")
    return message


def person(message):
    """The public face of someone from a hello: name, picture and colour, cleaned."""
    return {"name": clean_name(message.get("name")) or "someone",
            "avatar": clean_avatar(message.get("avatar")),
            "colour": clean_colour(message.get("colour"))}


def chat_line(message):
    """A message as the room sent it, cleaned again on arrival, or None if it isn't one."""
    if message.get("type") != "message":
        return None
    text = clean_text(message.get("text"))
    at = message.get("at")
    if not text or type(at) not in (int, float):
        return None
    return {**person(message), "text": text, "at": float(at), "id": int(message.get("id") or 0)}
