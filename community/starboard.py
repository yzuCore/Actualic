"""Starboard and clownboard: publication and privacy retraction."""

from core import application_emojis as icons

import asyncio
import logging
from dataclasses import dataclass
from time import time
from datetime import timedelta
from weakref import WeakValueDictionary
from types import SimpleNamespace

import discord
from discord.ext import commands, tasks

from community.settings import owner, single_emoji
from core import metrics, theme
from core.command_input import TextChannelReference
from core.command_ui import UsageError, card, field


def public_source(channel):
    if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
        return False
    base = channel.permissions_for(channel.guild.default_role)
    return (
        base.view_channel
        and base.read_message_history
        and all(
            o.view_channel is not False and o.read_message_history is not False
            for o in channel.overwrites.values()
        )
    )


@dataclass(frozen=True)
class Board:
    """One highlight board. Both boards share the same publishing, recovery and privacy rules."""

    name: str  # The module, its settings key and its command.
    entries: str  # Where published messages are recorded.
    title: str
    footer: str
    nonce: str
    icon: str | None = None
    colour: int = theme.COMMUNITY


STARS = Board("starboard", "stars", "Starboard", "Actualic star", "star", "starboard_featured")
CLOWNS = Board("clownboard", "clowns", "Clownboard", "Actualic clown", "clown", colour=theme.WARNING)


def clown_rank(count):
    for needed, label in ((20, "The entire circus"), (12, "Ringmaster"), (7, "Full-time clown"), (4, "Certified clown")):
        if count >= needed:
            return label
    return "Clown in training"


def register(bot, svc):
    @bot.command(
        help="Server owner: ?starboard #destination emoji count. Highlights public text channels only."
    )
    @commands.check(owner)
    async def starboard(
        ctx, channel: TextChannelReference, emoji: str = "⭐", count: int = 3
    ):
        if channel.guild != ctx.guild or not 1 <= count <= 100:
            raise UsageError("Choose a channel in this server and between 1 and 100 reactions.")
        await asyncio.to_thread(
            svc.change,
            ctx.guild.id,
            starboard=dict(channel=channel.id, emoji=emoji, count=count),
        )
        await ctx.send("Starboard saved. Enable it in modules.")


def register_clownboard(bot, svc):
    @bot.command(
        help="Server owner: collect the worst messages in a channel: ?clownboard #channel 🤡 3. Use off to stop. Public text channels only."
    )
    @commands.check(owner)
    async def clownboard(ctx, channel: TextChannelReference | str, emoji: str = "🤡", count: int = 3):
        if isinstance(channel, str):
            if channel.casefold() != "off":
                raise UsageError(f"Choose a channel, such as `{ctx.clean_prefix}clownboard #clownboard`, or `off`.")
            await asyncio.to_thread(svc.set_module, ctx.guild.id, CLOWNS.name, False)
            await ctx.send(embed=card("Clownboard", "The clownboard is off. The clowns are safe, for now.",
                                      colour=CLOWNS.colour))
            return
        if channel.guild != ctx.guild or not 1 <= count <= 100:
            raise UsageError("Choose a channel in this server and between 1 and 100 reactions.")
        if not single_emoji(emoji):
            raise UsageError("Choose one emoji.")
        allowed = channel.permissions_for(ctx.guild.me)
        if not (allowed.view_channel and allowed.send_messages and allowed.embed_links and allowed.read_message_history):
            raise UsageError(f"Actualic needs View Channel, Send Messages, Embed Links and Read Message History in #{channel.name}.")
        await asyncio.to_thread(svc.change, ctx.guild.id, clownboard=dict(channel=channel.id, emoji=emoji, count=count))
        await asyncio.to_thread(svc.set_module, ctx.guild.id, CLOWNS.name, True)
        embed = card("Clownboard", f"The worst messages now end up in {channel.mention}.", colour=CLOWNS.colour)
        field(embed, "What it takes", f"{count} × {emoji}")
        field(embed, "Turn it off", f"`{ctx.clean_prefix}clownboard off`")
        embed.set_footer(text="Only messages everyone can already see are posted")
        await ctx.send(embed=embed)


