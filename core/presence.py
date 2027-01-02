import asyncio
import inspect
import json
import logging
import math
import os
import sqlite3
import time

import discord
from discord.ext import commands, tasks

from core.application_emojis import prefix
from core.command_ui import card, public_command
from core.paths import CONFIG
from database.storage import _connection, load_json

log = logging.getLogger(__name__)
MINUTES = 3
STATUSES = ("online", "idle", "dnd", "invisible")
AWAY = 3


async def scrobbles(bot):
    index = getattr(getattr(bot, "lastfm_service", None), "index", None)
    if index is None:
        return None
    now = int(time.time())
    try:
        plays = await asyncio.to_thread(index.plays_since, now - now % 86400)
    except (sqlite3.Error, OSError):
        log.info("Today's scrobbles couldn't be counted just now.")
        return None
    return f"🎵 scrobbles today: {plays:,}" if plays else None


def citrus(bot):
    return "🍊 powered by citrus" if getattr(bot.get_cog("Citrus"), "scripts", None) else None


def latency(bot):
    return f"⚡ latency: {round(bot.latency * 1000)} ms" if math.isfinite(bot.latency) else None


def command_count(bot):
    return f"🧩 {sum(map(public_command, bot.walk_commands())):,} commands available"


def servers(bot):
    count = len(bot.guilds)
    return f"🌐 serving {count:,} server{'' if count == 1 else 's'}" if count else None


LINES = (
    lambda bot: "🔗 actualic.net",
    scrobbles,
    citrus,
    lambda bot: "👁️ the machine is watching",
    latency,
    command_count,
    servers,
)


class Presence(commands.Cog):
    def __init__(self, bot, root=None):
        self.bot, self.root = bot, root
        self.turn = 0
        self.chosen = None

    async def choose(self, status, text=""):
        if status not in STATUSES or not isinstance(text, str):
            return
        self.chosen = {"status": status, "text": text.strip()[:128]}
        if self.root is not None:
            await asyncio.to_thread(remembered, self.root, self.chosen, "chosen_status")
        await self.show()

    async def line(self):
        for _ in LINES:
            text = LINES[self.turn % len(LINES)](self.bot)
            if inspect.isawaitable(text):
                text = await text
            if text:
                break
            self.turn += 1
        return text

    async def show(self):
        chosen = self.chosen or {"status": "idle", "text": ""}
        text = chosen["text"] or await self.line()
        try:
            await self.bot.change_presence(status=discord.Status(chosen["status"]), activity=discord.CustomActivity(text))
        except (discord.DiscordException, OSError, AttributeError):
            log.info("The status line couldn't be changed just now.")

    @commands.Cog.listener()
    async def on_ready(self):
        if self.chosen is None and self.root is not None:
            try:
                self.chosen = await asyncio.to_thread(remembered, self.root, None, "chosen_status")
            except (sqlite3.Error, OSError):
                log.warning("The status the owner picked couldn't be read.")
        await self.show()
        if not self.rotate.is_running():
            self.rotate.start()

    async def cog_unload(self):
        self.rotate.cancel()

    @tasks.loop(minutes=MINUTES)
    async def rotate(self):
        if self.rotate.current_loop and self.bot.is_ready():
            self.turn += 1
            await self.show()


def about(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{round(minutes / 60)} hours"


def remembered(root, value=None, table="status_notes"):
    with _connection(root) as db:
        db.execute(f"CREATE TABLE IF NOT EXISTS {table}(id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL)")
        if value:
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES(1,?)", (json.dumps(value),))
        row = db.execute(f"SELECT value FROM {table}").fetchone()
    return json.loads(row[0]) if row else None


class StatusNotes(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        channel = os.getenv("ACTUALIC_STATUS_CHANNEL", "").strip()
        self.channel = int(channel) if channel.isdecimal() else None
        self.root = root
        self.version = load_json(CONFIG / "release_notes.json").get("version")
        self.online = False

    async def cog_load(self):
        if self.channel:
            self.watch.start()

    async def cog_unload(self):
        self.watch.cancel()

    @commands.Cog.listener()
    async def on_ready(self):
        self.online = True

    @commands.Cog.listener()
    async def on_resumed(self):
        self.online = True

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.online = False

    def music_works(self):
        audio = getattr(self.bot, "audio", None)
        return audio is None or bool(audio.node_manager.available_nodes)

    def news(self, last, now):
        saved = {"seen": now, "version": self.version}
        if not last:
            return [("reply_success", "Online", "I'll post here after updates, "
                     "when something stops working, and when it's fixed.")], saved
        notes, gone = [], now - last["seen"]
        offline = f"I was offline for about {about(gone)}." if gone >= AWAY * 60 else ""
        if last.get("version") != self.version:
            notes.append(("reply_success", "Updated and back online", f"Now on **{self.version}**. {offline}".strip()))
        elif offline:
            notes.append(("reply_success", "Back online", offline))
        since, told = last.get("no_music"), last.get("told", False)
        if self.music_works():
            if told:
                notes.append(("reply_success", "Music is working again", f"It was down for about {about(now - since)}."))
        else:
            since = since or now
            if not told and now - since >= AWAY * 60:
                told = True
                notes.append(("reply_error", "Music isn't working", "Everything else is fine. I'll post here when it's back."))
            saved.update(no_music=since, told=told)
        return notes, saved

    @tasks.loop(minutes=1)
    async def watch(self):
        if not self.online:
            return
        try:
            notes, saved = self.news(await asyncio.to_thread(remembered, self.root), int(time.time()))
            await asyncio.to_thread(remembered, self.root, saved)
            for emoji, title, text in notes:
                channel = self.bot.get_channel(self.channel) or await self.bot.fetch_channel(self.channel)
                await channel.send(embed=card(prefix(emoji, title, limit=256), text))
        except (discord.DiscordException, OSError, sqlite3.Error):
            log.warning("A status note couldn't be posted.")

    @watch.before_loop
    async def before_watch(self):
        await self.bot.wait_until_ready()
        self.online = True
