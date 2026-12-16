"""Commands that look up, search and annotate moderation cases."""

import asyncio
from datetime import datetime, timedelta, timezone
import re

import discord
from discord.ext import commands

from core import theme
from core.command_input import MemberIDReference, MemberReference
from core.command_ui import avatar_url, card, field, safe, send_record_pages, UsageError
from core.paths import RUNTIME as BASE_DIR
from core.permissions import confirm_permission
from database.data_manager import load_data
from moderation.authorization import check_target, given_access, require_moderation_scope, staff_permissions


@commands.command(aliases=["warns"])
@staff_permissions("warn", manage_messages=True)
async def cases(ctx, user: str, before: int = None, *, action: str = None):
    """Review a member's recent moderation cases. ?warns @member shows only warnings, including image scan warns."""
    from core.command_input import select_member_id
    import sqlite3

    uid = await select_member_id(ctx, user)
    if not (ctx.channel.permissions_for(ctx.author).manage_messages
            or given_access(ctx.bot, ctx.guild, ctx.author, "warn")):
        raise commands.MissingPermissions(["manage_messages"])
    require_moderation_scope(ctx, "cases", ctx.author)
    member = ctx.guild.get_member(uid)
    if member is None:
        try:
            member = await ctx.bot.fetch_user(uid)
        except discord.NotFound, discord.HTTPException:
            member = None
    from database.cases import history_page

    if before is not None and not 0 < before < 2**63:
        raise UsageError("Choose a case number of 1 or more.")
    if action is None and (ctx.invoked_with or "").casefold() == "warns":
        action = "warn"  # Matches warn, mute-and-warn and image scan warn cases.
    if action:
        action = action.strip().casefold()
        if not action or len(action) > 40:
            raise UsageError("Use an action or severity of up to 40 characters.")
    try:
        records, cursor = await asyncio.to_thread(
            history_page, BASE_DIR, ctx.guild.id, uid, before, action
        )
    except OSError, sqlite3.Error:
        raise UsageError("Actualic can't open the moderation cases right now. Try again in a minute.") from None
    heading = "Warnings" if action == "warn" else "Moderation history"
    embed = card(
        heading,
        f"**{safe(getattr(member, 'display_name', uid), 120)}**",
        colour=theme.ACCENT if records else theme.SUCCESS,
    )
    if member and avatar_url(member):
        embed.set_thumbnail(url=avatar_url(member))
    if not records:
        embed.description += ("\n\nNo warnings recorded." if action == "warn"
                              else "\n\nNo cases match this view." if action or before else "\n\nNo cases recorded.")
    for entry in records:
        label = CASE_LABELS.get(entry.get("action")) or (
            entry.get("action") or entry.get("severity") or "Case").replace("_", " ").title()
        moderator = entry.get("moderator_id")
        byline = f" · By <@{moderator}>" if moderator else ""
        stamp = entry.get("timestamp") or ""
        try:
            timestamp = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            formatted = safe(stamp, 80)
        else:
            formatted = discord.utils.format_dt(timestamp, "f")
        field(
            embed,
            f"#{entry['case_id']} · {label}",
            f"{safe(entry.get('reason'),600)}\n-# {formatted}{byline}",
            inline=False,
        )
    embed.set_footer(
        text=(
            f"Older cases · {ctx.clean_prefix}cases {uid} {cursor}"
            + (f" {action}" if action else "")
            if cursor
            else ("End of warnings" if action == "warn" else "End of moderation history")
        )
    )
    embed.timestamp = None
    await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


CASE_LABELS = {"imagescan_warn": "Image scan warn"}


async def parse_case_reference(ctx, reference):
    target, separator, number = reference.rpartition("/")
    if not separator or not re.fullmatch(r"[0-9]{1,18}", number) or not int(number):
        raise UsageError(
            "Type the member's ID, a slash, then the case number."
        )
    return await MemberIDReference().convert(ctx, target), int(number)


@commands.command(help="Search moderation case reasons in this server.")
@commands.guild_only()
@staff_permissions("warn", manage_messages=True)
@commands.cooldown(2, 15, commands.BucketType.member)
async def casefind(ctx, *, phrase: str):
    from database.cases import search_reasons

    phrase = phrase.strip()
    if not 2 <= len(phrase) <= 120:
        raise UsageError("Enter 2–120 characters to search for.")
    rows = await asyncio.to_thread(search_reasons, BASE_DIR, ctx.guild.id, phrase)
    embed = card("Case search", "No matching case reasons." if not rows else None)
    for member, number, entry in rows:
        field(embed, f"{member}/{number}", safe(entry.get("reason"), 500), inline=False)
    await send_record_pages(ctx, embed)


