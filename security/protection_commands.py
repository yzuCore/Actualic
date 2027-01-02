import asyncio
import time

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_input import (
    is_server_owner,
    MemberOrRoleReference,
    MemberReference,
    MemberIDReference,
    RoleReference,
    TextChannelReference,
    duration_seconds,
    duration_label,
    retention_days,
    require_server_owner,
)
from core.command_ui import safe, BriefUsageError, UsageError, card, field
from core.permissions import confirm_permission
from security.auto_actions import ACTIONS, LABELS, TIMEOUT_MAX, choose, missing_permission
from security.invite_roles import install_invite_roles
from security.protection_rules import (
    PRESETS,
    preset_changes,
    integration_summary,
    guard_summary,
    exemption_command,
)
from security.quarantine_features import ManualQuarantineView
from security.quarantine_records import QuarantineCleanup, QuarantineRecords
from security.recovery_features import install_recovery
from security.security_features import Protection
from security.security_setup import show_security


def add_listeners(bot, service):
    async def still_held(member):
        try:
            await service.quarantine.keep(member)
        except discord.HTTPException, OSError, RuntimeError:
            await service.alert(
                member.guild,
                "Quarantine access review needed",
                f"{member.mention} is in quarantine, but their access couldn't be closed again after their roles changed.",
                key="access-failed",
            )

    async def changed_member(before, after):
        if before.roles != after.roles:
            await still_held(after)

    async def deleted_role(role):
        manager = service.quarantine
        if any(record.get("role_id") == role.id for record in manager.records(role.guild.id).values()):
            try:
                await manager.restrict_all(role.guild)
            except discord.HTTPException, OSError, RuntimeError:
                await service.alert(role.guild, "Quarantine access review needed",
                                    "The Quarantined role was deleted and some channels couldn't be closed again.",
                                    key="access-failed")

    bot.add_listener(still_held, "on_member_join")
    bot.add_listener(changed_member, "on_member_update")
    bot.add_listener(deleted_role, "on_guild_role_delete")

    async def resume_quarantines():
        for guild in bot.guilds:
            try:
                await service.quarantine.prune_releases(guild.id)
            except OSError:
                pass
            records = service.quarantine.records(guild.id)
            if not records:
                continue
            try:
                await service.quarantine.restrict_all(guild)
                for member_id in list(records):
                    if member := guild.get_member(int(member_id)):
                        await still_held(member)
            except discord.HTTPException, OSError, RuntimeError:
                await service.alert(
                    guild,
                    "Quarantine recovery needs review",
                    "Could not verify all channel restrictions after reconnecting.",
                    key="recovery",
                )
            if any(r["status"] != "active" for r in records.values()):
                await service.alert(
                    guild,
                    "Incomplete quarantine records",
                    "Use .quarantine status to review and .quarantine release @Member to restore a member when appropriate.",
                    key="recovery-incomplete",
                )

    bot.add_listener(resume_quarantines, "on_ready")

    async def edited(before, after):
        if before.content != after.content:
            await service.moderate(after, edited=True)

    bot.add_listener(edited, "on_message_edit")

    async def new_channel(channel):
        try:
            await service.quarantine.restrict_channel(channel)
        except discord.HTTPException, OSError, RuntimeError:
            await service.alert(
                channel.guild,
                "Quarantine access review needed",
                f"Could not restrict {channel.mention} for active quarantines.",
                key="access-failed",
            )

    async def changed_channel(before, after):
        if (
            before.overwrites != after.overwrites
            or before.category_id != after.category_id
        ):
            await new_channel(after)

    bot.add_listener(new_channel, "on_guild_channel_create")
    bot.add_listener(changed_channel, "on_guild_channel_update")


