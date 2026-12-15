"""Author-controlled text snapshots for explicitly enabled recovery channels."""

import asyncio
import logging
import io
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4
from weakref import WeakValueDictionary
from time import time

import discord
from discord.ext import commands, tasks
from discord import app_commands

from core import application_emojis as icons, metrics
from core.command_input import (
    CategoryReference,
    TextChannelReference,
    duration_label,
    retention_days,
)
from core.command_ui import OwnedView, UsageError, card, safe
from database.storage import _connection

log = logging.getLogger(__name__)
DAY = 86400
CHANNEL_LIMIT = 100
RECOVERY_CHOICES = 25
GUILD_MESSAGE_LIMIT = 2000
GUILD_BYTE_LIMIT = 4 * 1024 * 1024
FOREVER = -2
NO_EXPIRY = 2**63 - 1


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
        return db.execute(
            """SELECT content FROM recovery_messages
            WHERE guild=? AND channel=? AND author=? AND expires>? AND epoch=''
            ORDER BY message DESC LIMIT 100""",
            (guild, channel, author, now),
        ).fetchall()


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


class RecoveryStatusView(OwnedView):
    def __init__(self, ctx, service, choices, *, admin=False, personal=False, available=True, auto=False):
        super().__init__(ctx)
        self.service = service
        self.test.emoji = icons.icon("recovery_restore", "🔎")
        if not personal:
            self.remove_item(self.auto_on)
            self.remove_item(self.auto_off)
            self.remove_item(self.erase)
            if not admin:
                self.remove_item(self.retention)
                self.remove_item(self.enable)
                self.remove_item(self.disable)
            else:
                self.enable.disabled = available
                self.disable.disabled = not available
                select = discord.ui.ChannelSelect(
                    placeholder="Channel and category settings",
                    row=2,
                    channel_types=[
                        discord.ChannelType.text,
                        discord.ChannelType.news,
                        discord.ChannelType.category,
                    ],
                )

                async def edit_scope(interaction):
                    target = select.values[0]
                    await interaction.response.send_modal(
                        RecoverySettings(self, target.id, target.type)
                    )

                select.callback = edit_scope
                self.add_item(select)
        else:
            self.remove_item(self.personal)
            self.remove_item(self.retention)
            self.remove_item(self.enable)
            self.remove_item(self.disable)
            self.auto_on.disabled = auto
            self.auto_off.disabled = not auto
            if choices:
                selector = discord.ui.Select(
                    placeholder="Retrieve from a restored channel",
                    options=choices,
                    row=0,
                )
                selector.callback = lambda interaction: self.retrieve(
                    interaction, selector
                )
                self.add_item(selector)

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("Open a fresh recovery panel in this server.", ephemeral=True)
            return False
        if self.service.bot.feature_state.data.get("maintenance"):
            await interaction.response.send_message("Actualic is undergoing maintenance.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="My recovery", row=1, style=discord.ButtonStyle.primary)
    async def personal(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.followup.send(
                "Open this panel in the server where you used the command.",
                ephemeral=True,
            )
            return
        await self.service.show_status(self.ctx, personal=interaction)

    async def update_switch(self, interaction, mode):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.service.bot.get_guild(self.ctx.guild.id)
        if guild is None or interaction.guild_id != guild.id or self.is_finished():
            await interaction.followup.send("Open a fresh recovery panel in this server.", ephemeral=True)
            return
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if mode == "auto":
                if not self.service.bot.intents.message_content:
                    raise UsageError("Automatic saving requires Discord Message Content access.")
                async with self.service.guild_guard(guild.id):
                    await asyncio.to_thread(consent, self.service.root, guild.id, actor.id, True, int(time()))
            else:
                await self.service.change_availability(guild, actor, mode == "enable")
        except (UsageError, discord.HTTPException, sqlite3.Error, OSError):
            await interaction.followup.send("This setting could not be changed. Check your permissions and Discord Message Content access.", ephemeral=True)
            return
        if mode == "auto":
            await self.service.show_status(self.ctx, personal=interaction)
        else:
            await interaction.followup.send("Message recovery enabled." if mode == "enable" else "New captures are paused.", ephemeral=True)
            if self.message:
                await self.service.show_status(self.ctx, message=self.message)

    @discord.ui.button(label="Enable auto-save", style=discord.ButtonStyle.success, row=1)
    async def auto_on(self, interaction, button):
        await self.update_switch(interaction, "auto")

    @discord.ui.button(label="Disable auto-save", row=1)
    async def auto_off(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, -3))

    @discord.ui.button(label="Erase my copies", style=discord.ButtonStyle.danger, row=1)
    async def erase(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, -3))

    @discord.ui.button(label="Default retention", row=1)
    async def retention(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, 0))

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success, row=0)
    async def enable(self, interaction, button):
        await self.update_switch(interaction, "enable")

    @discord.ui.button(label="Disable", row=0)
    async def disable(self, interaction, button):
        await self.update_switch(interaction, "disable")

    @discord.ui.button(label="Test recovery", row=3)
    async def test(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.followup.send("Open a fresh recovery panel.", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            await interaction.followup.send("Try this test in an eligible text channel.", ephemeral=True)
            return
        guild = interaction.guild
        days, _, _ = await asyncio.to_thread(recording_details, self.service.root, guild.id,
                                             interaction.user.id, int(time()), channel.id, channel.category_id)
        problem = self.service.recording_block(guild, channel, days)
        try:
            passed = await asyncio.to_thread(test_roundtrip, days or 3)
        except (sqlite3.Error, OSError):
            passed = False
        detail = "Capture, storage and author-only retrieval passed in an isolated test." if passed else "The recovery storage test failed."
        if problem:
            detail += f"\nRecording in this channel: {problem}"
        else:
            detail += "\nThis channel can capture opted-in messages."
        await interaction.followup.send(detail + "\nNo Discord message or saved copy was changed.", ephemeral=True)

    async def retrieve(self, interaction, selector):
        await interaction.response.defer(ephemeral=True, thinking=True)
        source, destination = map(int, selector.values[0].split(":"))
        guild = self.service.bot.get_guild(self.ctx.guild.id)
        if guild is None:
            await interaction.followup.send(
                "This server is unavailable.", ephemeral=True
            )
            return

        class RetrievalContext:
            author = interaction.user
            channel = discord.Object(id=destination)

            async def send(self, text):
                await interaction.followup.send(text, ephemeral=True)

        ctx = RetrievalContext()
        ctx.guild = guild
        try:
            await self.service.read.callback(self.service, ctx, str(source))
        except (UsageError, discord.HTTPException) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not verify access or deliver your copies."
                ),
                ephemeral=True,
            )


