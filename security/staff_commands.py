"""Discord-first setup for staff and safety features."""

import asyncio
from datetime import datetime, timezone
import os

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_input import (
    MemberIDReference,
    MemberReference,
    RoleReference,
    TextChannelReference,
)
from core.command_ui import OwnedView, UsageError, card, field, safe
from security.ops_policy import (
    MODULES,
    SCOPES,
    TEMPLATES,
    automation_rule_id,
    rule_position,
)

STAFF_ACTION_STYLE = {
    "note": ("Staff note", "reply_info", theme.INFORMATION),
    "infraction": ("Staff infraction", "mod_warn", theme.WARNING),
    "strike": ("Staff strike", "mod_warn", theme.WARNING),
    "suspension": ("Staff suspension", "mod_timeout", theme.ERROR),
    "termination": ("Staff termination", "mod_ban", theme.CRITICAL),
}


def staff_record_card(kind, number, subject, actor, created, *, reason=None):
    label, emoji, colour = STAFF_ACTION_STYLE[kind]
    description = f"**Staff member** <@{subject}>\n**Issued by** <@{actor}>"
    if reason is None:
        description += "\n-# Recorded for staff review. Discord roles were unchanged."
    embed = card(prefix(emoji, label, limit=256), description, colour=colour)
    if reason is not None:
        field(embed, "Note" if kind == "note" else "Reason", safe(reason, 1024), inline=False)
    embed.add_field(name="Staff record", value=f"`#{number}`")
    embed.add_field(name="Issued", value=f"<t:{created}:f>")
    return embed


GUIDES = {
    "staff": (
        "Staff",
        "staff note @Member Follow-up needed",
        "Private notes, infractions and team activity.",
    ),
    "appeals": (
        "Appeals",
        "appeals channel #staff-log",
        "Review ban appeals in a private staff channel.",
    ),
    "scam": (
        "Scam protection",
        "scam channel #staff-log",
        "Choose an alert destination before enabling. Default mode is alert only.",
    ),
    "verification": (
        "Verification",
        "verification setup 7 @Verified #members",
        "Set a minimum account age, role and one or more member channels.",
    ),
    "automation": (
        "Automation",
        "automation template rules",
        "Create replies and notices from rules or templates.",
    ),
    "delegation": (
        "Staff permissions",
        "staff grant @Moderators staff_read staff_write",
        "Role grants still require the corresponding Discord permissions.",
    ),
    "incidents": (
        "Incidents",
        "staff incidents",
        "Record protection events for private staff review.",
    ),
}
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


