import json
import re
from collections import deque
from dataclasses import dataclass
from time import monotonic, time

import aiohttp

from core.command_ui import BriefUsageError

API = "https://www.virustotal.com/api/v3"
MAX_FILE = 32_000_000
MAX_ANSWER = 4_000_000
A_MINUTE, A_DAY = 4, 500

JUDGES = {
    "Kaspersky": ("kaspersky",),
    "BitDefender": ("bitdefender",),
    "ESET": ("esetnod32", "eset"),
    "Malwarebytes": ("malwarebytes",),
    "Microsoft": ("microsoft",),
    "Sophos": ("sophos",),
    "Symantec": ("symantec",),
    "Avast": ("avast",),
    "Avira": ("avira", "aviranocloud"),
    "F-Secure": ("fsecure", "withsecure"),
    "Trend Micro": ("trendmicro",),
    "McAfee": ("mcafee", "mcafeed", "mcafeescanner"),
    "Fortinet": ("fortinet",),
    "Dr.Web": ("drweb",),
    "Google": ("google",),
}
BY_NAME = {name: judge for judge, names in JUDGES.items() for name in names}
FEWEST = 10
SURE = 5


@dataclass(frozen=True)
class Verdict:
    kind: str
    score: int
    judges: tuple
    others: tuple
    answered: int

    @property
    def against(self):
        return sum(flagged is True for _, flagged, _ in self.judges)

    @property
    def heard(self):
        return sum(flagged is not None for _, flagged, _ in self.judges)

    @property
    def flagged(self):
        return self.kind in {"malicious", "suspicious", "tricky"}


def judge(results):
    judges, others, answered = {}, [], 0
    for name, entry in results.items() if isinstance(results, dict) else ():
        if not isinstance(entry, dict):
            continue
        category = entry.get("category")
        flagged = True if category in {"malicious", "suspicious"} else False if category in {"harmless", "undetected"} else None
        called = str(entry.get("result") or category)[:80] if flagged else ""
        known = BY_NAME.get(re.sub(r"[^a-z0-9]", "", str(name).casefold()))
        if known:
            if flagged is not None and not (judges.get(known) or (None,))[0]:
                judges[known] = flagged, called
        elif flagged is not None:
            answered += 1
            if flagged:
                others.append((str(name)[:60], called))
    rows = tuple((name, *judges.get(name, (None, ""))) for name in JUDGES)
    against, heard, rest = sum(row[1] is True for row in rows), len(judges), len(others)
    if heard + answered < FEWEST:
        kind = "unknown"
    elif against >= 3 or (against == 2 and rest >= 4):
        kind = "malicious"
    elif against or rest >= 20 or (rest >= 3 and heard < 4):
        kind = "suspicious"
    else:
        kind = "tricky" if rest >= 3 else "probably" if rest else "clean"
    return Verdict(kind, max(0, min(99, 100 - 25 * against - 2 * min(rest, 25))), rows, tuple(sorted(others, key=lambda row: row[0].casefold())), answered)


class NotSeen(Exception):
    pass


class VirusTotal:
    def __init__(self, key):
        self.key = key
        self.recent = deque()
        self.day, self.used = None, 0

    def take(self):
        now, today = monotonic(), int(time() // 86400)
        while self.recent and now - self.recent[0] >= 60:
            self.recent.popleft()
        if self.day != today:
            self.day, self.used = today, 0
        if self.used >= A_DAY:
            raise BriefUsageError("Actualic has used all of today's file checks. There are more tomorrow.")
        if len(self.recent) >= A_MINUTE:
            raise BriefUsageError(f"A few files are being checked already. Try again in {int(61 - (now - self.recent[0]))} seconds.")
        self.recent.append(now)
        self.used += 1

    async def ask(self, method, path, *, data=None, seconds=20):
        self.take()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=seconds), headers={"x-apikey": self.key}) as session:
                async with session.request(method, API + path, data=data, allow_redirects=False) as response:
                    if response.status == 404:
                        raise NotSeen
                    if response.status == 429:
                        raise BriefUsageError("VirusTotal is busy. Try again in a minute.")
                    if response.status in (401, 403):
                        raise BriefUsageError("VirusTotal didn't accept Actualic's key. Whoever runs Actualic needs to check it.")
                    if response.status != 200:
                        raise BriefUsageError("VirusTotal isn't answering right now. Try again in a few minutes.")
                    body = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        body += chunk
                        if len(body) > MAX_ANSWER:
                            raise ValueError
            answer = json.loads(body)["data"]
            if not isinstance(answer, dict):
                raise ValueError
            return answer
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            raise BriefUsageError("VirusTotal's answer didn't load properly. Try again in a minute.") from None

    async def look_up(self, sha256):
        found = (await self.ask("GET", f"/files/{sha256}")).get("attributes") or {}
        results = found.get("last_analysis_results")
        if not results:
            raise NotSeen
        when = found.get("last_analysis_date")
        return results, when if isinstance(when, int) else None

    async def upload(self, data, filename):
        form = aiohttp.FormData()
        form.add_field("file", data, filename=filename, content_type="application/octet-stream")
        number = (await self.ask("POST", "/files", data=form, seconds=120)).get("id")
        if not isinstance(number, str) or not re.fullmatch(r"[\w=+/-]{1,300}", number):
            raise BriefUsageError("VirusTotal didn't take the file. Try again in a minute.")
        return number

    async def finished(self, number):
        found = (await self.ask("GET", f"/analyses/{number}")).get("attributes") or {}
        return found.get("results") if found.get("status") == "completed" else None