class RecoverySettings(discord.ui.Modal, title="Message recovery settings"):
    value = discord.ui.TextInput(label="Value", max_length=32)

    def __init__(self, view, scope, channel_type=None):
        super().__init__(timeout=90)
        self.view, self.scope, self.channel_type = view, scope, channel_type
        self.value.label = (
            "Type ERASE to turn auto-save off and purge"
            if scope == -3
            else (
                "Type on or off (off erases your copies)"
                if scope == -2
                else (
                    "Type on or off"
                    if scope == -1
                    else (
                        "Retention, e.g. 7d, 30d or forever"
                        if scope == 0
                        else "Retention, forever, exclude or inherit"
                    )
                )
            )
        )

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.view.service.bot.get_guild(self.view.ctx.guild.id)
        if (
            guild is None
            or interaction.guild_id != guild.id
            or interaction.user.id != self.view.ctx.author.id
        ):
            return
        service = self.view.service
        if self.view.is_finished() or service.bot.feature_state.data.get("maintenance"):
            await interaction.followup.send(
                "Reopen the recovery panel when available.", ephemeral=True
            )
            return
        value = self.value.value.strip().casefold()
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if self.scope >= -1 and not actor.guild_permissions.administrator:
                raise UsageError("Administrator permission is required.")
            async with service.guild_guard(guild.id):
                if self.scope in {-3, -2}:
                    if (self.scope == -3 and value != "erase") or (
                        self.scope == -2 and value not in {"on", "off"}
                    ):
                        raise UsageError("Enter the requested confirmation.")
                    if value == "on" and not service.bot.intents.message_content:
                        raise UsageError(
                            "Automatic saving requires Message Content access."
                        )
                    await asyncio.to_thread(
                        consent,
                        service.root,
                        guild.id,
                        actor.id,
                        value == "on",
                        int(time()),
                    )
                elif self.scope == -1:
                    if value not in {"on", "off"}:
                        raise UsageError("Choose on or off.")
                    await asyncio.to_thread(
                        scope_policy, service.root, guild.id, -1, int(value == "on")
                    )
                else:
                    days = recovery_retention(value, inherit=self.scope != 0)
                    if self.scope == 0:
                        await asyncio.to_thread(
                            scope_policy, service.root, guild.id, 0, days
                        )
                    else:
                        target = await guild.fetch_channel(self.scope)
                        if isinstance(target, discord.CategoryChannel):
                            await asyncio.to_thread(
                                scope_policy,
                                service.root,
                                guild.id,
                                target.id,
                                None if days == -1 else days,
                            )
                        elif isinstance(target, discord.TextChannel) and (
                            days in {-1, 0} or not target.is_nsfw()
                        ):
                            await asyncio.to_thread(
                                configure, service.root, guild.id, target.id, days
                            )
                        else:
                            raise UsageError("Choose an eligible channel or category.")
        except (UsageError, discord.HTTPException, sqlite3.Error, OSError) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not save the recovery setting."
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Recovery settings saved.", ephemeral=True
        )
        if self.scope == -3:
            await service.show_status(self.view.ctx, personal=interaction)
        elif self.view.message:
            await service.show_status(self.view.ctx, message=self.view.message)


