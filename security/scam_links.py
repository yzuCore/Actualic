"""Indexed SQLite store for scam links: moderator-reviewed entries, guild
allowlists, a member report queue and persisted threat-feed snapshots.

Matching is exact: a full canonical URL, or a domain only where a moderator
explicitly configured that domain. Feed entries are exact URLs only, so one bad
link never flags a whole shared service. Nothing here visits a link: URLs are
parsed as text. Feed data is kept for local matching and is never listed back
to servers; Doctor and `scam list` show only counts, freshness and each
server's own reviewed entries.
"""

import sqlite3
import time
from urllib.parse import urlsplit

from database.storage import _connection
from security.threat_feed import URLS, canonical, domain

REVIEWED_DAYS = 90  # A reviewed entry lapses unless a moderator confirms it again.
REPORT_DAYS = 90
MAX_REVIEWED = 500  # Per server, entries plus allowlist.
MAX_PENDING = 200
URLS_PER_MESSAGE = 12
# Shared services and public suffixes: blocking one of these as a domain would flag
# every member's links to it. They can only be blocked as exact URLs. Specific
# subdomains (such as someone.github.io) remain blockable.
SHARED = frozenset("""
discord.com discord.gg discordapp.com discord.media discordapp.net google.com youtube.com youtu.be
github.com github.io githubusercontent.com gitlab.com gitlab.io twitter.com x.com t.co tiktok.com instagram.com
facebook.com fb.com reddit.com redd.it imgur.com dropbox.com microsoft.com live.com office.com sharepoint.com
onedrive.com apple.com icloud.com amazon.com amazonaws.com cloudfront.net azurewebsites.net windows.net
pages.dev workers.dev vercel.app netlify.app herokuapp.com web.app firebaseapp.com appspot.com blogspot.com
wordpress.com medium.com substack.com notion.site bit.ly tinyurl.com is.gd goo.gl steamcommunity.com
steampowered.com twitch.tv spotify.com soundcloud.com wikipedia.org archive.org
co.uk org.uk ac.uk gov.uk com.au net.au co.nz co.jp com.br com.mx co.in co.za
""".split())


def links(content):
    """Canonical URLs in a message, parsed as text and never fetched."""
    found = []
    for value in URLS.findall(content or "")[:URLS_PER_MESSAGE]:
        url = canonical(value.rstrip(".,!?)]}"))
        if url and url not in found:
            found.append(url)
    return found


def suffixes(host):
    """example.co.uk -> example.co.uk, co.uk (never a bare top-level label)."""
    labels = (host or "").split(".")
    return [".".join(labels[i:]) for i in range(len(labels) - 1)]


def entry(kind, value):
    """Validate a moderator-supplied URL or domain into its canonical form."""
    if kind == "url":
        url = canonical(value.strip("<>"))
        if not url:
            raise ValueError("Enter a full http or https link.")
        return url
    if kind == "domain":
        value = value.strip().removeprefix("*.").lower()
        result = domain(value)
        if "." not in result:
            raise ValueError("Type a website address such as example.com. One ending on its own, like .com, is too broad.")
        if result in SHARED:
            raise ValueError(f"{result} is a shared service, so blocking it would flag everyone's links. Block the exact link instead.")
        return result
    raise ValueError("Choose url or domain.")


