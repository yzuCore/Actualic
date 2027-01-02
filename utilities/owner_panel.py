import asyncio
import base64
from collections import deque
from datetime import datetime
from functools import lru_cache
import io
import json
import logging
import math
from pathlib import Path
import re
import time
from types import SimpleNamespace

import aiohttp
import discord
from discord.ext import commands

from citrus import engine
from core import metrics, own_commands, supervisor, theme
from core.command_ui import OwnedView, clipped, safe
from core.diagnostic_events import MARKER, describe_event, parse_event
from core.paths import ROOT
from management.maintenance import LABELS as MAINTENANCE_LABELS
from utilities import owner_query

log = logging.getLogger("actualic.owner_panel")
EYES = Path(__file__).with_name("owner-eye.json")
NO_ICON = "https://cdn.discordapp.com/embed/avatars/0.png"
REPOSITORY = "https://github.com/yzuCore/Actualic"
CHANGELOG = "https://actualic.net/changelog"
AGENT = "ActualicBot (+https://actualic.net)"
SHOWN_SERVERS = 5
TEXT_LIMIT = 3900
INVITE_SECONDS = 3600
NOTES_AN_HOUR = 20
SLOW_MS = 500
COLOURS = {"calm": theme.PRIMARY, "alert": theme.ERROR, "maintenance": theme.WARNING, "reading": 0x4FD6E8,
           "welcome": 0xFF8AD8, "sad": 0x6F87F0}
PAGES = {
    "overview": ("Overview", "How everything is doing", "👁️"), "servers": ("Servers", "Icons, details and invite links", "🌐"),
    "health": ("Health", "Speed, memory, jobs and errors", "🩺"), "updates": ("Updates", "What's new in this version", "📰"),
    "announce": ("Announce", "Post in every server", "📣"), "query": ("Query", "Ask about servers, commands and jobs", "🔎"),
    "citrus": ("Citrus", "Run a Lua script safely", "🍊"),
}


