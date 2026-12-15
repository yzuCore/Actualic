"""Locally cached exact-URL matching against an explicitly enabled public feed."""

from datetime import datetime, timezone
import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

FEED = "https://raw.githubusercontent.com/openphish/public_feed/main/feed.txt"
MAX_AGE = 24 * 3600
URLS = re.compile(r"https?://[^\s<>\x60]+", re.I)
DOMAIN = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9][a-z0-9-]{0,62}"
)


def domain(value):
    value = value.rstrip(".").encode("idna").decode("ascii").lower()
    if not DOMAIN.fullmatch(value) or len(value) > 253:
        raise ValueError("Type a website address such as example.com, without https:// or anything after it.")
    return value


def canonical(value):
    try:
        url = urlsplit(value)
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or url.username
            or url.password
        ):
            return None
        host = url.hostname
        try:
            addr = ipaddress.ip_address(host)
            host = f"[{addr}]" if addr.version == 6 else str(addr)
        except ValueError:
            host = domain(host)
        port = url.port
        if port is not None and port != (443 if url.scheme == "https" else 80):
            host = f"{host}:{port}"
        return urlunsplit((url.scheme, host, url.path or "/", url.query, ""))
    except (ValueError, UnicodeError):
        return None


class ThreatFeed:
    def __init__(self):
        self.entries = frozenset()
        self.fetched = None
        self.attempted = None
        self.failed = False

    def ready(self, now):
        return (
            self.fetched is not None
            and 0 <= (now - self.fetched).total_seconds() < MAX_AGE
        )

    def refresh_due(self, now):
        if self.attempted is None:
            return True
        interval = 30 * 60 if self.failed else 12 * 3600
        return (now - self.attempted).total_seconds() >= interval

    async def refresh(self, http):
        async with http.get(FEED, allow_redirects=False) as response:
            if response.status != 200:
                raise ValueError("Threat feed unavailable.")
            body = bytearray()
            async for chunk in response.content.iter_chunked(32768):
                body.extend(chunk)
                if len(body) > 4_000_000:
                    raise ValueError("Threat feed exceeded the size limit.")
        entries = frozenset(filter(None, map(canonical, body.decode().splitlines())))
        if len(entries) < 10:
            raise ValueError("Threat feed returned an incomplete snapshot.")
        self.entries = entries
        self.fetched = datetime.now(timezone.utc)

    def health(self, now, enabled, *, guild_enabled=True):
        reason = (
            "Server scanning is off and the host has not enabled OpenPhish."
            if not enabled and not guild_enabled else
            "The host has not enabled OpenPhish (ACTUALIC_OPENPHISH=1). OpenPhish’s terms (checked 10 December 2026) require its written consent for automated detection and bar showing feed data to others, so get that consent before enabling it."
            if not enabled else
            "Scam scanning is off for this server."
            if not guild_enabled else
            "The last refresh failed. A recent cached snapshot is still in use."
            if self.ready(now) and self.failed else
            "A recent snapshot is available."
            if self.ready(now) else
            "The cached snapshot expired. URL matching is paused."
            if self.fetched else
            "The first refresh failed. Actualic will retry automatically."
            if self.failed else
            "Waiting for the first successful refresh."
        )
        return {
            "status": (
                "disabled"
                if not (enabled and guild_enabled)
                else (
                    "ready"
                    if self.ready(now)
                    else "stale" if self.fetched else "unavailable"
                )
            ),
            "reason": reason,
            "last_success": self.fetched.isoformat() if self.fetched else None,
            "last_attempt": self.attempted.isoformat() if self.attempted else None,
            "last_attempt_failed": self.failed,
        }

    def match(self, content, exceptions, now):
        if not self.ready(now):
            return None
        for value in URLS.findall(content)[:12]:
            normalized = canonical(value.rstrip(".,!?)]}"))
            if normalized in self.entries:
                host = urlsplit(normalized).hostname
                if host not in exceptions:
                    return host
        return None
