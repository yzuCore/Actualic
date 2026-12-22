"""Your chat profile, kept beside the eye's preferences.

The last private chat's code is a secret, so it lives in a file of its own: locked to this Windows account where
Windows can, and readable only by you elsewhere. "address" is only for a PC that uses its own chat server.
"""

import base64
import json
import os
from pathlib import Path

from ..eye_preferences import _write, preference_path
from .avatars import DEFAULT, clean_avatar
from .protocol import clean_colour, clean_name

DEFAULTS = {"name": "", "avatar": DEFAULT, "colour": "purple", "address": "", "autoconnect": False,
            "notify": True}


def folder():
    return preference_path().parent


def load(home=None):
    path = Path(home or folder()) / "chat.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {"name": clean_name(data.get("name")), "avatar": clean_avatar(data.get("avatar", DEFAULT)),
            "colour": clean_colour(data.get("colour")),
            "address": data["address"].strip()[:200] if isinstance(data.get("address"), str) else "",
            "autoconnect": data.get("autoconnect") is True, "notify": data.get("notify") is not False}


def save(profile, home=None):
    clean = {**DEFAULTS, **load(home), **{k: v for k, v in profile.items() if k in DEFAULTS}}
    clean = {"name": clean_name(clean["name"]), "avatar": clean_avatar(clean["avatar"]),
             "colour": clean_colour(clean["colour"]), "address": str(clean["address"]).strip()[:200],
             "autoconnect": clean["autoconnect"] is True, "notify": clean["notify"] is not False}
    _write(Path(home or folder()) / "chat.json", json.dumps(clean, indent=2))
    return clean


def _lock():
    from ..accounts import default_lock

    return default_lock()


CODE_FILE = "chat-private-code"


def save_key(key, home=None, lock="default", name=CODE_FILE):
    path = Path(home or folder()) / name
    if not key:
        path.unlink(missing_ok=True)
        return
    lock = _lock() if lock == "default" else lock
    data = key.encode("utf-8")
    text = "dpapi:" + base64.b64encode(lock.lock(data)).decode() if lock else "plain:" + key
    _write(path, text)
    if os.name != "nt":
        path.chmod(0o600)


def load_key(home=None, lock="default", name=CODE_FILE):
    path = Path(home or folder()) / name
    try:
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    kind, _, value = text.partition(":")
    try:
        if kind == "dpapi":
            lock = _lock() if lock == "default" else lock
            return lock.unlock(base64.b64decode(value)).decode("utf-8") if lock else ""
        return value if kind == "plain" else ""
    except (OSError, ValueError, UnicodeDecodeError):
        return ""  # another account's or another PC's key: ask for it again


def hidden(key):
    """How a code is shown in passing: enough to recognise, not enough to use."""
    return "" if not key else f"{key[:3]}…{key[-2:]}" if len(key) > 8 else "•" * len(key)
