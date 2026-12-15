"""Saved message copies: what may be kept, for how long, and reading or forgetting them."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time

from core import at_rest
from core.command_input import duration_label, retention_days
from database.storage import _connection


DAY = 86400
CHANNEL_LIMIT = 100
RECOVERY_CHOICES = 25
GUILD_MESSAGE_LIMIT = 2000
GUILD_BYTE_LIMIT = 4 * 1024 * 1024
FOREVER = -2
NO_EXPIRY = 2**63 - 1
PURPOSE = "message-recovery"
# Marks encrypted text in the content column, which older releases wrote as plain text.
SEALED = "\x01sealed:"


def seal(content):
    """Encrypted text, or the text as it is when this copy of Actualic has no encryption key."""
    try:
        return SEALED + at_rest.cipher(PURPOSE).encrypt(content.encode()).decode("ascii")
    except at_rest.Unavailable:
        return content


def unseal(content):
    """The original text, or None when the key that sealed it is missing or has changed."""
    if not content.startswith(SEALED):
        return content
    from cryptography.fernet import InvalidToken

    try:
        return at_rest.cipher(PURPOSE).decrypt(content[len(SEALED):].encode("ascii")).decode()
    except (at_rest.Unavailable, InvalidToken):
        return None


def seal_saved(root):
    """Encrypt copies earlier releases saved as plain text. Returns how many changed."""
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        rows = db.execute("SELECT content,guild,channel,message FROM recovery_messages WHERE substr(content,1,?)<>?",
                          (len(SEALED), SEALED)).fetchall()
        sealed = [(seal(content), *key) for content, *key in rows]
        sealed = [row for row in sealed if row[0].startswith(SEALED)]
        db.executemany("UPDATE recovery_messages SET content=? WHERE guild=? AND channel=? AND message=?", sealed)
        return len(sealed)


async def finish_capture_io(operation, invalidated):
    # A cancelled waiter cannot stop SQLite's worker thread. Hold the guild guard
    # through completion so deletes and policy changes cannot overtake the write.
    worker = asyncio.create_task(operation)
    interrupted = False
    while True:
        try:
            await asyncio.shield(worker)
            return interrupted
        except asyncio.CancelledError:
            if worker.cancelled():
                raise
            interrupted = True
            invalidated.set()


def recovery_retention(value, *, inherit=False):
    if str(value).strip().casefold() in {"forever", "indefinite", "never"}:
        return FOREVER
    return retention_days(value, maximum=365, inherit=inherit)


def retention_text(days):
    return "No time limit" if days == FOREVER else duration_label(days * DAY) if days > 0 else "Excluded"


def prepare(db):
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='trigger' AND name='recovery_forget_policy'"
    ).fetchone():
        return
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_message_channels (
        guild INTEGER, channel INTEGER, days INTEGER NOT NULL,
        PRIMARY KEY(guild,channel)) WITHOUT ROWID""")
    if not any(
        column[1] == "retire_at"
        for column in db.execute("PRAGMA table_info(recovery_message_channels)")
    ):
        db.execute("ALTER TABLE recovery_message_channels ADD COLUMN retire_at INTEGER")
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_message_scopes (
        guild INTEGER, scope INTEGER, days INTEGER NOT NULL,
        PRIMARY KEY(guild,scope)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_message_consent (
        guild INTEGER, author INTEGER, since INTEGER NOT NULL,
        PRIMARY KEY(guild,author)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS recovery_messages (
        guild INTEGER, channel INTEGER, message INTEGER, author INTEGER NOT NULL,
        observed INTEGER NOT NULL, expires INTEGER NOT NULL, content TEXT NOT NULL, epoch TEXT NOT NULL,
        PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    if not any(
        column[1] == "epoch"
        for column in db.execute("PRAGMA table_info(recovery_messages)")
    ):
        db.execute(
            "ALTER TABLE recovery_messages ADD COLUMN epoch TEXT NOT NULL DEFAULT 'unverified'"
        )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recovery_message_expiry ON recovery_messages(expires)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS recovery_message_author ON recovery_messages(author,guild,channel)"
    )

    db.execute("""CREATE TABLE IF NOT EXISTS recovery_capture_policy (
        guild INTEGER, channel INTEGER, message INTEGER, scope INTEGER NOT NULL,
        PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    db.execute(
        """CREATE TRIGGER IF NOT EXISTS recovery_forget_policy AFTER DELETE ON recovery_messages
        BEGIN DELETE FROM recovery_capture_policy WHERE guild=OLD.guild AND channel=OLD.channel AND message=OLD.message; END"""
    )


def configure(root, guild, channel, days):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if days == -1:
            db.execute(
                "DELETE FROM recovery_message_channels WHERE guild=? AND channel=?",
                (guild, channel),
            )
            return
        if not days:
            db.execute(
                "DELETE FROM recovery_messages WHERE guild=? AND channel=?",
                (guild, channel),
            )
        db.execute(
            "INSERT OR REPLACE INTO recovery_message_channels(guild,channel,days) VALUES (?,?,?)",
            (guild, channel, days),
        )
        if days > 0:
            db.execute(
                "UPDATE recovery_messages SET expires=min(expires, observed+?) WHERE guild=? AND channel=?",
                (round(days * DAY), guild, channel),
            )


def scope_policy(root, guild, scope, days):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if days is None:
            db.execute(
                "DELETE FROM recovery_message_scopes WHERE guild=? AND scope=?",
                (guild, scope),
            )
        else:
            db.execute(
                "INSERT OR REPLACE INTO recovery_message_scopes VALUES (?,?,?)",
                (guild, scope, days),
            )
        # Only shorten copies captured under the policy being changed.
        if days is not None and days > 0 and scope >= 0:
            db.execute(
                """UPDATE recovery_messages SET expires=min(expires,observed+?)
                   WHERE guild=? AND (channel,message) IN (
                     SELECT channel,message FROM recovery_capture_policy WHERE guild=? AND scope=?
                   )""",
                (round(days * DAY), guild, guild, scope),
            )


def consent(root, guild, author, enabled, now):
    with _connection(root) as db:
        prepare(db)
        if enabled:
            db.execute(
                "INSERT OR IGNORE INTO recovery_message_consent VALUES (?,?,?)",
                (guild, author, now),
            )
        else:
            db.execute(
                "DELETE FROM recovery_message_consent WHERE guild=? AND author=?",
                (guild, author),
            )
            db.execute(
                "DELETE FROM recovery_messages WHERE guild=? AND author=?",
                (guild, author),
            )


def capture_policy(db, guild, channel, category):
    if db.execute(
        "SELECT 1 FROM recovery_message_scopes WHERE guild=? AND scope=-1 AND days=0", (guild,)
    ).fetchone():
        return 0, 0
    override = db.execute(
        "SELECT days,retire_at FROM recovery_message_channels WHERE guild=? AND channel=?", (guild, channel)
    ).fetchone()
    if override is not None and override[1] is not None:
        return 0, channel
    if override is not None:
        return override[0], channel
    return db.execute(
        "SELECT days,scope FROM recovery_message_scopes WHERE guild=? AND scope IN (0,?) ORDER BY scope DESC LIMIT 1",
        (guild, category or 0),
    ).fetchone() or (3, 0)


def remember(
    root,
    guild,
    channel,
    message,
    author,
    content,
    now,
    epoch,
    *,
    category=None,
    automatic=False,
    invalidated=None,
):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if (
            automatic
            and not db.execute(
                "SELECT 1 FROM recovery_message_consent WHERE guild=? AND author=? AND since<=?",
                (guild, author, now),
            ).fetchone()
        ):
            return False
        days, applied_scope = capture_policy(db, guild, channel, category)
        if not days or (invalidated and invalidated.is_set()):
            return False
        content = seal(content)
        content_size = len(content.encode())
        if content_size > GUILD_BYTE_LIMIT:
            return False
        db.execute("DELETE FROM recovery_messages WHERE guild=? AND expires<=?", (guild, now))
        db.execute(
            "INSERT OR REPLACE INTO recovery_messages VALUES (?,?,?,?,?,?,?,?)",
            (
                guild, channel, message, author, now,
                NO_EXPIRY if days == FOREVER else now + round(days * DAY),
                content, epoch,
            ),
        )
        db.execute(
            """DELETE FROM recovery_messages WHERE guild=? AND channel=? AND message IN (
            SELECT message FROM recovery_messages WHERE guild=? AND channel=?
            ORDER BY observed DESC,message DESC LIMIT -1 OFFSET ?)""",
            (guild, channel, guild, channel, CHANNEL_LIMIT),
        )
        if not db.execute(
            "SELECT 1 FROM recovery_messages WHERE guild=? AND channel=? AND message=?",
            (guild, channel, message),
        ).fetchone():
            return False
        count, size = db.execute(
            """SELECT count(*),coalesce(sum(length(CAST(content AS BLOB))),0)
             FROM recovery_messages WHERE guild=? AND expires>?""",
            (guild, now),
        ).fetchone()
        if count > GUILD_MESSAGE_LIMIT or size > GUILD_BYTE_LIMIT:
            evicted = []
            for old_channel, old_message, old_size in db.execute(
                """SELECT channel,message,length(CAST(content AS BLOB)) FROM recovery_messages
                   WHERE guild=? AND NOT (channel=? AND message=?)
                   ORDER BY observed,message,channel""",
                (guild, channel, message),
            ):
                evicted.append((guild, old_channel, old_message))
                count -= 1
                size -= old_size
                if count <= GUILD_MESSAGE_LIMIT and size <= GUILD_BYTE_LIMIT:
                    break
            db.executemany(
                "DELETE FROM recovery_messages WHERE guild=? AND channel=? AND message=?", evicted
            )
        db.execute(
            "INSERT OR REPLACE INTO recovery_capture_policy VALUES (?,?,?,?)",
            (guild, channel, message, applied_scope),
        )
        if invalidated and invalidated.is_set():
            db.rollback()
            return False
        return True


def read_saved(root, guild, channel, author, now):
    with _connection(root) as db:
        prepare(db)
        rows = db.execute(
            """SELECT content FROM recovery_messages
            WHERE guild=? AND channel=? AND author=? AND expires>? AND epoch=''
            ORDER BY message DESC LIMIT 100""",
            (guild, channel, author, now),
        ).fetchall()
    return [(text,) for (content,) in rows if (text := unseal(content)) is not None]


def confirm_channel_loss(root, guild, channel, epoch, now=None):
    with _connection(root) as db:
        prepare(db)
        stamp = int(time()) if now is None else now
        db.execute(
            """INSERT INTO recovery_message_channels(guild,channel,days,retire_at)
            VALUES (?,?,-1,?) ON CONFLICT(guild,channel) DO UPDATE SET retire_at=excluded.retire_at""",
            (guild, channel, stamp + 7 * DAY),
        )
        db.execute(
            "UPDATE recovery_messages SET epoch='' WHERE guild=? AND channel=? AND epoch=?",
            (guild, channel, epoch),
        )


def transfer_policy(root, guild, original, replacement=None):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute(
            "SELECT days FROM recovery_message_channels WHERE guild=? AND channel=?",
            (guild, original),
        ).fetchone()
        if not row:
            return
        if replacement is not None and row[0] != -1:
            db.execute(
                "INSERT OR IGNORE INTO recovery_message_channels(guild,channel,days) VALUES (?,?,?)",
                (guild, replacement, row[0]),
            )
        db.execute(
            "DELETE FROM recovery_message_channels WHERE guild=? AND channel=?",
            (guild, original),
        )


def recovery_status(root, guild, author, now):
    with _connection(root) as db:
        prepare(db)
        configs = db.execute(
            "SELECT channel,days FROM recovery_message_channels WHERE guild=? ORDER BY channel",
            (guild,),
        ).fetchall()
        total, size = db.execute(
            "SELECT count(*),coalesce(sum(length(CAST(content AS BLOB))),0) FROM recovery_messages WHERE guild=? AND expires>?",
            (guild, now),
        ).fetchone()
        mine = db.execute(
            """SELECT channel,count(*) FROM recovery_messages
            WHERE guild=? AND author=? AND expires>? AND epoch='' GROUP BY channel ORDER BY max(observed) DESC LIMIT 20""",
            (guild, author, now),
        ).fetchall()
        return configs, total, size, mine


def scope_status(root, guild, author):
    with _connection(root) as db:
        prepare(db)
        policies = db.execute(
            "SELECT scope,days FROM recovery_message_scopes WHERE guild=? ORDER BY scope LIMIT 30",
            (guild,),
        ).fetchall()
        enabled = db.execute(
            "SELECT 1 FROM recovery_message_consent WHERE guild=? AND author=?",
            (guild, author),
        ).fetchone()
    return policies, bool(enabled)


def forget(root, guild, channel=None, messages=None, author=None):
    with _connection(root) as db:
        prepare(db)
        if messages is not None:
            db.executemany(
                "DELETE FROM recovery_messages WHERE guild=? AND channel=? AND message=?",
                ((guild, channel, message) for message in messages),
            )
        elif author is not None:
            db.execute(
                "DELETE FROM recovery_message_consent WHERE guild=? AND author=?",
                (guild, author),
            )
            db.execute(
                "DELETE FROM recovery_messages WHERE guild=? AND author=?",
                (guild, author),
            )
        else:
            db.execute("DELETE FROM recovery_messages WHERE guild=?", (guild,))
            db.execute("DELETE FROM recovery_message_channels WHERE guild=?", (guild,))
            db.execute("DELETE FROM recovery_message_scopes WHERE guild=?", (guild,))
            db.execute("DELETE FROM recovery_message_consent WHERE guild=?", (guild,))


def expire(root, now, epoch=None):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM recovery_messages WHERE expires<=?", (now,))
        if epoch is not None:
            db.execute(
                """DELETE FROM recovery_messages WHERE expires=? AND epoch NOT IN ('', ?)
                   AND observed<=?""",
                (NO_EXPIRY, epoch, now - 7 * DAY),
            )
        db.execute("DELETE FROM recovery_message_channels WHERE retire_at<=?", (now,))


def recording_details(root, guild, author, now, channel_id, category_id):
    with _connection(root) as db:
        prepare(db)
        days, _ = capture_policy(db, guild, channel_id, category_id)
        people = db.execute("SELECT count(*) FROM recovery_message_consent WHERE guild=?", (guild,)).fetchone()[0]
        latest = db.execute(
            "SELECT max(observed) FROM recovery_messages WHERE guild=? AND expires>? AND (? IS NULL OR author=?)",
            (guild, now, author, author),
        ).fetchone()[0]
        return days, people, latest


def test_roundtrip(days):
    with TemporaryDirectory(prefix="actualic-recovery-test-") as folder:
        root = Path(folder)
        text = "Actualic synthetic recovery check"
        scope_policy(root, 1, 0, days)
        consent(root, 1, 4, True, 1)
        if not remember(root, 1, 2, 5, 4, text, 2, "test", automatic=True):
            return False
        if read_saved(root, 1, 2, 4, 3):
            return False
        confirm_channel_loss(root, 1, 2, "test", 3)
        return read_saved(root, 1, 2, 4, 3) == [(text,)] and not read_saved(root, 1, 2, 6, 3)
