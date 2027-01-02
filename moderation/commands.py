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
    is_server_owner,
    ChannelReference,
    MemberIDReference,
    MemberReference,
    TextChannelReference,
    duration_label,
    duration_seconds,
    send_command_error,
)
from core.command_ui import BriefUsageError, RestrictedView, UsageError, card, field, safe, send_record_pages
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
                pass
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


@commands.command(aliases=["timeout"], help="Time out a member. Example: .mute @member 1h [reason]. Also .timeout.")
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


IMAGE_NAME = re.compile(r"\.(?:gif|png|jpe?g|webp|avif|bmp|heic)$", re.I)
IMAGE_LINK = re.compile(r"https?://(?:[\w-]+\.)*(?:tenor\.com|giphy\.com|klipy\.com)/"
                        r"|https?://\S+\.(?:gif|png|jpe?g|webp|avif)(?:[?#]\S*)?(?=$|[\s>)])", re.I)
SEARCH = 1000
PURGE_HELP = ("Say how many, then any of `skip 20`, a member, `bots`, `links` or `images`. "
              "Example: `{0}purge 40 skip 20` keeps the newest 20 and deletes the 40 before them.")


def has_image(message, *, links):
    files = [*message.attachments, *(file for copy in getattr(message, "message_snapshots", ()) for file in copy.attachments)]
    if any((file.content_type or "").startswith("image/") or IMAGE_NAME.search(file.filename or "") for file in files):
        return True
    return links and (any(embed.type in ("image", "gifv") for embed in message.embeds)
                      or bool(IMAGE_LINK.search(message.content or "")))


def purge_rules(ctx, words):
    kinds = {
        "bots": lambda message: message.author.bot,
        "links": lambda message: bool(re.search(r"https?://\S", message.content or "")),
        "images": lambda message: has_image(message, links=True),
    }
    skip, member, kind, words = 0, None, None, words.split()
    while words:
        word = words.pop(0).casefold()
        if word in ("skip", "keep") and words and re.fullmatch(r"[0-9]{1,4}", words[0]) and not skip:
            skip = int(words.pop(0))
            if skip > SEARCH:
                raise BriefUsageError(f"You can skip up to {SEARCH:,} messages.")
        elif (found := kinds.get(word) or kinds.get(f"{word}s")) and kind is None:
            kind = (word if word in kinds else f"{word}s", found)
        elif (person := re.fullmatch(r"<@!?([0-9]{15,20})>|([0-9]{15,20})", word)) and member is None:
            member = int(person[1] or person[2])
        else:
            raise BriefUsageError(PURGE_HELP.format(ctx.clean_prefix))
    if not member and not kind:
        return skip, None, ""

    def wanted(message):
        return (not member or message.author.id == member) and (not kind or kind[1](message))
    about = {"bots": " from bots", "links": " with links", "images": " with images"}[kind[0]] if kind else ""
    return skip, wanted, (f" from <@{member}>" if member else "") + about


@commands.command(name="purge", aliases=["clear"], help="Delete 1–1,000 messages. Add skip 20 to keep the newest 20.")
@commands.guild_only()
@staff_permissions("purge", manage_messages=True, read_message_history=True)
@commands.bot_has_permissions(manage_messages=True, read_message_history=True)
async def purge(ctx, amount: int, *, options: str = ""):
    if not 1 <= amount <= 1000:
        raise UsageError("Choose a message count from 1 to 1,000.")
    skip, wanted, about = purge_rules(ctx, options)
    reply = getattr(ctx.message, "reference", None)
    replied = bool(reply and reply.message_id and reply.channel_id == ctx.channel.id)
    before = discord.Object(reply.message_id) if replied else ctx.message
    if not skip and wanted is None:
        deleted = await ctx.channel.purge(limit=amount, before=before)
    else:
        passed = taken = 0

        def check(message):
            nonlocal passed, taken
            passed += 1
            if passed <= skip or taken >= amount or wanted is not None and not wanted(message):
                return False
            taken += 1
            return True

        deleted = await ctx.channel.purge(limit=skip + (SEARCH if wanted else amount), before=before, check=check)
    count = len(deleted)
    said = f"Deleted {count:,} {'message' if count == 1 else 'messages'}{about}."
    kept = (["the one you replied to"] if replied else []) + ([f"the {skip:,} before it" if replied else f"the newest {skip:,}"] if skip else [])
    if kept:
        said += f" Kept {' and '.join(kept)}."
    if wanted and count < amount:
        said += f"\n-# That's all I found in {SEARCH:,} messages."
    await ctx.send(
        embed=card(
            None,
            said if count else f"There was nothing to delete{about}.",
            colour=theme.SUCCESS if count else theme.PRIMARY,
        ),
        finished=bool(count),
    )


