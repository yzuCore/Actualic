"""Opt-in channel history backup, reposted through a webhook after a deleted channel is restored.

Copies are encrypted at rest (core.at_rest). Before reposting, the destination must be no more visible
than the original channel was when it was deleted, and each post's messages are reloaded so opt-outs
and profile erasure made during a long repost are respected.
"""

import asyncio
import json
import logging
import re
import sqlite3
from time import time
from weakref import WeakValueDictionary

import discord
from discord.ext import commands, tasks

from core import at_rest, theme
from core.application_emojis import prefix
from core.command_input import TextChannelReference, require_server_owner
from core.command_ui import UsageError, card, field, safe
from database.storage import _connection

log = logging.getLogger(__name__)
DAY = 86400
CHANNEL_LIMIT = 10
MESSAGE_LIMIT = 500
KEEP_DAYS = 30
# A deleted channel's copies stay this long so staff can restore the channel and repost them.
LOST_DAYS = 7
GROUP_SECONDS = 7 * 60
POST_DELAY = 1.2
RECONCILE_LIMIT = 100
RECONCILE_GRACE = 15
RESTORE_WEBHOOK = "Actualic restore"
TEXT_TYPES = (discord.MessageType.default, discord.MessageType.reply)
PURPOSE = "chat-backup"


def columns(db, table):
    return {row[1] for row in db.execute(f"PRAGMA table_info({table})")}


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_channels (
        guild INTEGER, channel INTEGER, name TEXT NOT NULL, since INTEGER NOT NULL,
        lost_at INTEGER, restored_to INTEGER,
        PRIMARY KEY(guild,channel)) WITHOUT ROWID""")
    have = columns(db, "chat_backup_channels")
    # Additive columns, so older releases can still read the table after a rollback.
    if "audience" not in have:
        db.execute("ALTER TABLE chat_backup_channels ADD COLUMN audience TEXT")
    if "progress" not in have:
        db.execute("ALTER TABLE chat_backup_channels ADD COLUMN progress INTEGER")
    if "pending_post" not in have:
        db.execute("ALTER TABLE chat_backup_channels ADD COLUMN pending_post TEXT")
    if "done" not in have:
        db.execute("ALTER TABLE chat_backup_channels ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
        db.execute("UPDATE chat_backup_channels SET done=1 WHERE restored_to IS NOT NULL")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_optout (
        guild INTEGER, author INTEGER, PRIMARY KEY(guild,author)) WITHOUT ROWID""")
    # Plain-text table from earlier releases. Rows are moved into chat_backup_items, encrypted, on start.
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_messages (
        guild INTEGER, channel INTEGER, message INTEGER, author INTEGER NOT NULL,
        name TEXT NOT NULL, avatar TEXT, content TEXT NOT NULL, created INTEGER NOT NULL,
        PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_items (
        guild INTEGER, channel INTEGER, message INTEGER, author INTEGER NOT NULL, created INTEGER NOT NULL,
        sealed TEXT NOT NULL, PRIMARY KEY(guild,channel,message)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS chat_backup_settings (
        guild INTEGER PRIMARY KEY, autorestore INTEGER NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS chat_backup_item_author ON chat_backup_items(author,guild)")
    db.execute("CREATE INDEX IF NOT EXISTS chat_backup_item_created ON chat_backup_items(created)")


def seal(cipher, name, avatar, content):
    return cipher.encrypt(json.dumps([name, avatar, content], ensure_ascii=False).encode()).decode("ascii")


def unseal(cipher, sealed):
    from cryptography.fernet import InvalidToken

    try:
        name, avatar, content = json.loads(cipher.decrypt(sealed.encode("ascii")))
    except (InvalidToken, ValueError):
        return None
    return name, avatar, content


def migrate_plain(root, cipher):
    """Encrypt copies saved by earlier releases and remove the plain-text rows."""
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
    guild, channel, message, author, name, avatar, content, created = row
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        if not db.execute("SELECT 1 FROM chat_backup_channels WHERE guild=? AND channel=? AND lost_at IS NULL",
                          (guild, channel)).fetchone():
            return False
        if db.execute("SELECT 1 FROM chat_backup_optout WHERE guild=? AND author=?", (guild, author)).fetchone():
            return False
        db.execute("INSERT OR REPLACE INTO chat_backup_items VALUES (?,?,?,?,?,?)",
                   (guild, channel, message, author, created, seal(cipher, name, avatar, content)))
        db.execute("""DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message <=
            (SELECT message FROM chat_backup_items WHERE guild=? AND channel=?
             ORDER BY message DESC LIMIT 1 OFFSET ?)""", (guild, channel, guild, channel, MESSAGE_LIMIT))
        return True


def edit(root, guild, channel, message, content, cipher):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT sealed FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                         (guild, channel, message)).fetchone()
        opened = unseal(cipher, row[0]) if row else None
        if opened is None:
            return
        if not content.strip():
            # Nothing left to repost; Discord refuses empty webhook posts.
            db.execute("DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                       (guild, channel, message))
            return
        db.execute("UPDATE chat_backup_items SET sealed=? WHERE guild=? AND channel=? AND message=?",
                   (seal(cipher, opened[0], opened[1], content), guild, channel, message))


def discard(root, guild, channel, messages):
    with _connection(root) as db:
        prepare(db)
        db.executemany("DELETE FROM chat_backup_items WHERE guild=? AND channel=? AND message=?",
                       [(guild, channel, m) for m in messages])


def channel_lost(root, guild, channel, now, audience=None):
    """Mark a backed-up channel deleted, remembering who could see it."""
    with _connection(root) as db:
        prepare(db)
        return db.execute("""UPDATE chat_backup_channels SET lost_at=?, audience=?
            WHERE guild=? AND channel=? AND lost_at IS NULL""",
                          (now, json.dumps(audience) if audience else None, guild, channel)).rowcount > 0


def carry_over(root, guild, original, replacement, now):
    """Keep backing up the channel deletion recovery recreated, under the same server limit."""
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
            out.append((message, author, opened[0], opened[1], opened[2], created))
    return out


def history(root, guild, channel, cipher):
    """The channel's backup state and its remaining copies (message, author, name, avatar, text, created)."""
    with _connection(root) as db:
        prepare(db)
        found = info(db, guild, channel)
        after = (found or {}).get("progress") or 0
        rows = db.execute("""SELECT message,author,created,sealed FROM chat_backup_items
            WHERE guild=? AND channel=? AND message>? ORDER BY message""", (guild, channel, after)).fetchall()
    return found, opened_rows(cipher, rows)


def current(root, guild, channel, messages, cipher):
    """Reload a post's messages just before sending it, or None if the backup itself is gone."""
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
    """Reserve a backup for reposting into one channel. Returns False if done or claimed elsewhere."""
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
    """Free a claim that posted nothing, so the repost can start again anywhere."""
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
    """For /mydata: (guild, channel, sent, text). Text reads as unavailable if the key is missing."""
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
                      "chat_backup_settings"):
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))


