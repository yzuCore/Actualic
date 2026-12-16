"""Giveaways with an Enter button, optional requirements and a draw that survives restarts.

Entries are saved per giveaway message. Staff need Manage Server, fetched fresh
from Discord before any change.
"""

import asyncio
import logging
import re
import secrets
import time

import discord
from discord.ext import commands, tasks

from core.application_emojis import icon, prefix
from core.command_input import RoleReference, duration_seconds
from core.command_ui import UsageError, card, field
from core.paths import RUNTIME
from core.theme import COMMUNITY, SUCCESS
from database.configuration import Configuration

log = logging.getLogger(__name__)

ENTER_ID = "actualic:giveaway:enter"
MIN_SECONDS, MAX_SECONDS = 60, 30 * 86400
MAX_WINNERS = 20
MAX_ACTIVE = 50  # Running giveaways per server.
MAX_ENTRIES = 20000
KEEP_ENDED = 7 * 86400  # Ended giveaways can be rerolled for a week.
ANNOUNCE_TRIES = 5  # Attempts in all at a winner announcement Discord refused, a minute or more apart.
REQUIREMENTS = ("role", "level", "age", "stay")


def message_id(text):
    """A message ID or link; the last number is the message."""
    numbers = re.findall(r"[0-9]{15,20}", text or "")
    if not numbers:
        raise UsageError("Use the giveaway's message ID or link.")
    return numbers[-1]


def requirement_text(record):
    parts = []
    if record.get("role"):
        parts.append(f"<@&{record['role']}> role")
    if record.get("level"):
        parts.append(f"level {record['level']}+")
    if record.get("age"):
        parts.append(f"account {record['age']}+ days old")
    if record.get("stay"):
        parts.append(f"in the server {record['stay']}+ days")
    return " · ".join(parts)


def unmet(record, member, level):
    """Why a member can't enter, or None. `level` is their current level."""
    now = time.time()
    if record.get("role") and not any(role.id == record["role"] for role in member.roles):
        return f"You need the <@&{record['role']}> role."
    if record.get("level") and level < record["level"]:
        return f"You need level {record['level']} (you're level {level})."
    if record.get("age") and now - member.created_at.timestamp() < record["age"] * 86400:
        return f"Your account needs to be at least {record['age']} days old."
    joined = getattr(member, "joined_at", None)
    if record.get("stay") and (joined is None or now - joined.timestamp() < record["stay"] * 86400):
        return f"You need to have been in the server for {record['stay']} days."
    return None


def draw(entrants, count, exclude=()):
    """Secure random winners, avoiding earlier winners while enough others remain."""
    pool = [member for member in entrants if member not in set(exclude)] or list(entrants)
    return secrets.SystemRandom().sample(pool, min(count, len(pool)))


def can_manage(member, channel):
    return member.guild.owner_id == member.id or channel.permissions_for(member).manage_guild