class StaffSetup(OwnedView):
    def __init__(self, ctx, ops, selected):
        super().__init__(ctx)
        self.ops, self.selected = ops, selected
        allowed = [
            section
            for section in MODULES
            if ops.allowed(ctx.guild, ctx.author, section)
        ]
        self.module.options = [
            discord.SelectOption(
                label=GUIDES[key][0], value=key, default=key == selected
            )
            for key in allowed
        ]
        self.busy = False

    def embed(self):
        name, example, summary = GUIDES[self.selected]
        cfg = self.ops.config(self.ctx.guild).get(self.selected, {})
        active = cfg.get("enabled", False)
        self.enable.disabled = active
        self.disable.disabled = not active
        if self.selected == "verification" and self.ctx.author.id == self.ctx.guild.owner_id:
            if self.edit_verification not in self.children:
                self.add_item(self.edit_verification)
        else:
            self.remove_item(self.edit_verification)
        embed = card(name, summary, colour=theme.SECURITY)
        field(embed, "Status", "Enabled" if active else "Disabled")
        if cfg.get("channel"):
            field(embed, "Staff channel", f"<#{cfg['channel']}>")
        if self.selected == "verification" and cfg.get("role"):
            field(embed, "Verification role", f"<@&{cfg['role']}>")
            field(embed, "Minimum age", f"{cfg.get('min_days',0)} days")
            field(embed, "Method", "Website (verify.actualic.net)" if cfg.get("method") == "web" else "Command")
            if cfg.get("extra"):
                field(embed, "Also given", " ".join(f"<@&{rid}>" for rid in cfg["extra"]))
            if cfg.get("lobby"):
                field(embed, "Verify channel", f"<#{cfg['lobby']}> (hidden once verified)")
            field(
                embed,
                "Gate channels",
                " ".join(f"<#{cid}>" for cid in cfg.get("gates", [])[:10]) or "None",
                inline=False,
            )
        elif self.selected == "automation":
            field(embed, "Saved rules", str(len(cfg.get("rules", []))))
        elif self.selected == "scam":
            field(
                embed,
                "Mode",
                (
                    "Remove matching messages"
                    if cfg.get("mode") == "delete"
                    else "Alert only"
                ),
            )
            from security.auto_actions import LABELS
            from core.command_input import duration_label

            punish = cfg.get("punish", "alert")
            field(
                embed,
                "Punishment",
                LABELS.get(punish, punish)
                + (f" for {duration_label(cfg.get('punish_seconds', 86400))}" if punish == "timeout" else "")
                + f"\n-# `{self.ctx.clean_prefix}scam punish <alert|timeout|kick|ban|quarantine>`",
            )
        field(
            embed,
            "Set up in Discord",
            f"`{self.ctx.clean_prefix}{example}`",
            inline=False,
        )
        embed.set_footer(text="Staff setup · Controls expire after 3 minutes")
        return embed

    @discord.ui.button(label="Set up verification", style=discord.ButtonStyle.primary)
    async def edit_verification(self, interaction, button):
        if (
            self.selected != "verification"
            or interaction.guild is None
            or interaction.user.id != interaction.guild.owner_id
        ):
            await interaction.response.send_message(
                "Only the current server owner can set verification gates.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(VerificationSetup(self))

    async def current_member(self, interaction, section):
        guild = interaction.guild
        if (
            self.is_finished()
            or guild is None
            or guild.id != self.ctx.guild.id
            or self.ctx.bot.feature_state.data.get("maintenance")
            or getattr(self.ctx.bot, "staff_ops_unavailable", False) is True
            or getattr(self.ctx.bot, "staff_ops", None) is not self.ops
        ):
            raise UsageError("Setup controls are unavailable. Open a fresh panel.")
        member = await guild.fetch_member(interaction.user.id)
        if not self.ops.allowed(guild, member, section):
            raise UsageError("Your current role cannot configure this module.")
        return member

    @discord.ui.select(placeholder="Choose a staff or safety module")
    async def module(self, interaction, select):
        section = select.values[0]
        await interaction.response.defer()
        try:
            await self.current_member(interaction, section)
        except (UsageError, discord.HTTPException, OSError) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not verify your server permissions."
                ),
                ephemeral=True,
            )
            return
        self.selected = section
        for option in select.options:
            option.default = option.value == section
        await interaction.edit_original_response(embed=self.embed(), view=self)

    async def toggle(self, interaction, enabled):
        if self.busy:
            await interaction.response.send_message(
                "A settings change is already in progress.", ephemeral=True
            )
            return
        self.busy = True
        section = self.selected
        try:
            await interaction.response.defer()
            member = await self.current_member(interaction, section)
            await self.ops.configure(
                interaction.guild, member, section, {"enabled": enabled}
            )
            await interaction.edit_original_response(embed=self.embed(), view=self)
        except (UsageError, discord.HTTPException, OSError) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not verify your server permissions or update this panel."
                ),
                ephemeral=True,
            )
        finally:
            self.busy = False

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success)
    async def enable(self, interaction, button):
        await self.toggle(interaction, True)

    @discord.ui.button(label="Disable", style=discord.ButtonStyle.secondary)
    async def disable(self, interaction, button):
        await self.toggle(interaction, False)


