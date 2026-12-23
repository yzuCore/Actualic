"""Citrus: Lua scripts that self-hosters drop in a folder to add their own commands.

Off unless ACTUALIC_CITRUS_SCRIPTS names a folder. Scripts run in citrus.engine's sandbox on a worker
thread, as subcommands of ?citrus, and what they save lives in the citrus_store table, which backups, ?forgetprofile and leaving
a server all cover.
"""
import asyncio
import hashlib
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
CHECK_EVERY = 3  # Seconds between looks at the folder. A saved script works without a reload.
LOADED = ".loaded.json"  # What was loaded, for the Citrus app to read after it sends a script.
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


def folder_state(where):
    """The scripts in the folder and when each last changed, or None if it can't be read."""
    try:
        return [(path.name, stat.st_mtime_ns, stat.st_size, stat.st_ino)
                for path in sorted(where.glob("*.lua")) for stat in (path.stat(),)]
    except OSError:
        return None


def write_loaded(where, files):
    """Leave a note of what was loaded. Citrus works the same without it."""
    try:
        fresh = where / f"{LOADED}.new"
        fresh.write_text(json.dumps({"files": files}), encoding="utf-8")
        os.replace(fresh, where / LOADED)
    except OSError as error:
        log.warning("Citrus couldn't write %s (%s).", LOADED, type(error).__name__)


def server_owner(guild):
    """The owner's names are empty when Discord hasn't sent that member yet; the ID and mention always work."""
    member = getattr(guild, "owner", None)
    key = getattr(guild, "owner_id", None)
    return {"id": str(key or ""), "name": getattr(member, "name", ""), "display_name": getattr(member, "display_name", ""),
            "mention": f"<@{key}>" if key else ""}


def context(ctx, text):
    guild, channel = ctx.guild, ctx.channel
    return {
        "args": text.split(), "text": text, "prefix": f"{ctx.clean_prefix}citrus ",
        "author": {"id": str(ctx.author.id), "name": ctx.author.name, "display_name": ctx.author.display_name,
                   "mention": ctx.author.mention},
        "server": {"id": str(guild.id), "name": guild.name, "member_count": guild.member_count or 0,
                   "owner": server_owner(guild)},
        "channel": {"id": str(channel.id), "name": getattr(channel, "name", "")},
    }


def build_embed(reply):
    raw = reply.get("colour") or "info"
    colour = int(raw[1:], 16) if raw.startswith("#") else COLOURS.get(raw, theme.INFORMATION)
    embed = card(reply.get("title") or None, reply.get("description") or None, colour=colour)
    for item in reply.get("fields") or []:
        field(embed, item.get("name") or "​", item.get("value") or "​", inline=bool(item.get("inline")))
    if reply.get("footer"):
        embed.set_footer(text=reply["footer"][:2048])
    if str(reply.get("image") or "").startswith("https://"):
        embed.set_image(url=reply["image"])
    if not (embed.title or embed.description or embed.fields or embed.footer.text or embed.image.url):
        embed.title = "​"  # Discord refuses an embed with nothing in it.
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
        self.loading, self.state, self.watcher = asyncio.Lock(), None, None

    async def cog_load(self):
        await self.reload()
        if folder() is not None and engine.available():
            self.watcher = asyncio.create_task(self.watch())

    async def cog_unload(self):
        if self.watcher is not None:
            self.watcher.cancel()
        self.unregister()

    async def watch(self):
        """Load scripts again whenever one is added, changed or removed."""
        while True:
            await asyncio.sleep(CHECK_EVERY)
            try:
                if await asyncio.to_thread(folder_state, folder()) != self.state:
                    await self.reload()
            except Exception:
                log.exception("Citrus couldn't load the changed scripts.")

    def unregister(self):
        for command in self.registered:
            if self.citrus.get_command(command.name) is command:
                self.citrus.remove_command(command.name)
        self.registered, self.scripts = [], {}

    async def reload(self):
        async with self.loading:
            await self.load_folder()

    async def load_folder(self):
        where = folder()
        if where is None or not engine.available() or not where.is_dir():
            self.unregister()
            missing = where is not None and engine.available()
            self.problems = [("folder", "The scripts folder doesn't exist.")] if missing else []
            self.state = None
            return
        # Noted before reading, so a script saved while these load is picked up on the next look.
        self.state = await asyncio.to_thread(folder_state, where)
        ready, problems, files = [], [], {}
        for path in sorted(where.glob("*.lua"))[:MAX_SCRIPTS]:
            try:
                data = await asyncio.to_thread(path.read_bytes)
                files[path.name] = {"sha256": hashlib.sha256(data).hexdigest(), "commands": [], "problems": []}
                source = data.decode("utf-8-sig")
                found = await asyncio.to_thread(engine.load_script, source, path.name)
            except (OSError, UnicodeDecodeError):
                problems.append((path.name, "Couldn't be read as UTF-8 text."))
            except engine.ScriptError as error:
                problems.append((path.name, str(error)))
            else:
                ready.append((path, source, found))
        # Swapped in one go, so commands that didn't change never go missing.
        self.unregister()
        for path, source, found in ready:
            for command in found:
                if self.citrus.get_command(command.name):
                    problems.append((path.name, f"{command.name} is already a Citrus command, so it was skipped."))
                    continue
                self.register(Script(path, source, command))
                files[path.name]["commands"].append(command.name)
        self.problems = problems
        for name, words in problems:
            if name in files:
                files[name]["problems"].append(words)
        await asyncio.to_thread(write_loaded, where, files)
        log.info("Citrus loaded %d commands, %d problems", len(self.scripts), len(self.problems))

    def register(self, script):
        async def callback(ctx, *, text: str = ""):
            await self.run(ctx, script, text)

        callback = commands.guild_only()(commands.cooldown(3, 10, commands.BucketType.user)(callback))
        # Hidden: scripts aren't Actualic's own commands, so help and the command count leave them out. ?citrus lists them.
        command = commands.Command(callback, name=script.command.name, hidden=True,
                                   help=script.command.description or "A Citrus script command.",
                                   usage=script.command.usage.removeprefix(script.command.name).strip() or None)
        self.citrus.add_command(command)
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

    @commands.group(name="citrus", invoke_without_command=True, case_insensitive=True)
    async def citrus(self, ctx, *, name: str = ""):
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
                f"`{ctx.clean_prefix}citrus {key}` {safe(script.command.description, 120) if script.command.description else ''}"
                for key, script in sorted(self.scripts.items()))[:4000]
        if self.scripts and name:
            missing = f"There's no Citrus command called {safe(name.split()[0], 60)}. These are ready to use:"
            embed.description = f"{missing}\n{embed.description}"[:4096]
        if owner and self.problems:
            field(embed, "Problems (only you see these)",
                  "\n".join(f"**{safe(file, 60)}** · {safe(text, 200)}" for file, text in self.problems[:8]), inline=False)

        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @citrus.command(name="reload")
    @commands.is_owner()
    async def citrus_reload(self, ctx):
        """Loads the scripts folder again. Only the bot's owner can do this."""
        await self.reload()
        embed = card(None, f"🍊 {len(self.scripts)} command{'s' * (len(self.scripts) != 1)} loaded"
                     + (f", {len(self.problems)} problem{'s' * (len(self.problems) != 1)}. Use `{ctx.clean_prefix}citrus` "
                        "to see them." if self.problems else "."), colour=theme.SUCCESS if not self.problems else theme.WARNING)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