def add_overview(service, protection):
    @protection.command(
        name="status",
        help="Show protection enforcement, thresholds and alert readiness.",
    )
    @commands.has_guild_permissions(administrator=True)
    async def protection_status(ctx):
        await show_security(ctx, service, "home")

    @protection.command(
        name="integrations",
        help="Alerts and an optional guard for unapproved bots and webhooks.",
    )
    @commands.has_guild_permissions(administrator=True)
    async def integrations(ctx, kind: str = "status", mode: str = "status"):
        require_server_owner(ctx.guild, ctx.author)
        kind, mode = kind.casefold(), mode.casefold()
        cfg = service.config(ctx.guild.id)
        if kind == "status":
            await ctx.send(
                integration_summary(cfg) + "\n"
                f"Use `{ctx.clean_prefix}protection integrations webhooks|bots|contain|guard on|off` to change coverage."
            )
            return
        if kind not in ("webhooks", "bots", "contain", "guard") or mode not in ("on", "off"):
            raise UsageError(
                f"Use `{ctx.clean_prefix}protection integrations webhooks|bots|contain|guard on|off`."
            )
        if kind == "guard":
            if mode == "on":
                service.validate_alert_channel(ctx.guild)
                me = ctx.guild.me.guild_permissions
                if not (me.administrator and me.view_audit_log):
                    raise UsageError("The integration guard needs Actualic to have Administrator.")
            await service.change(ctx.guild.id, {"guard_integrations": mode == "on"})
            cfg = service.config(ctx.guild.id)
            embed = card(
                prefix("security_panic", f"Integration guard {mode}", limit=256),
                "New bots are quarantined and new webhooks are deleted, unless an exempt member added them."
                if mode == "on" else None,
                colour=theme.SECURITY,
            )
            field(embed, "Now", guard_summary(cfg), inline=False)
            if mode == "on":
                field(embed, "Allow a bot",
                      f"`{ctx.clean_prefix}protection exempt add @Bot` · `{ctx.clean_prefix}quarantine release @Bot`",
                      inline=False)
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return
        if mode == "on":
            service.validate_alert_channel(ctx.guild)
            if kind == "contain" and (
                cfg["antinuke"] != "quarantine"
                or not (cfg.get("alert_webhooks") or cfg.get("alert_bots"))
            ):
                raise UsageError(
                    "Turn on `.antinuke quarantine` first, and at least one of these alerts."
                )
            if not ctx.guild.me.guild_permissions.view_audit_log:
                raise UsageError("Actualic needs View Audit Log.")
        key = "contain_integrations" if kind == "contain" else f"alert_{kind}"
        await service.change(ctx.guild.id, {key: mode == "on"})
        if kind == "contain":
            await ctx.send(
                f"✅ Stopping bursts of new bots and webhooks is {mode}."
            )
        else:
            await ctx.send(f"✅ Alerts for {kind} are {mode}.")


def invite_role_fixes(ctx, service, mode):
    me, fixes = ctx.guild.me.guild_permissions, []
    if mode == "alert" and not (me.administrator or me.manage_channels):
        fixes.append("Actualic needs Manage Channels to see new invites.")
    if mode != "alert" and not me.administrator:
        fixes.append("Actualic needs Administrator to delete invites and quarantine people.")
    if service.staff_channel(ctx.guild) is None:
        fixes.append(f"Alerts have nowhere to go. Choose a private channel with `{ctx.clean_prefix}protection alerts #mod-alerts`.")
    return fixes


def invites_there(invites):
    if invites is None:
        return "Discord wouldn't list this server's invites. Check Server Settings > Invites."
    if not invites:
        return "No invites give out roles."
    lines = []
    for invite in invites[:5]:
        roles = " ".join(f"<@&{role}>" for role in invite["role_ids"][:5])
        maker = f" · made by <@{invite['inviter']['id']}>" if invite.get("inviter") else ""
        place = f" in <#{invite['channel_id']}>" if invite.get("channel_id") else ""
        lines.append(f"{roles}{maker}{place}")
    if len(invites) > 5:
        lines.append(f"and {len(invites) - 5:,} more")
    return "\n".join([*lines, "Actualic leaves invites that were made before you turned this on. Remove any you don't want in Server Settings > Invites."])


