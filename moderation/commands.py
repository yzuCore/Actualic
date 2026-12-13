import asyncio
from datetime import datetime, timedelta, timezone
import logging
import re

import aiohttp
import discord
from discord.ext import commands
from discord.ui import Button

from core import theme
from core.command_input import (
    MemberIDReference,
    MemberReference,
    duration_label,
    duration_seconds,
    send_command_error,
)
from core.command_ui import RestrictedView, UsageError, avatar_url, card, field, safe, send_record_pages
from core.paths import RUNTIME as BASE_DIR
from database.data_manager import abandon_intent, confirm_intent, load_data, prepare_intent, record_action
from moderation.authorization import (
    approve_removal,
    check_protected_member,
    check_target,
    check_timeout_target,
    recheck_removal,
    require_moderation_scope,
)
from moderation.moderation_notices import notify, perform, receipt
from moderation.reason_templates import expand_reason
from security.security_features import ACTIONS as PROTECTED_ACTIONS


async def apply_recorded_action(
    ctx,
    target,
    label,
    reason,
    operation,
    *,
    severity,
    action,
    counters,
    removal=False,
    duration=None,
    case_reason=None,
):
    case_id = case_status = None
    if action in {"ban", "kick", "mute"}:
        check_protected_member(ctx, target.id)

    approver = await approve_removal(ctx, target, action, reason) if action in {"ban", "kick"} else None

    async def apply_and_record():
        nonlocal case_id, case_status
        try:
            intent = await asyncio.to_thread(
                prepare_intent,
                BASE_DIR,
                guild_id=ctx.guild.id,
                member=target.id,
                moderator=ctx.author.id,
                severity=severity,
                action=action,
                reason=(case_reason or reason) + (f" [Approved by {approver.author.id}]" if approver else ""),
                counters=counters,
            )
        except OSError, RuntimeError:
            raise UsageError("Could not save a moderation record. No action was sent.")
        try:
            marker = f" [Actualic:{intent.stem}]" if intent else ""
            # Discord limits the encoded audit reason; budget by UTF-8 bytes.
            brief = (
                reason.encode("utf-8")[:145].decode("utf-8", errors="ignore")
                if marker
                else reason
            )
            if action in {"ban", "kick", "mute"}:
                check_protected_member(ctx, target.id)
            if action in {"ban", "kick"}:
                protection = getattr(getattr(ctx, "bot", None), "protection", None)
                if protection and protection.config(ctx.guild.id).get("independent_removal") and approver is None:
                    raise UsageError("Independent approval was enabled. Run the command again.")
                if approver is not None:
                    await recheck_removal(approver, target, action, severity_warning=ctx.command.name == "mw")
            await operation(brief + marker)
        except UsageError, discord.Forbidden, discord.NotFound:
            await asyncio.to_thread(abandon_intent, intent)
            raise
        case_id, case_status = await asyncio.to_thread(
            confirm_intent,
            intent,
        )

    dm_status = await perform(
        ctx,
        target,
        label,
        reason,
        apply_and_record,
        removal=removal,
        duration=duration,
    )
    embed = receipt(
        ctx,
        target,
        label,
        reason,
        dm_status,
        duration=duration,
        case_id=case_id,
        case_status=case_status,
    )
    try:
        await ctx.send(embed=embed)
    except discord.HTTPException, OSError, aiohttp.ClientError:
        logging.getLogger(__name__).warning(
            "Could not deliver a completed moderation receipt."
        )


