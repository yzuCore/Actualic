import asyncio
import base64
from collections import OrderedDict
import copy
import ctypes
from ctypes import wintypes
import hashlib
import os
import time
from weakref import WeakValueDictionary

import aiohttp
from core import metrics
from database.storage import get_record, update_record


class LastFmError(ValueError):
    def __init__(
        self, message="Last.fm is unavailable. Please try again later.", code=None
    ):
        super().__init__(message)
        self.code = code


def valid_auth_value(value):
    # Last.fm credentials are opaque strings, not necessarily hexadecimal.
    # Keep printable ASCII punctuation; urlencode/form encoding handles it.
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 512
        and all(33 <= ord(character) <= 126 for character in value)
    )


def api_signature(params, secret):
    text = (
        "".join(
            f"{key}{params[key]}"
            for key in sorted(params)
            if key not in {"format", "callback", "api_sig"}
        )
        + secret
    )
    # MD5 is required by the Last.fm protocol, not used here for password storage.
    return hashlib.md5(text.encode("utf-8"), usedforsecurity=False).hexdigest()


class LastFmClient:
    def __init__(self, api_key, api_secret=None):
        self.api_key = api_key
        self.api_secret = api_secret
        self.rate_lock = asyncio.Lock()
        self.next_request = 0.0
        self.inflight = asyncio.Semaphore(2)
        self.cache = OrderedDict()
        self.cache_locks = WeakValueDictionary()
        self.cache_revision = 0
        self.http = None

    @property
    def can_auth(self):
        return bool(self.api_key and self.api_secret)

    def session(self):
        # One pooled session keeps TLS connections alive between API calls.
        # It binds to the running event loop; close() releases it on shutdown.
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=12),
                headers={"User-Agent": "Actualic Discord Bot"},
            )
        return self.http

    async def close(self):
        http, self.http = self.http, None
        if http is not None and not http.closed:
            await http.close()

    async def request(
        self, method, *, _signed=False, _post=False, _fresh=False, **params
    ):
        if not self.api_key:
            raise LastFmError(
                "Last.fm isn't set up on this copy of Actualic. The person who runs it can turn it on."
            )
        if _signed and not self.can_auth:
            raise LastFmError(
                "Last.fm sign-in isn't set up on this copy of Actualic. The person who runs it can turn it on."
            )
        if _signed or _post or _fresh or "sk" in params or "token" in params:
            return await self._fetch(method, _signed, _post, params)
        cache_key = (
            method,
            tuple(sorted((key, str(value)) for key, value in params.items())),
        )
        lock = self.cache_locks.get(cache_key)
        if lock is None:
            lock = self.cache_locks[cache_key] = asyncio.Lock()
        async with lock:
            cached = self.cache.get(cache_key)
            if cached and cached[0] > time.monotonic():
                metrics.event("lastfm_hit")
                self.cache.move_to_end(cache_key)
                return copy.deepcopy(cached[1])
            revision = self.cache_revision
            result = await self._fetch(method, False, False, params)
            if revision == self.cache_revision:
                ttl = 15 if method.casefold() == "user.getrecenttracks" else 60
                self.cache[cache_key] = (time.monotonic() + ttl, copy.deepcopy(result))
                self.cache.move_to_end(cache_key)
                while len(self.cache) > 256:
                    self.cache.popitem(last=False)
            return result

    async def _fetch(self, method, signed, post, params):
        metrics.event("lastfm_miss")
        payload = dict(params, method=method, api_key=self.api_key)
        if signed:
            payload["api_sig"] = api_signature(payload, self.api_secret)
        payload["format"] = "json"
        async with self.inflight:
            async with self.rate_lock:
                await asyncio.sleep(max(0, self.next_request - time.monotonic()))
                self.next_request = time.monotonic() + 0.5
            try:
                session = self.session()
                request = (
                    session.post("https://ws.audioscrobbler.com/2.0/", data=payload)
                    if post
                    else session.get(
                        "https://ws.audioscrobbler.com/2.0/", params=payload
                    )
                )
                async with request as response:
                    if response.status == 429:
                        metrics.event("lastfm_429")
                        raise LastFmError(
                            "Last.fm is busy. Try again in a minute.", code=29
                        )
                    result = await response.json()
                    # Last.fm can return useful API error codes with HTTP errors.
                    # Preserve those codes for authorisation recovery; never echo
                    # the remote message or a credential-bearing request URL.
                    if not isinstance(result, dict) or not result.get("error"):
                        response.raise_for_status()
            except LastFmError:
                raise
            except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
                metrics.event("lastfm_error")
                raise LastFmError() from None
        if not isinstance(result, dict):
            metrics.event("lastfm_error")
            raise LastFmError("Last.fm sent back something Actualic couldn't read. Try again in a minute.")
        if result.get("error"):
            try:
                code = int(result["error"])
            except ValueError, TypeError:
                code = None
            if code == 29:
                metrics.event("lastfm_429")
            elif code in {None, 8, 10, 11, 16, 26}:
                metrics.event("lastfm_error")
            messages = {
                4: "Last.fm rejected the authorisation token. Run ?fmlogin again and use the new link.",
                8: "Last.fm could not process this request. Please try again shortly.",
                10: "The bot Last.fm API key is invalid. Ask the bot owner to check its Last.fm application credentials.",
                11: "Last.fm is temporarily offline. Please try again later.",
                13: "Last.fm rejected the request signature (error 13). The bot owner must check that LASTFM_API_KEY and LASTFM_API_SECRET belong to the same Last.fm application, then restart the bot. Never post credentials in Discord.",
                16: "Last.fm encountered a temporary error. Please try again shortly.",
                26: "The bot Last.fm API key has been suspended. The bot owner needs to contact Last.fm.",
                6: "Last.fm could not find that user, artist or track.",
                9: "Your Last.fm authorisation expired or was revoked. Use ?fmlogin again.",
                14: "Approve the Last.fm authorisation link before clicking Finish.",
                15: "The authorisation link expired. Run ?fmlogin again.",
                29: "Last.fm is rate limiting requests. Please wait before trying again.",
            }
            raise LastFmError(
                messages.get(
                    code,
                    (
                        f"Last.fm could not complete that request (error {code}). Please try again later."
                        if code is not None
                        else "Last.fm returned an unrecognised error. Please try again later."
                    ),
                ),
                code,
            )
        metrics.event("lastfm_success")
        return result

    def invalidate(self):
        self.cache_revision += 1
        self.cache.clear()