def add_invite_roles(bot, service, protection):
    service.invite_roles = install_invite_roles(bot, service)

    @protection.command(name="inviteroles", aliases=["antiinviteroles"],
                        help="Stop invites that hand out roles. Choose what happens to whoever makes one.")
    @commands.has_guild_permissions(administrator=True)
    async def inviteroles(ctx, action: str = "status", duration: str = "1d"):
        action = action.casefold()
        if action != "status":
            require_server_owner(ctx.guild, ctx.author)
            changes = {"invite_roles": "off"}
            if action != "off":
                action = choose(action)
                changes = {"invite_roles": action, "invite_roles_since": int(time.time())}
                service.validate_alert_channel(ctx.guild)
                me = ctx.guild.me.guild_permissions
                if action == "alert" and not (me.administrator or me.manage_channels):
                    raise UsageError("Actualic needs Manage Channels to see new invites.")
                if action != "alert" and (not me.administrator or missing_permission(ctx.guild, action)):
                    raise UsageError("Actualic needs Administrator to delete invites and quarantine people.")
            if action == "timeout":
                changes["invite_roles_seconds"] = duration_seconds(duration, maximum=TIMEOUT_MAX)
                if not changes["invite_roles_seconds"] or changes["invite_roles_seconds"] < 60:
                    raise UsageError("Choose a time from 1 minute to 28 days, such as `1h` or `1d`.")
            await service.change(ctx.guild.id, changes)
        cfg = service.config(ctx.guild.id)
        mode = cfg.get("invite_roles", "off")
        if mode == "off":
            text = "Off. Anyone who can add roles to an invite may do so."
        elif mode == "alert":
            text = "Staff are told when someone makes an invite that gives out roles. Nothing is deleted."
        else:
            length = f" for {duration_label(cfg.get('invite_roles_seconds', 86400))}" if mode == "timeout" else ""
            text = (f"Invites that give out roles are deleted, with any message linking to them.\n**Whoever makes one** · {LABELS[mode]}{length}\n"
                    "**Anyone who joined through it** · Quarantine\n\n"
                    + ("Discord doesn't allow timeouts for administrators, so choose another action to cover them.\n" if mode == "timeout" else "")
                    + "Administrators aren't skipped, but anyone level with or above Actualic's role can't be punished. "
                    "Only the server owner and members exempted by name are trusted. Exempt roles don't count here.\n"
                    f"Trust someone with `{ctx.clean_prefix}protection exempt add @Member`.")
        embed = card(prefix("security_panic", "Invite roles", limit=256), text,
                     colour=theme.NEUTRAL if mode == "off" else theme.SECURITY)
        if mode != "off":
            fixes = invite_role_fixes(ctx, service, mode)
            if fixes:
                field(embed, "Needs fixing", "\n".join(fixes), inline=False)
        if action != "off":
            field(embed, "Already in this server", invites_there(await service.invite_roles.existing(ctx.guild)), inline=False)
        if action == "status":
            field(embed, "Change it", f"`{ctx.clean_prefix}protection inviteroles <{'|'.join(('off', *ACTIONS))}>`",
                  inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())


def add_watchers(service, protection):
    watchers = {
        "escalation": ("Role permission grants", "A role gains a sensitive permission, or a member is given such a role."),
        "overwrites": ("Channel permission grants", "A channel override hands a role or member a sensitive permission."),
        "longwindow": ("Sustained moderation", "One member takes 12 or more kicks, bans or timeouts in an hour."),
        "server_changes": ("Server and voice changes", "Server settings change, or many members are moved or disconnected."),
    }

    def watch_card(cfg, heading, colour=theme.SECURITY):
        embed = card(prefix("security_panic", heading, limit=256),
                     "These only tell staff. They never punish anyone.",
                     colour=colour)
        for kind, (label, detail) in watchers.items():
            state = "On" if cfg.get(f"alert_{kind}") else "Off"
            field(embed, f"{label} · {state}", f"{detail}\n-# Name: `{kind}`", inline=False)
        return embed

    @protection.command(name="watch", help="Optional alerts for permission grants, sustained moderation and server changes.")
    @commands.has_guild_permissions(administrator=True)
    async def watch(ctx, kind: str = "status", mode: str = ""):
        kind, mode = kind.casefold(), mode.casefold()
        if kind == "status":
            embed = watch_card(service.config(ctx.guild.id), "Protection alerts")
        else:
            if kind not in watchers or mode not in {"on", "off"}:
                raise UsageError(f"Use `{ctx.clean_prefix}protection watch {'|'.join(watchers)} on|off`.")
            if mode == "on":
                service.validate_alert_channel(ctx.guild)
                if not ctx.guild.me.guild_permissions.view_audit_log:
                    raise UsageError("Actualic needs View Audit Log.")
            await service.change(ctx.guild.id, {f"alert_{kind}": mode == "on"})
            embed = watch_card(service.config(ctx.guild.id), f"{watchers[kind][0]} alerts {mode}", theme.SUCCESS)
        embed.set_footer(text=f"Change one with {ctx.clean_prefix}protection watch <name> on|off")
        await ctx.send(embed=embed)


