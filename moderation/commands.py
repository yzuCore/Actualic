import asyncio
from datetime import timedelta
import logging
import re

import aiohttp
import discord
from discord.ext import commands
from discord.ui import Button

from core import application_emojis as icons, theme
from core.command_input import (
    MemberIDReference,
    MemberReference,
    duration_label,
    duration_seconds,
    send_command_error,
)
from core.command_ui import BriefUsageError, RestrictedView, UsageError, avatar_url, card, field, safe, send_record_pages
from core.paths import RUNTIME as BASE_DIR
from core.permissions import has_permission
from database.data_manager import abandon_intent, confirm_intent, prepare_intent, record_action
from moderation.authorization import (
    approve_removal,
    check_protected_member,
    check_target,
    check_timeout_target,
    has_access,
    recheck_removal,
    require_moderation_scope,
    staff_permissions,
)
from moderation.moderation_notices import notify, perform, receipt
from moderation.reason_templates import expand_reason
from security.protection_rules import ACTIONS as PROTECTED_ACTIONS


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
            raise UsageError("Actualic couldn't save a record of this, so nothing was done. Try again in a minute.")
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
                    raise UsageError("A second moderator now has to approve this. Run the command again.")
                if approver is not None:
                    await recheck_removal(approver, target, action, severity_warning=ctx.command.name == "mw",
                                          approving=True)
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
@staff_permissions("ban", ban_members=True)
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
            raise BriefUsageError("You can't ban yourself.")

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
        raise BriefUsageError("Discord couldn't find that account. Check the mention or ID.") from None

    except discord.Forbidden:
        raise BriefUsageError(
            "Discord refused the ban. Actualic needs Ban Members and a role above theirs."
        ) from None


@ban.error
async def ban_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command()
@staff_permissions("kick", kick_members=True)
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
        raise BriefUsageError("That member has already left the server.") from None

    except discord.Forbidden:
        raise BriefUsageError(
            "Discord refused the kick. Actualic needs Kick Members and a role above theirs."
        ) from None


@kick.error
async def kick_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(aliases=["timeout"], help="Time out a member. Example: ?mute @member 1h [reason]. Also ?timeout.")
@staff_permissions("timeout", moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def mute(
    ctx, member: MemberReference, duration: str = None, *, reason="No reason provided."
):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if not await check_target(ctx, member):
        return

    if not duration:
        await send_command_error(
            ctx, UsageError("You didn't say how long to mute them for. Choose anything from 1 second to 28 days.")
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
        raise BriefUsageError("That member has already left the server.") from None

    except UsageError:
        raise
    except discord.Forbidden:
        raise UsageError(
            "Discord refused the timeout. Check Moderate Members and Actualic’s role position."
        ) from None

    except discord.HTTPException:
        raise BriefUsageError(
            "Discord couldn’t confirm the timeout. Check the member’s status before retrying."
        ) from None


@mute.error
async def mute_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="purge", help="Delete 1–1,000 messages posted before this command.")
@commands.guild_only()
@staff_permissions("purge", manage_messages=True, read_message_history=True)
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
@staff_permissions("warn", manage_messages=True)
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
@staff_permissions("timeout", moderate_members=True)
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
        raise BriefUsageError("That member has already left the server.") from None

    except discord.Forbidden:
        raise BriefUsageError(
            "Discord refused to lift the timeout. Check Moderate Members and Actualic’s role position."
        ) from None

    except discord.HTTPException:
        raise BriefUsageError(
            "Discord couldn’t confirm the timeout removal. Check the member’s status before retrying."
        ) from None


@unmute.error
async def unmute_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="unban", help="Unban someone.")
@staff_permissions("ban", ban_members=True)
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
            raise BriefUsageError("Use a valid Discord user ID.")
        try:
            banned_user = await ctx.guild.fetch_ban(discord.Object(id=user_id))
        except discord.NotFound as ban_error:
            if ban_error.code != 10026:  # Discord's Unknown Ban response.
                raise
            banned_user = None

        if banned_user is None:
            raise BriefUsageError("That account isn't banned here.")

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
        raise BriefUsageError("Discord refused the unban. Actualic needs Ban Members.") from None


@unban.error
async def unban_error(ctx, error):
    await send_command_error(ctx, error)


@commands.command(name="timeoutlist", help="See which members are timed out and when they can talk again.")
@staff_permissions("timeout", moderate_members=True)
async def timeoutlist(ctx):
    members = sorted(
        (member for member in ctx.guild.members if member.is_timed_out()),
        key=lambda member: (
            member.timed_out_until is None, member.timed_out_until, member.id
        ),
    )
    title = icons.prefix("mod_timeout", "Active timeouts", limit=256)
    count = len(members)
    if not count:
        await ctx.send(embed=card(title, "Nobody is timed out.", colour=theme.SUCCESS))
        return

    embed = card(
        title,
        f"`{count:,}` member{'s' if count != 1 else ''} · Soonest to end first",
        colour=theme.WARNING,
    )
    for member in members:
        ends = member.timed_out_until
        field(
            embed,
            safe(member.display_name, 80),
            f"{member.mention} · {discord.utils.format_dt(ends, 'R') if ends else 'End time unavailable'}",
            inline=False,
        )
    await send_record_pages(ctx, embed)


@commands.command(
    name="nuke",
    help="Replace this text channel after administrator confirmation. Its message history will be lost.",
)
@commands.has_permissions(administrator=True)
async def nuke(ctx):
    channel_label = getattr(ctx.channel, "mention", "this channel")
    warning_embed = card(
        icons.prefix("mod_warn", "Replace channel?", limit=256),
        f"Actualic will recreate {channel_label} and **permanently delete its message history**.",
        colour=theme.WARNING,
    )
    if (ctx.bot.protection.config(ctx.guild.id)["antinuke"] != "off"
            and not ctx.bot.protection.exempt(ctx.guild, ctx.author.id, ctx.author)):
        warning_embed.description += "\n-# Anti-nuke counts this as a deletion by you."
    warning_embed.set_footer(text="Confirmation expires in 15 seconds")
    confirm_button = Button(
        label="Delete and recreate", style=discord.ButtonStyle.danger
    )
    cancel_button = Button(label="Cancel", style=discord.ButtonStyle.secondary)

    async def confirm_callback(interaction):
        if interaction.user != ctx.author:
            await interaction.response.send_message(
                "You cannot confirm this action.", ephemeral=True
            )
            return

        if view.is_finished() or not has_permission(interaction.user, "administrator"):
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

        embed = card(
            icons.prefix("reply_success", "Fresh start", limit=256),
            "This channel was recreated with the same settings. Its earlier messages are gone.",
            colour=theme.SUCCESS,
        )
        embed.set_footer(
            text=f"Requested by {ctx.author.display_name}"[:2048], icon_url=avatar_url(ctx.author)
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

    prompt = await ctx.send(embed=warning_embed, view=view, allowed_mentions=discord.AllowedMentions.none())
    if await view.wait():
        await prompt.edit(view=None)


@commands.command()
@staff_permissions("warn", manage_messages=True)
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
    if not has_access(ctx.bot, ctx.guild, ctx.author, permission, "ban" if removal else "timeout") or not getattr(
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


