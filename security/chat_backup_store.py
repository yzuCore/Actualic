import json
import re
from time import time

from core import at_rest
from core.command_ui import UsageError
from database.storage import _connection, add_column

DAY = 86400
CHANNEL_LIMIT = 10
MESSAGE_LIMIT = 500
KEEP_DAYS = 30
LOST_DAYS = 7
SERVER_LIMIT = 10_000
PURPOSE = "chat-backup"
UPLOADED = re.compile(r"attachment://|https?://(?:cdn|media)\.discordapp\.(?:com|net)/(?:ephemeral-)?attachments/", re.I)


def kept_embeds(embeds):
    kept = []
    for embed in embeds or ():
        if embed.get("type", "rich") != "rich":
            continue
        out = {key: embed[key] for key in ("title", "description", "url", "timestamp", "color") if embed.get(key)}
        for key, names in (("footer", ("text", "icon_url")), ("author", ("name", "url", "icon_url")),
                           ("image", ("url",)), ("thumbnail", ("url",))):
            part = {name: value for name in names
                    if (value := (embed.get(key) or {}).get(name)) and not UPLOADED.match(value)}
            if part.get({"footer": "text", "author": "name"}.get(key, "url")):
                out[key] = part
        if fields := [{name: item.get(name) for name in ("name", "value", "inline")} for item in embed.get("fields") or ()]:
            out["fields"] = fields
        if out.keys() - {"url", "timestamp", "color"}:
            kept.append(out)
    return kept[:10]


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_channels (
        guild INTEGER, channel INTEGER, name TEXT NOT NULL, since INTEGER NOT NULL,
        lost_at INTEGER, restored_to INTEGER,
        PRIMARY KEY(guild,channel)) WITHOUT ROWID""")
    add_column(db, "chat_backup_channels", "audience", "TEXT")
    add_column(db, "chat_backup_channels", "progress", "INTEGER")
    add_column(db, "chat_backup_channels", "pending_post", "TEXT")
    if add_column(db, "chat_backup_channels", "done", "INTEGER NOT NULL DEFAULT 0"):
        db.execute("UPDATE chat_backup_channels SET done=1 WHERE restored_to IS NOT NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_optout (
        guild INTEGER, author INTEGER, PRIMARY KEY(guild,author)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_messages (
        guild INTEGER, channel INTEGER, message INTEGER, author INTEGER NOT NULL,
        name TEXT NOT NULL, avatar TEXT, content TEXT NOT NULL, created INTEGER NOT NULL,
        PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_items (
        guild INTEGER, channel INTEGER, message INTEGER, author INTEGER NOT NULL, created INTEGER NOT NULL,
        sealed TEXT NOT NULL, PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_settings (
        guild INTEGER PRIMARY KEY, autorestore INTEGER NOT NULL DEFAULT 0)""")
    add_column(db, "chat_backup_settings", "server", "INTEGER")
    add_column(db, "chat_backup_settings", "starts", "INTEGER")
    add_column(db, "chat_backup_settings", "bots", "INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_exempt (
        guild INTEGER, channel INTEGER, PRIMARY KEY(guild,channel)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_backup_item_author ON chat_backup_items(author,guild)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_backup_item_created ON chat_backup_items(created)")


def seal(cipher, name, avatar, content, embeds=None):
    values = [name, avatar, content] + ([] if embeds is None else [embeds])
    return cipher.encrypt(json.dumps(values, ensure_ascii=False).encode()).decode("ascii")


def unseal(cipher, sealed):
    from cryptography.fernet import InvalidToken

    try:
        name, avatar, content, *bot = json.loads(cipher.decrypt(sealed.encode("ascii")))
    except (InvalidToken, ValueError):
        return None
    return name, avatar, content, bot[0] if bot else None


def migrate_plain(root, cipher):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        rows = db.execute("SELECT guild,channel,message,author,name,avatar,content,created FROM chat_backup_messages"
                          ).fetchall()
        db.executemany("INSERT OR IGNORE INTO chat_backup_items VALUES (?,?,?,?,?,?)",
                       [(g, c, m, a, created, seal(cipher, n, av, text)) for g, c, m, a, n, av, text, created in rows])
        db.execute("DELETE FROM chat_backup_messages")
        return len(rows)


def enabled_channels(root):
    with _connection(root) as db:
        prepare(db)
        return {(g, c) for g, c in db.execute("SELECT guild,channel FROM chat_backup_channels WHERE lost_at IS NULL")}


def autorestore_guilds(root):
    with _connection(root) as db:
        prepare(db)
        return {g for (g,) in db.execute("SELECT guild FROM chat_backup_settings WHERE autorestore=1")}


def set_autorestore(root, guild, on):
    with _connection(root) as db:
        prepare(db)
        db.execute("""INSERT INTO chat_backup_settings(guild,autorestore) VALUES (?,?)
            ON CONFLICT(guild) DO UPDATE SET autorestore=excluded.autorestore""", (guild, int(on)))


def bot_guilds(root):
    with _connection(root) as db:
        prepare(db)
        return {g for (g,) in db.execute("SELECT guild FROM chat_backup_settings WHERE bots=1")}


def set_bots(root, guild, on, cipher):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        db.execute("""INSERT INTO chat_backup_settings(guild,bots) VALUES (?,?)
            ON CONFLICT(guild) DO UPDATE SET bots=excluded.bots""", (guild, int(on)))
        if on or cipher is None:
            return
        gone = [(guild, channel, message) for channel, message, sealed in db.execute(
            "SELECT channel,message,sealed FROM chat_backup_items WHERE guild=?", (guild,))
            if (opened := unseal(cipher, sealed)) and opened[3] is not None]
        db.executemany("DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message=?", gone)


def server_settings(root):
    with _connection(root) as db:
        prepare(db)
        chosen = {g: (starts or 1) if on else 0 for g, on, starts in db.execute(
            "SELECT guild,server,starts FROM chat_backup_settings WHERE server IS NOT NULL")}
        return chosen, {(g, c) for g, c in db.execute("SELECT guild,channel FROM chat_backup_exempt")}


def cancel_unstarted(root, now):
    with _connection(root) as db:
        prepare(db)
        return db.execute("UPDATE chat_backup_settings SET server=NULL, starts=NULL WHERE server=1 AND starts>?",
                          (now,)).rowcount


def set_server(root, guild, starts):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        db.execute("""INSERT INTO chat_backup_settings(guild,server,starts) VALUES (?,?,?)
            ON CONFLICT(guild) DO UPDATE SET server=excluded.server, starts=excluded.starts""",
                   (guild, int(starts is not None), starts))
        if starts is None:
            for table in ("chat_backup_items", "chat_backup_messages", "chat_backup_channels"):
                db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))


