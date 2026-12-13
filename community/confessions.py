"""Anonymous confessions, posted as numbered cards from a form.

Off until a server sets a channel. Text only, no pings, and the word filter
applies. Nobody can look up an author: it's kept only so staff can block by
number, and is dropped after AUTHOR_DAYS or on profile deletion.
"""

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, field
from core.paths import RUNTIME
from core.theme import COMMUNITY
from database.configuration import Configuration

log = logging.getLogger(__name__)

OPEN_ID = "actualic:confess:open"
REPORT_ID = "actualic:confess:report"
AUTHOR_DAYS = 7
COOLDOWN = 300
MAX_LENGTH = 1500
BLOCK_DAYS = {"1": 1, "7": 7, "30": 30, "forever": None}


def settings_key(guild_id):
    return f"guild:{guild_id}"


def entry_key(guild_id, number):
    return f"entry:{guild_id}:{number}"


def blocked(cfg, user_id, now=None):
    until = (cfg.get("blocked") or {}).get(str(user_id), 0)
    return until is None or until > (now or time.time())


class ConfessionForm(discord.ui.Modal, title="Anonymous confession"):
    text = discord.ui.TextInput(label="Your confession", style=discord.TextStyle.paragraph,
                                min_length=3, max_length=MAX_LENGTH)

    def __init__(self, cog):
        super().__init__(timeout=600)
        self.cog = cog

    async def on_submit(self, interaction):
        await self.cog.submit(interaction, str(self.text.value))


class ReportForm(discord.ui.Modal, title="Report this confession"):
    reason = discord.ui.TextInput(label="What's wrong with it?", max_length=300)

    def __init__(self, cog, message):
        super().__init__(timeout=600)
        self.cog, self.message = cog, message

    async def on_submit(self, interaction):
        await self.cog.report(interaction, self.message, str(self.reason.value))


class ConfessionView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Confess", style=discord.ButtonStyle.primary, custom_id=OPEN_ID)
    async def confess(self, interaction, button):
        if self.cog.refusal(interaction) is None:
            await interaction.response.send_modal(ConfessionForm(self.cog))
        else:
            await interaction.response.send_message(self.cog.refusal(interaction), ephemeral=True)

    @discord.ui.button(label="Report", style=discord.ButtonStyle.secondary, custom_id=REPORT_ID)
    async def report(self, interaction, button):
        cfg = self.cog.settings(interaction.guild_id)
        if not cfg.get("reports"):
            await interaction.response.send_message("This server hasn't set up confession reports.", ephemeral=True)
            return
        await interaction.response.send_modal(ReportForm(self.cog, interaction.message))


