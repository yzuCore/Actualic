from dataclasses import dataclass, field

from . import links
from .lookalikes import WORDS, lookalike, mixed_letters, owner, well_known

CLEAR, SUSPICIOUS, SCAM = "clear", "suspicious", "scam"
ORDER = {CLEAR: 0, SUSPICIOUS: 1, SCAM: 2}
ENDINGS = frozenset("""
app br ca co com de dev es eu fr gg gift gov in info io it jp me net nl org pl ru shop site tv uk us xyz
""".split())


@dataclass(frozen=True)
class Reason:
    code: str
    text: str


@dataclass
class Result:
    url: str
    verdict: str = CLEAR
    reasons: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    hops: list = field(default_factory=list)
    host: str = ""

    def add(self, verdict, code, text):
        self.reasons.append(Reason(code, text))
        self.verdict = max(self.verdict, verdict, key=ORDER.get)

    def as_dict(self):
        return {"url": self.url, "host": self.host, "verdict": self.verdict, "hops": self.hops,
                "reasons": [vars(reason) for reason in self.reasons], "notes": [vars(note) for note in self.notes]}


class Engine:
    def __init__(self, store=None):
        self.store = store

    def check(self, link, scope=None, *, shown=None, trace=False, follow=None):
        link = links.read(link) if isinstance(link, str) else link
        result = Result(link.url, host=link.host)
        decided = self.judge(result, link, scope)
        if decided is None and shown:
            self.compare(result, link, shown)
        if trace and decided is None and result.verdict != SCAM:
            if follow is None:
                from .tracer import trace as follow
            hops, stopped = follow(link)
            result.hops = [hop.url for hop in hops]
            for hop in hops:
                self.judge(result, hop, scope, arrived=True)
            if stopped:
                result.notes.append(Reason("trace_stopped", stopped))
            else:
                result.notes = [note for note in result.notes if note.code != "short_link"]
        return result

    def scan(self, text, scope=None, *, trace=False):
        return [self.check(link, scope, shown=shown, trace=trace) for link, shown in links.find(text)]

    def review(self, scope, link, scam, *, whole_site=False):
        link = links.read(link)
        value = link.host.removeprefix("www.") if whole_site else link.key
        if whole_site and (value in links.SHARED | links.SHORTENERS or (scam and well_known(value) and not links.shared(value))):
            raise ValueError("Lots of people use that site, so decide on the exact link instead.")
        self.store.review(scope, "site" if whole_site else "page", value, scam)
        return value

    def judge(self, result, link, scope, arrived=False):
        host, where = link.host, f"It ends up at {link.host}. " if arrived else ""
        if self.store is not None:
            labels = host.split(".")
            sites = [host] if link.address else [".".join(labels[i:]) for i in range(len(labels) - 1)]
            decided = None if scope is None else self.store.decided(scope, link.key, sites)
            if decided:
                result.add(SCAM, "reviewed", f"{where}Someone here marked it as a scam.")
            elif decided is False and not arrived:
                result.notes.append(Reason("allowed", "Someone here marked it as fine."))
            if decided is not None:
                return decided
            if self.store.fresh():
                if known := self.store.phish(link.key):
                    target = f" It imitates {known[1]}." if known[1] and known[1] != "Other" else ""
                    result.add(SCAM, "phishtank", f"{where}PhishTank confirmed this page as phishing (#{known[0]}).{target}")
            elif not arrived:
                result.notes.append(Reason("no_list", "PhishTank's list is missing or too old, so it wasn't used."))
        before = link.before.lower()
        if "." in before or any(word in before for word in WORDS):
            result.add(SUSPICIOUS, "disguised", f"The part before the @ is a decoy. It really goes to {host}.")
        if found := lookalike(host):
            result.add(SUSPICIOUS, "lookalike", f"{where}This doesn't look like the real {found[0]}: {found[1]}.")
        elif mixed_letters(host):
            result.add(SUSPICIOUS, "mixed_letters", f"{where}The name mixes letters from different alphabets.")
        if link.address and not links.public(link.address):
            result.notes.append(Reason("local_address", f"{where}It's an address on a private network, not a public website."))
        elif link.address:
            result.add(SUSPICIOUS, "bare_address", f"{where}It's a bare number instead of a name, which real sites rarely use.")
        if links.site(host) in links.SHORTENERS and not arrived:
            result.notes.append(Reason("short_link", "It's a short link, so where it goes is hidden. Trace it to find out."))
        return None

    @staticmethod
    def compare(result, link, shown):
        words = shown.strip().strip("*_~`<>")
        try:
            if any(c.isspace() for c in words) or "." not in words:
                return
            claimed = links.read(words)
        except links.BadLink:
            return
        ending = claimed.host.rsplit(".", 1)[-1]
        if not words.lower().startswith(("http://", "https://", "www.")) and ending not in ENDINGS:
            return
        same_owner = owner(link.host) and owner(link.host) == owner(claimed.host)
        if not same_owner and links.site(claimed.host) != links.site(link.host):
            result.add(SUSPICIOUS, "mismatch", f"It says {claimed.host} but goes to {link.host}.")