def set_exempt(root, guild, channel, on):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if not on:
            return db.execute("DELETE FROM chat_backup_exempt WHERE guild=? AND channel=?", (guild, channel)).rowcount > 0
        fresh = db.execute("INSERT OR IGNORE INTO chat_backup_exempt VALUES (?,?)", (guild, channel)).rowcount > 0
        for table in ("chat_backup_items", "chat_backup_messages", "chat_backup_channels"):
            db.execute(f"DELETE FROM {table} WHERE guild=? AND channel=?", (guild, channel))
        return fresh


def enable(root, guild, channel, name, now):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT lost_at FROM chat_backup_channels WHERE guild=? AND channel=?", (guild, channel)).fetchone()
        if row and row[0] is None:
            return False
        active = db.execute("SELECT count(*) FROM chat_backup_channels WHERE guild=? AND lost_at IS NULL",
                            (guild,)).fetchone()[0]
        if active >= CHANNEL_LIMIT:
            raise UsageError(f"Chat backup is limited to {CHANNEL_LIMIT} channels per server. Turn it off somewhere first.")
        db.execute("""INSERT INTO chat_backup_channels(guild,channel,name,since) VALUES (?,?,?,?)
            ON CONFLICT(guild,channel) DO UPDATE SET name=excluded.name, since=excluded.since,
            lost_at=NULL, restored_to=NULL, audience=NULL, progress=NULL, done=0""", (guild, channel, name, now))
        return True


def disable(root, guild, channel):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        found = db.execute("DELETE FROM chat_backup_channels WHERE guild=? AND channel=?", (guild, channel)).rowcount
        db.execute("DELETE FROM chat_backup_items WHERE guild=? AND channel=?", (guild, channel))
        db.execute("DELETE FROM chat_backup_messages WHERE guild=? AND channel=?", (guild, channel))
        return bool(found)


def store(root, row, cipher):
    return bool(store_many(root, [row], cipher))