class ScamLinkStore:
    def __init__(self, root):
        self.root = root
        self.guilds = set()  # Servers with reviewed entries: others skip the database.
        self.allowing = set()  # Servers with allowlist entries.

    def setup(self):
        with _connection(self.root) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS scam_links(
                guild INTEGER NOT NULL,           -- 0 for a feed snapshot, else the server
                kind TEXT NOT NULL CHECK(kind IN ('url', 'domain')),
                value TEXT NOT NULL,
                source TEXT NOT NULL,             -- 'review' or 'feed:<provider>'
                added INTEGER NOT NULL,
                verified INTEGER NOT NULL,
                expires INTEGER,
                actor INTEGER,
                PRIMARY KEY(guild, kind, value, source)) WITHOUT ROWID;
            CREATE INDEX IF NOT EXISTS scam_links_value ON scam_links(value, kind);
            CREATE TABLE IF NOT EXISTS scam_allow(
                guild INTEGER NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('url', 'domain')),
                value TEXT NOT NULL, added INTEGER NOT NULL, actor INTEGER,
                PRIMARY KEY(guild, kind, value)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS scam_reports(
                id INTEGER PRIMARY KEY, guild INTEGER NOT NULL, url TEXT NOT NULL,
                reporter INTEGER NOT NULL, created INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected')),
                decided_by INTEGER, decided INTEGER, UNIQUE(guild, url));
            CREATE INDEX IF NOT EXISTS scam_reports_pending ON scam_reports(guild, status);
            CREATE TABLE IF NOT EXISTS scam_feeds(
                source TEXT PRIMARY KEY, fetched INTEGER, attempted INTEGER,
                failed INTEGER NOT NULL DEFAULT 0, entries INTEGER NOT NULL DEFAULT 0);
            """)
            self.guilds = {g for (g,) in db.execute("SELECT DISTINCT guild FROM scam_links WHERE guild != 0")}
            self.allowing = {g for (g,) in db.execute("SELECT DISTINCT guild FROM scam_allow")}

    # Feeds ---------------------------------------------------------------------

    def replace_feed(self, source, urls, fetched):
        """Swap in a complete snapshot atomically. A failed refresh never calls this."""
        with _connection(self.root) as db:
            db.execute("DELETE FROM scam_links WHERE guild=0 AND source=?", (source,))
            db.executemany(
                "INSERT OR IGNORE INTO scam_links VALUES (0,'url',?,?,?,?,NULL,NULL)",
                ((url, source, fetched, fetched) for url in urls),
            )
            db.execute(
                """INSERT INTO scam_feeds(source, fetched, attempted, failed, entries) VALUES (?,?,?,0,?)
                   ON CONFLICT(source) DO UPDATE SET fetched=excluded.fetched,
                   attempted=excluded.attempted, failed=0, entries=excluded.entries""",
                (source, fetched, fetched, len(urls)),
            )

    def record_failure(self, source, attempted):
        with _connection(self.root) as db:
            db.execute(
                """INSERT INTO scam_feeds(source, attempted, failed) VALUES (?,?,1)
                   ON CONFLICT(source) DO UPDATE SET attempted=excluded.attempted, failed=1""",
                (source, attempted),
            )

    def feed_snapshot(self, source):
        with _connection(self.root) as db:
            state = db.execute("SELECT fetched, attempted, failed, entries FROM scam_feeds WHERE source=?",
                               (source,)).fetchone()
            urls = frozenset(v for (v,) in db.execute(
                "SELECT value FROM scam_links WHERE guild=0 AND source=?", (source,)))
        return state, urls

    # Reviewed entries and allowlists ---------------------------------------------

    def count(self, db, guild):
        return db.execute(
            "SELECT (SELECT count(*) FROM scam_links WHERE guild=?) + (SELECT count(*) FROM scam_allow WHERE guild=?)",
            (guild, guild),
        ).fetchone()[0]

    def block(self, guild, kind, value, actor, now=None, days=REVIEWED_DAYS):
        now = int(now or time.time())
        value = entry(kind, value)
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            self.write_block(db, guild, kind, value, actor, now, days)
        self.guilds.add(guild)
        return value

    def write_block(self, db, guild, kind, value, actor, now, days=REVIEWED_DAYS):
        exists = db.execute("SELECT 1 FROM scam_links WHERE guild=? AND kind=? AND value=? AND source='review'",
                            (guild, kind, value)).fetchone()
        if not exists and self.count(db, guild) >= MAX_REVIEWED:
            raise ValueError(f"Servers can keep up to {MAX_REVIEWED} reviewed links and allowlist entries.")
        db.execute(
            """INSERT INTO scam_links VALUES (?,?,?,'review',?,?,?,?)
               ON CONFLICT(guild, kind, value, source) DO UPDATE SET
               verified=excluded.verified, expires=excluded.expires, actor=excluded.actor""",
            (guild, kind, value, now, now, now + days * 86400, actor),
        )

    def unblock(self, guild, kind, value):
        value = entry(kind, value)
        with _connection(self.root) as db:
            removed = db.execute("DELETE FROM scam_links WHERE guild=? AND kind=? AND value=? AND source='review'",
                                 (guild, kind, value)).rowcount
        return value, bool(removed)

    def allow(self, guild, kind, value, actor, now=None):
        value = entry(kind, value)
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            exists = db.execute("SELECT 1 FROM scam_allow WHERE guild=? AND kind=? AND value=?",
                                (guild, kind, value)).fetchone()
            if not exists and self.count(db, guild) >= MAX_REVIEWED:
                raise ValueError(f"Servers can keep up to {MAX_REVIEWED} reviewed links and allowlist entries.")
            db.execute("INSERT OR REPLACE INTO scam_allow VALUES (?,?,?,?,?)",
                       (guild, kind, value, int(now or time.time()), actor))
        self.allowing.add(guild)
        return value

    def disallow(self, guild, kind, value):
        value = entry(kind, value)
        with _connection(self.root) as db:
            removed = db.execute("DELETE FROM scam_allow WHERE guild=? AND kind=? AND value=?",
                                 (guild, kind, value)).rowcount
        return value, bool(removed)

    def listing(self, guild, now=None):
        now = int(now or time.time())
        with _connection(self.root) as db:
            blocked = db.execute(
                """SELECT kind, value, verified, expires FROM scam_links
                   WHERE guild=? AND source='review' ORDER BY kind, value""", (guild,)).fetchall()
            allowed = db.execute("SELECT kind, value FROM scam_allow WHERE guild=? ORDER BY kind, value",
                                 (guild,)).fetchall()
        return [dict(kind=k, value=v, verified=ver, expired=exp is not None and exp <= now)
                for k, v, ver, exp in blocked], [dict(kind=k, value=v) for k, v in allowed]

    def summary(self, guild, now=None):
        now = int(now or time.time())
        with _connection(self.root) as db:
            active, expired = db.execute(
                """SELECT sum(expires IS NULL OR expires > ?), sum(expires IS NOT NULL AND expires <= ?)
                   FROM scam_links WHERE guild=? AND source='review'""", (now, now, guild)).fetchone()
            pending = db.execute("SELECT count(*) FROM scam_reports WHERE guild=? AND status='pending'",
                                 (guild,)).fetchone()[0]
            feeds = db.execute("SELECT source, fetched, attempted, failed, entries FROM scam_feeds").fetchall()
        return dict(active=active or 0, expired=expired or 0, pending=pending,
                    feeds={s: dict(fetched=f, attempted=a, failed=bool(x), entries=n) for s, f, a, x, n in feeds})

    # Member reports and moderator review -----------------------------------------

    def report(self, guild, url, reporter, now=None):
        url = entry("url", url)
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT count(*) FROM scam_reports WHERE guild=? AND status='pending'",
                          (guild,)).fetchone()[0] >= MAX_PENDING:
                raise ValueError("This server's review queue is full. Ask a moderator to review it.")
            try:
                return db.execute("INSERT INTO scam_reports(guild, url, reporter, created) VALUES (?,?,?,?) RETURNING id",
                                  (guild, url, reporter, int(now or time.time()))).fetchone()[0]
            except sqlite3.IntegrityError:
                raise ValueError("That link was already reported.") from None

    def pending(self, guild, limit=20):
        with _connection(self.root) as db:
            return [dict(id=i, url=u, reporter=r, created=c) for i, u, r, c in db.execute(
                """SELECT id, url, reporter, created FROM scam_reports WHERE guild=? AND status='pending'
                   ORDER BY id LIMIT ?""", (guild, limit))]

    def decide(self, guild, report_id, actor, approve, scope="url", now=None):
        """Approve (block the exact URL, or its domain when scope is 'domain') or reject a report."""
        now = int(now or time.time())
        with _connection(self.root) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT url FROM scam_reports WHERE guild=? AND id=? AND status='pending'",
                             (guild, report_id)).fetchone()
            if row is None:
                raise ValueError("That report isn't waiting for review.")
            if approve:
                value = entry(scope, urlsplit(row[0]).hostname if scope == "domain" else row[0])
                self.write_block(db, guild, scope, value, actor, now)
            db.execute("UPDATE scam_reports SET status=?, decided_by=?, decided=? WHERE id=?",
                       ("approved" if approve else "rejected", actor, now, report_id))
        if not approve:
            return None
        self.guilds.add(guild)
        return value

    # Matching --------------------------------------------------------------------

    def match(self, guild, urls, now=None):
        """The first reviewed match for this server that the allowlist doesn't cover."""
        if guild not in self.guilds or not urls:
            return None
        now = int(now or time.time())
        with _connection(self.root) as db:
            for url in urls:
                host = urlsplit(url).hostname or ""
                hosts = suffixes(host) or [host]
                allowed = db.execute(
                    f"""SELECT 1 FROM scam_allow WHERE guild=? AND (
                        (kind='url' AND value=?) OR (kind='domain' AND value IN ({",".join("?" * len(hosts))})))""",
                    (guild, url, *hosts)).fetchone()
                if allowed:
                    continue
                hit = db.execute(
                    f"""SELECT kind, value FROM scam_links WHERE guild=? AND source='review'
                        AND (expires IS NULL OR expires > ?)
                        AND ((kind='url' AND value=?) OR (kind='domain' AND value IN ({",".join("?" * len(hosts))})))
                        ORDER BY kind DESC LIMIT 1""",
                    (guild, now, url, *hosts)).fetchone()
                if hit:
                    return dict(kind=hit[0], value=hit[1], host=host)
        return None

    def allowlisted(self, guild, url):
        host = urlsplit(url).hostname or ""
        hosts = suffixes(host) or [host]
        with _connection(self.root) as db:
            return db.execute(
                f"""SELECT 1 FROM scam_allow WHERE guild=? AND (
                    (kind='url' AND value=?) OR (kind='domain' AND value IN ({",".join("?" * len(hosts))})))""",
                (guild, url, *hosts)).fetchone() is not None


