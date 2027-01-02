import ipaddress
import re
from urllib.parse import urlsplit, urlunsplit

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