@lru_cache(maxsize=1)
def eyes():
    try:
        return {name: base64.b64decode(data) for name, data in json.loads(EYES.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}


async def eye_file(mood):
    data = (await asyncio.to_thread(eyes)).get(mood)
    return discord.File(io.BytesIO(data), f"eye-{mood}.gif", description=f"Actualic's eye, looking {mood}") if data else None


def eye_picture(mood):
    return discord.ui.MediaGallery(discord.MediaGalleryItem(f"attachment://eye-{mood}.gif"))


def ago(when, style="R"):
    return discord.utils.format_dt(when, style) if when else "unknown"


def lasted(seconds):
    days, rest = divmod(int(seconds), 86400)
    hours, rest = divmod(rest, 3600)
    parts = [(days, "d"), (hours, "h"), (rest // 60, "m")]
    return " ".join(f"{count}{unit}" for count, unit in parts if count) or "under a minute"


def bar(share, size=12):
    filled = max(0, min(size, round(share * size)))
    return "▰" * filled + "▱" * (size - filled)


def release_notes():
    try:
        return json.loads((ROOT / "config/release_notes.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}


_releases = {"at": -math.inf, "found": []}


async def releases():
    if time.monotonic() - _releases["at"] < 600:
        return _releases["found"]
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": AGENT}, timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get("https://api.github.com/repos/yzuCore/Actualic/releases?per_page=10") as answer:
                answer.raise_for_status()
                found = await answer.json()
        rows = [(item["published_at"], item["tag_name"].removeprefix("v"), (item["body"] or "").strip().partition("\n")[0])
                for item in found if not item["draft"]]
    except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
        rows = _releases["found"]
    _releases.update(at=time.monotonic(), found=sorted(rows, reverse=True)[:5])
    return _releases["found"]


def recent_errors():
    from management.console import recent_logs

    found = []
    for line in recent_logs("errors"):
        try:
            day, clock, level, text = line.split(maxsplit=3)
            when = datetime.fromisoformat(f"{day} {clock.replace(',', '.')}").astimezone()
        except ValueError:
            continue
        if time.time() - when.timestamp() < 3600:
            event = parse_event(text) if text.startswith(MARKER) else None
            found.append((when, describe_event(event) if event else text))
    return found


def readings():
    import psutil

    try:
        process = psutil.Process()
        cpu, memory, started = process.cpu_percent(0.15), process.memory_info().rss, process.create_time()
        whole = psutil.virtual_memory().total
    except (OSError, psutil.Error):
        cpu = memory = started = whole = None
    try:
        errors = recent_errors()
    except OSError:
        errors = []
    return SimpleNamespace(cpu=cpu, memory=memory, started=started, whole=whole, errors=errors)


def music_state(bot):
    audio = getattr(bot, "audio", None)
    if audio is None:
        return "Off", True
    working = bool(audio.node_manager.available_nodes)
    return ("Connected" if working else "Can't be reached"), working


def latency(bot):
    return round(bot.latency * 1000) if math.isfinite(bot.latency) else None


def stopped_jobs(bot):
    return [supervisor.job_name(loop) for loop in supervisor.repeating_jobs(bot) if loop.failed()]


def server_section(guild, text):
    return discord.ui.Section(discord.ui.TextDisplay(text),
                              accessory=discord.ui.Thumbnail(guild.icon.url if guild.icon else NO_ICON))


def server_facts(bot, guild):
    from community.onboarding import guild_prefix

    row = owner_query.server_row(guild)
    me = guild.me
    modes = bot.protection.config(guild.id) if getattr(bot, "protection", None) else {}
    marks = [name for flag, name in (("PARTNERED", "Partnered"), ("VERIFIED", "Verified"), ("COMMUNITY", "Community"),
                                     ("DISCOVERABLE", "In Discovery")) if flag in guild.features]
    return [
        f"**{row['members']:,}** members · {row['people']:,} people and {row['bots']:,} bots seen",
        f"**{row['channels']}** channels · **{row['roles']}** roles · **{row['boosts']}** boosts (level {row['level']})",
        f"Owned by <@{guild.owner_id}> · made {ago(guild.created_at)}",
        f"Actualic joined {ago(me.joined_at if me else None)} · prefix `{guild_prefix(bot, guild)}` · "
        + ("administrator" if row["admin"] else "not an administrator"),
        f"Anti-nuke {modes.get('antinuke', 'off')} · automod {modes.get('automod', 'off')}"
        + (" · in voice now" if row["voice"] else ""),
        *([" · ".join(marks)] if marks else []),
    ]


async def invite_link(guild):
    if guild.vanity_url_code:
        return f"https://discord.gg/{guild.vanity_url_code}", "The server's own link."
    for channel in filter(None, (guild.rules_channel, guild.system_channel, *guild.text_channels)):
        allowed = channel.permissions_for(guild.me)
        if allowed.view_channel and allowed.create_instant_invite:
            invite = await channel.create_invite(max_age=INVITE_SECONDS, max_uses=1, unique=True,
                                                 reason="One-use invite for the bot's owner")
            return invite.url, "Works once, for an hour. The server's audit log shows it."
    return None, "Actualic isn't allowed to make invites there."


async def send_invite(interaction, guild):
    await interaction.response.defer(ephemeral=True, thinking=True)
    if guild is None:
        words = "Actualic isn't in that server any more."
    else:
        try:
            link, about = await invite_link(guild)
            words = f"**{safe(guild.name, 100)}** · {link}\n-# {about}" if link else about
        except discord.HTTPException:
            words = "Discord didn't make the invite. Try again in a moment."
    await interaction.followup.send(words, ephemeral=True, suppress_embeds=True)


async def announce(bot, text):
    from community.server_setup import welcome_channel

    embed = discord.Embed(title="Staff announcement", description=text, color=theme.ACCENT)
    delivered = 0
    for guild in list(bot.guilds):
        channel = welcome_channel(guild)
        if channel is None:
            continue
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            delivered += 1
        except discord.HTTPException:
            continue
    return delivered


def script_context(bot, user, text, tables):
    return {
        "args": engine.split_words(text), "text": text, "prefix": "", "data": tables,
        "author": {"id": str(user.id), "name": user.name, "display_name": user.display_name, "mention": user.mention},
        "server": {"id": "0", "name": "Owner panel", "member_count": 0, "owner": {}},
        "channel": {"id": "0", "name": "owner-panel"},
        "bot": {"version": str(release_notes().get("version", "")), "latency_ms": latency(bot) or 0, "servers": len(bot.guilds),
                "maintenance": bool(bot.feature_state.data.get("maintenance"))},
    }


def run_script(source, context):
    if re.search(r"^\s*command\s*[{(]", source, re.MULTILINE):
        found = engine.load_script(source, "panel.lua")
        if not found:
            raise engine.ScriptError("The script doesn't define a command.")
        return engine.run_command(source, "panel.lua", found[0].name, context)
    wrapped = ('command{name="panel",run=function(ctx) local data=ctx.data; local function lines() ' + source
               + '\nend local answer=lines() if answer~=nil then ctx:reply(tostring(answer)) end end}')
    return engine.run_command(wrapped, "panel.lua", "panel", context)


def reply_text(reply):
    if reply.get("kind") != "embed":
        return str(reply.get("text") or "")
    lines = [f"### {reply['title']}" if reply.get("title") else "", str(reply.get("description") or "")]
    lines += [f"**{item.get('name', '')}**\n{item.get('value', '')}" for item in reply.get("fields") or []]
    lines.append(f"-# {reply['footer']}" if reply.get("footer") else "")
    return "\n".join(line for line in lines if line)


class Box(discord.ui.Modal):
    def __init__(self, panel, title, label, then, *, limit=4000, long=True, value="", placeholder=None):
        super().__init__(title=title, timeout=900)
        self.panel, self.then = panel, then
        self.typed = discord.ui.TextInput(label=label, max_length=limit, default=value or None, placeholder=placeholder,
                                          style=discord.TextStyle.paragraph if long else discord.TextStyle.short)
        self.add_item(self.typed)

    async def on_submit(self, interaction):
        if await self.panel.interaction_check(interaction):
            await self.then(interaction, self.typed.value)


class OwnerLayout(discord.ui.LayoutView):
    def __init__(self, bot, owner, *, ctx=None, timeout=900):
        super().__init__(timeout=timeout)
        self.bot, self.owner, self.message = bot, owner, None
        self.ctx = ctx or SimpleNamespace(command=SimpleNamespace(name="panel", qualified_name="panel"), author=owner)

    async def interaction_check(self, interaction):
        allowed = interaction.user.id == self.owner.id and await self.bot.is_owner(interaction.user)
        if not allowed:
            await interaction.response.send_message("You cannot use this control.", ephemeral=True)
        return allowed

    async def on_error(self, interaction, error, item):
        await OwnedView.on_error(self, interaction, error, item)

    def button(self, label, press, *, style=discord.ButtonStyle.secondary, emoji=None, disabled=False):
        button = discord.ui.Button(label=clipped(label, 80), style=style, emoji=emoji, disabled=disabled)
        button.callback = press
        return button

    def fill(self, mood, parts, rows=()):
        self.clear_items()
        items, left = [], TEXT_LIMIT
        for number, part in enumerate(parts):
            held = part.children[0] if isinstance(part, discord.ui.Section) else part
            if isinstance(held, discord.ui.TextDisplay):
                if left < 40:
                    break
                held.content = clipped(held.content, left)
                left -= len(held.content)
            if number and not (isinstance(part, discord.ui.Section) and isinstance(parts[number - 1], discord.ui.Section)):
                items.append(discord.ui.Separator())
            items.append(part)
        picture = [eye_picture(mood)] if mood in eyes() else []
        self.add_item(discord.ui.Container(*picture, *items, *([discord.ui.Separator()] if rows else []),
                                           *(discord.ui.ActionRow(*row) for row in rows), accent_colour=COLOURS[mood]))


class OwnerPanel(OwnerLayout):
    def __init__(self, bot, owner, *, ctx=None):
        super().__init__(bot, owner, ctx=ctx)
        self.page, self.place, self.server, self.note_page = "overview", 0, None, 0
        self.draft, self.said, self.upset, self.seen = "", "", False, None
        self.question, self.script, self.news = "", "", []
        self.drawing = asyncio.Lock()

    def trouble(self):
        found = [] if self.bot.is_ready() and latency(self.bot) is not None else ["Discord isn't connected"]
        if not music_state(self.bot)[1]:
            found.append("Music can't be reached")
        found += [f"{name} stopped" for name in stopped_jobs(self.bot)[:3]]
        delay = metrics.snapshot().get("loop_delay", {})
        if delay.get("p95_ms", 0) > SLOW_MS:
            found.append(f"The bot is running slowly ({delay['p95_ms']:.0f} ms behind)")
        if self.seen and self.seen.errors:
            found.append(f"{len(self.seen.errors)} error{'s' * (len(self.seen.errors) != 1)} in the last hour")
        return found

    def mood(self):
        if self.upset:
            return "alert"
        if self.page in ("overview", "health"):
            if self.bot.feature_state.data.get("maintenance"):
                return "maintenance"
            return "alert" if self.trouble() else "calm"
        return {"servers": "calm", "server": "welcome", "announce": "calm"}.get(self.page, "reading")

    def text(self, *lines):
        return discord.ui.TextDisplay("\n".join(line for line in lines if line))

    def overview_page(self):
        bot, seen, trouble = self.bot, self.seen, self.trouble()
        people = sum(guild.member_count or 0 for guild in bot.guilds)
        reason = bot.feature_state.maintenance_reason
        music, _ = music_state(bot)
        playing = sum(guild.voice_client is not None for guild in bot.guilds)
        say = "Maintenance is on, so commands are paused." if reason else (
            "Something needs a look." if trouble else "All quiet. Everything is working.")
        lag = latency(bot)
        yield discord.ui.Section(
            self.text("## Actualic owner panel", f"**{say}**", *(f"• {safe(line, 150)}" for line in trouble),
                      f"-# Version {safe(release_notes().get('version', 'unknown'), 40)} · checked "
                      f"{ago(discord.utils.utcnow())}"),
            accessory=discord.ui.Thumbnail(bot.user.display_avatar.url if bot.user else NO_ICON))
        yield self.text(f"🌐 **{len(bot.guilds):,}** servers · **{people:,}** members",
                        f"🎵 Music {music[0].lower() + music[1:]} · playing in **{playing}**",
                        f"⚡ Discord **{f'{lag} ms' if lag is not None else 'connecting'}** · dashboard "
                        f"{'on' if getattr(bot, 'dashboard_runner', None) else 'off'}",
                        f"⏱️ Up for **{lasted(time.time() - seen.started)}**" if seen and seen.started else "")
        newest = sorted((guild for guild in bot.guilds if guild.me and guild.me.joined_at),
                        key=lambda guild: guild.me.joined_at, reverse=True)[:3]
        if newest:
            yield self.text("### Newest servers", *(f"{safe(guild.name, 60)} · {guild.member_count or 0:,} members · "
                                                    f"{ago(guild.me.joined_at)}" for guild in newest))
        notes = bot.feature_state.data.get("server_notes", True)
        yield self.text(f"-# Maintenance {'on · ' + MAINTENANCE_LABELS.get(reason, 'reason unavailable') if reason else 'off'} · "
                        f"new server notes {'on' if notes else 'off'}")

    def ordered(self):
        return sorted((guild for guild in self.bot.guilds if not guild.unavailable),
                      key=lambda guild: (-(guild.member_count or 0), guild.name.casefold()))

    def servers_page(self):
        guilds = self.ordered()
        pages = max(1, math.ceil(len(guilds) / SHOWN_SERVERS))
        self.place = max(0, min(self.place, pages - 1))
        yield self.text("## Servers", f"**{len(guilds):,}** servers, largest first · page {self.place + 1} of {pages}")
        for guild in guilds[self.place * SHOWN_SERVERS:][:SHOWN_SERVERS]:
            yield server_section(guild, f"**{safe(guild.name, 70)}**\n{guild.member_count or 0:,} members · joined "
                                        f"{ago(guild.me.joined_at if guild.me else None)}\n-# `{guild.id}`")

    def server_page(self):
        guild = self.bot.get_guild(self.server)
        if guild is None:
            yield self.text("## Server", "Actualic isn't in that server any more.")
            return
        yield server_section(guild, f"## {safe(guild.name, 90)}\n-# `{guild.id}`"
                                    + (f"\n{safe(guild.description, 200)}" if guild.description else ""))
        yield self.text(*server_facts(self.bot, guild))
        if guild.banner:
            yield discord.ui.MediaGallery(discord.MediaGalleryItem(guild.banner.with_size(1024).url))

    def health_page(self):
        seen, measured, trouble = self.seen, metrics.snapshot(), self.trouble()
        yield self.text("## Health", *(f"• {safe(line, 150)}" for line in trouble) if trouble else ["Nothing is wrong."])
        if seen and seen.memory:
            peak = measured["memory"].get("peak")
            yield self.text(f"**Processor** {bar(min(1, seen.cpu / 100))} {seen.cpu:.0f}%",
                            f"**Memory** {bar(seen.memory / seen.whole)} {seen.memory / 1048576:,.0f} MB of "
                            f"{seen.whole / 1048576:,.0f} MB" + (f" · highest {peak / 1048576:,.0f} MB" if peak else ""))
        else:
            yield self.text("**Processor and memory** Unavailable")
        names = {"command": "Commands", "first_reply": "First reply", "sqlite": "Database", "loop_delay": "Bot delay"}
        speeds = [f"**{label}** {measured[name].get('recent_p95_ms', measured[name]['p95_ms']):,.0f} ms · slowest "
                  f"{measured[name].get('recent_max_ms', measured[name]['max_ms']):,.0f} ms"
                  for name, label in names.items() if name in measured]
        if speeds:
            yield self.text("### Speed", *speeds, "-# 19 in 20 are at least this quick.")
        jobs = list(supervisor.repeating_jobs(self.bot))
        errors = seen.errors[-4:] if seen else []
        yield self.text(f"### Jobs and errors\n**{sum(job.is_running() for job in jobs)}** of {len(jobs)} repeating jobs running",
                        *(f"{ago(when)} {safe(line, 160)}" for when, line in reversed(errors)),
                        "" if errors else "No errors in the last hour.")

    def updates_page(self):
        notes = release_notes()
        yield self.text(f"## {safe(notes.get('title', 'Release notes unavailable'), 200)}",
                        f"-# Version {safe(notes.get('version', 'unknown'), 40)}", clipped(notes.get("description") or "", 500))
        sections = notes.get("sections") or []
        pages = max(1, math.ceil(len(sections) / 4))
        self.note_page = max(0, min(self.note_page, pages - 1))
        shown = sections[self.note_page * 4:][:4]
        if shown:
            yield self.text(*(f"**{item['name']}**\n{clipped(item['value'], 450)}" for item in shown),
                            f"-# Page {self.note_page + 1} of {pages}" if pages > 1 else "")
        if self.news:
            yield self.text("### Recent updates", *(
                f"[{version}]({REPOSITORY}/releases/tag/v{version}) {ago(datetime.fromisoformat(when))}\n-# {clipped(about, 130)}"
                for when, version, about in self.news[:4]))

    def announce_page(self):
        yield self.text("## Announce", self.said or f"Posts one message in each of your **{len(self.bot.guilds)}** servers. "
                        "You see it first, and nothing is sent until you press Send.")
        if self.draft:
            yield self.text("### Preview", clipped(self.draft, 3000))

    def query_page(self):
        yield self.text("## Query",
                        "Ask about the bot in a line. It only reads, and it can't see messages or members' saved data.")
        if self.said:
            yield self.text(f"`{self.question.replace('`', '')}`", self.said)
        else:
            yield self.text("### Try", "```\n" + "\n".join(owner_query.EXAMPLES) + "\n```", *(
                f"**{name}** {', '.join(columns)}" for name, columns in owner_query.TABLES.items()))

    def citrus_page(self):
        yield self.text("## 🍊 Citrus", "Runs a Lua script once, in Citrus's sandbox. It can't reach files, the internet, the "
                        "token or your settings, and it's stopped after two seconds." if engine.available() else
                        "Lua isn't installed on this bot, so scripts can't run. Install `config/requirements-citrus.txt`.")
        if self.said:
            yield self.text(self.said)
        elif engine.available():
            yield self.text("### Try", "```lua\nreturn #data.servers\n```", "```lua\nlocal big = data.servers[1]\n"
                            "for _, s in ipairs(data.servers) do\n  if s.members > big.members then big = s end\nend\n"
                            "ctx:reply(big.name .. \" is the largest\")\n```",
                            f"-# `data` has {', '.join(owner_query.TABLES)}. `ctx.bot` has the version and ping.")
        cog = self.bot.get_cog("Citrus")
        if cog and cog.scripts:
            yield self.text(f"-# {len(cog.scripts)} script commands are loaded in servers: "
                            + clipped(", ".join(sorted(cog.scripts)), 200))

    def pager(self, page, pages, turn):
        async def back(interaction):
            turn(-1)
            await self.redraw(interaction)

        async def forward(interaction):
            turn(1)
            await self.redraw(interaction)

        return [self.button("Previous", back, disabled=page <= 0), self.button("Next", forward, disabled=page >= pages - 1)]

    def server_picker(self):
        guilds = self.ordered()[self.place * SHOWN_SERVERS:][:SHOWN_SERVERS]
        menu = discord.ui.Select(placeholder="Open a server", options=[
            discord.SelectOption(label=clipped(guild.name, 100), value=str(guild.id)) for guild in guilds])

        async def choose(interaction):
            self.page, self.server = "server", int(menu.values[0])
            await self.redraw(interaction)

        menu.callback = choose
        return menu

    def navigation(self):
        here = "servers" if self.page == "server" else self.page
        menu = discord.ui.Select(placeholder="Go to", options=[
            discord.SelectOption(label=label, description=about, value=name, emoji=emoji, default=name == here)
            for name, (label, about, emoji) in PAGES.items()])

        async def choose(interaction):
            self.page, self.said = menu.values[0], ""
            await self.redraw(interaction)

        menu.callback = choose
        return menu

    def turn_servers(self, by):
        self.place += by

    def turn_notes(self, by):
        self.note_page += by

    def controls(self):
        primary = discord.ButtonStyle.primary
        rows = []
        if self.page == "overview":
            notes = self.bot.feature_state.data.get("server_notes", True)
            on = self.bot.feature_state.data.get("maintenance")
            rows.append([self.button("End maintenance" if on else "Maintenance", self.toggle_maintenance,
                                     style=discord.ButtonStyle.success if on else discord.ButtonStyle.secondary),
                         self.button(f"New server notes: {'on' if notes else 'off'}", self.toggle_notes)])
        elif self.page == "servers":
            guilds = self.ordered()
            if guilds:
                rows.append([self.server_picker()])
                rows.append(self.pager(self.place, math.ceil(len(guilds) / SHOWN_SERVERS), self.turn_servers))
        elif self.page == "server":
            rows.append([self.button("Invite link", self.make_invite, style=primary,
                                     disabled=self.bot.get_guild(self.server) is None),
                         self.button("All servers", self.back_to_servers)])
        elif self.page == "updates":
            pages = math.ceil(len(release_notes().get("sections") or []) / 4)
            rows.append([*(self.pager(self.note_page, pages, self.turn_notes) if pages > 1 else []),
                         discord.ui.Button(label="Changelog", url=CHANGELOG),
                         discord.ui.Button(label="Releases", url=f"{REPOSITORY}/releases")])
        elif self.page == "announce":
            rows.append([self.button("Edit" if self.draft else "Write", self.write_announcement, style=primary)]
                        + ([self.button(f"Send to {len(self.bot.guilds)} servers", self.send_announcement,
                                        style=discord.ButtonStyle.danger),
                            self.button("Discard", self.discard_announcement)] if self.draft else []))
        elif self.page == "query":
            rows.append([self.button("Ask", self.ask_question, style=primary)])
        elif self.page == "citrus":
            rows.append([self.button("Write a script", self.write_script, style=primary, emoji="🍊",
                                     disabled=not engine.available())])
        rows.append([self.navigation()])
        rows.append([self.button("Refresh", self.redraw), self.button("Close", self.close, style=discord.ButtonStyle.danger)])
        return rows

    async def make_invite(self, interaction):
        await send_invite(interaction, self.bot.get_guild(self.server))

    async def back_to_servers(self, interaction):
        self.page = "servers"
        await self.redraw(interaction)

    async def toggle_maintenance(self, interaction):
        await interaction.response.defer()
        try:
            await self.bot.feature_state.set_maintenance()
        except (OSError, RuntimeError):
            await interaction.followup.send("Could not save maintenance mode; no change was applied.", ephemeral=True)
            return
        await self.redraw(interaction)

    async def toggle_notes(self, interaction):
        await interaction.response.defer()
        try:
            await self.bot.feature_state.set_server_notes()
        except (OSError, RuntimeError):
            await interaction.followup.send("Could not save that; no change was applied.", ephemeral=True)
            return
        await self.redraw(interaction)

    async def write_announcement(self, interaction):
        await interaction.response.send_modal(Box(self, "Announcement", "What should every server see?", self.keep_draft,
                                                  value=self.draft))

    async def keep_draft(self, interaction, text):
        self.draft, self.said = text.strip(), ""
        await self.redraw(interaction)

    async def discard_announcement(self, interaction):
        self.draft = self.said = ""
        await self.redraw(interaction)

    async def send_announcement(self, interaction):
        text, self.draft = self.draft, ""
        if not text:
            await self.redraw(interaction)
            return
        self.said = "Sending…"
        await self.redraw(interaction)
        delivered = await announce(self.bot, text)
        self.said = f"Delivered to {delivered} of {len(self.bot.guilds)} servers."
        await self.redraw(interaction)

    async def ask_question(self, interaction):
        await interaction.response.send_modal(Box(self, "Query", "Your question", self.answer_question, long=False,
                                                  limit=owner_query.MAX_QUERY, value=self.question,
                                                  placeholder=owner_query.EXAMPLES[0]))

    async def answer_question(self, interaction, text):
        self.question = " ".join(text.split())
        try:
            total, table = owner_query.ask(self.question, owner_query.snapshot(self.bot))
            self.said = f"**{total:,}** found" + (f"\n```\n{clipped(table, 3000)}\n```" if table else "")
        except owner_query.QueryError as error:
            self.said, self.upset = str(error), True
        await self.redraw(interaction)

    async def write_script(self, interaction):
        await interaction.response.send_modal(Box(self, "Citrus script", "Lua", self.run_typed, value=self.script,
                                                  placeholder="return #data.servers"))

    async def run_typed(self, interaction, source):
        self.script = source
        await interaction.response.defer()
        context = script_context(self.bot, self.owner, "", owner_query.snapshot(self.bot))
        try:
            result = await asyncio.to_thread(run_script, source, context)
        except engine.ScriptError as error:
            self.upset, self.said = True, f"### It hit a problem\n```\n{str(error).replace('`', 'ˋ')[:1500]}\n```"
        else:
            said = [reply_text(reply) for reply in result.replies if isinstance(reply, dict)]
            if result.logs:
                printed = "\n".join(str(line) for line in result.logs).replace("`", "ˋ")
                said.append(f"**Printed**\n```\n{clipped(printed, 900)}\n```")
            self.said = "### Result\n" + (clipped("\n".join(said), 2600) if said else "It ran, and didn't answer anything.")
        await self.redraw(interaction)

    def rebuild(self):
        parts = list(getattr(self, f"{self.page}_page")())
        self.shown = self.mood()
        self.fill(self.shown, parts, self.controls())

    async def prepare(self):
        if self.page in ("overview", "health"):
            self.seen = await asyncio.to_thread(readings)
        elif self.page == "updates":
            self.news = await releases()
        await asyncio.to_thread(eyes)
        self.rebuild()
        self.upset = False
        return await eye_file(self.shown)

    async def redraw(self, interaction):
        if not interaction.response.is_done():
            await interaction.response.defer()
        async with self.drawing:
            picture = await self.prepare()
            await interaction.edit_original_response(view=self, attachments=[picture] if picture else [],
                                                     allowed_mentions=discord.AllowedMentions.none())

    def finish(self, words):
        self.stop()
        self.fill("sad", [self.text("## Actualic owner panel", words)])

    async def close(self, interaction):
        await interaction.response.defer()
        async with self.drawing:
            self.finish("Closed.")
            picture = await eye_file("sad")
            await interaction.edit_original_response(view=self, attachments=[picture] if picture else [])

    async def on_timeout(self):
        if self.message:
            self.finish("Closed after 15 quiet minutes. Open it again with the panel command.")
            picture = await eye_file("sad")
            try:
                await self.message.edit(view=self, attachments=[picture] if picture else [])
            except discord.HTTPException:
                pass


async def owners(bot):
    await bot.is_owner(discord.Object(0))
    found = [bot.owner_id] if bot.owner_id else sorted(bot.owner_ids or ())
    return [bot.get_user(key) or await bot.fetch_user(key) for key in found[:5]]


@commands.command(hidden=True)
@commands.is_owner()
async def panel(ctx):
    if ctx.guild:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
    owner = (await owners(ctx.bot))[0] if own_commands.as_owner(ctx.author) else ctx.author
    view = OwnerPanel(ctx.bot, owner, ctx=ctx)
    picture = await view.prepare()
    try:
        view.message = await owner.send(view=view, allowed_mentions=discord.AllowedMentions.none(),
                                             **({"file": picture} if picture else {}))
    except discord.Forbidden:
        view.stop()
        await ctx.send("I couldn’t DM you. Enable DMs and try again.", **({"delete_after": 15} if ctx.guild else {}))


class ServerNote(OwnerLayout):
    def __init__(self, bot, owner, guild, *, joined):
        super().__init__(bot, owner, timeout=86400)
        self.guild_id, count = guild.id, len(bot.guilds)
        title = "New server" if joined else "Actualic was removed"
        heading = server_section(guild, f"## {title}\n**{safe(guild.name, 90)}**\n-# `{guild.id}`")
        if joined:
            facts = server_facts(bot, guild)
        else:
            stayed = guild.me.joined_at if guild.me else None
            facts = [f"**{guild.member_count or 0:,}** members", f"Joined {ago(stayed)}" if stayed else "",
                     "Its settings are kept for 90 days."]
        words = discord.ui.TextDisplay("\n".join(filter(None, [*facts, f"-# Actualic is in {count:,} servers now."])))
        invite = [self.button("Invite link", self.make_invite, style=discord.ButtonStyle.primary)] if joined else []
        self.fill("welcome" if joined else "sad", [heading, words], [[*invite, self.button("Stop these notes", self.stop_notes)]])

    async def make_invite(self, interaction):
        await send_invite(interaction, self.bot.get_guild(self.guild_id))

    async def stop_notes(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.bot.feature_state.set_server_notes(False)
        await interaction.followup.send("New server notes are off. The panel turns them back on.", ephemeral=True)


class ServerNotes(commands.Cog):
    def __init__(self, bot):
        self.bot, self.sent = bot, deque(maxlen=NOTES_AN_HOUR)

    def allowed(self):
        now = time.monotonic()
        if len(self.sent) == NOTES_AN_HOUR and now - self.sent[0] < 3600:
            return False
        self.sent.append(now)
        return True

    async def tell(self, guild, joined):
        if not self.bot.feature_state.data.get("server_notes", True) or not self.allowed():
            return
        try:
            await asyncio.to_thread(eyes)
            for owner in await owners(self.bot):
                view = ServerNote(self.bot, owner, guild, joined=joined)
                picture = await eye_file("welcome" if joined else "sad")
                await owner.send(view=view, allowed_mentions=discord.AllowedMentions.none(),
                                 **({"file": picture} if picture else {}))
        except discord.HTTPException:
            log.info("A new server note couldn't be sent.")

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        await self.tell(guild, True)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await self.tell(guild, False)