def doctor_row(summary, feed_enabled, guild_enabled, now):
    """Doctor's line for scam links: reviewed entries, reports and feed freshness."""
    if not guild_enabled:
        return "Off · Moderators can turn on scam protection from the staff setup."
    parts = [f"{summary['active']} reviewed link{'s' if summary['active'] != 1 else ''}"]
    if summary["expired"]:
        parts.append(f"{summary['expired']} expired, confirm or remove them")
    if summary["pending"]:
        parts.append(f"{summary['pending']} report{'s' if summary['pending'] != 1 else ''} waiting")
    feed = summary["feeds"].get("feed:openphish")
    if not feed_enabled:
        parts.append("OpenPhish off: its terms need written consent for this use")
        state = "Healthy"
    elif not feed or not feed["fetched"]:
        parts.append("OpenPhish waiting for its first refresh")
        state = "Degraded"
    else:
        age = now - feed["fetched"]
        when = f"<t:{feed['fetched']}:R>"
        if age >= 24 * 3600:
            parts.append(f"OpenPhish snapshot from {when} is too old, so feed matching is paused")
            state = "Degraded"
        elif feed["failed"]:
            parts.append(f"OpenPhish refresh failed; using the snapshot from {when}")
            state = "Degraded"
        else:
            parts.append(f"OpenPhish refreshed {when} ({feed['entries']:,} links)")
            state = "Healthy"
    return f"{state} · " + " · ".join(parts)