class Confessions(commands.Cog, name="Confessions"):
    def __init__(self, bot, root=RUNTIME):
        self.bot = bot
        self.store = Configuration(root / "confessions.json")
        self.recent = {}

    async def cog_load(self):
        self.bot.add_view(ConfessionView(self))

    def settings(self, guild_id):
        return self.store.data.get(settings_key(guild_id)) or {}

    def refusal(self, interaction):
        """Why this member can't confess right now, or None."""
        if interaction.guild is None:
            return "Confessions only work in servers."
        cfg = self.settings(interaction.guild_id)
        if not cfg.get("channel"):
            return "Confessions are off in this server."
        if blocked(cfg, interaction.user.id):
            return "You can't send confessions in this server."
        # No entry means no cooldown: monotonic time can start near zero on a fresh machine.
        last = self.recent.get((interaction.guild_id, interaction.user.id))
        wait = 0 if last is None else last + COOLDOWN - time.monotonic()
        if wait > 0:
            return f"You can confess again in {int(wait // 60) + 1} minute{'s' if wait > 60 else ''}."
        return None

    def filtered(self, guild, channel, text):
        cog = self.bot.get_cog("BadWords")
        if cog is None:
            return False
        from security.badwords import find_match

        cfg = cog.config(guild.id)
        return bool(cfg.get("enabled") and find_match(cfg, text, channel_ids=(channel.id, channel.category_id)))

    async def submit(self, interaction, text):
        reason = self.refusal(interaction)
        if reason:
            await interaction.response.send_message(reason, ephemeral=True)
            return
        guild = interaction.guild
        cfg = self.settings(guild.id)
        channel = guild.get_channel(cfg["channel"])
        if channel is None or not channel.permissions_for(guild.me).send_messages:
            await interaction.response.send_message("Actualic can't post in the confessions channel.", ephemeral=True)
            return
        if self.filtered(guild, channel, text):
            await interaction.response.send_message("That confession contains a word this server doesn't allow.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        numbers = {}

        def allocate(current):
            current = dict(current or {})
            numbers["n"] = current.get("next", 1)
            current["next"] = numbers["n"] + 1
            return current

        await asyncio.to_thread(self.store.mutate, settings_key(guild.id), allocate)
        number = numbers["n"]
        embed = card(f"Confession #{number}", text, colour=COMMUNITY)
        embed.set_footer(text="Anonymous · press Confess to send your own")
        try:
            message = await channel.send(embed=embed, view=ConfessionView(self),
                                         allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.followup.send("Actualic couldn't post your confession.", ephemeral=True)
            return
        self.recent[(guild.id, interaction.user.id)] = time.monotonic()
        await asyncio.to_thread(self.store.put, entry_key(guild.id, number), {
            "guild": guild.id, "channel": channel.id, "message": message.id,
            "author": interaction.user.id, "created": time.time()})
        if cfg.get("threads") and channel.permissions_for(guild.me).create_public_threads:
            try:
                await message.create_thread(name=f"Confession #{number}", auto_archive_duration=1440)
            except discord.HTTPException:
                pass
        await interaction.followup.send(f"Posted anonymously as Confession #{number}.", ephemeral=True)

    async def report(self, interaction, message, reason):
        cfg = self.settings(interaction.guild_id)
        channel = interaction.guild.get_channel(cfg.get("reports") or 0)
        if channel is None:
            await interaction.response.send_message("This server hasn't set up confession reports.", ephemeral=True)
            return
        title = message.embeds[0].title if message.embeds else "A confession"
        embed = card(f"Report: {title}", f"[Jump to it]({message.jump_url})")
        field(embed, "Reason", reason[:1000], inline=False)
        field(embed, "Reported by", interaction.user.mention)
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await interaction.response.send_message("Actualic couldn't send the report.", ephemeral=True)
            return
        await interaction.response.send_message("Thanks, the staff have been told.", ephemeral=True)

    def forget_old_authors(self, now=None):
        """Drop author links older than AUTHOR_DAYS (runs in a thread)."""
        cutoff = (now or time.time()) - AUTHOR_DAYS * 86400
        for key, record in list(self.store.data.items()):
            if key.startswith("entry:") and record.get("author") and record["created"] < cutoff:
                self.store.patch(key, {"author": None})

    @tasks.loop(hours=1)
    async def expire_authors(self):
        await asyncio.to_thread(self.forget_old_authors)

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.expire_authors.is_running():
            self.expire_authors.start()

    async def cog_unload(self):
        self.expire_authors.cancel()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        def purge():
            for key in list(self.store.data):
                if key == settings_key(guild.id) or key.startswith(f"entry:{guild.id}:"):
                    self.store.remove(key)

        await asyncio.to_thread(purge)


    async def can_manage(self, ctx):
        member = await ctx.guild.fetch_member(ctx.author.id)
        if ctx.guild.owner_id != member.id and not member.guild_permissions.manage_guild:
            raise commands.MissingPermissions(["manage_guild"])

    def entry(self, guild_id, number):
        number = number.lstrip("#")
        record = self.store.data.get(entry_key(guild_id, number)) if number.isdigit() else None
        if record is None:
            raise UsageError("No confession with that number in this server.")
        return number, record

    @commands.group(name="confessions", aliases=["confession"], invoke_without_command=True,
                    case_insensitive=True, help="Anonymous confessions. Staff: channel, reports, threads, block, unblock, delete.")
    @commands.guild_only()
    async def confessions(self, ctx):
        cfg = self.settings(ctx.guild.id)
        channel = ctx.guild.get_channel(cfg.get("channel") or 0)
        embed = card("Confessions", "Members press **Confess** in the confessions channel to post anonymously. "
                     f"Nobody can see who wrote one; the link used for blocking is deleted after {AUTHOR_DAYS} days.")
        field(embed, "Channel", channel.mention if channel else f"Off · `{ctx.clean_prefix}confessions channel #channel`")
        reports = ctx.guild.get_channel(cfg.get("reports") or 0)
        field(embed, "Reports", reports.mention if reports else "Off")
        field(embed, "Threads", "On" if cfg.get("threads") else "Off")
        field(embed, "Posted", f"{cfg.get('next', 1) - 1:,}")
        embed.set_footer(text=f"{ctx.clean_prefix}confessions channel · reports · threads · block · unblock · delete")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @confessions.command(name="channel", help="Manage Server: turn confessions on in a channel, or off.")
    @commands.guild_only()
    async def set_channel(self, ctx, *, channel: str):
        await self.can_manage(ctx)
        if channel.casefold() == "off":
            await asyncio.to_thread(self.store.patch, settings_key(ctx.guild.id), {"channel": None})
            await ctx.send("Confessions are off.")
            return
        target = await TextChannelReference().convert(ctx, channel)
        perms = target.permissions_for(ctx.guild.me)
        if not (perms.send_messages and perms.embed_links):
            raise UsageError(f"Actualic needs Send Messages and Embed Links in {target.mention}.")
        await asyncio.to_thread(self.store.patch, settings_key(ctx.guild.id), {"channel": target.id})
        embed = card("Confessions", "Press **Confess** to post anonymously. Be kind; the server's rules still apply.",
                     colour=COMMUNITY)
        await target.send(embed=embed, view=ConfessionView(self))
        await ctx.send(f"Confessions are on in {target.mention}.")

    @confessions.command(name="reports", help="Manage Server: where reported confessions go, or off.")
    @commands.guild_only()
    async def set_reports(self, ctx, *, channel: str):
        await self.can_manage(ctx)
        target = None if channel.casefold() == "off" else await TextChannelReference().convert(ctx, channel)
        await asyncio.to_thread(self.store.patch, settings_key(ctx.guild.id), {"reports": target and target.id})
        await ctx.send(f"Reports go to {target.mention}." if target else "Confession reports are off.")

    @confessions.command(name="threads", help="Manage Server: open a thread under each confession (on or off).")
    @commands.guild_only()
    async def set_threads(self, ctx, state: bool):
        await self.can_manage(ctx)
        await asyncio.to_thread(self.store.patch, settings_key(ctx.guild.id), {"threads": state})
        await ctx.send(f"Confession threads are {'on' if state else 'off'}.")

    @confessions.command(name="block", help="Manage Server: block a confession's author without revealing them. Days: 1, 7, 30 or forever.")
    @commands.guild_only()
    async def block(self, ctx, number: str, days: str = "forever"):
        await self.can_manage(ctx)
        number, record = self.entry(ctx.guild.id, number)
        if days.casefold() not in BLOCK_DAYS:
            raise UsageError("Block for 1, 7, 30 days or forever.")
        if not record.get("author"):
            raise UsageError(f"Confession #{number} is over {AUTHOR_DAYS} days old, so its author is no longer stored.")
        span = BLOCK_DAYS[days.casefold()]
        until = None if span is None else time.time() + span * 86400

        def change(current):
            current = dict(current or {})
            current["blocked"] = dict(current.get("blocked") or {}, **{str(record["author"]): until})
            current.setdefault("blocked_by_number", {})[number] = str(record["author"])
            return current

        await asyncio.to_thread(self.store.mutate, settings_key(ctx.guild.id), change)
        await ctx.send(f"The author of Confession #{number} is blocked "
                       + ("for good." if until is None else f"until <t:{int(until)}:f>."))

    @confessions.command(name="unblock", help="Manage Server: unblock the author of a confession number.")
    @commands.guild_only()
    async def unblock(self, ctx, number: str):
        await self.can_manage(ctx)
        number = number.lstrip("#")
        result = {}

        def change(current):
            current = dict(current or {})
            by_number = dict(current.get("blocked_by_number") or {})
            author = by_number.pop(number, None)
            result["found"] = author is not None
            current["blocked_by_number"] = by_number
            if author:
                current["blocked"] = {k: v for k, v in (current.get("blocked") or {}).items() if k != author}
            return current

        await asyncio.to_thread(self.store.mutate, settings_key(ctx.guild.id), change)
        await ctx.send(f"Unblocked the author of Confession #{number}." if result["found"]
                       else f"Nobody was blocked through Confession #{number}.")

    @confessions.command(name="delete", help="Manage Server: delete a confession's message.")
    @commands.guild_only()
    async def delete(self, ctx, number: str):
        await self.can_manage(ctx)
        number, record = self.entry(ctx.guild.id, number)
        channel = ctx.guild.get_channel(record["channel"])
        try:
            if channel:
                await channel.get_partial_message(record["message"]).delete()
        except discord.HTTPException:
            pass
        await asyncio.to_thread(self.store.patch, entry_key(ctx.guild.id, number), {"message": None, "deleted": True})
        await ctx.send(f"Deleted Confession #{number}.")