def store_many(root, rows, cipher, names=None):
    saved, full = 0, set()
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        for (guild, channel), label in (names or {}).items():
            if db.execute("SELECT 1 FROM chat_backup_settings WHERE guild=? AND server=1", (guild,)).fetchone() and not db.execute(
                    "SELECT 1 FROM chat_backup_exempt WHERE guild=? AND channel=?", (guild, channel)).fetchone():
                db.execute("""INSERT INTO chat_backup_channels(guild,channel,name,since) VALUES (?,?,?,?)
                    ON CONFLICT(guild,channel) DO UPDATE SET name=excluded.name WHERE name<>excluded.name""",
                           (guild, channel, label, int(time())))
        for guild, channel, message, author, name, avatar, content, created, *bot in rows:
            if not db.execute("SELECT 1 FROM chat_backup_channels WHERE guild=? AND channel=? AND lost_at IS NULL",
                              (guild, channel)).fetchone():
                continue
            if db.execute("SELECT 1 FROM chat_backup_optout WHERE guild=? AND author=?", (guild, author)).fetchone():
                continue
            db.execute("INSERT OR REPLACE INTO chat_backup_items VALUES (?,?,?,?,?,?)",
                       (guild, channel, message, author, created, seal(cipher, name, avatar, content, *bot)))
            full.add((guild, channel))
            saved += 1
        for guild, channel in full:
            db.execute("""DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message <=
                (SELECT message FROM chat_backup_items WHERE guild=? AND channel=?
                 ORDER BY message DESC LIMIT 1 OFFSET ?)""", (guild, channel, guild, channel, MESSAGE_LIMIT))
    return saved


