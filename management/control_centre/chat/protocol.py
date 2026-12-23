import json
import os
import re
import unicodedata

from .avatars import clean_avatar

PORT = 8770
GLOBAL = "global"
SERVER = ""
CODE = re.compile(r"[A-Za-z0-9_-]{8,64}")
MAX_LINE = 16 * 1024
MAX_TEXT = 500
MAX_NAME = 24
HISTORY = 100
COLOURS = ("purple", "amber", "green", "cyan", "red", "text")
HIDDEN = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")


class ProtocolError(ValueError):
    pass


def clean_text(value, limit=MAX_TEXT, lines=True):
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
    code = value.strip().strip("'\"").strip() if isinstance(value, str) else ""
    return code if CODE.fullmatch(code) else ""


def server_address(saved=""):
    return (os.environ.get("ACTUALIC_CHAT_SERVER") or saved or SERVER).strip()


def encode(message):
    data = (json.dumps(message, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if len(data) > MAX_LINE:
        raise ProtocolError("That message is too big to send.")
    return data


def decode(line):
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
    return {"name": clean_name(message.get("name")) or "someone",
            "avatar": clean_avatar(message.get("avatar")),
            "colour": clean_colour(message.get("colour"))}


def chat_line(message):
    if message.get("type") != "message":
        return None
    text = clean_text(message.get("text"))
    at = message.get("at")
    if not text or type(at) not in (int, float):
        return None
    return {**person(message), "text": text, "at": float(at), "id": int(message.get("id") or 0)}
