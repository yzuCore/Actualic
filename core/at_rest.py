"""Encryption at rest for stored member content.

Keys are derived from the bot's private session key file (the one Last.fm sign-ins use), so no new
secret has to be managed. Each purpose gets its own derived key.
"""

import base64
import os
import stat
from functools import lru_cache
from pathlib import Path


class Unavailable(Exception):
    pass


def _key_bytes():
    path = Path(os.environ.get("ACTUALIC_SESSION_KEY_FILE", "/etc/actualic/session.key"))
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)), "rb") as stream:
            info = os.fstat(stream.fileno())
            if os.name != "nt" and (not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077
                                    or info.st_uid != os.getuid()):
                raise Unavailable("The session key must be a private file owned by the bot account.")
            key = stream.read().strip()
    except OSError:
        raise Unavailable("The session key file can't be read.") from None
    if len(key) < 32:
        raise Unavailable("The session key file is too short.")
    return key


@lru_cache(maxsize=8)
def cipher(purpose):
    """A Fernet cipher for one purpose. Raises Unavailable when no usable key is configured."""
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF

    derived = HKDF(algorithm=hashes.SHA256(), length=32, salt=None,
                   info=b"actualic at rest: " + purpose.encode()).derive(_key_bytes())
    return Fernet(base64.urlsafe_b64encode(derived))