class VerificationSetup(discord.ui.Modal, title="Account-age verification"):
    def __init__(self, panel):
        super().__init__(timeout=120)
        self.panel = panel
        self.role = discord.ui.RoleSelect()
        self.gates = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text], min_values=1, max_values=10
        )
        self.days = discord.ui.TextInput(max_length=4, placeholder="7")
        self.add_item(discord.ui.Label(text="Verification role", component=self.role))
        self.add_item(
            discord.ui.Label(
                text="Member channels unlocked by this role", component=self.gates
            )
        )
        self.add_item(
            discord.ui.Label(text="Minimum account age in days", component=self.days)
        )

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            member = await self.panel.current_member(interaction, "verification")
            await self.panel.ops.configure(
                interaction.guild,
                member,
                "verification",
                {
                    "role": str(self.role.values[0].id),
                    "gates": [str(c.id) for c in self.gates.values],
                    "min_days": self.days.value,
                },
            )
        except (UsageError, ValueError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except (discord.HTTPException, OSError):
            await interaction.followup.send(
                "Could not confirm permissions or save these settings.", ephemeral=True
            )
            return
        if not self.panel.is_finished() and self.panel.message:
            try:
                await self.panel.message.edit(embed=self.panel.embed(), view=self.panel)
            except discord.HTTPException:
                pass
        await interaction.followup.send(
            "Verification settings saved. Enable verification from the setup panel when ready.",
            ephemeral=True,
        )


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

    async def configure(self, ctx, section, patch=None, *, edit=None):
        try:
            await self.ops.configure(ctx.guild, ctx.author, section, patch, edit=edit)
        except (ValueError, TypeError) as error:
            raise UsageError(str(error)) from None
        name = GUIDES[section][0] if section in GUIDES else "Retention"
        await ctx.send(embed=card(name, "Settings saved.", colour=theme.SUCCESS))

    async def guide(self, ctx, section):
        if not self.ops.allowed(ctx.guild, ctx.author, section):
            raise UsageError("You lack permission to configure that module.")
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
        name="infraction",
        help="Record a staff infraction without applying a Discord punishment.",
    )
    async def infraction(self, ctx, member: MemberReference, *, text: str):
        await self.typed_infraction(ctx, member, "infraction", text)

    async def typed_infraction(self, ctx, member, kind, text):
        guild = ctx.guild
        self.ops.private(guild, ctx.channel)
        actor, target = await asyncio.gather(guild.fetch_member(ctx.author.id), guild.fetch_member(member.id))
        self.ops.private(guild, ctx.channel)
        number = await self.ops.staff_action(
            guild, actor, "infraction", target, text, outcome=None if kind == "infraction" else kind,
        )
        self.ops.private(guild, ctx.channel)
        created = int(discord.utils.utcnow().timestamp())
        embed = staff_record_card(kind, number, target.id, actor.id, created)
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
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError("You need Administrator to read configuration history.")
        if record_id is not None and confirmation == "RESTORE":
            row = next((item for item in records if item["id"] == record_id), None)
            if not row:
                raise UsageError("That configuration revision is unavailable.")
            details = row["details"]
            section = details["setting"]
            before, after = details.get("before", {}), details["after"]
            if (
                not before
                or before.keys() != after.keys()
                or not before.keys() <= HISTORY_FIELDS.get(section, set())
            ):
                raise UsageError(
                    "This revision includes values without a previous explicit setting."
                )

            def restore(current):
                if any(current.get(key) != value for key, value in after.items()):
                    raise UsageError(
                        "Those settings changed since this revision. Review the latest history."
                    )
                return before

            await self.ops.configure(ctx.guild, actor, section, edit=restore)
            await ctx.send("Restored the reviewed settings and recorded the change.")
            return
        if confirmation:
            raise UsageError("Use RESTORE to confirm.")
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
                f"**#{row['id']} · {data['setting']}** · <t:{row['created']}:R>\nActor `{row['actor']}` · {changes}"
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
            raise UsageError("Allow DMs to see configuration history.") from None
        await ctx.send("Sent the configuration history by DM.")

    @staff.command(name="retention", help="Keep new staff records for 7–365 days.")
    async def retention(self, ctx, days: int):
        await self.configure(ctx, "retention", days)

    @staff.command(name="module", help="Turn a staff or safety module on or off.")
    async def toggle_module(self, ctx, module: str, state: str):
        module = module.casefold()
        if module not in MODULES:
            raise UsageError("Choose a module from the staff setup panel.")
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

    @scam.command(name="mode", help="Choose alert only or remove exact feed matches.")
    async def scam_mode(self, ctx, mode: str):
        await self.configure(ctx, "scam", {"mode": mode.casefold()})

    @scam.command(name="punish", help="Owner or admin: what happens to members who post scam links (alert, timeout, kick, ban or quarantine).")
    async def scam_punish(self, ctx, action: str, duration: str = "1d"):
        from core.command_input import duration_seconds
        from security.auto_actions import choose, missing_permission

        try:
            action = choose(action)
        except commands.BadArgument as error:
            raise UsageError(str(error)) from None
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
            raise UsageError("You lack the scam settings permission.")
        config = self.ops.config(ctx.guild).get("scam", {})
        now = datetime.now(timezone.utc)
        simulation = ThreatFeed()
        sample = "https://actualic-test.invalid/check"
        simulation.entries, simulation.fetched = frozenset({sample}), now
        detected = simulation.match(sample, config.get("trusted", ()), now)
        live = getattr(self.ops, "feed", None)
        health = (
            live.health(now, os.getenv("ACTUALIC_OPENPHISH") == "1", guild_enabled=bool(config.get("enabled")))
            if live
            else {"status": "unavailable"}
        )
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
                + f" No moderation actions were taken.\n\nLive provider: {feed_status} · Last refresh: {refreshed}\n{health.get('reason', '')}",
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
            raise UsageError(str(error)) from None

        def update(cfg):
            trusted = set(cfg.get("trusted", []))
            (trusted.add if action == "add" else trusted.discard)(hostname)
            return {"trusted": sorted(trusted)}

        await self.configure(ctx, "scam", edit=update)

    async def scam_moderator(self, ctx):
        """Fetch the moderator again and recheck the scam scope before any change."""
        if not self.ops.allowed(ctx.guild, ctx.author, "scam"):
            raise UsageError("You lack the scam settings permission.")
        try:
            actor = await ctx.guild.fetch_member(ctx.author.id)
        except discord.NotFound:
            raise UsageError("You lack the scam settings permission.") from None
        if not self.ops.allowed(ctx.guild, actor, "scam"):
            raise UsageError("You lack the scam settings permission.")
        return actor

    async def scam_change(self, ctx, method, *args, with_actor=False):
        actor = await self.scam_moderator(ctx)
        if with_actor:
            args = (*args, actor.id)
        try:
            return await asyncio.to_thread(method, ctx.guild.id, *args)
        except ValueError as error:
            raise UsageError(str(error)) from None

    @scam.command(name="block", help="Moderators: flag an exact link, or a whole domain you name, for 90 days.")
    async def scam_block(self, ctx, kind: str, value: str):
        value = await self.scam_change(ctx, self.impl.links.block, kind.casefold(), value, with_actor=True)
        await ctx.send(embed=card("Scam links", f"Messages with `{safe(value, 200)}` now alert staff for 90 days. "
                                  "Reviewed links never remove messages.", colour=theme.SUCCESS))

    @scam.command(name="unblock", help="Moderators: stop flagging a link or domain.")
    async def scam_unblock(self, ctx, kind: str, value: str):
        value, removed = await self.scam_change(ctx, self.impl.links.unblock, kind.casefold(), value)
        await ctx.send(embed=card("Scam links", f"`{safe(value, 200)}` " + (
            "is no longer flagged." if removed else "wasn't on this server's list."), colour=theme.SUCCESS))

    @scam.command(name="allow", help="Moderators: never flag an exact link or a domain in this server.")
    async def scam_allow(self, ctx, kind: str, value: str):
        value = await self.scam_change(ctx, self.impl.links.allow, kind.casefold(), value, with_actor=True)
        await ctx.send(embed=card("Scam links", f"`{safe(value, 200)}` is allowlisted in this server.", colour=theme.SUCCESS))

    @scam.command(name="disallow", help="Moderators: remove a link or domain from the allowlist.")
    async def scam_disallow(self, ctx, kind: str, value: str):
        value, removed = await self.scam_change(ctx, self.impl.links.disallow, kind.casefold(), value)
        await ctx.send(embed=card("Scam links", f"`{safe(value, 200)}` " + (
            "was removed from the allowlist." if removed else "wasn't allowlisted."), colour=theme.SUCCESS))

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
            raise UsageError(str(error)) from None
        await ctx.send(f"Thanks. Report #{number} is waiting for a moderator.", delete_after=15)

    @scam.command(name="approve", help="Moderators: approve a report. Choose url (exact link) or domain.")
    async def scam_approve(self, ctx, report: int, scope: str = "url"):
        scope = scope.casefold()
        if scope not in ("url", "domain"):
            raise UsageError("Choose url or domain.")
        actor = await self.scam_moderator(ctx)
        try:
            value = await asyncio.to_thread(self.impl.links.decide, ctx.guild.id, report, actor.id, True, scope)
        except ValueError as error:
            raise UsageError(str(error)) from None
        await ctx.send(embed=card("Scam links", f"Report #{report} approved: `{safe(value, 200)}` now alerts staff.",
                                  colour=theme.SUCCESS))

    @scam.command(name="reject", help="Moderators: reject a report without flagging anything.")
    async def scam_reject(self, ctx, report: int):
        actor = await self.scam_moderator(ctx)
        try:
            await asyncio.to_thread(self.impl.links.decide, ctx.guild.id, report, actor.id, False)
        except ValueError as error:
            raise UsageError(str(error)) from None
        await ctx.send(embed=card("Scam links", f"Report #{report} rejected.", colour=theme.SUCCESS))

    @commands.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Configure account-age verification. Members use verify.",
    )
    async def verification(self, ctx):
        await self.guide(ctx, "verification")

    @verification.command(
        name="setup",
        help="Set minimum account age, a dedicated role and at least one gate channel.",
    )
    async def verification_setup(
        self, ctx, days: int, role: RoleReference, *gates: TextChannelReference
    ):
        if not gates:
            raise UsageError("Select at least one gate channel, such as #members.")
        await self.configure(
            ctx,
            "verification",
            {
                "min_days": days,
                "role": str(role.id),
                "gates": [str(g.id) for g in gates],
            },
        )

    @verification.command(
        name="method", help="Verify with the command (account age only) or the website (check, sign-in and reviews)."
    )
    async def verification_method(self, ctx, method: str):
        method = method.casefold()
        if method not in ("command", "web", "website"):
            raise UsageError("Choose `command` or `web`.")
        await self.configure(ctx, "verification", {"method": "command" if method == "command" else "web"})

    @verification.command(
        name="review",
        help="Choose what sends a website verification to staff review: young, spammer, rejoin, default_avatar, raid. Use none for no reviews.",
    )
    async def verification_review(self, ctx, *rules: str):
        from security.web_verification import RULES

        chosen = [] if [r.casefold() for r in rules] == ["none"] else [r.casefold() for r in rules]
        unknown = [r for r in chosen if r not in RULES]
        if unknown or not rules:
            raise UsageError("Choose from " + ", ".join(f"`{r}`" for r in RULES) + ", or `none`.")
        await self.configure(ctx, "verification", {"review": chosen})

    @verification.command(
        name="panel", help="Post a Verify button for website verification in the channel new members can see."
    )
    async def verification_panel(self, ctx, channel: TextChannelReference):
        cog = ctx.bot.get_cog("WebVerification")
        if cog is None:
            raise UsageError("Website verification isn't available on this copy of Actualic.")
        await cog.post_panel(ctx.guild, ctx.author, channel)
        cfg = self.ops.config(ctx.guild).get("verification", {})
        note = ""
        if not cfg.get("lobby") and ctx.author.id == ctx.guild.owner_id:
            try:
                await self.ops.configure(ctx.guild, ctx.author, "verification", {"lobby": channel.id})
                note = " Verified members won't see this channel any more."
            except UsageError as error:
                note = f" It's still visible to verified members: {error}"
        elif not cfg.get("lobby"):
            note = " The server owner can hide it from verified members with `verification lobby`."
        await ctx.send(f"Posted the Verify button in {channel.mention}.{note}")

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
        name="lobby", help="Hide the channel with the Verify button or ?verify from verified members. Use off to stop."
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
        name="channel", help="Choose a private destination for verification logs."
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
            raise UsageError("That custom command is unavailable in this channel.")

    @automation.command(name="list", help="List stable rule IDs, triggers and actions.")
    async def automation_list(self, ctx):
        if not self.ops.allowed(ctx.guild, ctx.author, "automation"):
            raise UsageError("You lack the automation permission.")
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
                "action": action,
                "channel": str(channel.id) if channel else None,
            }
            return {"rules": rules}

        await self.configure(ctx, "automation", edit=update)