def audience(channel):
    """Capture both role visibility and effective member visibility."""
    guild = channel.guild
    if not guild.chunked:
        return None
    return {
        "roles": sorted(role.id for role in guild.roles if channel.permissions_for(role).view_channel),
        "viewers": sorted(member.id for member in guild.members if not member.bot
                          and channel.permissions_for(member).view_channel),
        # Kept apart so a member hidden by name stays hidden even after leaving and rejoining.
        "denied": sorted(target.id for target, overwrite in channel.overwrites.items()
                         if not isinstance(target, discord.Role) and overwrite.view_channel is False),
        "nsfw": bool(getattr(channel, "nsfw", False)),
    }


def newcomer(channel, member_id, since):
    """A member who joined after the original was deleted and sees the destination only through roles.

    Roles are compared separately, so these members don't make the audience wider.
    """
    member = channel.guild.get_member(member_id)
    joined = getattr(member, "joined_at", None)
    if since is None or joined is None or joined.timestamp() <= since:
        return False
    return not any(getattr(target, "id", None) == member_id and overwrite.view_channel
                   for target, overwrite in channel.overwrites.items() if not isinstance(target, discord.Role))


def wider(channel, original, since=None):
    """Why reposting into channel could show messages to more people than the original, or None.

    `since` is when the original was deleted.
    """
    if not original or "viewers" not in original:
        return ("This backup was saved before Actualic recorded who could see the channel, so it can't check "
                "that the history would stay private. It won't be reposted.")
    now = audience(channel)
    if now is None:
        return "Actualic can't verify the destination's full member list. Try again once it has loaded."
    extra = {m for m in set(now["viewers"]) - set(original["viewers"]) if not newcomer(channel, m, since)}
    if (set(now["roles"]) - set(original["roles"]) or extra
            or set(now["viewers"]) & set(original.get("denied", ()))):
        return (f"#{channel.name} is visible to roles or members who couldn't see the original channel. "
                "Match its permissions to the original first.")
    if original["nsfw"] and not now["nsfw"]:
        return f"The original channel was age-restricted. Mark #{channel.name} age-restricted first."
    return None