def edit(root, guild, channel, message, content, cipher, embeds=None):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT sealed FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                         (guild, channel, message)).fetchone()
        opened = unseal(cipher, row[0]) if row else None
        if opened is None:
            return
        kept = opened[3]
        if kept is not None and embeds is not None:
            kept = kept_embeds(embeds)
        if not content.strip() and not kept:
            db.execute("DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                       (guild, channel, message))
            return
        db.execute("UPDATE chat_backup_items SET sealed=? WHERE guild=? AND channel=? AND message=?",
                   (seal(cipher, opened[0], opened[1], content, kept), guild, channel, message))


def discard(root, guild, channel, messages):
    with _connection(root) as db:
        prepare(db)
        db.executemany("DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                       [(guild, channel, m) for m in messages])


def channel_lost(root, guild, channel, now, audience=None):
    with _connection(root) as db:
        prepare(db)
        return db.execute("""UPDATE chat_backup_channels SET lost_at=?, audience=?
            WHERE guild=? AND channel=? AND lost_at IS NULL""",
                          (now, json.dumps(audience) if audience else None, guild, channel)).rowcount > 0


def carry_over(root, guild, original, replacement, now):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT name FROM chat_backup_channels WHERE guild=? AND channel=? AND lost_at IS NOT NULL",
                         (guild, original)).fetchone()
        if not row:
            return None
        db.execute("INSERT OR IGNORE INTO chat_backup_channels(guild,channel,name,since) VALUES (?,?,?,?)",
                   (guild, replacement, row[0], now))
        return db.execute("SELECT count(*) FROM chat_backup_items WHERE guild=? AND channel=?",
                          (guild, original)).fetchone()[0]


def expire(root, now):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        db.execute("DELETE FROM chat_backup_items WHERE created < ?", (now - KEEP_DAYS * DAY,))
        lost = db.execute("SELECT guild,channel FROM chat_backup_channels WHERE lost_at < ?",
                          (now - LOST_DAYS * DAY,)).fetchall()
        db.executemany("DELETE FROM chat_backup_items WHERE guild=? AND channel=?", lost)
        db.executemany("DELETE FROM chat_backup_channels WHERE guild=? AND channel=?", lost)
        for guild, count in db.execute("SELECT guild,count(*) FROM chat_backup_items GROUP BY guild HAVING count(*)>?",
                                       (SERVER_LIMIT,)).fetchall():
            db.execute("""DELETE FROM chat_backup_items WHERE guild=? AND (channel,message) IN (
                SELECT i.channel,i.message FROM chat_backup_items i JOIN chat_backup_channels c
                ON c.guild=i.guild AND c.channel=i.channel AND c.lost_at IS NULL
                WHERE i.guild=? ORDER BY i.message LIMIT ?)""", (guild, guild, count - SERVER_LIMIT))


def opt_out(root, guild, author, out):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if out:
            db.execute("INSERT OR IGNORE INTO chat_backup_optout VALUES (?,?)", (guild, author))
            db.execute("DELETE FROM chat_backup_messages WHERE guild=? AND author=?", (guild, author))
            return db.execute("DELETE FROM chat_backup_items WHERE guild=? AND author=?", (guild, author)).rowcount
        db.execute("DELETE FROM chat_backup_optout WHERE guild=? AND author=?", (guild, author))
        return 0


def info(db, guild, channel):
    row = db.execute("""SELECT name,lost_at,restored_to,audience,progress,done,pending_post FROM chat_backup_channels
        WHERE guild=? AND channel=?""", (guild, channel)).fetchone()
    if row is None:
        return None
    name, lost_at, restored_to, audience, progress, done, pending = row
    return dict(name=name, lost_at=lost_at, restored_to=restored_to,
                audience=json.loads(audience) if audience else None, progress=progress, done=bool(done),
                pending_post=json.loads(pending) if pending else None)


def opened_rows(cipher, rows):
    out = []
    for message, author, created, sealed in rows:
        opened = unseal(cipher, sealed)
        if opened is not None:
            out.append((message, author, *opened[:3], created) + (() if opened[3] is None else (opened[3],)))
    return out


def history(root, guild, channel, cipher):
    with _connection(root) as db:
        prepare(db)
        found = info(db, guild, channel)
        after = (found or {}).get("progress") or 0
        rows = db.execute("""SELECT message,author,created,sealed FROM chat_backup_items
            WHERE guild=? AND channel=? AND message>? ORDER BY message""", (guild, channel, after)).fetchall()
    return found, opened_rows(cipher, rows)


def current(root, guild, channel, messages, cipher):
    with _connection(root) as db:
        prepare(db)
        if info(db, guild, channel) is None:
            return None
        marks = ",".join("?" * len(messages))
        rows = db.execute(f"""SELECT i.message,i.author,i.created,i.sealed FROM chat_backup_items i
            WHERE i.guild=? AND i.channel=? AND i.message IN ({marks}) AND NOT EXISTS
            (SELECT 1 FROM chat_backup_optout o WHERE o.guild=i.guild AND o.author=i.author)
            ORDER BY i.message""", (guild, channel, *messages)).fetchall()
    return opened_rows(cipher, rows)


def claim(root, guild, channel, target):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        found = info(db, guild, channel)
        if not found or found["done"] or found["restored_to"] not in (None, target):
            return False
        db.execute("UPDATE chat_backup_channels SET restored_to=? WHERE guild=? AND channel=?", (target, guild, channel))
        return True


def journal_post(root, guild, channel, pending):
    with _connection(root) as db:
        prepare(db)
        return bool(db.execute("""UPDATE chat_backup_channels SET pending_post=? WHERE guild=? AND channel=?
            AND (pending_post IS NULL OR ? IS NULL)""",
                               (pending, guild, channel, pending)).rowcount)


def advance(root, guild, channel, message):
    with _connection(root) as db:
        prepare(db)
        db.execute("UPDATE chat_backup_channels SET progress=max(coalesce(progress,0),?),pending_post=NULL WHERE guild=? AND channel=?",
                   (message, guild, channel))


def finish(root, guild, channel):
    with _connection(root) as db:
        prepare(db)
        db.execute("UPDATE chat_backup_channels SET done=1 WHERE guild=? AND channel=?", (guild, channel))


def release(root, guild, channel):
    with _connection(root) as db:
        prepare(db)
        db.execute("UPDATE chat_backup_channels SET restored_to=NULL WHERE guild=? AND channel=? AND progress IS NULL AND pending_post IS NULL",
                   (guild, channel))


def status(root, guild, author):
    with _connection(root) as db:
        prepare(db)
        channels = db.execute("""SELECT c.channel,c.name,c.lost_at,c.restored_to,count(m.message),c.done
            FROM chat_backup_channels c LEFT JOIN chat_backup_items m ON m.guild=c.guild AND m.channel=c.channel
            WHERE c.guild=? GROUP BY c.channel ORDER BY c.lost_at IS NOT NULL, c.name""", (guild,)).fetchall()
        out = db.execute("SELECT 1 FROM chat_backup_optout WHERE guild=? AND author=?", (guild, author)).fetchone()
        mine = db.execute("SELECT count(*) FROM chat_backup_items WHERE guild=? AND author=?",
                          (guild, author)).fetchone()[0]
    return channels, bool(out), mine


def forget_author(db, author):
    prepare(db)
    db.execute("DELETE FROM chat_backup_items WHERE author=?", (author,))
    db.execute("DELETE FROM chat_backup_messages WHERE author=?", (author,))


def author_counts(db, author):
    prepare(db)
    return db.execute("SELECT guild,count(*) FROM chat_backup_items WHERE author=? GROUP BY guild ORDER BY guild",
                      (author,)).fetchall()


def author_messages(db, author):
    prepare(db)
    rows = db.execute("""SELECT guild,channel,created,sealed FROM chat_backup_items WHERE author=?
        ORDER BY guild,channel,message""", (author,)).fetchall()
    try:
        cipher = at_rest.cipher(PURPOSE)
    except at_rest.Unavailable:
        cipher = None
    out = []
    for guild, channel, created, sealed in rows:
        opened = unseal(cipher, sealed) if cipher else None
        out.append((guild, channel, created, opened[2] if opened else "(encrypted copy; ask the operator)"))
    return out


def forget_guild(root, guild):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        for table in ("chat_backup_items", "chat_backup_messages", "chat_backup_channels", "chat_backup_optout",
                      "chat_backup_settings", "chat_backup_exempt"):
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))