@commands.command(
    help="Update the reason on a case, using MEMBER_ID/CASE_NUMBER. The original reason is kept in the audit history."
)
@commands.guild_only()
@commands.has_guild_permissions(administrator=True)
@commands.cooldown(2, 15, commands.BucketType.member)
async def casereason(ctx, reference: str, *, reason: str):
    from database.cases import edit_reason

    if not 1 <= len(reason.strip()) <= 500:
        raise UsageError("Enter a reason of up to 500 characters.")
    member, number = await parse_case_reference(ctx, reference)
    if member in (ctx.author.id, ctx.guild.owner_id, ctx.guild.me.id):
        raise UsageError("You cannot edit that member’s case.")
    target = ctx.guild.get_member(member)
    if target is None:
        try:
            target = await ctx.guild.fetch_member(member)
        except discord.NotFound:
            pass  # Historical cases can belong to members who left.
    if target and not await check_target(ctx, target):
        return
    changed = await asyncio.to_thread(
        edit_reason,
        BASE_DIR,
        ctx.guild.id,
        member,
        number,
        ctx.author.id,
        reason.strip(),
        discord.utils.utcnow().isoformat(),
    )
    if not changed:
        raise UsageError("That case was not found in this server.")
    await ctx.send(
        embed=card(
            "Case reason updated",
            f"Saved an audited edit for `{reference}`.",
            colour=theme.SUCCESS,
        )
    )


@commands.command(
    help="DM the edit history for a case using MEMBER_ID/CASE_NUMBER. Administrator only."
)
@commands.guild_only()
@commands.has_guild_permissions(administrator=True)
@commands.cooldown(2, 15, commands.BucketType.member)
async def casehistory(ctx, reference: str):
    from database.cases import CASE_HISTORY_RETENTION_DAYS, read_edit_history

    member, number = await parse_case_reference(ctx, reference)
    before = (
        discord.utils.utcnow() - timedelta(days=CASE_HISTORY_RETENTION_DAYS)
    ).isoformat()
    history = await asyncio.to_thread(
        read_edit_history, BASE_DIR, ctx.guild.id, member, number, before
    )
    # Recheck Discord authority after reading sensitive history.
    actor = await confirm_permission(ctx.guild, ctx.author.id, "administrator", commands.CheckFailure())
    embed = card(
        f"Case edit history · {reference}",
        "No retained edits." if not history else None,
    )
    if len(history) > 30:
        embed.set_footer(
            text="Showing the newest 30 edits. Older retained edits are omitted."
        )
    else:
        embed.set_footer(text=f"{len(history)} retained edits")
    for moderator, when, old, new in history[:30]:
        field(
            embed,
            f"{when[:10]} · Moderator {moderator}",
            f"**Before** {safe(old,390)}\n**After** {safe(new,390)}",
            inline=False,
        )
    from core.command_ui import record_pages

    for page in record_pages(None, embed):
        await actor.send(embed=page, allowed_mentions=discord.AllowedMentions.none())
    await ctx.send("Case edit history sent by DM.")


@commands.command(name="modstats", help="Show your moderation statistics for this server.")
@commands.has_permissions(moderate_members=True)
async def modstats(ctx, moderator: MemberReference = None):
    moderator = moderator or ctx.author
    stats = (
        (await asyncio.to_thread(load_data))["moderator_stats"]
        .get(str(ctx.guild.id), {})
        .get(str(moderator.id), {})
    )
    embed = card(
        "Moderation activity",
        f"Recorded actions for {moderator.mention} in this server.",
        ctx=ctx,
    )
    embed.set_thumbnail(url=avatar_url(moderator))
    for label, key in (
        ("Warnings", "warns"),
        ("Timeouts", "mutes"),
        ("Kicks", "kicks"),
        ("Bans", "bans"),
    ):
        field(embed, label, str(stats.get(key, 0)))
    await ctx.send(embed=embed)


@commands.command(name="ms", help="Show your moderation statistics for this server.")
@commands.has_permissions(moderate_members=True)
async def ms(ctx, moderator: MemberReference = None):
    await modstats.callback(ctx, moderator)