class MemberId:
    """Just enough of a member for the owner check, when only an ID is known."""

    def __init__(self, uid):
        self.id = uid


def snapshot(message):
    """The row kept for a message, or None when there is nothing worth keeping."""
    text = message.content or ""
    if message.attachments:
        count = len(message.attachments)
        text = (text + "\n" if text else "") + f"*({count} attachment{'s' if count != 1 else ''} not kept)*"
    if not text.strip():
        return None
    author = message.author
    return (message.guild.id, message.channel.id, message.id, author.id, author.display_name[:80],
            str(author.display_avatar.url), text[:2000], int(message.created_at.timestamp()))


def webhook_name(name):
    # Discord refuses webhook names containing these words.
    cleaned = re.sub(r"(?i)discord|clyde", "", name or "").strip()
    return (cleaned or "Member")[:80]


def posts(rows):
    """Group consecutive messages by one author into posts within Discord's 2,000-character limit."""
    grouped = []
    for message, author, name, avatar, content, created in rows:
        if not content.strip():
            continue
        line = content
        last = grouped[-1] if grouped else None
        if (last and last["author"] == author and created - last["last"] <= GROUP_SECONDS
                and len(last["content"]) + 1 + len(line) <= 2000):
            last["content"] += "\n" + line
            last["last"] = created
            last["ids"].append(message)
            continue
        header = f"-# <t:{created}:f>\n"
        grouped.append(dict(author=author, name=name, avatar=avatar, last=created, ids=[message],
                            content=(header + line)[:2000]))
    return grouped