def add_quarantine_check(service, protection):
    @protection.command(name="quarantinecheck", help="Check whether a quarantined member can see other channels.")
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(1, 10, commands.BucketType.guild)
    async def quarantinecheck(ctx, member: MemberReference):
        current = service.quarantine.active(ctx.guild.id, member.id)
        if not current:
            raise UsageError("That member has no active quarantine record.")
        member = await ctx.guild.fetch_member(member.id)
        channels = await ctx.guild.fetch_channels()
        await confirm_permission(ctx.guild, ctx.author.id, "administrator",
                                 UsageError("You need Administrator to run this check."))
        if service.quarantine.active(ctx.guild.id, member.id) != current:
            raise UsageError("The quarantine changed. Run the check again.")
        channel_id = current.get("room_id")
        visible = [ch for ch in channels if not isinstance(ch, discord.CategoryChannel)
                   and ch.id != channel_id and ch.permissions_for(member).view_channel]
        room = next((ch for ch in channels if ch.id == channel_id), None)
        if not visible and room is not None and room.permissions_for(member).view_channel:
            embed = card(
                prefix("reply_success", "Quarantine access verified", limit=256),
                f"{member.mention} can only see {room.mention}.",
                colour=theme.SUCCESS,
            )
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return
        listed = ", ".join(ch.mention for ch in visible[:8])
        issue = f"Visible outside quarantine: {listed}." if visible else "No other server channels are visible."
        if len(visible) > 8:
            issue += f" Plus {len(visible) - 8} more."
        if room is None or not room.permissions_for(member).view_channel:
            issue += " The quarantine channel is unavailable to the member."
        try:
            await ctx.author.send(
                embed=card("Quarantine needs attention", f"{member.mention}\n\n{issue}", colour=theme.WARNING),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await ctx.send("Quarantine needs attention. Enable DMs for the channel details.")
        else:
            await ctx.send("Quarantine needs attention. Details sent by DM.")


def add_settings(service, protection):
    @protection.command(name="protected", help="Allow only the owner to moderate protected members with Actualic.")
    async def protected(ctx, mode: str = "status", member: MemberIDReference = None):
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can change this.")
        mode = mode.casefold()
        saved = service.config(ctx.guild.id).get("protected_members", [])
        if mode == "status":
            await ctx.send(f"Protected members: {len(saved)}. Only the server owner can sanction them through Actualic.")
            return
        if mode not in {"add", "remove"} or member is None:
            raise UsageError(f"Use `{ctx.clean_prefix}protection protected add|remove @member`.")
        if mode == "add":
            await ctx.guild.fetch_member(member)
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can change this.")

        def change(data):
            data = data or {}
            values = set(data.get("protected_members", []))
            if mode == "add":
                if len(values) >= 100 and member not in values:
                    raise UsageError("This server already has 100 protected members.")
                values.add(member)
            else:
                values.discard(member)
            data["protected_members"] = sorted(values)
            return data

        await asyncio.to_thread(service.state.mutate, ctx.guild.id, change)
        await ctx.send("✅ Protected member policy updated.")

    @protection.command(name="approval", help="Require a second moderator to approve bans and kicks through Actualic.")
    @commands.has_guild_permissions(administrator=True)
    async def approval(ctx, mode: str = "status"):
        mode = mode.casefold()
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can change the approval policy.")
        if mode == "status":
            active = service.config(ctx.guild.id).get("independent_removal")
            await ctx.send("Independent approval is " + ("on." if active else "off."))
            return
        if mode not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}protection approval on|off`.")
        if mode == "on":
            service.validate_alert_channel(ctx.guild)
        await service.change(ctx.guild.id, {"independent_removal": mode == "on"})
        await ctx.send("✅ Independent approval is " + ("on." if mode == "on" else "off."))

    @protection.command(name="alerts", help="Choose the channel for protection alerts.")
    @commands.has_permissions(administrator=True)
    async def alerts(ctx, channel: TextChannelReference):
        permissions = channel.permissions_for(ctx.author)
        if not permissions.view_channel:
            raise commands.MissingPermissions(["view_channel"])
        service.check_alert_permissions(ctx.guild, channel)
        await service.change(ctx.guild.id, {"alert_channel": channel.id})
        await ctx.send("✅ Protection alerts will go to " + channel.mention + ".")

    @protection.command(
        name="exempt",
        help="Add/remove a member or role exemption for both anti-nuke and spam rules.",
    )
    @commands.has_permissions(administrator=True)
    async def exempt(ctx, action: str, target: MemberOrRoleReference):
        await exemption_command(ctx, service, action, target)

    @protection.command(
        name="staff",
        help="Choose roles allowed to view quarantine review rooms. Administrators always have access.",
    )
    @commands.has_permissions(administrator=True)
    async def staff(ctx, action: str, role: RoleReference):
        action = action.casefold()
        if action not in ("add", "remove") or role == ctx.guild.default_role:
            raise UsageError("Use add/remove with a staff role, not @everyone.")
        values = set(service.config(ctx.guild.id)["staff_roles"])
        values.add(role.id) if action == "add" else values.discard(role.id)
        if service.quarantine.state.data.get(str(ctx.guild.id), {}).get("category_id"):
            await service.quarantine.configure_staff(ctx.guild, sorted(values))
        else:
            def changes(cfg):
                saved = set(cfg["staff_roles"])
                return {"staff_roles": sorted(saved | {role.id} if action == "add" else saved - {role.id})}

            await service.change(ctx.guild.id, changes)
        await ctx.send(
            "✅ Quarantine staff access updated."
        )

    @protection.command(
        name="threshold",
        help="Set 1–10 destructive audit actions within 5–60 seconds. A threshold of 1 reacts to any single deletion/ban/kick.",
    )
    @commands.has_permissions(administrator=True)
    async def threshold(ctx, count: int, seconds: str):
        raw = str(seconds)
        seconds = (
            duration_seconds(
                raw + "s" if raw.isascii() and raw.isdecimal() else raw, maximum=60
            )
            or 0
        )
        await service.set_threshold(ctx.guild.id, count, seconds)
        await ctx.send(
            f"✅ Anti-nuke now reacts to {count} deletions, kicks or bans within {seconds} seconds."
        )

    @protection.command(
        name="spam",
        help="Set mention limit (3–20), repeated messages (3–10) and repeat window (3–30 seconds).",
    )
    @commands.has_permissions(administrator=True)
    async def spam(ctx, mentions: int, repeats: int, seconds: str):
        raw = str(seconds)
        seconds = (
            duration_seconds(
                raw + "s" if raw.isascii() and raw.isdecimal() else raw, maximum=30
            )
            or 0
        )
        if not 3 <= mentions <= 20 or not 3 <= repeats <= 10 or not 3 <= seconds <= 30:
            raise UsageError("Use 3–20 mentions, 3–10 repeats and 3–30 seconds.")
        await service.change(
            ctx.guild.id,
            {"mention_limit": mentions, "repeat_limit": repeats, "repeat_window": seconds},
        )
        await ctx.send("✅ Spam thresholds updated.")


def add_modes(bot, service):
    @bot.command(
        help="Review anti-nuke or choose alerts, off, quarantine, light, medium or harsh."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def antinuke(ctx, mode: str = "status", preset: str = None):
        require_server_owner(ctx.guild, ctx.author)
        mode = mode.casefold()
        if mode == "status":
            await show_security(ctx, service, "antinuke")
            return
        if mode in PRESETS and preset is None:
            preset, mode = mode, "quarantine"
        preset = preset.casefold() if preset else None
        if mode not in ("off", "alerts", "quarantine"):
            raise UsageError("Use off, alerts or quarantine. Add light, medium or harsh to choose a preset.")
        if preset and (mode == "off" or preset not in PRESETS):
            raise UsageError("Choose light, medium or harsh with alerts or quarantine.")
        service.validate_antinuke(ctx.guild, mode)
        if mode == "quarantine":
            embed, view = service.quarantine_prompt(ctx, preset)
            view.message = await ctx.send(embed=embed, view=view)
            return
        await service.change(ctx.guild.id, {"antinuke": mode, **(preset_changes(preset) if preset else {})})
        await ctx.send(
            "✅ Anti-nuke is off." if mode == "off" else "✅ Anti-nuke is on. It only alerts staff."
        )

    @bot.command(
        help="Set spam handling: off, alerts, delete, or timeout with a length such as 10m. Handles mention spam and repeated text."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def automod(ctx, mode: str = "status", *, length: str = ""):
        require_server_owner(ctx.guild, ctx.author)
        if mode == "status":
            await show_security(ctx, service, "spam")
            return
        mode = mode.casefold()
        if mode not in ("off", "alerts", "delete", "timeout") or (length and mode != "timeout"):
            raise UsageError("Use off, alerts, delete, or timeout with a length such as 10m.")
        seconds = 0
        if mode == "timeout":
            seconds = duration_seconds(length or "10m", maximum=28 * 86400) or 0
            if seconds < 60:
                raise UsageError("Choose a timeout from 1 minute to 28 days, such as 10m, 1h or 1d.")
        await service.set_spam_response(ctx.guild, mode, seconds)
        await show_security(ctx, service, "spam")


def add_quarantine(bot, service):
    @bot.group(
        case_insensitive=True,
        aliases=["q", "jail"],
        invoke_without_command=True,
        help="Quarantine with .q @member [reason]. Using it again on the same member releases them, as does .unjail @member.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def quarantine(ctx, member: MemberReference = None, *, reason: str = ""):
        if member is None:
            await show_records(ctx)
            return
        record = service.quarantine.active(ctx.guild.id, member.id)
        if record is not None:
            try:
                result = await service.quarantine.release(ctx, member.id, expected_room=record.get("room_id"), reviewed=True)
            except commands.CheckFailure as error:
                raise BriefUsageError(str(error)) from None
            await ctx.send(result)
            return
        reason = reason.strip() or "No reason provided."
        if len(reason) > 400:
            raise BriefUsageError("Keep the reason to 400 characters or fewer.")
        try:
            service.quarantine.check_requester(ctx.guild, ctx.author, member)
            service.quarantine.validate(ctx.guild, member, {role.id for role in member.roles if role.managed} if member.bot else ())
        except commands.CheckFailure as error:
            raise UsageError(str(error)) from None
        if member.bot and service.exempt(ctx.guild, member.id, member):
            raise UsageError(f"This bot is trusted here. The server owner can change that with `{ctx.clean_prefix}trustbots`.")
        if service.exempt(ctx.guild, member.id, member):
            raise UsageError(
                "This member is exempt from quarantine. Review the exemptions in `.protection`."
            )
        view = ManualQuarantineView(ctx, service.quarantine, member, reason.strip())
        embed = card(
            "Quarantine this bot?" if member.bot else "Quarantine this member?",
            f"{member.mention} will "
            + ("lose its roles, and its own role's permissions are cleared. A release gives them back." if member.bot
               else "lose assignable roles and get a quarantine channel.") + f"\n\n**Reason** · {safe(reason,400)}",
            colour=theme.SECURITY,
            ctx=ctx,
        )
        embed.remove_footer()
        view.message = await ctx.send(
            embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
        )

    @quarantine.command(
        name="status", help="Review active quarantines in a private paginated list."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def status(ctx):
        await show_records(ctx)

    async def show_records(ctx):
        view = QuarantineRecords(ctx, service.quarantine)
        try:
            view.message = await ctx.author.send(embed=view.render(), view=view)
        except discord.Forbidden:
            raise UsageError(
                "Enable DMs to review quarantine records privately."
            ) from None
        await ctx.send("📬 Sent the quarantine records by DM.", delete_after=10)

    @quarantine.command(
        name="release", help="Restore a quarantined member’s saved roles and access."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def release(ctx, member_id: MemberIDReference):
        try:
            result = await service.quarantine.release(ctx, member_id)
        except commands.CheckFailure as error:
            raise UsageError(str(error)) from None
        await ctx.send(result)

    @quarantine.command(
        name="cleanup",
        help="Archive or delete old quarantine channels. Channels still in use are left alone.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def cleanup(ctx):
        view = QuarantineCleanup(ctx, service.quarantine)
        view.message = await ctx.send(embed=view.embed(), view=view)

    @quarantine.command(
        name="retention",
        help="Set how long dated completed releases are kept. Off keeps them indefinitely.",
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def retention(ctx, days: str = ""):
        if days:
            value = (
                0
                if days.casefold() in {"indefinite", "forever"}
                else retention_days(days, maximum=3650)
            )
            await service.quarantine.prune_releases(ctx.guild.id, days=value)
        else:
            value = service.quarantine.retention_days(ctx.guild.id)
        label = duration_label(value * 86400) if value else "indefinitely"
        await ctx.send(f"✅ Completed quarantine cases are kept {label}.")


def install_protection(bot, root, legacy=None):
    service = Protection(bot, root, legacy)
    bot.protection = service
    bot.add_listener(service.audit, "on_audit_log_entry_create")
    from security.action_notices import RoomButton, UndoButton
    bot.add_dynamic_items(UndoButton, RoomButton)

    add_listeners(bot, service)

    @bot.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Configure opt-in anti-nuke, spam rules, alert channel and exemptions.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def protection(ctx):
        await show_security(ctx, service, "home")

    add_overview(service, protection)
    add_watchers(service, protection)
    add_invite_roles(bot, service, protection)
    add_quarantine_check(service, protection)
    add_settings(service, protection)
    add_modes(bot, service)
    add_quarantine(bot, service)

    service.recovery = install_recovery(bot, root, service, protection)
    return service