def install(bot, board=STARS):
    svc = bot.community
    locks = WeakValueDictionary()
    logger = logging.getLogger(__name__)
    sweep_after = {}
    retract_after = {}
    last_guild = 0
    sweep_failed = False

    def guard(guild):
        return locks.setdefault(guild.id, asyncio.Lock())

    async def pending_post(guild, dest, record, key):
        # Allow an interrupted request to settle before fixing a history horizon.
        if record.get("dispatch_at", 0) + 120 > time():
            return None, False
        lower = record.get("scan_after", record.get("since", int(key)))
        upper = record.get("scan_before")
        if upper is None:
            # First recovery attempt fixes the horizon so channel traffic cannot
            # extend this search indefinitely. Discord snowflakes sort by time.
            upper = discord.utils.time_snowflake(discord.utils.utcnow(), high=True) + 1
        after = discord.Object(id=lower)
        before = discord.Object(id=upper)
        count = 0
        async for post in dest.history(
            limit=100, after=after, before=before, oldest_first=True
        ):
            count += 1
            if post.author.id == bot.user.id and any(
                e.footer.text == f"{board.footer} · {key}" for e in post.embeds
            ):
                return post, True
        if count == 100:
            await svc.change_entries(
                guild.id,
                board.entries,
                set_values={key: dict(record, scan_after=post.id, scan_before=upper)},
            )
            return None, False
        return None, True

    register(bot, svc) if board is STARS else register_clownboard(bot, svc)

    async def highlight(payload):
        guild = bot.get_guild(payload.guild_id)
        if not guild or not svc.enabled(guild.id, board.name):
            return
        cfg = svc.config(guild.id).get(board.name, {})
        if str(payload.emoji) != cfg.get("emoji") or payload.channel_id == cfg.get(
            "channel"
        ):
            return
        source = guild.get_channel(payload.channel_id)
        dest = guild.get_channel(cfg["channel"])
        if not public_source(source) or not isinstance(dest, discord.TextChannel):
            return
        key = str(payload.message_id)
        async with guard(guild):
            entries = dict(svc.config(guild.id).get(board.entries, {}))
            previous = entries.get(key)
            if previous:
                if (
                    previous["post"]
                    or previous.get("retract")
                    or previous.get("retired")
                    or previous.get("needs_review")
                ):
                    return
                previous_dest = guild.get_channel(previous["dest"])
                if previous_dest:
                    existing, complete = await pending_post(
                        guild, previous_dest, previous, key
                    )
                    if existing:
                        private = not public_source(guild.get_channel(source.id))
                        entries[key] = dict(previous, post=existing.id, retract=private)
                        await svc.change_entries(
                            guild.id, board.entries, set_values={key: entries[key]}
                        )
                        if private:
                            await retract_entries(guild, {key: entries[key]})
                        return
                    if not complete:
                        return
                    if previous.get("dispatched") is not False:
                        await svc.change_entries(
                            guild.id,
                            board.entries,
                            set_values={key: dict(previous, needs_review=True)},
                        )
                        return
                    await svc.change_entries(guild.id, board.entries, remove=(key,))
                else:
                    return
            try:
                message = await source.fetch_message(payload.message_id)
            except discord.NotFound:
                return
            reaction = next(
                (r for r in message.reactions if str(r.emoji) == cfg["emoji"]), None
            )
            if (
                not reaction
                or reaction.count < cfg["count"]
                or not public_source(source)
            ):
                return
            if (
                not svc.enabled(guild.id, board.name)
                or cfg != svc.config(guild.id).get(board.name)
                or not public_source(guild.get_channel(source.id))
            ):
                return
            embed = card(
                board.title,
                icons.prefix(board.icon, message.content[:4000] or "Attachment")
                if board.icon else message.content[:4000] or "Attachment",
                colour=board.colour,
            )
            embed.set_footer(text=f"{board.footer} · {key}")
            embed.set_author(name=message.author.display_name)
            for a in message.attachments[:10]:
                if len(embed) + len(a.url) + len(a.filename) > 5500:
                    break
                embed.add_field(
                    name="Attachment",
                    value=f"[{discord.utils.escape_markdown(a.filename)}]({a.url})",
                    inline=False,
                )
            if board is CLOWNS:
                embed.add_field(name="Verdict", value=f"{clown_rank(reaction.count)} · {reaction.count} {cfg['emoji']}")
            embed.add_field(
                name="Original", value=f"[Open message]({message.jump_url})"
            )
            # Reserve before sending. An interrupted delivery can never create a second copy.
            entries[key] = dict(
                source=source.id,
                dest=dest.id,
                post=None,
                dispatched=False,
                since=discord.utils.time_snowflake(
                    discord.utils.utcnow() - timedelta(minutes=1)
                ),
            )
            await svc.change_entries(guild.id, board.entries, set_values={key: entries[key]})
            try:
                fresh = await guild.fetch_channel(source.id)
            except discord.HTTPException, OSError:
                await svc.change_entries(guild.id, board.entries, remove=(key,))
                return
            if (
                not public_source(fresh)
                or not public_source(guild.get_channel(source.id))
                or not svc.enabled(guild.id, board.name)
                or cfg != svc.config(guild.id).get(board.name)
            ):
                await svc.change_entries(guild.id, board.entries, remove=(key,))
                return
            entries[key] = dict(entries[key], dispatched=True, dispatch_at=int(time()))
            await svc.change_entries(guild.id, board.entries, set_values={key: entries[key]})
            if not public_source(guild.get_channel(source.id)):
                # No send was attempted, so the reservation can be removed.
                await svc.change_entries(guild.id, board.entries, remove=(key,))
                return
            try:
                sent = await dest.send(
                    embed=embed,
                    allowed_mentions=discord.AllowedMentions.none(),
                    nonce=f"{board.nonce}{key}",
                )
            except discord.Forbidden, discord.NotFound:
                entries.pop(key)
                await svc.change_entries(guild.id, board.entries, remove=(key,))
                raise
            entries[key]["post"] = sent.id
            if not public_source(guild.get_channel(source.id)):
                entries[key]["retract"] = True
            await svc.change_entries(guild.id, board.entries, set_values={key: entries[key]})
            if entries[key].get("retract"):
                await retract_entries(guild, {key: entries[key]})

    bot.add_listener(highlight, "on_raw_reaction_add")

    async def retract_entries(guild, entries):
        nonlocal sweep_failed
        removed = []
        for key, record in entries.items():
            try:
                async with asyncio.timeout(8):
                    dest = guild.get_channel(record["dest"])
                    if dest is None:
                        dest = await guild.fetch_channel(record["dest"])
                    if record["post"]:
                        await dest.get_partial_message(record["post"]).delete()
                    else:
                        post, complete = await pending_post(guild, dest, record, key)
                        if post:
                            await post.delete()
                        elif not complete:
                            continue
                        elif record.get("dispatched") is not False:
                            # A late delivery may exist beyond the frozen horizon.
                            # Keep the privacy record and extend on a later sweep.
                            await svc.change_entries(
                                guild.id,
                                board.entries,
                                set_values={
                                    key: dict(
                                        record,
                                        scan_after=record.get(
                                            "scan_before",
                                            record.get(
                                                "scan_after",
                                                record.get("since", int(key)),
                                            ),
                                        ),
                                        scan_before=None,
                                        dispatch_at=int(time()),
                                    )
                                },
                            )
                            continue
            except discord.NotFound:
                pass
            except discord.HTTPException, OSError, TimeoutError:
                sweep_failed = True
                logger.warning("%s retraction pending in guild %s.", board.title, guild.id)
                continue
            removed.append(key)
        if removed:
            await svc.change_entries(guild.id, board.entries, remove=removed)

    async def retract(
        guild,
        *,
        channel_id=None,
        message_ids=(),
        retry_only=False,
        deleted_destination=None,
        deleted_posts=(),
        privacy_sources=(),
        queue_only=False,
    ):
        if not guild:
            return
        async with guard(guild):
            entries = {}
            removed = []
            for key, record in svc.config(guild.id).get(board.entries, {}).items():
                if (
                    record["dest"] == deleted_destination
                    or record["post"] in deleted_posts
                ):
                    if record["post"]:
                        # Retain a compact tombstone so reactions cannot republish
                        # a highlight intentionally deleted by staff.
                        entries[key] = {
                            "source": record["source"],
                            "dest": 0,
                            "post": 0,
                            "retired": True,
                        }
                    else:
                        removed.append(key)
                elif (
                    record["source"] == channel_id
                    or record["source"] in privacy_sources
                    or int(key) in message_ids
                    or (retry_only and record.get("retract"))
                ):
                    if record.get("retired"):
                        removed.append(key)
                    else:
                        entries[key] = dict(record, retract=True)
            if removed or (entries and not retry_only):
                await svc.change_entries(
                    guild.id, board.entries, set_values=entries, remove=removed
                )
            pending = {
                key: record
                for key, record in entries.items()
                if not record.get("retired")
            }
            if pending and not queue_only:
                previous = retract_after.get(guild.id, 0)
                order = sorted(
                    pending, key=lambda key: (int(key) <= previous, int(key))
                )[:4]
                retract_after[guild.id] = int(order[-1])
                await retract_entries(guild, {key: pending[key] for key in order})

    async def check_visibility(guild, *, queue_only=False):
        if guild.unavailable:
            return
        sources = {v["source"] for v in svc.config(guild.id).get(board.entries, {}).values()}
        private = {cid for cid in sources if not public_source(guild.get_channel(cid))}
        if private:
            await retract(guild, privacy_sources=private, queue_only=queue_only)

    async def role_changed(before, after):
        if after.is_default():
            await check_visibility(after.guild)

    async def retry_publications(guild):
        nonlocal sweep_failed
        records = svc.config(guild.id).get(board.entries, {})
        pending = sorted(
            int(key)
            for key, record in records.items()
            if not record.get("post")
            and not record.get("retract")
            and not record.get("retired")
            and not record.get("needs_review")
        )
        if not pending:
            sweep_after.pop(guild.id, None)
            return
        previous = sweep_after.get(guild.id, 0)
        order = [key for key in pending if key > previous] + [
            key for key in pending if key <= previous
        ]
        for key in order[:2]:
            sweep_after[guild.id] = key
            source = records[str(key)]["source"]
            try:
                async with asyncio.timeout(10):
                    if not public_source(guild.get_channel(source)):
                        await retract(guild, message_ids={key})
                        continue
                    async with guard(guild):
                        record = svc.config(guild.id).get(board.entries, {}).get(str(key))
                        if (
                            not record
                            or record.get("post")
                            or record.get("retract")
                            or record.get("retired")
                        ):
                            continue
                        dest = guild.get_channel(record["dest"])
                        if dest is None:
                            try:
                                dest = await guild.fetch_channel(record["dest"])
                            except discord.NotFound:
                                await svc.change_entries(
                                    guild.id, board.entries, remove=(str(key),)
                                )
                                continue
                        post, complete = await pending_post(
                            guild, dest, record, str(key)
                        )
                        if post:
                            # The source may have become private while history was read.
                            private = not public_source(guild.get_channel(source))
                            updated = dict(record, post=post.id, retract=private)
                            await svc.change_entries(
                                guild.id, board.entries, set_values={str(key): updated}
                            )
                            if private:
                                await retract_entries(guild, {str(key): updated})
                            continue
                        if not complete:
                            continue
                        if record.get("dispatched") is not False:
                            await svc.change_entries(
                                guild.id,
                                board.entries,
                                set_values={str(key): dict(record, needs_review=True)},
                            )
                            continue
                        await svc.change_entries(guild.id, board.entries, remove=(str(key),))
                    cfg = svc.config(guild.id).get(board.name, {})
                    if svc.enabled(guild.id, board.name) and cfg.get("emoji"):
                        await highlight(
                            SimpleNamespace(
                                guild_id=guild.id,
                                channel_id=source,
                                message_id=key,
                                emoji=cfg["emoji"],
                            )
                        )
            except discord.HTTPException, OSError, RuntimeError, TimeoutError:
                sweep_failed = True
                logger.warning("%s publication recovery will retry.", board.title)

    @tasks.loop(minutes=5)
    async def retry_retractions():
        nonlocal last_guild, sweep_failed
        sweep_failed = False
        active = {guild.id for guild in bot.guilds}
        for cursors in (sweep_after, retract_after):
            for departed in cursors.keys() - active:
                del cursors[departed]
        eligible = [
            g for g in bot.guilds if not g.unavailable and svc.config(g.id).get(board.entries)
        ]
        for guild in sorted(eligible, key=lambda g: (g.id <= last_guild, g.id))[:4]:
            last_guild = guild.id
            try:
                await check_visibility(guild, queue_only=True)
                await retract(guild, retry_only=True)
                await retry_publications(guild)
            except OSError, RuntimeError:
                sweep_failed = True
                logger.warning("%s recovery state could not be loaded.", board.title)
        metrics.event(
            f"{board.name}_retries_error" if sweep_failed else f"{board.name}_retries_success"
        )

    setattr(bot, f"{board.name}_retries", retry_retractions)

    async def ready():
        if not retry_retractions.is_running():
            retry_retractions.start()

    bot.add_listener(ready, "on_ready")
    bot.add_listener(check_visibility, "on_guild_available")
    bot.add_listener(role_changed, "on_guild_role_update")

    async def channel_changed(before, after):
        if not public_source(after):
            await retract(after.guild, channel_id=after.id)

    async def channel_deleted(channel):
        await retract(
            channel.guild, channel_id=channel.id, deleted_destination=channel.id
        )

    async def bulk_deleted(payload):
        await retract(
            bot.get_guild(payload.guild_id),
            message_ids=payload.message_ids,
            deleted_posts=payload.message_ids,
        )

    bot.add_listener(channel_changed, "on_guild_channel_update")
    bot.add_listener(channel_deleted, "on_guild_channel_delete")
    bot.add_listener(bulk_deleted, "on_raw_bulk_message_delete")

    return retract