class ChatBackup(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.root = root
        self.enabled = set()
        self.locks = WeakValueDictionary()
        self.restoring = set()
        self.auto_tasks = set()
        self.autorestore = set()
        # Deleted backed-up channels, so recovery can still ask about them after the delete event.
        self.lost = set()
        self.post_delay = POST_DELAY
        self.cipher = None

    def lock(self, channel_id):
        return self.locks.setdefault(channel_id, asyncio.Lock())

    async def cog_load(self):
        try:
            self.cipher = at_rest.cipher(PURPOSE)
        except at_rest.Unavailable:
            # Without encryption nothing is recorded; turning backup on explains why.
            log.warning("Chat backup is paused: no encryption key is configured.")
        if self.cipher is not None:
            moved = await asyncio.to_thread(migrate_plain, self.root, self.cipher)
            if moved:
                log.info("Encrypted %s chat backup copies from an earlier release.", moved)
            self.enabled = await asyncio.to_thread(enabled_channels, self.root)
        self.autorestore = await asyncio.to_thread(autorestore_guilds, self.root)
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    def need_cipher(self):
        if self.cipher is None:
            raise UsageError("Chat backup isn't set up on this copy of Actualic. The person who runs it needs to add its key.")
        return self.cipher

    def always_restore(self, guild_id, channel_id):
        key = (guild_id, channel_id)
        return guild_id in self.autorestore and (key in self.enabled or key in self.lost)

    async def change_autorestore(self, guild, actor, on):
        """Shared by the command and the dashboard."""
        require_server_owner(guild, actor)
        await asyncio.to_thread(set_autorestore, self.root, guild.id, on)
        (self.autorestore.add if on else self.autorestore.discard)(guild.id)
        return ("Backed-up channels now come back automatically when anyone deletes them, staff included, "
                "and their messages are reposted. To delete one for good, turn chat backup off for it first."
                if on else "Backed-up channels follow the normal deletion recovery rules again.")

    def notice(self, prefix):
        return (f"Actualic now keeps a copy of this channel's newest {MESSAGE_LIMIT} text messages for up to "
                f"{KEEP_DAYS} days, so they can be restored if the channel is deleted. Edits update the copy and "
                f"deleted messages are removed. Use `{prefix}chatbackup optout` to keep your messages out.")

    async def change_channel(self, guild, actor, channel, on, prefix="?"):
        """Shared by the command and the dashboard; returns (reply text, changed)."""
        require_server_owner(guild, actor)
        if on:
            self.need_cipher()
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.send_messages):
                raise UsageError(f"Actualic needs View Channel and Send Messages in #{channel.name} to tell members "
                                 "before backup starts.")
            changed = await asyncio.to_thread(enable, self.root, guild.id, channel.id, channel.name, int(time()))
            if not changed:
                return f"#{channel.name} is already backed up.", False
            # Members are told before anything is recorded; no notice, no backup.
            try:
                await channel.send(self.notice(prefix), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                await asyncio.to_thread(disable, self.root, guild.id, channel.id)
                raise UsageError(f"Actualic couldn't post the notice in #{channel.name}, so chat backup stays off. "
                                 "Check it can send messages there.") from None
            self.enabled.add((guild.id, channel.id))
            return f"Chat backup is on for #{channel.name}. New messages from now on are kept.", True
        async with self.lock(channel.id):
            found = await asyncio.to_thread(disable, self.root, guild.id, channel.id)
        self.enabled.discard((guild.id, channel.id))
        return (f"Chat backup is off for #{channel.name} and its copies are deleted." if found
                else f"#{channel.name} wasn't backed up."), found

    async def overview(self, guild):
        """What the dashboard shows: every text channel Actualic can see, with backup state."""
        channels, _, _ = await asyncio.to_thread(status, self.root, guild.id, 0)
        counts = {c: n for c, _, lost, _, n, _ in channels if lost is None}
        return {
            "autorestore": guild.id in self.autorestore,
            "limit": CHANNEL_LIMIT, "messages": MESSAGE_LIMIT, "days": KEEP_DAYS,
            "channels": [{"id": str(c.id), "name": c.name, "on": c.id in counts, "count": counts.get(c.id, 0)}
                         for c in guild.text_channels],
            "deleted": [{"id": str(c), "name": name, "count": n, "reposted": str(to) if to and done else None}
                        for c, name, lost, to, n, done in channels if lost is not None],
        }

    async def plan_restore(self, guild, old_id, channel=None):
        """Checks shared by every repost path. Returns (channel, backup info, rows still to post)."""
        found, rows = await asyncio.to_thread(history, self.root, guild.id, old_id, self.need_cipher())
        if not found or found["lost_at"] is None:
            raise UsageError("That deleted channel has no backup.")
        if found["done"]:
            raise UsageError(f"This backup was already reposted in <#{found['restored_to']}>.")
        if channel is None:
            channel = self.find_replacement(guild, old_id, found)
            if channel is None:
                raise UsageError("Restore the channel first, then repost its messages.")
        if found["restored_to"] and found["restored_to"] != channel.id:
            raise UsageError(f"This backup is partly reposted in <#{found['restored_to']}>. Continue it there.")
        problem = wider(channel, found["audience"], found["lost_at"])
        if problem:
            raise UsageError(problem)
        if not channel.permissions_for(guild.me).manage_webhooks:
            raise UsageError(f"Actualic needs Manage Webhooks in #{channel.name} to repost messages.")
        if not rows and not found["pending_post"]:
            raise UsageError("That backup has no messages left to repost.")
        if guild.id in self.restoring:
            raise UsageError("A restore is already running in this server. Wait for it to finish.")
        return channel, found, rows

    async def dashboard_restore(self, guild, uid, old_id):
        """Start a repost from the dashboard; it runs in the background like the automatic one."""
        require_server_owner(guild, MemberId(uid))
        channel, found, rows = await self.plan_restore(guild, old_id)
        protection = getattr(self.bot, "protection", None)

        async def tell(text):
            if protection is not None:
                await protection.alert(guild, "Chat backup", text, key=("chat_backup", old_id))

        task = asyncio.create_task(self.auto_restore(guild, old_id, channel, rows, found, tell, uid))
        self.auto_tasks.add(task)
        task.add_done_callback(self.auto_tasks.discard)
        return f"Reposting {len(rows)} messages in #{channel.name}. The alert channel says when it's done."

    @tasks.loop(minutes=30)
    async def sweep(self):
        try:
            await asyncio.to_thread(expire, self.root, int(time()))
        except (sqlite3.Error, OSError):
            log.warning("Chat backup retention sweep failed.")

    @commands.group(name="chatbackup", invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def chatbackup(self, ctx):
        """Show which channels keep a restorable copy of their recent messages."""
        channels, out, mine = await asyncio.to_thread(status, self.root, ctx.guild.id, ctx.author.id)
        p = ctx.clean_prefix
        embed = card("Chat backup",
                     f"Opted-in channels keep their newest {MESSAGE_LIMIT} text messages for up to {KEEP_DAYS} days. "
                     "If a channel is deleted and restored, staff can repost the history. Attachments are not kept.")
        author = ctx.author
        # The full inventory names channels a member may not be able to see, including deleted ones.
        staff = ctx.guild.owner_id == author.id or author.guild_permissions.administrator

        def visible(channel_id):
            channel = ctx.guild.get_channel(channel_id)
            return channel is not None and channel.permissions_for(author).view_channel

        active = [f"<#{c}> · {n} messages" for c, _, lost, _, n, _ in channels
                  if lost is None and (staff or visible(c))]
        lost = [f"**#{safe(name, 60)}** (`{c}`) · {n} messages"
                + (f" · reposted in <#{to}>" if to and done
                   else f" · partly reposted, `{p}chatbackup restore {c}` continues" if to
                   else f" · `{p}chatbackup restore {c}`")
                for c, name, gone, to, n, done in channels if gone is not None] if staff else []
        field(embed, "Backed up", "\n".join(active) or f"None. The server owner can use `{p}chatbackup on #channel`.",
              inline=False)
        if lost:
            field(embed, "Deleted channels", "\n".join(lost), inline=False)
        field(embed, "Automatic restore",
              ("On: backed-up channels come back with their messages whoever deletes them." if ctx.guild.id in self.autorestore
               else f"Off: deletion recovery rules apply. The owner can use `{p}chatbackup autorestore on`."), inline=False)
        field(embed, "Your messages",
              (f"Opted out. `{p}chatbackup optin` to allow backups again." if out
               else f"{mine} kept. `{p}chatbackup optout` removes them and keeps yours out."), inline=False)
        await ctx.send(embed=embed)

    @chatbackup.command(name="on")
    @commands.guild_only()
    async def turn_on(self, ctx, channel: TextChannelReference = None):
        """Back up a channel's recent messages. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            raise UsageError("Choose a text channel.")
        text, _ = await self.change_channel(ctx.guild, ctx.author, channel, True, ctx.clean_prefix)
        await ctx.send(text)

    @chatbackup.command(name="off")
    @commands.guild_only()
    async def turn_off(self, ctx, channel: TextChannelReference = None):
        """Stop backing up a channel and delete its copies. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        channel = channel or ctx.channel
        text, _ = await self.change_channel(ctx.guild, ctx.author, channel, False)
        await ctx.send(text)

    @chatbackup.command(name="autorestore")
    @commands.guild_only()
    async def auto_restore_setting(self, ctx, mode: str):
        """Bring backed-up channels and their messages back whoever deletes them: on or off. Server owner only."""
        if mode.casefold() not in ("on", "off"):
            raise UsageError(f"Use `{ctx.clean_prefix}chatbackup autorestore on` or `off`.")
        await ctx.send(await self.change_autorestore(ctx.guild, ctx.author, mode.casefold() == "on"))

    @chatbackup.command(name="optout")
    @commands.guild_only()
    async def optout(self, ctx):
        """Keep your messages out of chat backups in this server and delete existing copies."""
        removed = await asyncio.to_thread(opt_out, self.root, ctx.guild.id, ctx.author.id, True)
        await ctx.send(f"Your messages won't be backed up here. {removed} saved copies were deleted.")

    @chatbackup.command(name="optin")
    @commands.guild_only()
    async def optin(self, ctx):
        """Allow your new messages to be backed up again in this server."""
        await asyncio.to_thread(opt_out, self.root, ctx.guild.id, ctx.author.id, False)
        await ctx.send("Your new messages can be backed up here again.")

    @chatbackup.command(name="preview")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def preview_restore(self, ctx, old_channel_id: int, channel: TextChannelReference = None):
        """Check a chat restore and send the plan privately."""
        command = ctx.clean_prefix
        try:
            target, found, rows = await self.plan_restore(ctx.guild, old_channel_id, channel)
        except UsageError as error:
            embed = card(prefix("reply_error", "Restore needs attention"), str(error), colour=theme.WARNING)
            field(embed, "Find a backup", f"Use `{command}chatbackup` for eligible deleted channels.", inline=False)
        else:
            embed = card("Chat restore preview", "Actualic hasn't reposted anything.", colour=theme.INFORMATION)
            field(embed, "Destination", target.mention)
            field(embed, "Saved messages left", f"{len(rows):,}")
            if found["pending_post"]:
                field(embed, "Interrupted post", "Actualic will check the destination for the last post before continuing.",
                      inline=False)
            field(embed, "Repost", f"`{command}chatbackup restore {old_channel_id} {target.id}`", inline=False)
        actor = ctx.guild.get_member(ctx.author.id)
        if actor is None or not actor.guild_permissions.administrator:
            raise commands.MissingPermissions(["administrator"])
        try:
            await ctx.author.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await ctx.send(embed=card(prefix("reply_error", "Couldn't send the preview"),
                                      "Allow direct messages from this server and try again.", colour=theme.ERROR))
        else:
            await ctx.send(embed=card("Preview sent", "Check your direct messages.", colour=theme.INFORMATION))

    @chatbackup.command(name="restore")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def restore(self, ctx, old_channel_id: int, channel: TextChannelReference = None):
        """Repost a deleted channel's backed-up messages into its restored channel."""
        p = ctx.clean_prefix
        try:
            channel, found, rows = await self.plan_restore(ctx.guild, old_channel_id, channel)
        except UsageError as error:
            if "Restore the channel first" in str(error):
                raise UsageError(f"Restore the channel first with `{p}protection restore {old_channel_id}`, "
                                 f"or name a channel: `{p}chatbackup restore {old_channel_id} #channel`.") from None
            if "no backup" in str(error):
                raise UsageError(f"No deleted channel with a backup has that ID. `{p}chatbackup` lists them.") from None
            raise
        minutes = max(1, round(len(posts(rows)) * self.post_delay / 60))
        await ctx.send(f"Reposting {len(rows)} messages in {channel.mention}. This takes about "
                       f"{minutes} minute{'s' if minutes != 1 else ''}.")
        sent, total = await self.run_restore(ctx.guild, old_channel_id, channel, rows, found, ctx.author.id)
        if sent < total:
            await ctx.send(f"Restore stopped after {sent} of {total} posts because your Administrator permission, "
                           f"{channel.mention} or its permissions changed. Run the command again to continue.")
        else:
            await ctx.send(f"Reposted {len(rows)} messages in {channel.mention}.")

    def find_replacement(self, guild, old_id, found):
        """The channel that replaced a deleted one: from deletion recovery, or one recreated with the same name.

        Either way, plan_restore still checks it's no more visible than the original.
        """
        recovery = getattr(getattr(self.bot, "protection", None), "recovery", None)
        replacement = recovery.replacement(guild, old_id) if recovery else old_id
        channel = guild.get_channel(replacement) if replacement != old_id else None
        if isinstance(channel, discord.TextChannel):
            return channel
        lost_at = found["lost_at"] or 0
        matches = [c for c in guild.text_channels
                   if c.name == found["name"] and c.created_at.timestamp() >= lost_at - 60]
        return matches[0] if len(matches) == 1 else None

    async def run_restore(self, guild, old_id, channel, rows, found, actor_id=None):
        """Repost the remaining copies; returns (posts sent, posts planned). Progress is saved per post."""
        if guild.id in self.restoring:
            raise UsageError("A restore is already running in this server. Wait for it to finish.")
        self.restoring.add(guild.id)
        progress = {"sent": 0}
        batch = posts(rows)
        try:
            if not await asyncio.to_thread(claim, self.root, guild.id, old_id, channel.id):
                raise UsageError("This backup was already reposted.")
            try:
                if found["pending_post"] and self.still_allowed(guild, actor_id, channel, found):
                    await self.reconcile_post(guild, old_id, channel, found["pending_post"])
                    found, rows = await asyncio.to_thread(history, self.root, guild.id, old_id, self.cipher)
                    if not found:
                        raise UsageError("This backup was removed during the restore.")
                    batch = posts(rows)
                completed = await self.repost(guild, old_id, actor_id, channel, batch, found, progress)
            except BaseException:
                await asyncio.to_thread(release, self.root, guild.id, old_id)
                raise
            if completed:
                await asyncio.to_thread(finish, self.root, guild.id, old_id)
            else:
                await asyncio.to_thread(release, self.root, guild.id, old_id)
        finally:
            self.restoring.discard(guild.id)
        return progress["sent"], len(batch)

    def still_allowed(self, guild, actor_id, channel, found):
        """Rechecked before every post: the destination, its audience and the admin who started it."""
        live = guild.get_channel(channel.id)
        if live is None or wider(live, found["audience"], found["lost_at"]):
            return False
        # Automatic restores have no member; deletion recovery already authorised them.
        if actor_id is None:
            return True
        member = guild.get_member(actor_id)
        return member is not None and member.guild_permissions.administrator

    async def reconcile_post(self, guild, old_id, channel, pending):
        webhook_id, after, checkpoint, started = pending
        if not channel.permissions_for(guild.me).read_message_history:
            raise UsageError("Give Actualic Read Message History in the restored channel to check the interrupted post.")
        try:
            count = 0
            async for message in channel.history(limit=RECONCILE_LIMIT + 1, oldest_first=True,
                                                 after=discord.Object(id=after)):
                if message.webhook_id == webhook_id:
                    await asyncio.to_thread(advance, self.root, guild.id, old_id, checkpoint)
                    return
                count += 1
        except discord.HTTPException:
            raise UsageError("Actualic couldn't check the interrupted post. Try again when Discord is available.") from None
        if count > RECONCILE_LIMIT:
            raise UsageError("The restore is paused. There are too many new messages to check whether the last one was posted, and posting it twice would be worse.")
        if time() - started < RECONCILE_GRACE:
            raise UsageError("Discord may still finish the interrupted post. Wait a few seconds, then retry.")
        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)

    async def remove_leftover_webhooks(self, guild, channel):
        try:
            for webhook in await channel.webhooks():
                if webhook.name == RESTORE_WEBHOOK and getattr(webhook.user, "id", None) == guild.me.id:
                    await webhook.delete(reason="Cleaning up an interrupted chat restore")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            raise UsageError("Actualic couldn't check or clean up earlier restore webhooks. Check Manage Webhooks and try again.") from None

    async def repost(self, guild, old_id, actor_id, channel, batch, found, progress):
        """Returns True if every post was handled, False if a recheck stopped it."""
        if not self.still_allowed(guild, actor_id, channel, found):
            return False
        await self.remove_leftover_webhooks(guild, channel)
        if not self.still_allowed(guild, actor_id, channel, found):
            return False
        if not batch:
            return True
        if found["progress"] is None:
            await channel.send(f"Restoring messages backed up from **#{safe(found['name'], 80)}**. "
                               "Times show when each was first sent.", allowed_mentions=discord.AllowedMentions.none())
        try:
            webhook = await channel.create_webhook(name=RESTORE_WEBHOOK, reason="Chat backup restore")
        except discord.HTTPException:
            raise UsageError(f"Actualic couldn't create a webhook in {channel.mention}.") from None
        after = max(1, (webhook.id >> 22) << 22)
        try:
            for post in batch:
                if not self.still_allowed(guild, actor_id, channel, found):
                    return False
                # Reload so an opt-out, profile erasure or backup removal since the start is respected.
                rows = await asyncio.to_thread(current, self.root, guild.id, old_id, post["ids"], self.cipher)
                if rows is None:
                    return False
                for fresh in posts(rows):
                    if not self.still_allowed(guild, actor_id, channel, found):
                        return False
                    checkpoint = max(fresh["ids"])
                    intent = json.dumps([webhook.id, after, checkpoint, time()])
                    if not await asyncio.to_thread(journal_post, self.root, guild.id, old_id, intent):
                        return False
                    if not self.still_allowed(guild, actor_id, channel, found):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        return False
                    approved = await asyncio.to_thread(current, self.root, guild.id, old_id, fresh["ids"], self.cipher)
                    if approved is None:
                        return False
                    if posts(approved) != [fresh] or not self.still_allowed(guild, actor_id, channel, found):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        return False
                    try:
                        sent = await webhook.send(fresh["content"], username=webhook_name(fresh["name"]),
                                                  avatar_url=fresh["avatar"],
                                                  allowed_mentions=discord.AllowedMentions.none(), wait=True)
                    except (discord.Forbidden, discord.NotFound):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        raise
                    await asyncio.to_thread(advance, self.root, guild.id, old_id, checkpoint)
                    after = sent.id
                await asyncio.to_thread(advance, self.root, guild.id, old_id, max(post["ids"]))
                progress["sent"] += 1
                await asyncio.sleep(self.post_delay)
            return True
        finally:
            try:
                await webhook.delete(reason="Chat backup restore finished")
            except discord.HTTPException:
                pass  # A leftover webhook is harmless and staff can remove it.

    @commands.Cog.listener()
    async def on_message(self, message):
        if (self.cipher is None or message.guild is None or (message.guild.id, message.channel.id) not in self.enabled
                or message.author.bot or message.webhook_id or message.type not in TEXT_TYPES):
            return
        row = snapshot(message)
        if row is None:
            return
        async with self.lock(message.channel.id):
            try:
                await asyncio.to_thread(store, self.root, row, self.cipher)
            except (sqlite3.Error, OSError):
                log.warning("Chat backup could not store a message.")

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if (self.cipher is not None and (payload.guild_id, payload.channel_id) in self.enabled
                and "content" in payload.data):
            async with self.lock(payload.channel_id):
                await asyncio.to_thread(edit, self.root, payload.guild_id, payload.channel_id,
                                        payload.message_id, str(payload.data["content"])[:2000], self.cipher)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        if (payload.guild_id, payload.channel_id) in self.enabled:
            async with self.lock(payload.channel_id):
                await asyncio.to_thread(discard, self.root, payload.guild_id, payload.channel_id, (payload.message_id,))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        if (payload.guild_id, payload.channel_id) in self.enabled:
            async with self.lock(payload.channel_id):
                await asyncio.to_thread(discard, self.root, payload.guild_id, payload.channel_id, payload.message_ids)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        key = (channel.guild.id, channel.id)
        if key in self.enabled:
            self.enabled.discard(key)
            self.lost.add(key)
            try:
                seen = audience(channel)
            except (AttributeError, TypeError):
                seen = None  # Unknown audience: the backup can't be reposted, which is the safe outcome.
            async with self.lock(channel.id):
                await asyncio.to_thread(channel_lost, self.root, channel.guild.id, channel.id, int(time()), seen)

    @commands.Cog.listener()
    async def on_actualic_channel_restored(self, guild, old_id, new_id):
        count = await asyncio.to_thread(carry_over, self.root, guild.id, old_id, new_id, int(time()))
        if count is None:
            return
        self.lost.discard((guild.id, old_id))
        self.enabled.add((guild.id, new_id))
        channel = guild.get_channel(new_id)
        if not count or channel is None or self.cipher is None:
            return
        protection = getattr(self.bot, "protection", None)

        async def tell(text):
            if protection is not None:
                await protection.alert(guild, "Chat backup", text, key=("chat_backup", old_id))

        try:
            channel, found, rows = await self.plan_restore(guild, old_id, channel)
        except UsageError as error:
            await tell(f"<#{new_id}> was restored with {count} backed-up messages, but they weren't reposted: "
                       f"{error} Then run `chatbackup restore {old_id}`.")
            return
        task = asyncio.create_task(self.auto_restore(guild, old_id, channel, rows, found, tell))
        self.auto_tasks.add(task)
        task.add_done_callback(self.auto_tasks.discard)

    async def auto_restore(self, guild, old_id, channel, rows, found, tell, actor_id=None):
        try:
            sent, total = await self.run_restore(guild, old_id, channel, rows, found, actor_id)
        except UsageError as error:
            await tell(f"Couldn't repost the backup in <#{channel.id}>: {error} Run `chatbackup restore {old_id}` to retry.")
        except discord.HTTPException:
            await tell(f"Reposting the backup in <#{channel.id}> was interrupted. Run `chatbackup restore {old_id}` "
                       "to continue from where it stopped.")
        else:
            await tell(f"Reposted {len(rows)} backed-up messages in <#{channel.id}>." if sent == total
                       else f"Stopped reposting in <#{channel.id}> after {sent} of {total} posts because the channel "
                            f"or its permissions changed. Run `chatbackup restore {old_id}` to continue.")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.enabled = {key for key in self.enabled if key[0] != guild.id}
        self.autorestore.discard(guild.id)
        await asyncio.to_thread(forget_guild, self.root, guild.id)