class GiveawayView(discord.ui.View):
    """One persistent view serves every giveaway message."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        self.enter.emoji = icon("starboard_star")

    @discord.ui.button(label="Enter", style=discord.ButtonStyle.success, custom_id=ENTER_ID)
    async def enter(self, interaction, button):
        await self.cog.toggle(interaction)


class Giveaways(commands.Cog, name="Giveaways"):
    def __init__(self, bot, root=RUNTIME):
        self.bot = bot
        self.root = root
        self.store = Configuration(root / "giveaways.json")
        self.locks = {}

    async def cog_load(self):
        self.bot.add_view(GiveawayView(self))

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.expire.is_running():
            self.expire.start()

    async def cog_unload(self):
        self.expire.cancel()

    def lock(self, key):
        return self.locks.setdefault(key, asyncio.Lock())

    async def level(self, guild_id, member_id):
        """Raises OSError if the database is busy, so a draw waits for the next try instead of dropping entrants."""
        from community.levels import member_xp

        return await asyncio.to_thread(member_xp, self.root, guild_id, member_id) // 100


    async def toggle(self, interaction):
        key = str(interaction.message.id)
        record = self.store.data.get(key)
        if record is None or record.get("ended"):
            await interaction.response.send_message("This giveaway has ended.", ephemeral=True)
            return
        member = interaction.user
        if member.bot:
            await interaction.response.send_message("Bots can't enter.", ephemeral=True)
            return
        if member.id not in record.get("entrants", ()):
            try:
                level = await self.level(record["guild"], member.id) if record.get("level") else 0
            except OSError:
                log.warning("A giveaway entry's level couldn't be checked.")
                await interaction.response.send_message("Your level couldn't be checked just now. Click Enter again.",
                                                        ephemeral=True)
                return
            reason = unmet(record, member, level)
            if reason:
                await interaction.response.send_message(reason, ephemeral=True)
                return
        result = {}

        def change(current):
            if current is None or current.get("ended"):
                result["state"] = "ended"
                return current
            entrants = list(current.get("entrants", []))
            if member.id in entrants:
                entrants.remove(member.id)
                result["state"] = "left"
            elif len(entrants) >= MAX_ENTRIES:
                result["state"] = "full"
                return current
            else:
                entrants.append(member.id)
                result["state"] = "entered"
            result["count"] = len(entrants)
            return dict(current, entrants=entrants)

        await asyncio.to_thread(self.store.mutate, key, change)
        text = {
            "ended": "This giveaway has ended.",
            "full": "This giveaway is full.",
            "entered": f"You're in! {result.get('count', 0):,} entries so far. Click again to leave.",
            "left": "You left the giveaway.",
        }[result["state"]]
        await interaction.response.send_message(text, ephemeral=True)


    def embed(self, record, winners=None):
        ended = record.get("ended")
        lines = [f"Hosted by <@{record['host']}>"]
        if ended:
            lines.append("Ended <t:%d:R>" % int(record["ends"]))
        else:
            lines.append(f"Ends <t:{int(record['ends'])}:R> (<t:{int(record['ends'])}:f>)")
        embed = card(record["prize"], "\n".join(lines), colour=SUCCESS if ended else COMMUNITY)
        field(embed, "Winners", str(record["winners"]))
        field(embed, "Entries", f"{len(record.get('entrants', ())):,}")
        if requirement_text(record):
            field(embed, "Requirements", requirement_text(record), inline=False)
        if ended:
            field(embed, "Won by", " ".join(f"<@{w}>" for w in (winners or [])) or "No eligible entries", inline=False)
        embed.set_footer(text="Giveaway" + (" · ended" if ended else " · click Enter to join"))
        return embed


    async def eligible(self, guild, record):
        found = []
        for member_id in record.get("entrants", ()):
            member = guild.get_member(member_id)
            if member is None or member.bot:
                continue  # Left the server.
            if unmet(record, member, await self.level(guild.id, member_id) if record.get("level") else 0):
                continue
            found.append(member_id)
        return found

    async def finish(self, key, *, count=None, reroll=False):
        """End (or reroll) a giveaway and announce the winners. Returns the winner IDs."""
        async with self.lock(key):
            record = self.store.data.get(key)
            if record is None or (record.get("ended") and not reroll) or (reroll and not record.get("ended")):
                return None
            guild = self.bot.get_guild(record["guild"])
            if guild is None:
                # Possibly a Discord outage. Give up only after a week.
                if time.time() - record["ends"] > KEEP_ENDED:
                    await asyncio.to_thread(self.store.remove, key)
                return None
            channel = guild.get_channel_or_thread(record["channel"])
            if channel is None:
                await asyncio.to_thread(self.store.remove, key)
                return None
            pool = await self.eligible(guild, record)
            winners = draw(pool, count or record["winners"], exclude=record.get("won", []) if reroll else ())
            ended = dict(record, ended=True, ended_at=time.time(),
                         won=sorted(set(record.get("won", [])) | set(winners)))
            await asyncio.to_thread(self.store.put, key, ended)
            message = channel.get_partial_message(int(key))
            if not reroll:
                try:
                    await message.edit(embed=self.embed(ended, winners), view=None)
                except discord.HTTPException:
                    pass  # The card was deleted; still announce.
            if not await self.announce(channel, key, record, winners, reroll):
                pending = {"winners": winners, "reroll": reroll, "tries": 1, "next": time.time() + 60}
                await asyncio.to_thread(self.store.put, key, dict(ended, announce=pending))
            return winners

    async def announce(self, channel, key, record, winners, reroll):
        """Post the result under the giveaway card. False if Discord refused, so it can be retried."""
        if winners:
            text = prefix("starboard_featured", " ".join(f"<@{w}>" for w in winners)
                          + (" won" if not reroll else " won the reroll for") + f" **{record['prize']}**!")
        else:
            text = f"Nobody could win **{record['prize']}**: no eligible entries."
        try:
            await channel.send(text, reference=channel.get_partial_message(int(key)).to_reference(fail_if_not_exists=False),
                               allowed_mentions=discord.AllowedMentions(users=[discord.Object(w) for w in winners],
                                                                        roles=False, everyone=False))
        except discord.HTTPException as error:
            log.warning("Giveaway announcement failed: %s", type(error).__name__)
            return False
        return True

    async def retry_announcement(self, key):
        async with self.lock(key):
            record = self.store.data.get(key)
            pending = (record or {}).get("announce")
            if not pending or time.time() < pending["next"]:
                return
            guild = self.bot.get_guild(record["guild"])
            channel = guild and guild.get_channel_or_thread(record["channel"])
            done = channel is not None and await self.announce(channel, key, record, pending["winners"],
                                                               pending["reroll"])
            tries = pending["tries"] + 1
            if done or tries >= ANNOUNCE_TRIES:
                if not done:
                    log.warning("Giveaway announcement abandoned after %s tries.", tries)
                record = {k: v for k, v in record.items() if k != "announce"}
            else:
                record = dict(record, announce=dict(pending, tries=tries, next=time.time() + 60 * 2 ** tries))
            await asyncio.to_thread(self.store.put, key, record)

    @tasks.loop(seconds=15)
    async def expire(self):
        now = time.time()
        for key, record in list(self.store.data.items()):
            if record.get("ended"):
                if now - record.get("ended_at", now) > KEEP_ENDED:
                    await asyncio.to_thread(self.store.remove, key)
                elif record.get("announce"):
                    try:
                        await self.retry_announcement(key)
                    except Exception:  # noqa: BLE001 - one bad giveaway must not stop the others
                        log.exception("Giveaway announcement retry failed")
            elif record["ends"] <= now:
                try:
                    await self.finish(key)
                except Exception:  # noqa: BLE001 - one bad giveaway must not stop the others
                    log.exception("Giveaway draw failed")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for key, record in list(self.store.data.items()):
            if record["guild"] == guild.id:
                await asyncio.to_thread(self.store.remove, key)


    async def managed(self, ctx, reference):
        """The giveaway in this server, after rechecking the caller's Manage Server."""
        key = message_id(reference)
        record = self.store.data.get(key)
        if record is None or record["guild"] != ctx.guild.id:
            raise UsageError("No giveaway with that message in this server.")
        member = await ctx.guild.fetch_member(ctx.author.id)
        channel = ctx.guild.get_channel_or_thread(record["channel"]) or ctx.channel
        if not can_manage(member, channel):
            raise commands.MissingPermissions(["manage_guild"])
        return key, record

    @commands.group(name="giveaway", aliases=["giveaways", "gw"], invoke_without_command=True,
                    case_insensitive=True, help="Run giveaways with a button to enter. Example: ?giveaway start 1d 1 Nitro")
    @commands.guild_only()
    async def giveaway(self, ctx):
        await self.list_giveaways(ctx)

    @giveaway.command(name="start", help="Manage Server: start a giveaway. Example: ?giveaway start 1d 2 Discord Nitro")
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True)
    @commands.bot_has_permissions(send_messages=True, embed_links=True)
    async def start(self, ctx, duration: str, winners: int, *, prize: str):
        seconds = duration_seconds(duration, maximum=MAX_SECONDS)
        if not seconds or seconds < MIN_SECONDS:
            raise UsageError("Use a duration from 1 minute to 30 days, like `30m`, `1d` or `1w`.")
        if not 1 <= winners <= MAX_WINNERS:
            raise UsageError(f"Choose 1 to {MAX_WINNERS} winners.")
        prize = prize.strip()
        if not 1 <= len(prize) <= 200:
            raise UsageError("Keep the prize under 200 characters.")
        active = sum(1 for r in self.store.data.values() if r["guild"] == ctx.guild.id and not r.get("ended"))
        if active >= MAX_ACTIVE:
            raise UsageError(f"This server already has {MAX_ACTIVE} running giveaways.")
        record = {"guild": ctx.guild.id, "channel": ctx.channel.id, "host": ctx.author.id, "prize": prize,
                  "winners": winners, "ends": time.time() + seconds, "entrants": []}
        message = await ctx.channel.send(embed=self.embed(record), view=GiveawayView(self))
        record["message"] = message.id
        await asyncio.to_thread(self.store.put, str(message.id), record)
        try:
            await ctx.message.delete()
        except (discord.HTTPException, AttributeError):
            pass

    @giveaway.command(name="require", help="Manage Server: set a requirement. role @role, level 5, age 7 (days), stay 3 (days) or clear.")
    @commands.guild_only()
    async def require(self, ctx, giveaway: str, kind: str, *, value: str = ""):
        key, record = await self.managed(ctx, giveaway)
        if record.get("ended"):
            raise UsageError("That giveaway has ended.")
        kind = kind.casefold()
        if kind == "clear":
            changes = {name: None for name in REQUIREMENTS}
        elif kind == "role":
            changes = {"role": (await RoleReference().convert(ctx, value)).id}
        elif kind in {"level", "age", "stay"}:
            if not value.isdigit() or not 1 <= int(value) <= (5000 if kind == "level" else 3650):
                raise UsageError(f"Give a whole number for {kind}.")
            changes = {kind: int(value)}
        else:
            raise UsageError("Choose role, level, age, stay or clear.")
        await asyncio.to_thread(self.store.patch, key, changes)
        updated = self.store.data[key]
        try:
            channel = ctx.guild.get_channel_or_thread(updated["channel"])
            await channel.get_partial_message(int(key)).edit(embed=self.embed(updated))
        except (discord.HTTPException, AttributeError):
            pass
        await ctx.send(f"Requirements: {requirement_text(updated) or 'none'}.",
                       allowed_mentions=discord.AllowedMentions.none())

    @giveaway.command(name="end", help="Manage Server: end a giveaway now and draw the winners.")
    @commands.guild_only()
    async def end(self, ctx, giveaway: str):
        key, record = await self.managed(ctx, giveaway)
        if record.get("ended"):
            raise UsageError("That giveaway has already ended. Use reroll to draw again.")
        await self.finish(key)
        await ctx.send("Giveaway ended.")

    @giveaway.command(name="reroll", help="Manage Server: draw new winners for an ended giveaway.")
    @commands.guild_only()
    async def reroll(self, ctx, giveaway: str, winners: int = None):
        key, record = await self.managed(ctx, giveaway)
        if not record.get("ended"):
            raise UsageError("That giveaway is still running.")
        if winners is not None and not 1 <= winners <= MAX_WINNERS:
            raise UsageError(f"Choose 1 to {MAX_WINNERS} winners.")
        await self.finish(key, count=winners, reroll=True)

    @giveaway.command(name="cancel", help="Manage Server: cancel a giveaway without drawing winners.")
    @commands.guild_only()
    async def cancel(self, ctx, giveaway: str):
        key, record = await self.managed(ctx, giveaway)
        async with self.lock(key):
            await asyncio.to_thread(self.store.remove, key)
        try:
            await ctx.guild.get_channel_or_thread(record["channel"]).get_partial_message(int(key)).delete()
        except (discord.HTTPException, AttributeError):
            pass
        await ctx.send(f"Cancelled the **{record['prize']}** giveaway.", allowed_mentions=discord.AllowedMentions.none())

    @giveaway.command(name="list", help="Show this server's running giveaways.")
    @commands.guild_only()
    async def list_giveaways(self, ctx):
        running = sorted((r for r in self.store.data.values() if r["guild"] == ctx.guild.id and not r.get("ended")),
                         key=lambda r: r["ends"])
        embed = card("Giveaways", None if running else
                     f"No giveaways are running. Start one with `{ctx.clean_prefix}giveaway start 1d 1 Prize`.")
        for record in running[:10]:
            link = f"https://discord.com/channels/{record['guild']}/{record['channel']}/{record['message']}"
            field(embed, record["prize"][:250],
                  f"[Jump]({link}) · ends <t:{int(record['ends'])}:R> · {len(record.get('entrants', ())):,} entries "
                  f"· {record['winners']} winner{'s' if record['winners'] != 1 else ''}", inline=False)
        embed.set_footer(text=f"{ctx.clean_prefix}giveaway start <duration> <winners> <prize> · "
                              "end · reroll · cancel · require")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


__all__ = ["Giveaways", "draw", "unmet"]
