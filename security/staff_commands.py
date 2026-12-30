import asyncio
from datetime import datetime, timezone

import discord
from discord.ext import commands

from core.clear_errors import plain_reason
from core import theme
from core.application_emojis import prefix
from core.command_input import (
    MemberIDReference,
    MemberReference,
    RoleReference,
    TextChannelReference,
)
from core.command_ui import UsageError, card, field, safe
from core.permissions import confirm_permission
from security.ops_policy import (
    MODULES,
    SCOPES,
    TEMPLATES,
    automation_rule_id,
    rule_position,
)
from security.staff_panel import GUIDES, StaffSetup

STAFF_ACTION_STYLE = {
    "note": ("Staff note", "reply_info", theme.INFORMATION),
    "infraction": ("Staff infraction", "mod_warn", theme.WARNING),
    "strike": ("Staff strike", "mod_warn", theme.WARNING),
    "demotion": ("Staff demotion", "log_role_remove", theme.WARNING),
    "suspension": ("Staff suspension", "mod_timeout", theme.ERROR),
    "termination": ("Staff termination", "mod_ban", theme.CRITICAL),
}


def staff_record_card(kind, number, subject, actor, created, *, reason=None):
    label, emoji, colour = STAFF_ACTION_STYLE[kind]
    description = f"**Staff member** <@{subject}>\n**Issued by** <@{actor}>\n-# Record #{number} · <t:{created}:f>"
    if reason is None:
        description += "\n-# Recorded for staff review. Discord roles were unchanged."
    embed = card(prefix(emoji, label, limit=256), description, colour=colour)
    if reason is not None:
        field(embed, "Note" if kind == "note" else "Reason", safe(reason, 1024), inline=False)
    embed.timestamp = None
    embed.remove_footer()
    return embed


PRIVATE_TITLES = {
    "staff": "Staff records",
    "note": "Staff note",
    "infraction": "Staff infraction",
    "appeals": "Ban appeals",
    "review": "Appeal decision",
    "incidents": "Security incidents",
    "audit": "Settings audit",
    "verification": "Verification log",
    "leaderboard": "Staff activity",
}


def state_value(value):
    value = value.casefold()
    if value not in ("on", "off"):
        raise UsageError("Choose on or off.")
    return value == "on"


