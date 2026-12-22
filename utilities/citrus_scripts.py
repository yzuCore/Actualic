"""Citrus: Lua scripts that self-hosters drop in a folder to add their own commands.

Off unless ACTUALIC_CITRUS_SCRIPTS names a folder. Scripts run in citrus.engine's sandbox on a worker
thread, and what they save lives in the citrus_store table, which backups, ?forgetprofile and leaving
a server all cover.
"""
import asyncio
import json
import logging
import os
from pathlib import Path

import discord
from discord.ext import commands

from citrus import engine
from core import theme
from core.command_ui import BriefUsageError, card, field, safe
from database.storage import _connection

SETTING = "ACTUALIC_CITRUS_SCRIPTS"
MAX_SCRIPTS = 50
PROJECT = Path(__file__).resolve().parents[1]
ORANGE = 0xFF8C1A
COLOURS = {"info": theme.INFORMATION, "success": theme.SUCCESS, "warning": theme.WARNING, "danger": theme.ERROR,
           "community": theme.COMMUNITY, "music": theme.MUSIC, "neutral": theme.NEUTRAL}
log = logging.getLogger("actualic.citrus")


def _exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='citrus_store'").fetchone()


def _prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS citrus_store (
        guild INTEGER NOT NULL, script TEXT NOT NULL, member INTEGER NOT NULL,
        store_key TEXT NOT NULL, value TEXT NOT NULL,
        PRIMARY KEY (guild, script, member, store_key)
    ) WITHOUT ROWID""")


def load_stores(root, guild, script, member):
    """The server's store and the member's store for one script. Member 0 holds the server's."""
    stores = {0: {}, member: {}}
    with _connection(root) as db:
        if not _exists(db):
            return {}, {}
        rows = db.execute("SELECT member, store_key, value FROM citrus_store WHERE guild=? AND script=? "
                          "AND member IN (0, ?)", (guild, script, member))
        for owner, key, value in rows:
            stores[owner][key] = json.loads(value)
    return stores[0], stores[member]


def save_stores(root, guild, script, member, store, mine):
    with _connection(root) as db:
        _prepare(db)
        db.execute("BEGIN IMMEDIATE")
        for owner, values in ((0, store), (member, mine)):
            db.execute("DELETE FROM citrus_store WHERE guild=? AND script=? AND member=?", (guild, script, owner))
            db.executemany("INSERT INTO citrus_store VALUES (?, ?, ?, ?, ?)",
                           [(guild, script, owner, key, json.dumps(value, ensure_ascii=False, allow_nan=False))
                            for key, value in values.items()])