class MessageRecovery(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.root = root
        self.guild_guards = WeakValueDictionary()
        self.automatic_pending = {}
        self.epoch = uuid4().hex
        self.menu_limits = commands.CooldownMapping.from_cooldown(
            3, 15, lambda interaction: interaction.user.id
        )
        self.save_menu = app_commands.ContextMenu(
            name="Save for channel recovery", callback=self.save_message_menu
        )

    def guild_guard(self, guild_id):
        lock = self.guild_guards.get(guild_id)
        if lock is None:
            lock = self.guild_guards[guild_id] = asyncio.Lock()
        return lock

    async def cog_load(self):
        self.bot.tree.add_command(self.save_menu)
        self.prune.start()

    async def cog_unload(self):
        self.prune.cancel()
        self.bot.tree.remove_command(
            self.save_menu.name, type=discord.AppCommandType.message
        )

    @tasks.loop(minutes=15)
    async def prune(self):
        try:
            await asyncio.to_thread(expire, self.root, int(time()), self.epoch)
        except (sqlite3.Error, OSError):
            metrics.event("message_recovery_error")
            log.warning("Message-recovery retention sweep failed.")
        else:
            metrics.event("message_recovery_success")

    @commands.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def recovermessages(self, ctx):
        """Save your own selected messages for private recovery after a channel is restored."""
        await self.show_status(ctx)

    @recovermessages.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def configure(self, ctx, channel: TextChannelReference, days: str):
        """Set channel retention, forever, inherit or exclude."""
        days = recovery_retention(days, inherit=True)
        if days not in {-1, 0} and channel.is_nsfw():
            raise UsageError("Choose a non-age-restricted text channel.")
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError(
                "You need Administrator to change message recovery settings."
            )
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                configure, self.root, ctx.guild.id, channel.id, days
            )
        await ctx.send(
            "Channel now inherits its recovery policy."
            if days == -1
            else (
                "Channel retention updated."
                if days
                else "Channel excluded and saved copies cleared."
            )
        )

    @recovermessages.command(name="availability")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def set_availability(self, ctx, mode: str):
        """Keep recovery available indefinitely, or pause new saves."""
        mode = mode.casefold()
        if mode not in {"on", "off", "indefinite"}:
            raise UsageError("Choose on, off, or indefinite.")
        await self.change_availability(ctx.guild, await ctx.guild.fetch_member(ctx.author.id), mode != "off")
        await ctx.send(
            "Recovery stays available until turned off."
            if mode != "off"
            else "New saves are paused. Existing copies still expire on schedule."
        )

    async def change_availability(self, guild, actor, enabled):
        if not actor.guild_permissions.administrator:
            raise UsageError("Administrator access is required.")
        async with self.guild_guard(guild.id):
            await asyncio.to_thread(scope_policy, self.root, guild.id, -1, int(enabled))

    @recovermessages.command(name="server")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def server_policy(self, ctx, days: str):
        """Set default retention for eligible channels. Zero disables inheritance."""
        await self.set_scope(ctx, 0, days)

    @recovermessages.command(name="category")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def category_policy(self, ctx, category: CategoryReference, days: str):
        """Override a category. Zero excludes it. Use -1 to inherit."""
        await self.set_scope(ctx, category.id, days)

    async def set_scope(self, ctx, scope, days):
        days = recovery_retention(days, inherit=scope != 0)
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError("Administrator permission is required.")
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                scope_policy,
                self.root,
                ctx.guild.id,
                scope,
                None if days == -1 else days,
            )
        await ctx.send("Recovery policy updated.")

    @recovermessages.command(name="auto")
    @commands.guild_only()
    async def automatic(self, ctx, mode: str):
        """Opt in to automatic saving of your own future text in eligible channels."""
        mode = mode.casefold()
        if mode not in {"on", "off"}:
            raise UsageError(
                "Use on to opt in or off to revoke consent and clear your saved copies."
            )
        if mode == "on" and not self.bot.intents.message_content:
            raise UsageError(
                "Automatic saving requires Discord Message Content access."
            )
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                consent,
                self.root,
                ctx.guild.id,
                ctx.author.id,
                mode == "on",
                int(time()),
            )
        await ctx.send(
            "Auto-save is on for your future messages in eligible channels in this server. Turn it off to erase your copies here."
            if mode == "on"
            else "Automatic saving is off and your copies in this server were cleared."
        )

    @commands.Cog.listener()
    async def on_message(self, message):
        channel, guild = message.channel, message.guild
        if (
            not self.bot.intents.message_content
            or not guild
            or message.author.bot
            or message.webhook_id
            or not isinstance(channel, discord.TextChannel)
        ):
            return
        if (
            channel.is_nsfw()
            or not message.content.strip()
            or self.bot.protection.recovery.mode(guild) == "off"
        ):
            return
        if guild.me is None:
            return
        actualic = channel.permissions_for(guild.me)
        if not actualic.view_channel or not actualic.read_message_history:
            return
        key = (guild.id, channel.id, message.id)
        if key in self.automatic_pending or len(self.automatic_pending) >= 16:
            metrics.event("message_capture_busy")
            return
        epoch = self.epoch
        invalidated = self.automatic_pending[key] = Event()
        try:
            prefixes = await self.bot.get_prefix(message)
            if message.content.startswith(
                prefixes if isinstance(prefixes, str) else tuple(prefixes)
            ):
                return
            async with self.guild_guard(guild.id):
                if (
                    invalidated.is_set()
                    or epoch != self.epoch
                    or self.bot.protection.recovery.mode(guild) == "off"
                    or guild.me is None
                    or not channel.permissions_for(guild.me).view_channel
                    or not channel.permissions_for(guild.me).read_message_history
                ):
                    return
                interrupted = await finish_capture_io(asyncio.to_thread(
                    remember,
                    self.root,
                    guild.id,
                    channel.id,
                    message.id,
                    message.author.id,
                    message.content,
                    int(message.created_at.timestamp()),
                    epoch,
                    category=channel.category_id,
                    automatic=True,
                    invalidated=invalidated,
                ), invalidated)
                if invalidated.is_set():
                    interrupted |= await finish_capture_io(
                        asyncio.to_thread(forget, self.root, guild.id, channel.id, (message.id,)), invalidated
                    )
                if interrupted:
                    raise asyncio.CancelledError
        except (sqlite3.Error, OSError):
            log.warning("Automatic recovery capture failed.")
        finally:
            self.automatic_pending.pop(key, None)

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(3, 15, commands.BucketType.member)
    async def save(self, ctx):
        channel = ctx.channel
        ref = ctx.message.reference
        if (
            not isinstance(channel, discord.TextChannel)
            or channel.is_nsfw()
            or not ref
            or ref.channel_id != channel.id
            or not ref.message_id
        ):
            raise UsageError("Reply to one of your own messages in this text channel.")
        await self.save_personal(channel, ctx.guild, ctx.author.id, ref.message_id)
        await ctx.send("Saved your message privately for channel recovery.")

    async def save_message_menu(
        self, interaction: discord.Interaction, message: discord.Message
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (
            not interaction.guild
            or not isinstance(message.channel, discord.TextChannel)
            or message.channel.is_nsfw()
        ):
            await interaction.followup.send(
                "Choose a text message in an eligible server channel.", ephemeral=True
            )
            return
        if (
            message.guild != interaction.guild
            or message.author.id != interaction.user.id
        ):
            await interaction.followup.send(
                "You can save only your own messages.", ephemeral=True
            )
            return
        member = interaction.guild.get_member(interaction.user.id)
        if (
            member is None
            or not message.channel.permissions_for(member).read_message_history
        ):
            await interaction.followup.send(
                "You need access to that message.", ephemeral=True
            )
            return
        if self.bot.feature_state.data.get("maintenance"):
            await interaction.followup.send(
                "Actualic is undergoing maintenance.", ephemeral=True
            )
            return
        cooldown = self.menu_limits.get_bucket(interaction)
        if cooldown.update_rate_limit():
            await interaction.followup.send(
                "Try again in a few seconds.", ephemeral=True
            )
            return
        try:
            await self.save_personal(
                message.channel, interaction.guild, interaction.user.id, message.id
            )
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except (sqlite3.Error, OSError):
            await interaction.followup.send(
                "Saved-message storage is temporarily unavailable.", ephemeral=True
            )
        else:
            await interaction.followup.send(
                "Saved your message privately for channel recovery.", ephemeral=True
            )

    async def save_personal(self, channel, guild, author_id, message_id):
        async with self.guild_guard(guild.id):
            epoch = self.epoch
            try:
                original = await channel.fetch_message(message_id)
            except (discord.NotFound, discord.Forbidden):
                raise UsageError("That message is no longer accessible.") from None
            if (
                original.author.id != author_id
                or not original.content.strip()
                or original.webhook_id
            ):
                raise UsageError(
                    "Choose your own message with text. Attachments and embeds aren’t saved."
                )
            if self.bot.protection.recovery.mode(guild) == "off":
                raise UsageError("Channel recovery is disabled here.")
            saved = await asyncio.to_thread(
                remember,
                self.root,
                guild.id,
                channel.id,
                original.id,
                author_id,
                original.content,
                int(time()),
                epoch,
                category=channel.category_id,
            )
        if not saved:
            raise UsageError(
                "This channel is excluded from recovery or storage is full."
            )

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.member)
    async def status(self, ctx):
        """Review your recoverable copies and, for administrators, channel settings."""
        await self.show_status(ctx)

    def recording_block(self, guild, channel, days):
        if self.bot.protection.recovery.mode(guild) == "off":
            return "Channel recovery is off. Turn on reviewed recovery from the Protection panel."
        if not self.bot.intents.message_content:
            return "Discord Message Content access is off. Members can still try saving their own messages manually."
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            return "Automatic capture needs a non-age-restricted text channel."
        if not days:
            return "This channel is excluded or its inherited policy is off."
        if guild.me is None:
            return "Actualic’s channel access is unavailable."
        permissions = channel.permissions_for(guild.me)
        missing = [label for flag, label in (("view_channel", "View Channel"), ("read_message_history", "Read Message History"))
                   if not getattr(permissions, flag)]
        return f"Actualic needs {' and '.join(missing)} here." if missing else None

    async def show_status(self, ctx, *, personal=None, message=None):
        now = int(time())
        policies, total, size, mine = await asyncio.to_thread(
            recovery_status, self.root, ctx.guild.id, ctx.author.id, now
        )
        scopes, auto_enabled = await asyncio.to_thread(
            scope_status, self.root, ctx.guild.id, ctx.author.id
        )
        recovery = self.bot.protection.recovery
        choices = []
        admin = not personal and ctx.author.guild_permissions.administrator
        configured = dict(scopes)
        available = bool(configured.get(-1, 1))
        days, people, latest = await asyncio.to_thread(
            recording_details, self.root, ctx.guild.id, None if admin else ctx.author.id,
            now, ctx.channel.id, getattr(ctx.channel, "category_id", None),
        )
        reason = self.recording_block(ctx.guild, ctx.channel, days)
        if admin and not people:
            reason = reason or "Nobody has opted into auto-save. Members can opt in under My recovery."
        if not admin and not auto_enabled:
            reason = reason or "Your auto-save is off. You can save individual messages or opt in."
        state = "Disabled" if not available else "Enabled but not recording" if reason else "Enabled"
        lines = [
            f"**{state}**",
            "New saves are paused for this server." if not available else
            reason or "Automatic saving is active for eligible messages in this channel.",
            f"Latest saved capture · <t:{latest}:R>" if latest else "Latest saved capture · None yet",
        ]
        if personal:
            lines.append(f"Your auto-save · {'On' if auto_enabled else 'Off'}")
        if admin:
            lines.append(
                f"Default retention · {retention_text(configured.get(0, 3))}\n"
                f"Server storage · {total:,}/{GUILD_MESSAGE_LIMIT:,} copies · "
                f"{size / 1048576:.2f}/{GUILD_BYTE_LIMIT / 1048576:g} MiB · {people:,} opted in\n"
                f"Up to {CHANNEL_LIMIT} per channel. Oldest copies are replaced at capacity, "
                "including copies without a time limit. Messages may be skipped while capture is busy."
            )
            for scope, days in scopes:
                if scope < 0:
                    continue
                category = ctx.guild.get_channel(scope) if scope else None
                if not scope or (
                    category is not None
                    and category.permissions_for(ctx.guild.default_role).view_channel
                ):
                    label = safe(category.name, 50) if category else "Server default"
                    if scope:
                        lines.append(f"{label} · {retention_text(days)}")
            for channel_id, days in policies:
                channel = ctx.guild.get_channel(channel_id)
                if (
                    channel is not None
                    and channel.permissions_for(ctx.guild.default_role).view_channel
                ):
                    lines.append(f"{safe(channel.name, 60)} · {retention_text(days)}")
        if admin:
            lines.append("Use the channel picker for private overrides.")
        recoverable = 0
        sources = 0
        for original, count in (mine if personal else ()):
            replacement = recovery.replacement(ctx.guild, original)
            channel = ctx.guild.get_channel(replacement) if replacement else None
            if (
                channel and recovery.mode(ctx.guild) != "off"
                and channel.permissions_for(ctx.author).read_message_history
                and channel.permissions_for(ctx.author).view_channel
            ):
                recoverable += count
                sources += 1
                if len(choices) < RECOVERY_CHOICES:
                    choices.append(
                        discord.SelectOption(
                            label=channel.name[:80],
                            value=f"{original}:{channel.id}",
                            description=f"{count} saved messages",
                        )
                    )
        if personal:
            lines.append(f"Ready to recover · {recoverable:,} saved messages")
            if sources > RECOVERY_CHOICES:
                lines.append(
                    f"Showing {RECOVERY_CHOICES} of {sources} channels. In another restored channel, "
                    f"run `{ctx.clean_prefix}recovermessages read`."
                )
        view = RecoveryStatusView(ctx, self, choices, admin=admin, personal=bool(personal),
                                  available=available, auto=auto_enabled)
        headline, *details = lines[:24] or ["Open **My recovery** to manage your saved messages and consent."]
        embed = card("Your recovery" if personal else "Message recovery",
                     headline + ("\n\n" + "\n".join(details) if details else ""))
        embed.remove_footer()
        embed.timestamp = None
        if personal:
            await personal.followup.send(embed=embed, view=view, ephemeral=True)
        elif message:
            await message.edit(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            view.message = message
        else:
            view.message = await ctx.send(
                embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
            )

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(2, 30, commands.BucketType.member)
    async def read(self, ctx, old_channel_id: str = None):
        """Send your latest saved text from a restored channel by DM."""
        if old_channel_id is None:
            recovery = self.bot.protection.recovery
            sources = [
                key
                for key, case in recovery.records(ctx.guild).items()
                if case.get("state") == "restored"
                and recovery.replacement(ctx.guild, int(key)) == ctx.channel.id
            ]
            if len(sources) != 1:
                raise UsageError(
                    "Open the recovered channel or choose a source from recovery status."
                )
            old_channel_id = sources[0]
        if (
            not old_channel_id.isascii()
            or not old_channel_id.isdecimal()
            or len(old_channel_id) > 20
        ):
            raise UsageError("Use the original channel ID from the recovery record.")
        if not 0 < int(old_channel_id) < 2**63:
            raise UsageError("Use a valid channel ID.")
        recovery = self.bot.protection.recovery
        case = recovery.records(ctx.guild).get(
            str(int(old_channel_id)), {}
        )
        if case.get("state") != "restored" or recovery.replacement(ctx.guild, int(old_channel_id)) != ctx.channel.id:
            raise UsageError(
                "Run this in the replacement channel from a completed recovery."
            )
        member = await ctx.guild.fetch_member(ctx.author.id)
        channel = await ctx.guild.fetch_channel(ctx.channel.id)
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            raise UsageError(
                "Message recovery requires a non-age-restricted text channel."
            )
        permissions = channel.permissions_for(member)
        if not permissions.view_channel or not permissions.read_message_history:
            raise UsageError(
                "You need access to the restored channel and its message history."
            )
        async with self.guild_guard(ctx.guild.id):
            case = recovery.records(ctx.guild).get(
                str(int(old_channel_id)), {}
            )
            if (
                case.get("state") != "restored"
                or recovery.replacement(ctx.guild, int(old_channel_id)) != channel.id
                or self.bot.protection.recovery.mode(ctx.guild) == "off"
            ):
                raise UsageError(
                    "Channel recovery must be active and the replacement must remain listed."
                )
            rows = await asyncio.to_thread(
                read_saved,
                self.root,
                ctx.guild.id,
                int(old_channel_id),
                ctx.author.id,
                int(time()),
            )
            if not rows:
                await ctx.send("You have no unexpired copies for this channel.")
                return
            text = "\n\n".join(content for (content,) in reversed(rows))
            try:
                await asyncio.wait_for(
                    ctx.author.send(
                        "Your saved messages from the restored channel.",
                        file=discord.File(
                            io.BytesIO(text.encode("utf-8")),
                            filename="actualic-recovered-messages.txt",
                        ),
                        allowed_mentions=discord.AllowedMentions.none(),
                    ),
                    timeout=5,
                )
            except (discord.Forbidden, TimeoutError):
                raise UsageError("I couldn’t send your saved copies by DM.") from None
        await ctx.send("Sent your saved copies by DM.")

    @recovermessages.command()
    @commands.guild_only()
    async def forget(self, ctx):
        """Delete your saved message copies from this server."""
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                forget, self.root, ctx.guild.id, author=ctx.author.id
            )
        await ctx.send("Auto-save is off and your copies in this server were erased.")

    async def discard(self, guild, channel, messages):
        if guild is not None:
            messages = tuple(messages)
            for message in messages:
                pending = self.automatic_pending.get((guild, channel, message))
                if pending is not None:
                    pending.set()
            async with self.guild_guard(guild):
                await asyncio.to_thread(forget, self.root, guild, channel, messages)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self.discard(payload.guild_id, payload.channel_id, (payload.message_id,))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self.discard(payload.guild_id, payload.channel_id, payload.message_ids)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if "content" in payload.data:
            await self.discard(
                payload.guild_id, payload.channel_id, (payload.message_id,)
            )

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.epoch = uuid4().hex
        for pending in self.automatic_pending.values():
            pending.set()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        epoch = self.epoch
        if isinstance(channel, discord.TextChannel):
            for (guild_id, channel_id, _), pending in self.automatic_pending.items():
                if (guild_id, channel_id) == (channel.guild.id, channel.id):
                    pending.set()
            async with self.guild_guard(channel.guild.id):
                await asyncio.to_thread(
                    confirm_channel_loss, self.root, channel.guild.id, channel.id, epoch
                )

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for (guild_id, _, _), pending in self.automatic_pending.items():
            if guild_id == guild.id:
                pending.set()
        async with self.guild_guard(guild.id):
            await asyncio.to_thread(forget, self.root, guild.id)
