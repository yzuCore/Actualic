import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

CREDIT = "Link check by linkTrace"
LIST = "linktrace/phishtank.sqlite3"
WAIT, RETRY = 6 * 3_600, 3 * 3_600
TELLING = frozenset({"phishtank", "lookalike", "mixed_letters", "disguised", "mismatch"})


def switched_on():
    return os.getenv("ACTUALIC_LINKTRACE") != "0"


class LinkChecks:
    def __init__(self, root):
        self.path, self.lock = Path(root) / LIST, threading.RLock()
        self.engine, self.state, self.fresh = None, {}, False

    def start(self):
        with self.lock:
            if self.engine is None:
                from security.linktrace import Engine, Store

                self.engine = Engine(Store(self.path))
            self.state, self.fresh = self.engine.store.feed(), self.engine.store.fresh()
            return self.engine

    def refresh(self):
        try:
            engine = self.start()
            from security.linktrace import FeedProblem, update

            try:
                update(engine.store, wait=WAIT, retry=RETRY)
            except FeedProblem as problem:
                return str(problem)
            finally:
                self.start()
        except (ImportError, OSError, sqlite3.Error) as error:
            return f"linkTrace isn't available: {type(error).__name__}."
        return None

    def check(self, content):
        if "http" not in content.casefold():
            return []
        try:
            results = self.start().scan(content)
        except (ImportError, OSError, sqlite3.Error):
            return []
        found = []
        for result in results:
            reasons = [reason.text for reason in result.reasons if reason.code in TELLING]
            if reasons:
                found.append((result.verdict == "scam", result.host, result.url, " ".join(reasons)))
        return sorted(found, key=lambda item: not item[0])

    def close(self):
        with self.lock:
            if self.engine is not None:
                self.engine.store.close()
                self.engine = None

    def health(self, guild_enabled=True):
        def written(moment):
            return datetime.fromtimestamp(moment, timezone.utc).isoformat() if moment else None

        fetched = self.state.get("fetched")
        if not guild_enabled:
            status, reason = "disabled", "Scam scanning is off for this server."
        elif self.fresh:
            status, reason = "ready", f"{self.state['entries']:,} confirmed phishing pages are being checked for."
        elif fetched:
            status, reason = "stale", "The list is too old, so only suspicious-looking links are noticed until it updates."
        else:
            status, reason = "unavailable", "Waiting for the first download. Suspicious-looking links are noticed already."
        return {"status": status, "reason": reason, "last_success": written(fetched),
                "last_attempt": written(self.state.get("tried")), "last_attempt_failed": bool(self.state.get("problem"))}


def feed_health(ops, guild_enabled):
    checks = getattr(ops, "link_checks", None)
    if checks is None:
        return None
    if not switched_on():
        return {"status": "disabled", "reason": "Link checking is switched off on this bot (ACTUALIC_LINKTRACE=0).",
                "last_success": None, "last_attempt": None, "last_attempt_failed": False}
    return checks.health(guild_enabled)