def forget_member(db, member):
    if _exists(db):
        db.execute("DELETE FROM citrus_store WHERE member=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        if _exists(db):
            db.execute("DELETE FROM citrus_store WHERE guild=?", (guild,))


def folder():
    """The scripts folder, or None when Citrus is off. A relative path starts at the bot's folder."""
    value = os.environ.get("ACTUALIC_CITRUS_SCRIPTS", "").strip()
    if not value:
        return None
    path = Path(value).expanduser()
    return path if path.is_absolute() else PROJECT / path


def context(ctx, text):
    guild, channel = ctx.guild, ctx.channel
    return {
        "args": text.split(), "text": text, "prefix": ctx.clean_prefix,
        "author": {"id": str(ctx.author.id), "name": ctx.author.name, "display_name": ctx.author.display_name,
                   "mention": ctx.author.mention},
        "server": {"id": str(guild.id), "name": guild.name, "member_count": guild.member_count or 0},
        "channel": {"id": str(channel.id), "name": getattr(channel, "name", "")},
    }


def build_embed(reply):
    raw = reply.get("colour") or "info"
    colour = int(raw[1:], 16) if raw.startswith("#") else COLOURS.get(raw, theme.INFORMATION)
    embed = card(reply.get("title") or "​", reply.get("description") or None, colour=colour)
    for item in reply.get("fields") or []:
        field(embed, item.get("name") or "​", item.get("value") or "​", inline=bool(item.get("inline")))
    if reply.get("footer"):
        embed.set_footer(text=reply["footer"][:2048])
    if str(reply.get("image") or "").startswith("https://"):
        embed.set_image(url=reply["image"])
    return embed


class Script:
    def __init__(self, path, source, command):
        self.path, self.source, self.command = path, source, command


class Citrus(commands.Cog, name="Citrus"):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.slots = asyncio.Semaphore(2)
        # One run at a time per server and script: each run loads the stores, changes them and saves them
        # whole, so two overlapping runs would otherwise lose one run's changes.
        self.locks = {}
        self.scripts, self.problems, self.registered = {}, [], []

    async def cog_load(self):
        await self.reload()

    async def cog_unload(self):
        self.unregister()

    def unregister(self):
        for command in self.registered:
            if self.bot.get_command(command.name) is command:
                self.bot.remove_command(command.name)
        self.registered, self.scripts = [], {}

    async def reload(self):
        self.unregister()
        self.problems = []
        where = folder()
        if where is None or not engine.available():
            return
        if not where.is_dir():
            self.problems.append(("folder", "The scripts folder doesn't exist."))
            return
        for path in sorted(where.glob("*.lua"))[:MAX_SCRIPTS]:
            try:
                source = await asyncio.to_thread(path.read_text, encoding="utf-8")
                found = await asyncio.to_thread(engine.load_script, source, path.name)
            except (OSError, UnicodeDecodeError):
                self.problems.append((path.name, "Couldn't be read as UTF-8 text."))
                continue
            except engine.ScriptError as error:
                self.problems.append((path.name, str(error)))
                continue
            for command in found:
                if command.name in self.scripts or self.bot.get_command(command.name):
                    self.problems.append((path.name, f"{command.name} is already a command, so it was skipped."))
                    continue
                self.register(Script(path, source, command))
        log.info("Citrus loaded %d commands, %d problems", len(self.scripts), len(self.problems))

    def register(self, script):
        async def callback(ctx, *, text: str = ""):
            await self.run(ctx, script, text)

        callback = commands.guild_only()(commands.cooldown(3, 10, commands.BucketType.user)(callback))
        command = commands.Command(callback, name=script.command.name,
                                   help=script.command.description or "A Citrus script command.",
                                   usage=script.command.usage.removeprefix(script.command.name).strip() or None)
        self.bot.add_command(command)
        self.registered.append(command)
        self.scripts[script.command.name] = script

    async def run(self, ctx, script, text):
        permission = script.command.permission
        if permission and not getattr(ctx.author.guild_permissions, permission, False):
            raise BriefUsageError(f"You need the {permission.replace('_', ' ').title()} permission for this command.")
        if self.slots.locked():
            raise BriefUsageError("Two other scripts are running. Try again in a moment.")
        stem, guild, member = script.path.stem, ctx.guild.id, ctx.author.id
        async with self.locks.setdefault((guild, stem), asyncio.Lock()), self.slots:
            store, mine = await asyncio.to_thread(load_stores, self.root, guild, stem, member)
            try:
                result = await asyncio.to_thread(engine.run_command, script.source, script.path.name,
                                                 script.command.name, context(ctx, text), store, mine)
            except engine.ScriptError as error:
                log.warning("Citrus script %s failed: %s", script.path.name, error)
                embed = card(f"{script.command.name} hit a problem", f"```\n{str(error).replace('`', 'ˋ')[:1500]}\n```",
                             colour=theme.ERROR)
                embed.set_footer(text=f"Citrus script · {script.path.name}")
                await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
                return
            if (result.store, result.user_store) != (store, mine):
                await asyncio.to_thread(save_stores, self.root, guild, stem, member, result.store, result.user_store)
        for reply in result.replies[:3]:
            if not isinstance(reply, dict):
                continue
            if reply.get("kind") == "embed":
                await ctx.send(embed=build_embed(reply), allowed_mentions=discord.AllowedMentions.none())
            elif reply.get("text"):
                await ctx.send(str(reply["text"])[:2000], allowed_mentions=discord.AllowedMentions.none())
        if not result.replies:
            try:
                await ctx.message.add_reaction("🍊")
            except discord.HTTPException:
                pass

    @commands.group(name="citrus", invoke_without_command=True)
    async def citrus(self, ctx):
        """Lists the Citrus script commands on this bot."""
        owner = await self.bot.is_owner(ctx.author)
        embed = card("🍊 Citrus scripts", colour=ORANGE)
        if folder() is None:
            embed.description = ("Citrus is off on this bot. If you host Actualic yourself, set "
                                 f"`{SETTING}` to a folder of `.lua` scripts to add your own commands.")
        elif not engine.available():
            embed.description = "Citrus is on, but Lua isn't installed. Install `config/requirements-citrus.txt`."
        elif not self.scripts:
            embed.description = "No script commands are loaded yet."
        else:
            embed.description = "\n".join(
                f"`{ctx.clean_prefix}{name}` {safe(script.command.description, 120) if script.command.description else ''}"
                for name, script in sorted(self.scripts.items()))[:4000]
        if owner and self.problems:
            field(embed, "Problems (only you see these)",
                  "\n".join(f"**{safe(name, 60)}** · {safe(text, 200)}" for name, text in self.problems[:8]), inline=False)
        if owner and folder() is not None:
            embed.set_footer(text=f"{ctx.clean_prefix}citrus reload picks up changed scripts")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @citrus.command(name="reload")
    @commands.is_owner()
    async def citrus_reload(self, ctx):
        """Loads the scripts folder again. Only the bot's owner can do this."""
        await self.reload()
        embed = card("🍊 Citrus reloaded", f"{len(self.scripts)} command{'s' * (len(self.scripts) != 1)} loaded"
                     + (f", {len(self.problems)} problem{'s' * (len(self.problems) != 1)}. Use `{ctx.clean_prefix}citrus` "
                        "to see them." if self.problems else "."), colour=theme.SUCCESS if not self.problems else theme.WARNING)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