class WindowsProtector:
    """DPAPI binds encrypted Last.fm session keys to the Windows user account."""

    @staticmethod
    def _transform(value, decrypt=False):
        if os.name != "nt":
            raise LastFmError(
                "Last.fm sign-in isn't set up on this copy of Actualic. The person who runs it can turn it on."
            )

        class Blob(ctypes.Structure):
            _fields_ = [
                ("size", wintypes.DWORD),
                ("data", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        buffer = ctypes.create_string_buffer(value)
        incoming = Blob(len(value), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        outgoing = Blob()
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        if decrypt:
            function = crypt32.CryptUnprotectData
            function.argtypes = [
                ctypes.POINTER(Blob),
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(Blob),
            ]
            description = None
        else:
            function = crypt32.CryptProtectData
            function.argtypes = [
                ctypes.POINTER(Blob),
                wintypes.LPCWSTR,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                wintypes.DWORD,
                ctypes.POINTER(Blob),
            ]
            description = "Actualic Last.fm session"
        function.restype = wintypes.BOOL
        if not function(
            ctypes.byref(incoming),
            description,
            None,
            None,
            None,
            1,
            ctypes.byref(outgoing),
        ):
            raise LastFmError(
                "Secure Last.fm storage is unavailable. Run ?fmlogin again under the bot Windows account."
            )
        try:
            return ctypes.string_at(outgoing.data, outgoing.size)
        finally:
            kernel32.LocalFree(ctypes.cast(outgoing.data, ctypes.c_void_p))

    def protect(self, value):
        return base64.b64encode(self._transform(value.encode("utf-8"))).decode("ascii")

    def unprotect(self, value):
        try:
            return self._transform(
                base64.b64decode(value, validate=True), decrypt=True
            ).decode("utf-8")
        except ValueError, UnicodeError:
            raise LastFmError(
                "Your Last.fm sign-in couldn't be read. Run ?fmlogin again."
            ) from None


class UnixProtector:
    def cipher(self):
        import stat
        from pathlib import Path
        from cryptography.fernet import Fernet

        key = Path(
            os.environ.get("ACTUALIC_SESSION_KEY_FILE", "/etc/actualic/session.key")
        )
        with os.fdopen(os.open(key, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or info.st_uid != os.getuid()
            ):
                raise LastFmError(
                    "Session key must be a private file owned by the bot account."
                )
            return Fernet(stream.read().strip())

    def protect(self, value):
        return self.cipher().encrypt(value.encode()).decode("ascii")

    def unprotect(self, value):
        from cryptography.fernet import InvalidToken

        try:
            return self.cipher().decrypt(value.encode("ascii")).decode()
        except InvalidToken:
            raise LastFmError(
                "Stored authorisation requires the original encryption key."
            ) from None


class SessionStore:
    def __init__(self, path, protector=None):
        self.path = path
        self.protector = protector or (
            WindowsProtector() if os.name == "nt" else UnixProtector()
        )

    def save(self, user_id, username, key):
        record = {
            "username": username,
            "protected_key": self.protector.protect(key),
        }
        update_record(self.path, user_id, lambda _: record)

    def get(self, user_id, username):
        item = get_record(self.path, user_id)
        if (
            not isinstance(item, dict)
            or item.get("username", "").casefold() != username.casefold()
        ):
            raise LastFmError(
                "Use ?fmlogin to authorise your own Last.fm account before loving tracks."
            )
        return self.protector.unprotect(item["protected_key"])

    def remove(self, user_id):
        update_record(self.path, user_id, lambda _: None)
