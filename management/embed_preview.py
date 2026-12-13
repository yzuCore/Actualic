"""Draw Discord embeds in a terminal and check them against Discord's limits.

Used by `actualic module preview` and `module check`. No dependencies beyond discord.py; colour is
plain ANSI so it works in Windows Terminal, PowerShell and SSH sessions alike.
"""

from __future__ import annotations

import re
import textwrap
from datetime import datetime, timezone

LIMITS = {"title": 256, "description": 4096, "fields": 25, "field name": 256, "field value": 1024,
          "footer": 2048, "author": 256, "total": 6000}

MENTIONS = (
    (re.compile(r"<a?:([A-Za-z0-9_]+):\d+>"), lambda m: f":{m[1]}:"),
    (re.compile(r"<@!?(\d+)>"), lambda m: "@member"),
    (re.compile(r"<@&(\d+)>"), lambda m: "@role"),
    (re.compile(r"<#(\d+)>"), lambda m: "#channel"),
    (re.compile(r"<t:(\d+)(?::([tTdDfFR]))?>"),
     lambda m: datetime.fromtimestamp(int(m[1]), timezone.utc).strftime(
         "%d %b %Y" if (m[2] or "f") in "dD" else "%d %b %Y %H:%M")),
)


def readable(text):
    """Discord markup as a person sees it: emojis by name, mentions and timestamps spelled out."""
    for pattern, replace in MENTIONS:
        text = pattern.sub(replace, text)
    return text


def problems(embed):
    """Every Discord limit this embed breaks, as short sentences. Empty when it would send."""
    found = []

    def check(label, value, limit=None):
        if value and len(value) > (limit or LIMITS[label]):
            found.append(f"{label} is {len(value):,} characters (limit {limit or LIMITS[label]:,})")

    check("title", embed.title)
    check("description", embed.description)
    check("footer", embed.footer.text if embed.footer else None)
    check("author", embed.author.name if embed.author else None)
    if len(embed.fields) > LIMITS["fields"]:
        found.append(f"{len(embed.fields)} fields (limit {LIMITS['fields']})")
    for index, item in enumerate(embed.fields, 1):
        if not item.name or not item.value:
            found.append(f"field {index} has an empty name or value")
        check("field name", item.name)
        check("field value", item.value)
    if len(embed) > LIMITS["total"]:
        found.append(f"{len(embed):,} characters in all (limit {LIMITS['total']:,})")
    return found


class Style:
    def __init__(self, colour):
        self.on = colour

    def __call__(self, text, code):
        return f"\x1b[{code}m{text}\x1b[0m" if self.on and text else text

    def rgb(self, value):
        if not self.on or value is None:
            return "│"
        return f"\x1b[38;2;{(value >> 16) & 255};{(value >> 8) & 255};{value & 255}m▌\x1b[0m"


def markdown(text, style):
    """Bold for **text**; other markup is left as written, which is how it reads anyway."""
    return re.sub(r"\*\*(.+?)\*\*", lambda m: style(m[1], "1"), text)


def wrap(text, width):
    lines = []
    for raw in (text or "").split("\n"):
        lines += textwrap.wrap(raw, width, replace_whitespace=False, drop_whitespace=True) or [""]
    return lines


def columns(fields, width, style):
    """Up to three inline fields side by side, as Discord shows them on a wide screen."""
    gap = 3
    each = max(12, (width - gap * (len(fields) - 1)) // len(fields))
    blocks = [[style(line, "1") for line in wrap(readable(f.name), each)] +
              [markdown(line, style) for line in wrap(readable(f.value), each)] for f in fields]
    plain = [[*wrap(readable(f.name), each), *wrap(readable(f.value), each)] for f in fields]
    rows = []
    for row in range(max(map(len, blocks))):
        cells = []
        for block, raw in zip(blocks, plain):
            cell = block[row] if row < len(block) else ""
            visible = raw[row] if row < len(raw) else ""
            cells.append(cell + " " * (each - len(visible)))
        rows.append((" " * gap).join(cells).rstrip())
    return rows


def render(embed, width=72, colour=False):
    """The embed as terminal lines with a coloured bar down the left, like Discord draws it."""
    style = Style(colour)
    inner = max(24, width - 3)
    body = []
    if embed.author and embed.author.name:
        body.append(style(readable(embed.author.name), "2"))
    if embed.title:
        body += [style(line, "1") for line in wrap(readable(embed.title), inner)]
    if embed.description:
        body += [markdown(line, style) for line in wrap(readable(embed.description), inner)]
    pending = []

    def flush():
        if pending:
            body.append("")
            body.extend(columns(pending, inner, style))
            pending.clear()

    for item in embed.fields:
        if item.inline:
            pending.append(item)
            if len(pending) == 3:
                flush()
            continue
        flush()
        body.append("")
        body += [style(line, "1") for line in wrap(readable(item.name), inner)]
        body += [markdown(line, style) for line in wrap(readable(item.value), inner)]
    flush()
    if embed.image and embed.image.url:
        body += ["", style("[image]", "2")]
    footer = embed.footer.text if embed.footer else None
    if footer or embed.timestamp:
        stamp = embed.timestamp.strftime("%d %b %Y %H:%M") if embed.timestamp else ""
        body += ["", style(" · ".join(part for part in (readable(footer or ""), stamp) if part), "2")]
    bar = style.rgb(embed.colour.value if embed.colour else None)
    return [f"{bar} {line}" for line in body]


def summary(embed):
    issues = problems(embed)
    size = f"{len(embed):,}/{LIMITS['total']:,} characters · {len(embed.fields)}/{LIMITS['fields']} fields"
    return size if not issues else size + " · " + "; ".join(issues)