@commands.command(name="slowmode", aliases=["slow"], help="Make people wait between messages, such as 10s. off stops it.")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def slowmode(ctx, time: str = None, channel: TextChannelReference = None):
    place = channel or ctx.channel
    if place.guild.id != ctx.guild.id or not hasattr(place, "slowmode_delay"):
        raise BriefUsageError("Choose a text channel in this server.")
    if time is None:
        now = place.slowmode_delay
        await ctx.send(f"{place.mention} " + (f"has a slowmode of **{duration_label(now)}**." if now else "has no slowmode.")
                       + f"\nChange it with `{ctx.clean_prefix}slowmode 10s`" + (f" or `{ctx.clean_prefix}slowmode off`." if now else "."))
        return
    if time.casefold() in ("off", "0", "0s", "none"):
        seconds = 0
    else:
        seconds = duration_seconds(f"{time}s" if time.isdecimal() else time, maximum=21600)
        if not seconds:
            raise BriefUsageError("Choose a time up to 6 hours, such as `10s`, `5m` or `1h`, or use `off`.")
    for person, problem in ((ctx.author, commands.MissingPermissions), (ctx.guild.me, commands.BotMissingPermissions)):
        rights = place.permissions_for(person)
        if not (rights.view_channel and rights.manage_channels):
            raise problem(["manage_channels"])
    try:
        await place.edit(slowmode_delay=seconds, reason=f"Slowmode set by {ctx.author.id}")
    except discord.Forbidden:
        raise BriefUsageError(f"Discord refused. Actualic needs Manage Channels in {place.mention}.") from None
    await ctx.send(f"✅ People can post in {place.mention} once every **{duration_label(seconds)}**. Staff who can manage "
                   "messages or channels aren't slowed." if seconds else f"✅ Slowmode is off in {place.mention}.")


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


@commands.command(aliases=["untimeout"], help="Remove a member's timeout. Example: .unmute @member [reason]. Also .untimeout.")
@staff_permissions("timeout", moderate_members=True)
@commands.bot_has_permissions(moderate_members=True)
async def unmute(ctx, member: MemberReference, *, reason="No reason provided."):
    reason = expand_reason(ctx.bot, ctx.guild, reason)
    if not await check_target(ctx, member):
        return
    try:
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
            if ban_error.code != 10026:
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