class StaffCommands(commands.Cog):
    def __init__(self, implementation):
        self.impl = implementation
        self.ops = implementation.ops
        self.cooldown = commands.CooldownMapping.from_cooldown(
            4, 15, commands.BucketType.member
        )

    async def cog_check(self, ctx):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        bucket = self.cooldown.get_bucket(ctx.message)
        retry = bucket.update_rate_limit()
        if retry:
            raise commands.CommandOnCooldown(bucket, retry, commands.BucketType.member)
        return True

    async def configure(self, ctx, section, patch=None, *, edit=None, said="Settings saved."):
        try:
            await self.ops.configure(ctx.guild, ctx.author, section, patch, edit=edit)
        except (ValueError, TypeError) as error:
            raise UsageError(plain_reason(error)) from None
        name = GUIDES[section][0] if section in GUIDES else "Retention"
        await ctx.send(embed=card(name, said, colour=theme.SUCCESS))

    async def guide(self, ctx, section):
        if not self.ops.allowed(ctx.guild, ctx.author, section):
            raise UsageError("Your role isn't allowed to change this. Ask an administrator.")
        view = StaffSetup(ctx, self.ops, section)
        view.message = await ctx.send(embed=view.embed(), view=view)

    async def private_result(self, ctx, action, args=""):
        await self.impl.send_result(ctx, action, args)

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Open staff setup. Manage notes, infractions and staff activity.",
    )
    async def staff(self, ctx):
        if self.ops.allowed(ctx.guild, ctx.author, "staff"):
            await self.guide(ctx, "staff")
        else:
            await self.private_result(ctx, "staff")

    @staff.command(
        name="note", help="Save a private staff note in a restricted staff channel."
    )
    async def note(self, ctx, member: MemberReference, *, text: str):
        await self.private_result(ctx, "note", f"{member.id} {text}")

    @staff.command(
        name="infraction", aliases=["infract"],
        help="Give a staff member a warning, strike, demotion, suspension or termination, and log it.",
    )
    async def infraction(self, ctx, member: MemberReference, *, text: str = ""):
        from security.staff_infractions import InfractionCard

        self.ops.staff_only(ctx.guild, ctx.channel)
        if not self.ops.enabled(ctx.guild, "staff"):
            raise UsageError(f"Staff records are turned off in this server. Turn them on from `{ctx.clean_prefix}staff`.")
        self.ops.check_target(ctx.guild, ctx.author, member)
        view = InfractionCard(ctx, self.ops, member, text)
        view.message = await ctx.send(embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none(),
                                      as_written=True)

    @staff.command(name="channel", help="Choose where infractions are logged, or use off to stop.")
    async def infraction_channel(self, ctx, channel: str):
        if channel.casefold() in ("off", "none"):
            await self.configure(ctx, "staff", {"channel": None})
            return
        target = await TextChannelReference().convert(ctx, channel)
        await self.configure(ctx, "staff", {"channel": str(target.id)}, said=f"Infractions will be logged in {target.mention}.")

    @staff.command(name="demotion", help="Record a staff demotion handled outside Actualic.")
    async def demotion(self, ctx, member: MemberReference, *, reason: str = "No reason provided."):
        await self.typed_infraction(ctx, member, "demotion", reason)

    async def typed_infraction(self, ctx, member, kind, text):
        from security.staff_infractions import record_infraction

        guild = ctx.guild
        self.ops.private(guild, ctx.channel)
        actor, target = await asyncio.gather(guild.fetch_member(ctx.author.id), guild.fetch_member(member.id))
        self.ops.private(guild, ctx.channel)
        number, note = await record_infraction(self.ops, guild, actor, target, kind, text)
        self.ops.private(guild, ctx.channel)
        created = int(discord.utils.utcnow().timestamp())
        embed = staff_record_card(kind, number, target.id, actor.id, created)
        if note:
            embed.description += f"\n{note}"
        field(embed, "Private case history", f"`{ctx.clean_prefix}staff records {number}`", inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), delete_after=30)

    @staff.command(name="strike", help="Record a private staff strike.")
    async def strike(self, ctx, member: MemberReference, *, reason: str = "No reason provided."):
        await self.typed_infraction(ctx, member, "strike", reason)

    @staff.command(name="suspension", help="Record a staff suspension handled outside Actualic.")
    async def suspension(self, ctx, member: MemberReference, *, reason: str = "No reason provided."):
        await self.typed_infraction(ctx, member, "suspension", reason)

    @staff.command(name="termination", help="Record a staff termination handled outside Actualic.")
    async def termination(self, ctx, member: MemberReference, *, reason: str = "No reason provided."):
        await self.typed_infraction(ctx, member, "termination", reason)

    @staff.command(name="records", help="Receive private staff records by DM. Add a record number to open one case.")
    async def records(self, ctx, number: int = None):
        await self.private_result(ctx, "staff", "" if number is None else str(number))

    @staff.command(
        name="leaderboard",
        help="Receive staff activity and moderation cases by DM.",
    )
    async def leaderboard(self, ctx):
        await self.private_result(ctx, "leaderboard")

    @staff.command(name="expiry", help="Keep new infractions for 1–365 days, or use 0 for no automatic expiry.")
    async def expiry(self, ctx, days: int):
        await self.configure(ctx, "staff", {"infraction_days": days})

    @staff.command(
        name="incidents",
        help="Receive security incidents by DM, or switch incident history on or off.",
    )
    async def incidents(self, ctx, state: str = None):
        if state is None:
            await self.private_result(ctx, "incidents")
        else:
            await self.configure(ctx, "incidents", {"enabled": state_value(state)})

    @staff.command(name="audit", help="Receive the settings change history by DM.")
    async def audit(self, ctx):
        await self.private_result(ctx, "audit")

    @staff.command(
        name="grant",
        help="Set a role's delegated scopes. Omit scopes to remove its grant.",
    )
    async def grant(self, ctx, role: RoleReference, *scopes: str):
        def update(current):
            grants = dict(current.get("grants", {}))
            if scopes:
                grants[str(role.id)] = list(scopes)
            else:
                grants.pop(str(role.id), None)
            return {"grants": grants}

        await self.configure(ctx, "delegation", edit=update)

    @staff.command(
        name="permissions",
        help="Open the staff permissions setup and toggle delegation.",
    )
    async def permissions(self, ctx):
        await self.guide(ctx, "delegation")

    @staff.command(
        name="restrict",
        help="Require delegated moderation scopes as well as native Discord permissions.",
    )
    async def restrict(self, ctx, state: str):
        await self.configure(
            ctx, "delegation", {"restrict_moderation": state_value(state)}
        )

    @staff.command(
        name="configlog",
        help="Privately compare recent safe staff settings and restore a reviewed record.",
    )
    @commands.has_guild_permissions(administrator=True)
    async def configlog(self, ctx, record_id: int = None, confirmation: str = ""):
        from database.ops_store import HISTORY_FIELDS

        records = await self.ops.store.records(ctx.guild.id, ("audit",))
        records = [row for row in records if row["details"].get("after")]
        actor = await confirm_permission(ctx.guild, ctx.author.id, "administrator",
                                         UsageError("You need Administrator to see past settings changes."))
        if record_id is not None and confirmation == "RESTORE":
            row = next((item for item in records if item["id"] == record_id), None)
            if not row:
                raise UsageError("There's no settings change with that number.")
            details = row["details"]
            section = details["setting"]
            before, after = details.get("before", {}), details["after"]
            if (
                not before
                or before.keys() != after.keys()
                or not before.keys() <= HISTORY_FIELDS.get(section, set())
            ):
                raise UsageError(
                    "That change can't be undone here, because some of those settings had never been set before. Change them by hand instead."
                )

            def restore(current):
                if any(current.get(key) != value for key, value in after.items()):
                    raise UsageError(
                        "Those settings have been changed again since then. `.staff configlog` shows the latest."
                    )
                return before

            await self.ops.configure(ctx.guild, actor, section, edit=restore)
            await ctx.send("✅ Restored the reviewed settings and recorded the change.")
            return
        if confirmation:
            raise UsageError("Type RESTORE after the number to confirm.")
        if record_id is not None:
            records = [item for item in records if item["id"] == record_id]
        lines = []
        for row in records[:8]:
            data = row["details"]
            before, after = data.get("before", {}), data["after"]
            changes = ", ".join(
                f"{key}: {before.get(key, 'unset')} → {value}"
                for key, value in after.items()
            )
            lines.append(
                f"**#{row['id']} · {data['setting']}** · <t:{row['created']}:R>\n<@{row['actor']}> · `{row['actor']}` · {changes}"
            )
        message = card(
            "Configuration history",
            "\n\n".join(lines) or "No matching configuration changes.",
        )
        message.set_footer(
            text=f"Restore a reviewed change with {ctx.clean_prefix}staff configlog ID RESTORE"
        )
        try:
            await ctx.author.send(
                embed=message, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden:
            raise UsageError("Actualic couldn't DM you. Allow DMs from this server, then try again.") from None
        await ctx.send("📬 I've sent you the settings changes by DM.")

    @staff.command(name="retention", help="Keep new staff records for 7–365 days.")
    async def retention(self, ctx, days: int):
        await self.configure(ctx, "retention", days)

    @staff.command(name="module", help="Turn a staff or safety module on or off.")
    async def toggle_module(self, ctx, module: str, state: str):
        module = module.casefold()
        if module not in MODULES:
            raise UsageError("Choose a feature from the `.staff` panel.")
        await self.configure(ctx, module, {"enabled": state_value(state)})

    @staff.command(
        name="purge",
        help="Remove this server's staff-operation records for a member or departed-member ID.",
    )
    async def purge(self, ctx, member_id: MemberIDReference, confirm: str):
        if confirm.casefold() != "delete":
            raise UsageError("Type DELETE after the member or ID to confirm removal.")
        await self.private_result(ctx, "purge", f"{member_id} DELETE")

    @staff.command(
        name="scopes", help="List available delegated staff and moderation permissions."
    )
    async def scopes(self, ctx):
        await ctx.send(
            embed=card(
                "Staff permission scopes",
                "\n".join(
                    f"`{scope}` · {perm.replace('_',' ').title()}"
                    for scope, perm in SCOPES.items()
                ),
            )
        )

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Manage appeals or open the appeal inbox.",
    )
    async def appeals(self, ctx):
        await self.guide(ctx, "appeals")

    @appeals.command(name="inbox", help="Receive recent ban appeals by DM.")
    async def inbox(self, ctx):
        await self.private_result(ctx, "appeals")

    @appeals.command(name="review", help="Record an approval or denial for an appeal.")
    async def review(self, ctx, appeal_id: int, decision: str, *, reason: str):
        await self.private_result(ctx, "review", f"{appeal_id} {decision} {reason}")

    @appeals.command(
        name="channel", help="Choose a private destination for appeal notifications."
    )
    async def appeals_channel(self, ctx, channel: TextChannelReference):
        await self.configure(ctx, "appeals", {"channel": str(channel.id)})

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Open phishing protection setup and current settings.",
    )
    async def scam(self, ctx):
        await self.guide(ctx, "scam")

    @scam.command(name="channel", help="Choose a private staff alert channel.")
    async def scam_channel(self, ctx, channel: TextChannelReference):
        await self.configure(ctx, "scam", {"channel": str(channel.id)})

    @scam.command(name="mode", help="Choose alert only, or also remove links that are confirmed scams.")
    async def scam_mode(self, ctx, mode: str):
        await self.configure(ctx, "scam", {"mode": mode.casefold()})

    @scam.command(name="punish", help="Owner or admin: what happens to members who post scam links (alert, timeout, kick, ban or quarantine).")
    async def scam_punish(self, ctx, action: str, duration: str = "1d"):
        from core.command_input import duration_seconds
        from security.auto_actions import choose, missing_permission

        try:
            action = choose(action)
        except commands.BadArgument as error:
            raise UsageError(plain_reason(error)) from None
        patch = {"punish": action}
        if action == "timeout":
            seconds = duration_seconds(duration, maximum=28 * 86400)
            if not seconds or seconds < 60:
                raise UsageError("Use a timeout from 1 minute to 28 days, such as `1h` or `1d`.")
            patch["punish_seconds"] = seconds
        missing = missing_permission(ctx.guild, action)
        await self.configure(ctx, "scam", patch)
        if missing:
            await ctx.send(f"Saved, but Actualic needs **{missing}** before it can do this.")

    @scam.command(name="feed", help="Check phishing feed freshness and availability.")
    async def feed(self, ctx):
        await self.private_result(ctx, "feed")

    @scam.command(
        name="test",
        help="Run a local simulation without opening links or enforcing rules.",
    )
    async def scam_test(self, ctx):
        from security.threat_feed import ThreatFeed

        if not self.ops.allowed(ctx.guild, ctx.author, "scam"):
            raise UsageError("Your role isn't allowed to change scam protection. Ask an administrator.")
        config = self.ops.config(ctx.guild).get("scam", {})
        now = datetime.now(timezone.utc)
        simulation = ThreatFeed()
        sample = "https://actualic-test.invalid/check"
        simulation.entries, simulation.fetched = frozenset({sample}), now
        detected = simulation.match(sample, config.get("trusted", ()), now)
        from security.link_checks import feed_health

        health = feed_health(self.ops, now, bool(config.get("enabled"))) or {"status": "unavailable"}
        feed_status = health["status"].title()
        refreshed = health.get("last_success") or "Never"
        await ctx.send(
            embed=card(
                "Scam protection simulation",
                (
                    "The test link matched."
                    if detected
                    else "The test domain was excluded by your trusted domains."
                )
                + f" No moderation actions were taken.\n\nLive list: {feed_status} · Last refresh: {refreshed}\n{health.get('reason', '')}",
            )
        )

    @scam.command(name="trust", help="Add or remove an exact trusted hostname.")
    async def trust(self, ctx, action: str, hostname: str):
        action = action.casefold()
        if action not in ("add", "remove"):
            raise UsageError("Choose add or remove.")
        from security.threat_feed import domain

        try:
            hostname = domain(hostname)
        except ValueError as error:
            raise UsageError(plain_reason(error)) from None

        def update(cfg):
            trusted = set(cfg.get("trusted", []))
            (trusted.add if action == "add" else trusted.discard)(hostname)
            return {"trusted": sorted(trusted)}

        await self.configure(ctx, "scam", edit=update)

    async def scam_moderator(self, ctx):
        if not self.ops.allowed(ctx.guild, ctx.author, "scam"):
            raise UsageError("Your role isn't allowed to change scam protection. Ask an administrator.")
        try:
            actor = await ctx.guild.fetch_member(ctx.author.id)
        except discord.NotFound:
            raise UsageError("Your role isn't allowed to change scam protection. Ask an administrator.") from None
        if not self.ops.allowed(ctx.guild, actor, "scam"):
            raise UsageError("Your role isn't allowed to change scam protection. Ask an administrator.")
        return actor

    async def scam_change(self, ctx, method, *args, with_actor=False):
        actor = await self.scam_moderator(ctx)
        if with_actor:
            args = (*args, actor.id)
        try:
            return await asyncio.to_thread(method, ctx.guild.id, *args)
        except ValueError as error:
            raise UsageError(plain_reason(error)) from None

    @scam.command(name="block", help="Moderators: flag an exact link, or a whole domain you name, for 90 days.")
    async def scam_block(self, ctx, kind: str, value: str):
        value = await self.scam_change(ctx, self.impl.links.block, kind.casefold(), value, with_actor=True)
        await ctx.send(embed=card(None, f"Messages with `{safe(value, 200)}` now alert staff for 90 days.",
                                  colour=theme.SUCCESS))

    @scam.command(name="unblock", help="Moderators: stop flagging a link or domain.")
    async def scam_unblock(self, ctx, kind: str, value: str):
        value, removed = await self.scam_change(ctx, self.impl.links.unblock, kind.casefold(), value)
        await ctx.send(embed=card(None, f"`{safe(value, 200)}` " + (
            "is no longer flagged." if removed else "wasn't on this server's list."), colour=theme.SUCCESS if removed else theme.NEUTRAL))

    @scam.command(name="allow", help="Moderators: never flag an exact link or a domain in this server.")
    async def scam_allow(self, ctx, kind: str, value: str):
        value = await self.scam_change(ctx, self.impl.links.allow, kind.casefold(), value, with_actor=True)
        await ctx.send(embed=card(None, f"`{safe(value, 200)}` won't be flagged here.", colour=theme.SUCCESS))

    @scam.command(name="disallow", help="Moderators: remove a link or domain from the allowlist.")
    async def scam_disallow(self, ctx, kind: str, value: str):
        value, removed = await self.scam_change(ctx, self.impl.links.disallow, kind.casefold(), value)
        await ctx.send(embed=card(None, f"`{safe(value, 200)}` " + (
            "was removed from the allowlist." if removed else "wasn't allowlisted."), colour=theme.SUCCESS if removed else theme.NEUTRAL))

    @scam.command(name="list", help="Moderators: this server's reviewed links, allowlist and pending reports.")
    async def scam_list(self, ctx):
        await self.scam_moderator(ctx)
        self.ops.private(ctx.guild, ctx.channel)
        blocked, allowed = await asyncio.to_thread(self.impl.links.listing, ctx.guild.id)
        pending = await asyncio.to_thread(self.impl.links.pending, ctx.guild.id)
        embed = card("Scam links", "Feed data isn't listed here; only your moderators' decisions.", colour=theme.SECURITY)
        field(embed, "Flagged", "\n".join(
            f"{row['kind']} `{safe(row['value'], 120)}`" + (" · expired" if row["expired"] else f" · checked <t:{row['verified']}:d>")
            for row in blocked[:15]) or "None", inline=False)
        field(embed, "Allowlist", "\n".join(f"{row['kind']} `{safe(row['value'], 120)}`" for row in allowed[:15]) or "None", inline=False)
        field(embed, "Waiting for review", "\n".join(
            f"#{row['id']} `{safe(row['url'], 120)}` · <@{row['reporter']}>" for row in pending[:10]) or "None", inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @scam.command(name="report", help="Report a suspicious link for moderators to review. Actualic doesn't open it.")
    @commands.cooldown(1, 60, commands.BucketType.member)
    async def scam_report(self, ctx, link: str):
        if not self.ops.config(ctx.guild).get("scam", {}).get("enabled"):
            raise UsageError("Scam protection is off in this server.")
        try:
            number = await asyncio.to_thread(self.impl.links.report, ctx.guild.id, link, ctx.author.id)
        except ValueError as error:
            raise UsageError(plain_reason(error)) from None
        await ctx.send(f"✅ Thanks. Report #{number} is waiting for a moderator.", delete_after=15)

    @scam.command(name="approve", help="Moderators: approve a report. Choose url (exact link) or domain.")
    async def scam_approve(self, ctx, report: int, scope: str = "url"):
        scope = scope.casefold()
        if scope not in ("url", "domain"):
            raise UsageError("Choose url or domain.")
        actor = await self.scam_moderator(ctx)
        try:
            value = await asyncio.to_thread(self.impl.links.decide, ctx.guild.id, report, actor.id, True, scope)
        except ValueError as error:
            raise UsageError(plain_reason(error)) from None
        await ctx.send(embed=card(None, f"Report #{report} approved: `{safe(value, 200)}` now alerts staff.",
                                  colour=theme.SUCCESS))

    @scam.command(name="reject", help="Moderators: reject a report without flagging anything.")
    async def scam_reject(self, ctx, report: int):
        actor = await self.scam_moderator(ctx)
        try:
            await asyncio.to_thread(self.impl.links.decide, ctx.guild.id, report, actor.id, False)
        except ValueError as error:
            raise UsageError(plain_reason(error)) from None
        await ctx.send(embed=card(None, f"Report #{report} rejected.", colour=theme.SUCCESS))

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Set up verification for new members, on verify.actualic.net.",
    )
    async def verification(self, ctx):
        await self.guide(ctx, "verification")

    @verification.command(
        name="setup",
        help="Choose the minimum account age, the verified role and the channels it opens.",
    )
    async def verification_setup(
        self, ctx, days: int, role: RoleReference, *gates: TextChannelReference
    ):
        if not gates:
            raise UsageError("Choose at least one channel that opens once someone is verified, such as #members.")
        await self.configure(
            ctx,
            "verification",
            {
                "min_days": days,
                "role": str(role.id),
                "gates": [str(g.id) for g in gates],
            },
        )

    @staticmethod
    def website_cog(ctx):
        cog = ctx.bot.get_cog("WebVerification")
        if cog is None:
            raise UsageError("Verification isn't working right now. Try again in a few minutes.")
        return cog

    @verification.command(
        name="server",
        help="Owner: hide every channel from new members until they verify. Shows what will change first."
    )
    async def verification_server(self, ctx):
        from security.staff_panel import ServerVerification

        if ctx.author.id != ctx.guild.owner_id:
            raise UsageError("Only the server owner can set this up.")
        view = ServerVerification(ctx, self.website_cog(ctx))
        view.message = await ctx.send(embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none())

    @verification.command(
        name="undo", help="Owner: put back every channel permission the server setup changed, and turn verification off."
    )
    async def verification_undo(self, ctx):
        cog = self.website_cog(ctx)
        async with ctx.typing():
            restored, failed = await cog.undo_server(ctx.guild, ctx.author)
        text = (f"Verification is off, and {restored} channels are back how they were. "
                "Anything you've changed since was left alone. Both roles are still there.")
        if failed:
            text += f"\n{failed} couldn't be changed. Give Actualic Manage Permissions there and run this again."
        await ctx.send(embed=card("Verification undone", text, colour=theme.WARNING if failed else theme.SUCCESS))

    @verification.command(
        name="unverified", help="Owner: give new members this role, and take it off when they verify. Use off to stop."
    )
    async def verification_unverified(self, ctx, *, role: str):
        if role.casefold() in ("off", "none"):
            if self.ops.config(ctx.guild).get("verification", {}).get("server"):
                raise UsageError("Your channels are hidden from this role. Use `.verification undo` to put them back first.")
            await self.configure(ctx, "verification", {"unverified": None})
            return
        chosen = await RoleReference().convert(ctx, role)
        if self.ops.config(ctx.guild).get("verification", {}).get("server"):
            raise UsageError("To change the role for the whole server, run `.verification server` again.")
        await self.configure(ctx, "verification", {"unverified": str(chosen.id)})

    @verification.command(
        name="method", help="Choose how members verify: website (the default) or command, which only checks account age."
    )
    async def verification_method(self, ctx, method: str):
        method = method.casefold()
        if method not in ("command", "web", "website"):
            raise UsageError("Choose `website` or `command`.")
        await self.configure(ctx, "verification", {"method": "command" if method == "command" else "web"})

    @verification.command(
        name="review",
        help="Choose who waits for staff to approve them: young, spammer, rejoin, default_avatar, raid. Use none for no reviews.",
    )
    async def verification_review(self, ctx, *rules: str):
        from security.web_verification import RULES

        chosen = [] if [r.casefold() for r in rules] == ["none"] else [r.casefold() for r in rules]
        unknown = [r for r in chosen if r not in RULES]
        if unknown or not rules:
            raise UsageError("Choose from " + ", ".join(f"`{r}`" for r in RULES) + ", or `none`.")
        await self.configure(ctx, "verification", {"review": chosen})

    @verification.command(
        name="panel", help="Post the verify message and its button in a channel new members can see."
    )
    async def verification_panel(self, ctx, channel: TextChannelReference):
        cog = ctx.bot.get_cog("WebVerification")
        if cog is None:
            raise UsageError("Website verification isn't available on this copy of Actualic.")
        note = await cog.publish(ctx.guild, ctx.author, channel)
        await ctx.send(embed=card("Verify message posted", note, colour=theme.SUCCESS))

    @verification.command(
        name="embed", aliases=["message"],
        help="Change the title, text, colour, picture and button of the verify message, with a preview."
    )
    async def verification_embed(self, ctx):
        from security.verify_message import MessageEditor

        cog = ctx.bot.get_cog("WebVerification")
        if cog is None:
            raise UsageError("Website verification isn't available on this copy of Actualic.")
        cog.require_staff(ctx.guild, ctx.author)
        editor = MessageEditor(ctx, cog)
        editor.message = await ctx.send("This is what new members see.", embed=editor.preview(), view=editor)

    @verification.command(
        name="extra", help="Give up to 5 more roles when someone verifies, such as Member. Use none to clear them."
    )
    async def verification_extra(self, ctx, *roles: str):
        if [r.casefold() for r in roles] == ["none"]:
            await self.configure(ctx, "verification", {"extra": []})
            return
        if not roles:
            raise UsageError("Name the roles, for example `verification extra @Member`, or `none`.")
        converter = RoleReference()
        chosen = [await converter.convert(ctx, role) for role in roles]
        await self.configure(ctx, "verification", {"extra": [role.id for role in chosen]})

    @verification.command(
        name="lobby", help="Hide the channel with the Verify button or .verify from verified members. Use off to stop."
    )
    async def verification_lobby(self, ctx, channel: str):
        if channel.casefold() in ("off", "none"):
            await self.configure(ctx, "verification", {"lobby": None})
            return
        target = await TextChannelReference().convert(ctx, channel)
        await self.configure(ctx, "verification", {"lobby": target.id})

    @verification.command(name="logs", help="Receive recent verification events by DM.")
    async def verification_logs(self, ctx):
        await self.private_result(ctx, "verification")

    @verification.command(
        name="channel", help="Choose a private staff channel for verification logs and reviews."
    )
    async def verification_channel(self, ctx, channel: TextChannelReference):
        await self.configure(ctx, "verification", {"channel": str(channel.id)})

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Manage custom replies, keyword rules and join notices.",
    )
    async def automation(self, ctx):
        await self.guide(ctx, "automation")

    async def append_rule(self, ctx, rule):
        await self.configure(
            ctx, "automation", edit=lambda cfg: {"rules": [*cfg.get("rules", []), rule]}
        )

    @automation.command(
        name="reply", help="Create a custom prefix command that replies with a message."
    )
    async def automation_reply(self, ctx, name: str, *, message: str):
        await self.append_rule(
            ctx,
            {"trigger": "command", "match": name, "action": "reply", "text": message},
        )

    @automation.command(
        name="keyword",
        help="Reply when a message contains a keyword. Quote a multiword keyword.",
    )
    async def automation_keyword(self, ctx, keyword: str, *, message: str):
        await self.append_rule(
            ctx,
            {
                "trigger": "keyword",
                "match": keyword,
                "action": "reply",
                "text": message,
            },
        )

    @automation.command(
        name="welcome",
        help="Send a fixed welcome message to a channel when a member joins.",
    )
    async def automation_welcome(
        self, ctx, channel: TextChannelReference, *, message: str
    ):
        await self.append_rule(
            ctx,
            {
                "trigger": "join",
                "action": "send",
                "channel": str(channel.id),
                "text": message,
            },
        )

    @automation.command(
        name="template",
        help="Add the rules or welcome template. Welcome requires a channel.",
    )
    async def automation_template(
        self, ctx, name: str, channel: TextChannelReference = None
    ):
        name = name.casefold()
        if name not in TEMPLATES:
            raise UsageError("Choose rules or welcome.")
        rule = {"template": name}
        if channel is not None:
            rule["channel"] = str(channel.id)
        await self.append_rule(ctx, rule)

    @automation.command(
        name="run",
        help="Run a saved custom command, including names shared with built-in commands.",
    )
    async def automation_run(self, ctx, name: str):
        if not await self.impl.automate(
            ctx.guild, ctx.author, "command", name.casefold(), ctx.channel
        ):
            raise UsageError("There's no custom command with that name here.")

    @automation.command(name="list", help="List stable rule IDs, triggers and actions.")
    async def automation_list(self, ctx):
        if not self.ops.allowed(ctx.guild, ctx.author, "automation"):
            raise UsageError("Your role isn't allowed to change automatic replies. Ask an administrator.")
        rules = self.ops.config(ctx.guild).get("automation", {}).get("rules", [])
        lines = [
            f"**{number}.** `{automation_rule_id(rule)}` · {rule['trigger'].title()} · {safe(rule.get('match') or 'New member',100)} → {rule['action']}"
            for number, rule in enumerate(rules, 1)
        ]
        await ctx.send(
            embed=card("Automation rules", "\n".join(lines) or "No rules configured.")
        )

    @automation.command(
        name="remove",
        help="Remove a rule by the ID or number shown in automation list.",
    )
    async def automation_remove(self, ctx, number: str):
        def update(cfg):
            rules = list(cfg.get("rules", []))
            index = rule_position(rules, number)
            del rules[index]
            return {"rules": rules}

        await self.configure(ctx, "automation", edit=update)

    @automation.command(
        name="options",
        help="Set an existing rule's minimum account age and cooldown in seconds.",
    )
    async def automation_options(self, ctx, number: str, min_days: int, cooldown: int):
        def update(cfg):
            rules = list(cfg.get("rules", []))
            index = rule_position(rules, number)
            rules[index] = {
                **rules[index],
                "id": automation_rule_id(rules[index]),
                "min_days": min_days,
                "cooldown": cooldown,
            }
            return {"rules": rules}

        await self.configure(ctx, "automation", edit=update)

    @automation.command(
        name="action",
        help="Change a rule to reply, send or alert. Send and alert need a destination.",
    )
    async def automation_action(
        self, ctx, number: str, action: str, channel: TextChannelReference = None
    ):
        def update(cfg):
            rules = list(cfg.get("rules", []))
            index = rule_position(rules, number)
            rules[index] = {
                **rules[index],
                "id": automation_rule_id(rules[index]),
                "action": action.casefold(),
                "channel": str(channel.id) if channel else None,
            }
            return {"rules": rules}

        await self.configure(ctx, "automation", edit=update)
