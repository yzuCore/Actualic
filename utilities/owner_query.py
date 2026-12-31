import difflib
import math
import operator
import re
import time

import discord

from core import metrics, supervisor

MAX_QUERY, MAX_TESTS, MAX_ROWS = 300, 12, 25
TOKEN = re.compile(r'\s*(?:"([^"]*)"|(>=|<=|!=|=|>|<|,)|(-?\d+(?:\.\d+)?)(?![\w.])|([\w.\-]+))')
COMPARE = {"=": operator.eq, "!=": operator.ne, ">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le}
TABLES = {
    "servers": {"name": "", "id": "", "members": 0, "people": 0, "bots": 0, "channels": 0, "roles": 0, "boosts": 0,
                "level": 0, "age_days": 0, "joined_days": 0, "admin": False, "voice": False},
    "commands": {"name": "", "category": "", "aliases": 0, "slash": False, "hidden": False},
    "jobs": {"name": "", "running": False, "next_minutes": 0},
    "timings": {"name": "", "samples": 0, "p95_ms": 0, "max_ms": 0, "recent_p95_ms": 0, "recent_max_ms": 0},
    "events": {"name": "", "count": 0, "minutes_ago": 0},
}
SHOWN = {
    "servers": ("name", "members", "joined_days"), "commands": ("name", "category", "slash"),
    "jobs": ("name", "running", "next_minutes"), "timings": ("name", "samples", "p95_ms", "max_ms"),
    "events": ("name", "count", "minutes_ago"),
}
EXAMPLES = (
    "servers where members > 50 sort members",
    "count servers where admin = no",
    "commands where category contains music show name, slash limit 25",
    "timings show name, recent_p95_ms",
    "jobs where running = no",
    "events where count > 0 sort count",
)


class QueryError(Exception):
    pass


def days_since(when):
    return max(0, (discord.utils.utcnow() - when).days) if when else None


def server_row(guild):
    people = bots = 0
    for member in getattr(guild, "members", ()):
        if member.bot:
            bots += 1
        else:
            people += 1
    me = guild.me
    return {
        "name": guild.name, "id": str(guild.id), "members": guild.member_count or 0, "people": people, "bots": bots,
        "channels": len(guild.channels), "roles": len(guild.roles), "boosts": guild.premium_subscription_count or 0,
        "level": guild.premium_tier, "age_days": days_since(guild.created_at),
        "joined_days": days_since(me.joined_at if me else None),
        "admin": bool(me and me.guild_permissions.administrator), "voice": guild.voice_client is not None,
    }


def job_rows(bot):
    rows = []
    for loop in supervisor.repeating_jobs(bot):
        due = loop.next_iteration if loop.is_running() else None
        rows.append({"name": supervisor.job_name(loop), "running": loop.is_running() and not loop.failed(),
                     "next_minutes": max(0, round((due - discord.utils.utcnow()).total_seconds() / 60, 1)) if due else None})
    return rows


def snapshot(bot):
    from core.help_ui import category_of

    measured, now = metrics.snapshot(), time.time()
    seen = measured["last_seen"]
    slash = {command.name for command in bot.tree.get_commands()}
    return {
        "servers": [server_row(guild) for guild in bot.guilds if not guild.unavailable],
        "commands": [{"name": command.qualified_name, "category": category_of(command) or "", "aliases": len(command.aliases),
                      "slash": (command.root_parent or command).name in slash, "hidden": command.hidden}
                     for command in bot.walk_commands()],
        "jobs": job_rows(bot),
        "timings": [{"name": name, **{key: value.get(key) for key in TABLES["timings"] if key != "name"}}
                    for name, value in measured.items() if isinstance(value, dict) and "p95_ms" in value],
        "events": [{"name": name, "count": count,
                    "minutes_ago": round((now - seen[name]) / 60) if name in seen else None}
                   for name, count in measured.items() if isinstance(count, int)],
    }


def tokens(text):
    if len(text) > MAX_QUERY:
        raise QueryError(f"Keep it under {MAX_QUERY} characters.")
    text, found, at = text.strip().replace("“", '"').replace("”", '"'), [], 0
    while at < len(text):
        match = TOKEN.match(text, at)
        if match is None:
            unread = text[at:at + 12].replace("`", "")
            raise QueryError(f"I can't read `{unread}`. Put words with symbols in double quotes.")
        quoted, sign, number, word = match.groups()
        found.append(("text", quoted) if quoted is not None else ("sign", sign) if sign
                     else ("number", float(number)) if number else ("word", word))
        at = match.end()
        while at < len(text) and text[at].isspace():
            at += 1
    return found


class Question:
    def __init__(self, text):
        self.left = tokens(text)
        if not self.left:
            raise QueryError(f"Ask about {', '.join(TABLES)}.")
        self.count = self.take_word("count")
        self.table = self.name(TABLES, "table")
        self.columns = TABLES[self.table]
        self.any_of, self.tests, self.sort, self.falling, self.limit, self.show = [], 0, None, True, 10, SHOWN[self.table]
        used = set()
        while self.left:
            part = next((part for part in ("where", "sort", "limit", "show") if self.take_word(part)), None)
            if part is None:
                raise QueryError(f"I didn't expect `{self.said()}`. After the table, use where, sort, limit or show.")
            if part in used:
                raise QueryError(f"Use {part} once.")
            used.add(part)
            getattr(self, f"read_{part}")()

    def said(self):
        return str(self.left[0][1]).replace("`", "")[:40] if self.left else "nothing"

    def take_word(self, *words):
        if self.left and self.left[0][0] == "word" and self.left[0][1].casefold() in words:
            return self.left.pop(0)[1].casefold()
        return None

    def name(self, known, what):
        said = self.said().casefold()
        if self.left and self.left[0][0] == "word" and said in known:
            self.left.pop(0)
            return said
        close = difflib.get_close_matches(said, known, 1)
        hint = f"Did you mean `{close[0]}`?" if close else f"Use one of: {', '.join(known)}."
        raise QueryError(f"There's no {what} called `{said}`. {hint}")

    def read_where(self):
        group = [self.test()]
        while joined := self.take_word("and", "or"):
            if joined == "or":
                self.any_of.append(group)
                group = []
            group.append(self.test())
        self.any_of.append(group)

    def test(self):
        self.tests += 1
        if self.tests > MAX_TESTS:
            raise QueryError(f"Use up to {MAX_TESTS} comparisons.")
        column = self.name(self.columns, "column")
        kind = self.columns[column]
        if self.take_word("contains"):
            sign = "contains"
        elif self.left and self.left[0][0] == "sign" and self.left[0][1] in COMPARE:
            sign = self.left.pop(0)[1]
        else:
            raise QueryError(f"After `{column}`, use =, !=, >, <, >=, <= or contains.")
        if not self.left or self.left[0][0] == "sign":
            raise QueryError(f"What should `{column}` be compared with?")
        shape, value = self.left.pop(0)
        if isinstance(kind, bool):
            if sign not in ("=", "!=") or str(value).casefold() not in ("yes", "no", "true", "false"):
                raise QueryError(f"`{column}` is yes or no, such as `{column} = yes`.")
            return column, sign, str(value).casefold() in ("yes", "true")
        if isinstance(kind, int):
            if shape != "number" or sign == "contains":
                raise QueryError(f"`{column}` is a number, such as `{column} > 10`.")
            return column, sign, value
        if sign not in ("=", "!=", "contains"):
            raise QueryError(f"`{column}` is words, so use =, != or contains.")
        return column, sign, (f"{value:.0f}" if shape == "number" else value).casefold()

    def read_sort(self):
        self.take_word("by")
        self.sort = self.name(self.columns, "column")
        self.falling = self.columns[self.sort] != "" if (way := self.take_word("asc", "desc")) is None else way == "desc"

    def read_limit(self):
        if not self.left or self.left[0][0] != "number" or not 1 <= self.left[0][1] <= MAX_ROWS:
            raise QueryError(f"The limit is a number from 1 to {MAX_ROWS}.")
        self.limit = int(self.left.pop(0)[1])

    def read_show(self):
        chosen = [self.name(self.columns, "column")]
        while self.left and self.left[0] == ("sign", ","):
            self.left.pop(0)
            chosen.append(self.name(self.columns, "column"))
        self.show = tuple(dict.fromkeys(chosen))[:6]

    def answer(self, tables):
        rows = [row for row in tables[self.table]
                if not self.any_of or any(all(passes(row, test) for test in group) for group in self.any_of)]
        if self.sort:
            known = [row for row in rows if row[self.sort] is not None]
            known.sort(key=lambda row: row[self.sort].casefold() if isinstance(row[self.sort], str) else row[self.sort],
                       reverse=self.falling)
            rows = known + [row for row in rows if row[self.sort] is None]
        return len(rows), [] if self.count else rows[:self.limit]


def passes(row, test):
    column, sign, wanted = test
    value = row[column]
    if value is None:
        return False
    if isinstance(value, str):
        value = value.casefold()
    return wanted in value if sign == "contains" else COMPARE[sign](value, wanted)


def words(value):
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.1f}" if math.isfinite(value) else "-"
    if isinstance(value, int):
        return f"{value:,}"
    text = " ".join(value.replace("`", "ˋ").split())
    return text if len(text) <= 26 else text[:25] + "…"


def table(columns, rows):
    lines = [list(columns), *([words(row[column]) for column in columns] for row in rows)]
    wide = [max(len(line[index]) for line in lines) for index in range(len(columns))]
    number = [not any(isinstance(row[column], str) for row in rows) for column in columns]
    return "\n".join("  ".join(cell.rjust(size) if right else cell.ljust(size)
                               for cell, size, right in zip(line, wide, number)).rstrip() for line in lines)


def ask(text, tables):
    question = Question(text)
    total, rows = question.answer(tables)
    return total, table(question.show, rows) if rows else ""