@commands.command(name="timeoutlist", aliases=["mutelist"], help="See which members are timed out and when they can talk again.")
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
        f"{count:,} member{'s' if count != 1 else ''}",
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
        icons.prefix("mod_warn", "Clear this channel?", limit=256),
        f"Every message in {channel_label} will be **permanently deleted**.",
        colour=theme.WARNING,
    )
    if (ctx.bot.protection.config(ctx.guild.id)["antinuke"] != "off"
            and not ctx.bot.protection.exempt(ctx.guild, ctx.author.id, ctx.author)):
        warning_embed.description += "\n-# Anti-nuke counts this as a deletion by you."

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
        new_channel = None
        try:
            new_channel = await channel.clone(reason=f"Nuked by {ctx.author}")
            await new_channel.edit(position=channel.position)
            await channel.delete(reason=f"Nuked by {ctx.author}")
        except discord.HTTPException:
            text = "Discord wouldn't let Actualic replace this channel, so nothing was deleted."
            if new_channel is not None:
                try:
                    await new_channel.delete(reason="Nuke could not finish")
                except discord.HTTPException:
                    text += f" An empty copy was left behind: {new_channel.mention}."
            await interaction.followup.send(text, ephemeral=True)
            return
        await ctx.bot.protection.attribute(ctx.guild, ctx.author.id, PROTECTED_ACTIONS[discord.AuditLogAction.channel_delete],
                                       channel.id, channel.name, f"nuke-{channel.id}")

        embed = card(
            None,
            icons.prefix("reply_success", f"Channel cleared by {ctx.author.mention}."),
            colour=theme.SUCCESS,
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


@commands.command(name="delete", aliases=["deletechannel"],
                  help="Delete a channel for good, after asking. It counts towards anti-nuke like deleting it yourself.")
@commands.guild_only()
@commands.has_permissions(manage_channels=True)
@commands.bot_has_permissions(manage_channels=True)
async def delete(ctx, *, channel: ChannelReference = None):
    target_id, protection = (channel or ctx.channel).id, ctx.bot.protection

    def checked():
        place, actor = ctx.guild.get_channel(target_id), ctx.guild.get_member(ctx.author.id)
        if place is None:
            raise UsageError("Choose a channel in this server. Threads can't be deleted with this.")
        for person, problem in ((actor, commands.MissingPermissions), (ctx.guild.me, commands.BotMissingPermissions)):
            rights = place.permissions_for(person) if person else discord.Permissions.none()
            if not (rights.view_channel and rights.manage_channels):
                raise problem(["manage_channels"])
        if not is_server_owner(ctx.guild, ctx.author) and protection.recovery.always_restore(ctx.guild, target_id):
            raise UsageError("The server owner set this channel to always come back, so only they can delete it here.")
        return place

    place = checked()
    category = isinstance(place, discord.CategoryChannel)
    text = f"**{safe(place.name, 100)}** will be gone for good" + (
        ". The channels inside it stay." if category else ", with everything in it.")
    if protection.config(ctx.guild.id)["antinuke"] != "off" and not protection.exempt(ctx.guild, ctx.author.id, ctx.author):
        text += "\n-# Anti-nuke counts this as a deletion by you."
    view = RestrictedView(ctx, timeout=30)
    confirm = Button(label="Delete category" if category else "Delete channel", style=discord.ButtonStyle.danger)
    cancel = Button(label="Cancel", style=discord.ButtonStyle.secondary)

    async def finish(interaction, text, colour):
        if ctx.channel.id != target_id or ctx.guild.get_channel(target_id) is not None:
            try:
                await interaction.edit_original_response(embed=card(None, text, colour=colour), view=None)
            except discord.HTTPException:
                pass

    async def confirmed(interaction):
        if view.is_finished():
            await interaction.response.defer()
            return
        view.stop()
        await interaction.response.defer()
        try:
            place = checked()
            name = place.name
            await place.delete(reason=f"Deleted by {ctx.author} ({ctx.author.id})")
        except (UsageError, commands.CheckFailure) as error:
            words = str(error) if isinstance(error, UsageError) else "You or Actualic can't manage that channel any more."
            await finish(interaction, words, theme.WARNING)
            return
        except discord.HTTPException:
            await finish(interaction, "Discord wouldn't let Actualic delete that channel, so nothing changed.", theme.WARNING)
            return
        await protection.attribute(ctx.guild, ctx.author.id, PROTECTED_ACTIONS[discord.AuditLogAction.channel_delete],
                                   target_id, name, f"delete-{target_id}")
        if ctx.channel.id != target_id:
            await finish(interaction, icons.prefix("reply_success", f"Deleted **{safe(name, 100)}**."), theme.SUCCESS)

    async def cancelled(interaction):
        view.stop()
        await interaction.response.edit_message(embed=card(None, "Nothing was deleted.", colour=theme.PRIMARY), view=None)

    confirm.callback, cancel.callback = confirmed, cancelled
    view.add_item(confirm)
    view.add_item(cancel)
    prompt = await ctx.send(embed=card(icons.prefix("mod_warn", f"Delete this {'category' if category else 'channel'}?", limit=256),
                                       text, colour=theme.WARNING), view=view, allowed_mentions=discord.AllowedMentions.none())
    if await view.wait():
        try:
            await prompt.edit(view=None)
        except discord.HTTPException:
            pass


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
            await member.ban(reason=audit_reason, delete_message_seconds=0)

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