@commands.command(name="ban", help="Ban someone.")
@commands.has_permissions(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def ban(ctx, member: str, *, reason: str = "No reason provided."):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if re.fullmatch(r"(?:[0-9]{15,20}|<@!?[0-9]{15,20}>)", member):
        user = await ctx.bot.fetch_user(int(member.strip("<@!>")))
    elif member.isascii() and member.isdigit() and len(member) < 15:
        user = await ctx.bot.fetch_user(int(member))
    else:
        user = await MemberReference().convert(ctx, member)
    try:
        if user.id == ctx.author.id:
            embed = discord.Embed(
                description="⚠️ You cannot ban yourself.", color=theme.ERROR
            )
            await ctx.send(embed=embed)
            return

        member_obj = ctx.guild.get_member(user.id)
        if member_obj is None:
            try:
                member_obj = await ctx.guild.fetch_member(user.id)
            except discord.NotFound:
                pass  # Banning a user who has already left is supported.
        if member_obj:
            if not await check_target(ctx, member_obj):
                return

        async def remove(audit_reason):
            await recheck_removal(ctx, user, "ban")
            await ctx.guild.ban(user, reason=audit_reason, delete_message_days=0)

        await apply_recorded_action(
            ctx,
            user,
            "Banned",
            reason,
            remove,
            severity="high",
            action="ban",
            counters=("bans",),
            removal=True,
        )

    except UsageError:
        raise

    except discord.NotFound:
        embed = discord.Embed(
            description="⚠️ Could not find that user.", color=theme.ERROR
        )
        await ctx.send(embed=embed)

    except discord.Forbidden:
        embed = discord.Embed(
            description="⚠️ I do not have permission to ban this user.",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except discord.HTTPException as e:
        embed = discord.Embed(
            description=f"⚠️ Failed to ban the user: {type(e).__name__}",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except Exception as e:
        embed = discord.Embed(
            description=f"⚠️ An unexpected error occurred: {type(e).__name__}",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)


@ban.error
async def ban_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command()
@commands.has_permissions(kick_members=True)
@commands.bot_has_permissions(kick_members=True)
async def kick(ctx, member: MemberReference, *, reason=None):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if not await check_target(ctx, member):
        return
    try:
        if not reason:
            reason = "No reason provided"

        async def remove(audit_reason):
            await recheck_removal(ctx, member, "kick")
            await ctx.guild.kick(member, reason=audit_reason)

        await apply_recorded_action(
            ctx,
            member,
            "Kicked",
            reason,
            remove,
            severity="med",
            action="kick",
            counters=("kicks",),
            removal=True,
            case_reason=f"Kicked for {reason}",
        )

    except UsageError:
        raise

    except discord.NotFound:
        embed = discord.Embed(description="⚠️ User not found.", color=theme.ERROR)
        await ctx.send(embed=embed)

    except discord.Forbidden:
        embed = discord.Embed(
            description="⚠️ You need the KICK_MEMBERS permission to use this command.",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except Exception as e:
        embed = discord.Embed(
            description=f"⚠️ An unexpected error occurred: {type(e).__name__}",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)


@kick.error
async def kick_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(aliases=["timeout"], help="Time out a member. Example: ?mute @member 1h [reason]. Also ?timeout.")
@commands.has_permissions(moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def mute(
    ctx, member: MemberReference, duration: str = None, *, reason="No reason provided."
):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if not await check_target(ctx, member):
        return

    if not duration:
        await send_command_error(
            ctx, UsageError("Specify a duration from 1 second to 28 days.")
        )
        return
    seconds = duration_seconds(duration, maximum=28 * 86400)
    if seconds is None:
        await send_command_error(
            ctx,
            UsageError(
                'Use a duration like `10m`, `1h30m` or `"1 hour 30 minutes"` (up to 28 days).'
            ),
        )
        return
    try:
        check_timeout_target(member)
        until = discord.utils.utcnow() + timedelta(seconds=seconds)
        await apply_recorded_action(
            ctx,
            member,
            "Timed out",
            reason,
            lambda audit_reason: member.timeout(until, reason=audit_reason),
            severity="low",
            action="mute",
            counters=("mutes",),
            duration=f"{duration_label(seconds)} · ends <t:{int(until.timestamp())}:R>",
            case_reason=f"Muted for {duration}. {reason}",
        )

    except discord.NotFound:
        await ctx.send("⚠️ I couldn’t find that member.")

    except UsageError:
        raise
    except discord.Forbidden:
        raise UsageError(
            "Discord refused the timeout. Check Moderate Members and Actualic’s role position."
        ) from None

    except discord.HTTPException:
        await ctx.send(
            "⚠️ Discord couldn’t confirm the timeout. Check the member’s status before retrying."
        )


@mute.error
async def mute_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="purge", help="Delete 1–1,000 messages posted before this command.")
@commands.guild_only()
@commands.has_permissions(manage_messages=True, read_message_history=True)
@commands.bot_has_permissions(manage_messages=True, read_message_history=True)
async def purge(ctx, amount: int):
    if not 1 <= amount <= 1000:
        raise UsageError("Choose a message count from 1 to 1,000.")
    deleted = await ctx.channel.purge(limit=amount, before=ctx.message)
    count = len(deleted)
    await ctx.send(
        embed=card(
            "Messages deleted" if count else "No messages deleted",
            f"Deleted {count:,} earlier {'message' if count == 1 else 'messages'}.",
            colour=theme.SUCCESS if count else theme.PRIMARY,
        )
    )


@commands.command()
@commands.has_permissions(manage_messages=True)
async def warn(ctx, member: MemberReference, *, reason="No reason provided"):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if not await check_target(ctx, member):
        return
    case_id, case_status = await asyncio.to_thread(
        record_action,
        BASE_DIR,
        guild_id=ctx.guild.id,
        member=member.id,
        moderator=ctx.author.id,
        severity="low",
        action="warn",
        reason=f"Warned for {reason}",
        counters=("warns",),
    )
    if case_id is None and case_status != "Queued for recovery":
        raise UsageError("The warning could not be saved. The member was not notified.")
    dm_status = await notify(ctx, member, "Warned", reason)
    await ctx.send(
        embed=receipt(
            ctx,
            member,
            "Warned",
            reason,
            dm_status,
            case_id=case_id,
            case_status=case_status,
        )
    )


@warn.error
async def warn_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(aliases=["untimeout"], help="Remove a member's timeout. Example: ?unmute @member [reason]. Also ?untimeout.")
@commands.has_permissions(moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def unmute(ctx, member: MemberReference, *, reason="No reason provided."):
    if not await check_target(ctx, member):
        return
    try:
        # Journaled like mute so restarts and uncertain Discord outcomes can be
        # reconciled; the audit entry's cleared timeout distinguishes a removal.
        await apply_recorded_action(
            ctx,
            member,
            "Timeout removed",
            reason,
            lambda audit_reason: member.timeout(None, reason=audit_reason),
            severity="low",
            action="unmute",
            counters=(),
            case_reason=f"Timeout removed. {reason}",
        )

    except discord.NotFound:
        await ctx.send("⚠️ I couldn’t find that member.")

    except discord.Forbidden:
        embed = discord.Embed(
            description="⚠️ I do not have permission to unmute this user.",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except discord.HTTPException:
        await ctx.send(
            "⚠️ Discord couldn’t confirm the timeout removal. Check the member’s status before retrying."
        )


@unmute.error
async def unmute_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="unban", help="Unban someone.")
@commands.has_permissions(ban_members=True)
@commands.bot_has_permissions(ban_members=True)
async def unban(ctx, user_id: str):
    if isinstance(user_id, str):
        from core.command_input import reference_text

        target = reference_text(user_id)
        if re.fullmatch(r"(?:[0-9]+|<@!?[0-9]+>)", target):
            user_id = await MemberIDReference().convert(ctx, target)
        else:
            matches = []
            async for entry in ctx.guild.bans(limit=501):
                matches.append(entry.user)
            if len(matches) > 500:
                raise UsageError(
                    "This server has more than 500 bans. Use a user mention or ID."
                )
            exact = [
                user
                for user in matches
                if target.casefold() in {str(user).casefold(), user.name.casefold()}
            ]
            if len(exact) != 1:
                raise UsageError(
                    "No unique banned account matches that name. Use its mention or ID."
                )
            user_id = exact[0].id
    try:
        if not 0 < user_id < 2**64:
            await ctx.send("Provide a valid positive Discord user ID.")
            return
        try:
            banned_user = await ctx.guild.fetch_ban(discord.Object(id=user_id))
        except discord.NotFound as ban_error:
            if ban_error.code != 10026:  # Discord's Unknown Ban response.
                raise
            banned_user = None

        if banned_user is None:
            embed = discord.Embed(
                description="⚠️ That user is not banned.", color=theme.ERROR
            )
            await ctx.send(embed=embed)
            return

        dm_status = await perform(
            ctx,
            banned_user.user,
            "Unbanned",
            "Ban removed by a moderator.",
            lambda: ctx.guild.unban(banned_user.user),
        )
        await ctx.send(
            embed=receipt(
                ctx,
                banned_user.user,
                "Unbanned",
                "Ban removed by a moderator.",
                dm_status,
            )
        )

    except discord.Forbidden:
        embed = discord.Embed(
            description="⚠️ The bot needs the *BAN_MEMBERS* permission to perform this action.",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except discord.HTTPException as e:
        embed = discord.Embed(
            description=f"⚠️ Failed to unban the user: {type(e).__name__}",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)

    except commands.BadArgument:
        embed = discord.Embed(
            description="⚠️ Invalid **User ID** provided.", color=theme.ERROR
        )
        await ctx.send(embed=embed)

    except commands.MissingRequiredArgument:
        embed = discord.Embed(
            description="⚠️ Provide a **User ID**.", color=theme.ERROR
        )
        await ctx.send(embed=embed)

    except Exception as e:
        embed = discord.Embed(
            description=f"⚠️ unexpected error occurred: {type(e).__name__}",
            color=theme.ERROR,
        )
        await ctx.send(embed=embed)


@unban.error
async def unban_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="timeoutlist", help="Lists all members currently muted")
@commands.has_permissions(moderate_members=True)
async def timeoutlist(ctx):
    guild = ctx.guild
    timed_out_members = []

    for member in guild.members:
        if member.is_timed_out():
            timed_out_members.append(member)

    if timed_out_members:
        embed = discord.Embed(
            title="⏳ Timeout List",
            description=f"Currently, **{len(timed_out_members)}** member(s) are in timeout:",
            color=theme.PRIMARY,
            timestamp=discord.utils.utcnow(),
        )
        for member in timed_out_members:
            timeout_until = (
                discord.utils.format_dt(member.timed_out_until, "R")
                if member.timed_out_until
                else "Unknown"
            )
            embed.add_field(
                name=member.display_name,
                value=f"{member.mention} • Ends {timeout_until}",
                inline=False,
            )
    else:
        embed = discord.Embed(
            title="⏳ Timeout List",
            description="There are no members currently in timeout.",
            color=theme.SUCCESS,
            timestamp=discord.utils.utcnow(),
        )

    embed.set_footer(
        text=f"Requested by {ctx.author}",
        icon_url=(
            ctx.author.avatar.url
            if ctx.author.avatar
            else ctx.author.default_avatar.url
        ),
    )

    await send_record_pages(ctx, embed)


@commands.command(
    name="nuke",
    help="Replace this text channel after administrator confirmation. Its message history will be lost.",
)
@commands.has_permissions(administrator=True)
async def nuke(ctx):
    warning_embed = discord.Embed(
        description=(
            "⚠️ This will delete the current channel and recreate it.\n"
            "Are you sure you want to proceed? This action is **irreversible**."
        ),
        color=theme.WARNING,
    )
    if (ctx.bot.protection.config(ctx.guild.id)["antinuke"] != "off"
            and not ctx.bot.protection.exempt(ctx.guild, ctx.author.id, ctx.author)):
        warning_embed.description += "\nAnti-nuke counts this as a channel deletion by you."
    warning_embed.set_footer(
        text="Choose a button within 15 seconds.",
        icon_url=(
            ctx.author.avatar.url
            if ctx.author.avatar
            else ctx.author.default_avatar.url
        ),
    )
    confirm_button = Button(
        label="Delete and recreate", style=discord.ButtonStyle.danger
    )
    cancel_button = Button(label="Cancel", style=discord.ButtonStyle.green)

    async def confirm_callback(interaction):
        if interaction.user != ctx.author:
            await interaction.response.send_message(
                "You cannot confirm this action.", ephemeral=True
            )
            return

        if view.is_finished() or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message(
                "Confirmation expired or permission was revoked.", ephemeral=True
            )
            return
        view.stop()
        await interaction.response.edit_message(view=None)
        channel = ctx.channel
        if (
            not isinstance(channel, discord.TextChannel)
            or not channel.permissions_for(ctx.guild.me).manage_channels
        ):
            await interaction.followup.send(
                "The bot needs Manage Channels in a text channel.", ephemeral=True
            )
            return
        new_channel = await channel.clone(reason=f"Nuked by {ctx.author}")
        await new_channel.edit(position=channel.position)
        await channel.delete(reason=f"Nuked by {ctx.author}")
        # The audit log credits Actualic for this deletion, so anti-nuke counts it for the member instead.
        await ctx.bot.protection.attribute(ctx.guild, ctx.author.id, PROTECTED_ACTIONS[discord.AuditLogAction.channel_delete],
                                       channel.id, channel.name, f"nuke-{channel.id}")

        embed = discord.Embed(
            title="Channel recreated",
            description=f"Requested by {ctx.author.mention}",
            color=theme.SUCCESS,
        )
        embed.set_footer(
            text=f"Nuked by: {ctx.author}", icon_url=ctx.author.display_avatar.url
        )
        await new_channel.send(embed=embed)

    async def cancel_callback(interaction):
        if interaction.user != ctx.author:
            await interaction.response.send_message(
                "You cannot cancel this action.", ephemeral=True
            )
            return

        view.stop()
        await interaction.response.edit_message(view=None)
        await interaction.followup.send("⚠️ Action cancelled.", ephemeral=True)

    confirm_button.callback = confirm_callback
    cancel_button.callback = cancel_callback

    view = RestrictedView(ctx, permission="administrator", timeout=15)
    view.add_item(confirm_button)
    view.add_item(cancel_button)

    prompt = await ctx.send(embed=warning_embed, view=view)
    if await view.wait():
        await prompt.edit(view=None)


@commands.command()
@commands.has_permissions(manage_messages=True)
async def mw(ctx, member: MemberReference, severity: str):
    if not await check_target(ctx, member):
        return
    severity = severity.casefold()
    durations = {"low": 15, "med": 25, "high": 60}
    if severity != "severe" and severity not in durations:
        raise UsageError("Use low, med, high, or severe.")
    removal = severity == "severe"
    command, permission = (
        ("ban", "ban_members") if removal else ("mute", "moderate_members")
    )
    if not getattr(ctx.author.guild_permissions, permission) or not getattr(
        ctx.guild.me.guild_permissions, permission
    ):
        await ctx.send(
            "Both you and the bot need Ban Members for a severe warning."
            if removal
            else "Both you and the bot need Moderate Members for timed warnings."
        )
        return
    require_moderation_scope(ctx, "mw", ctx.author)
    require_moderation_scope(ctx, command, ctx.author)
    reason = f"{severity} warning"
    if removal:

        async def operation(audit_reason):
            await recheck_removal(ctx, member, "ban", severity_warning=True)
            await member.ban(reason=audit_reason)

        label, duration, counter = "Warned and banned", None, "bans"
    else:

        check_timeout_target(member)

        async def operation(audit_reason):
            await member.timeout(
                timedelta(minutes=durations[severity]), reason=audit_reason
            )

        label, duration, counter = (
            "Warned and timed out",
            f"{durations[severity]} minutes",
            "mutes",
        )

    await apply_recorded_action(
        ctx,
        member,
        label,
        reason,
        operation,
        severity=severity,
        action=command,
        counters=("warns", counter),
        removal=removal,
        duration=duration,
    )


@commands.command(aliases=["warns"])
@commands.has_permissions(manage_messages=True)
async def cases(ctx, user: str, before: int = None, *, action: str = None):
    """Review a member's recent moderation cases. ?warns @member shows only warnings, including image scan warns."""
    from core.command_input import select_member_id
    import sqlite3

    uid = await select_member_id(ctx, user)
    if not ctx.channel.permissions_for(ctx.author).manage_messages:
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
        raise UsageError("Choose a positive case number.")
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
        raise UsageError("The case database is temporarily unavailable.") from None
    embed = card(
        f"{'Warnings' if action == 'warn' else 'Moderation history'} · {getattr(member, 'display_name', uid)}",
        colour=theme.ACCENT if records else theme.SUCCESS,
    )
    if member and avatar_url(member):
        embed.set_thumbnail(url=avatar_url(member))
    if not records:
        embed.description = ("No warnings are recorded for this member." if action == "warn"
                             else "No cases are recorded for this member.")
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
            "Use a member mention, exact name or ID followed by /CASE_NUMBER."
        )
    return await MemberIDReference().convert(ctx, target), int(number)


@commands.command(help="Search moderation case reasons in this server.")
@commands.guild_only()
@commands.has_permissions(manage_messages=True)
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
    actor = await ctx.guild.fetch_member(ctx.author.id)
    if not actor.guild_permissions.administrator:
        raise commands.CheckFailure()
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
