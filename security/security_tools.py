import asyncio
from functools import partial
from collections import OrderedDict
from copy import deepcopy
from time import monotonic

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_input import OwnerSettingsRequired, duration_label, is_server_owner, require_server_owner
from security.protection_common import administrator
from core.command_ui import (
    usage_text,
    record_pages,
    PagesView,
    OwnedView,
    UsageError,
    card,
    field,
)
from core.permissions import has_permission

SENSITIVE = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "mention_everyone",
)


def audit_roles(guild):
    for role in guild.roles:
        perms = [p.replace("_", " ") for p in SENSITIVE if getattr(role.permissions, p)]
        if perms:
            yield role.mention, ", ".join(perms)


def recommendations(guild, service):
    cfg = service.config(guild.id)
    try:
        service.validate_alert_channel(guild)
    except UsageError as error:
        yield (
            "Choose **Set up alerts** and select a staff channel."
            if not cfg["alert_channel"]
            else str(error)
        )
    else:
        channel = guild.get_channel(cfg["alert_channel"])
        if channel.permissions_for(guild.default_role).view_channel:
            yield "Everyone can view the alert channel. Review access before posting moderation details."
    if cfg["antinuke"] == "off":
        yield "Open **Anti-nuke** and choose **Enable alerts only** to monitor destructive actions."
    elif not guild.me.guild_permissions.view_audit_log:
        yield "Grant Actualic View Audit Log to receive anti-nuke events."
    if cfg["automod"] == "off":
        yield "Open **Spam filter** and choose **Enable spam alerts** to monitor message floods."
    if cfg["raid_mode"] == "off":
        yield "Enable join alerts with `?security raid alerts`."


def audit_report(ctx, service):
    embed = card(
        "Server security audit",
        "Review each grant with your staff. Listed permissions can be intentional.",
        ctx=ctx,
    )
    for name, value in audit_roles(ctx.guild):
        embed.add_field(name="Privileged role", value=f"{name} · {value}", inline=False)
    for channel in ctx.guild.channels:
        overwrite = channel.overwrites_for(ctx.guild.default_role)
        grants = [
            p.replace("_", " ")
            for p in SENSITIVE
            if getattr(overwrite, p, None) is True
        ]
        if grants:
            embed.add_field(
                name="Explicit @everyone channel grant",
                value=f"{channel.mention} · {', '.join(grants)}",
                inline=False,
            )
    for item in recommendations(ctx.guild, service):
        embed.add_field(name="Configuration review", value=item, inline=False)
    if not embed.fields:
        field(embed, "Result", "No findings in the checks performed.")
    return embed


def spam_response(cfg):
    if cfg["automod"] == "delete" and cfg["spam_timeout"]:
        return f"delete, alert and time out for {duration_label(cfg['spam_timeout'])}"
    return {"off": "off", "alerts": "alert staff", "delete": "delete and alert"}[cfg["automod"]]


def protection_states(cfg):
    """(on, one line saying what it does) for each protection on the overview."""
    trigger = ("first qualifying action" if cfg["preset"] == "harsh"
               else f"{cfg['threshold']} actions in {cfg['window']}s")
    antinuke = {"alerts": f"alert staff · {trigger}", "quarantine": f"quarantine · {trigger}"}
    recovery = {"approval": "staff approve each restore", "auto": "restores on its own"}
    joins = f"{cfg['raid_count']} accounts in {cfg['raid_seconds']}s"
    return (
        (cfg["antinuke"] != "off", f"Anti-nuke · {antinuke.get(cfg['antinuke'], cfg['antinuke'])}"),
        (cfg["automod"] != "off", f"Spam filter · {spam_response(cfg)}"),
        (cfg["raid_mode"] != "off", "Join alerts · " + (
            "off" if cfg["raid_mode"] == "off" else
            f"{'contain' if cfg['raid_mode'] == 'contain' else 'alert staff'} · {joins}")),
        (cfg["recovery"] != "off", f"Channel recovery · {recovery.get(cfg['recovery'], cfg['recovery'])}"),
    )


def dashboard(ctx, service):
    cfg = service.config(ctx.guild.id)
    states = protection_states(cfg)
    on = [line for active, line in states if active]
    off = [line for active, line in states if not active]
    embed = card("Server protection", f"## {len(on)} of {len(states)} protections on", colour=theme.SECURITY)
    embed.remove_footer()
    embed.timestamp = None
    if on:
        field(embed, "Watching", "\n".join(prefix("reply_success", line) for line in on), inline=False)
    if off:
        field(embed, "Switched off", "\n".join(prefix("reply_error", line) for line in off), inline=False)
    channel = ctx.guild.get_channel(cfg["alert_channel"] or 0)
    field(
        embed,
        "Alerts go to",
        channel.mention if channel else "Nowhere yet, so staff won't hear about problems",
    )
    field(
        embed,
        "Next step",
        next(
            (usage_text(ctx, text) for text in recommendations(ctx.guild, service)),
            "Run the audit to review privileged roles.",
        ),
        inline=False,
    )
    return embed


def staff_command(callback):
    callback = commands.has_guild_permissions(administrator=True)(callback)
    callback = commands.guild_only()(callback)
    return commands.cooldown(2, 10, commands.BucketType.member)(callback)


SETUP_ROUTES = {
    "security": (
        "Server protection",
        "Configure raid alerts, anti-nuke and recovery.",
        "security",
    ),
    "scam": (
        "Scam protection",
        "Check the provider and configure private alerts.",
        "scam",
    ),
    "verification": (
        "Member verification",
        "Choose a role and onboarding channels.",
        "verification",
    ),
    "staff": (
        "Staff and appeals",
        "Manage activity, staff permissions and private reviews.",
        "staff",
    ),
    "automation": (
        "Automation",
        "Set up reusable replies or announcements.",
        "automation",
    ),
    "tickets": (
        "Tickets",
        "Create a private, persistent support panel.",
        "help ticketpanel",
    ),
    "logging": (
        "Server logs",
        "Choose a private log channel and event types.",
        "help eventlog",
    ),
    "music": (
        "Music",
        "Check voice permissions and configure a DJ role.",
        "help musicdj",
    ),
    "recovery": (
        "Channel recovery",
        "Start with manual approval and review the private alert channel.",
        "protection recovery",
    ),
    "community": (
        "Community modules",
        "Manage welcomes, ranks, starboard and reaction roles.",
        "modules",
    ),
}


class ServerSetupView(OwnedView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.protection = service

    @discord.ui.select(
        placeholder="Choose what to configure",
        options=[
            discord.SelectOption(label=label, description=description, value=key)
            for key, (label, description, _) in SETUP_ROUTES.items()
        ],
    )
    async def choose(self, interaction, select):
        from security.staff_panel import StaffSetup

        guild = interaction.guild
        member = guild.get_member(interaction.user.id) if guild else None
        if (
            guild != self.ctx.guild
            or not member
            or not has_permission(member, "manage_guild")
        ):
            await interaction.response.send_message(
                "Manage Server is required.", ephemeral=True
            )
            return
        key = select.values[0]
        staff = getattr(self.ctx.bot, "staff_ops", None)
        if key in {"scam", "verification", "staff", "automation"}:
            if staff is None or not staff.allowed(guild, member, key):
                await interaction.response.send_message(
                    "This setup requires the corresponding staff permission and a running staff service.",
                    ephemeral=True,
                )
                return
            view = StaffSetup(self.ctx, staff, key)
            await interaction.response.send_message(
                embed=view.embed(), view=view, ephemeral=True
            )
            return
        if key == "security":
            if not is_server_owner(guild, member):
                await interaction.response.send_message(
                    "Only the server owner can change protection settings.",
                    ephemeral=True,
                )
                return
            view = SetupView(self.ctx, self.protection)
            await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
            return
        if key == "logging" and has_permission(member, "administrator"):
            view = LogTestDrive(self.ctx)
            await interaction.response.send_message(
                embed=card("Event log test drive", "Choose a private staff channel to check its permissions and preview a log."),
                view=view, ephemeral=True,
            )
            return
        label, description, command = SETUP_ROUTES[key]
        readiness = {
            "tickets": "Actualic needs Manage Channels and access to your chosen category.",
            "logging": "Actualic needs View Channel, Send Messages and Embed Links in the log channel.",
            "music": "Actualic needs Connect and Speak in voice. Music also needs a running Lavalink service.",
            "community": "Run the module browser to check which features are enabled.",
            "recovery": f"Channel recovery is {self.protection.config(guild.id)['recovery']}. Start with approval. Use recovermessages server or category for defaults, and exclude sensitive channels explicitly.",
        }
        bot_member = guild.me
        native = bot_member.guild_permissions if bot_member else discord.Permissions.none()
        required = {
            "tickets": ("manage_channels",),
            "logging": ("view_channel", "send_messages", "embed_links"),
            "music": ("connect", "speak"),
            "recovery": ("manage_channels", "view_audit_log"),
        }.get(key, ())
        missing = [
            permission.replace("_", " ").title()
            for permission in required
            if not getattr(native, permission)
        ]
        if required:
            state = "Needs attention" if missing else "Server permissions available"
            readiness[key] = f"{state} · {readiness[key]} A channel or category can override these permissions."
        if missing:
            readiness[key] += (
                "\nServer permissions to review: " + ", ".join(missing) + "."
            )
        await interaction.response.send_message(
            embed=card(
                label,
                f"{description}\n\n{readiness[key]}\n\nRun `{self.ctx.clean_prefix}{command}`.",
            ),
            ephemeral=True,
        )


def install_security_tools(bot):
    service = bot.protection

    @bot.command(name="setup", help="Open the guided server configuration centre.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.cooldown(2, 15, commands.BucketType.member)
    async def server_setup(ctx):
        view = ServerSetupView(ctx, service)
        embed = card("Server setup", "Choose a feature below. Actualic will open its settings or show what to run.")
        field(embed, "New server?", f"`{ctx.clean_prefix}autosetup` walks you through a starter configuration.", inline=False)
        field(embed, "Check permissions", f"`{ctx.clean_prefix}doctor` sends you a private readiness report.", inline=False)
        embed.timestamp = None
        embed.remove_footer()
        view.message = await ctx.send(embed=embed, view=view)

    @bot.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Server security dashboard, audit, raid settings and setup.",
    )
    @staff_command
    async def security(ctx):
        await show_security(ctx, service)

    @security.command(
        name="audit",
        help="Review privileged roles, channel overrides and protection settings.",
    )
    @staff_command
    async def audit(ctx):
        view = AuditPrompt(ctx, service)
        view.message = await ctx.send(view=view)

    @security.command(
        name="dashboard", help="Show protection modes and recommended actions."
    )
    @staff_command
    async def show_dashboard(ctx):
        await show_security(ctx, service)

    monitor = JoinMonitor(service)
    bot.join_monitor = monitor
    bot.add_listener(monitor.joined, "on_member_join")

    @security.command(
        name="raid", help="Join alerts: ?security raid alerts 8 30, off, or status."
    )
    @staff_command
    async def raid(ctx, mode: str = "status", count: int = None, seconds: int = None):
        mode = mode.lower()
        if mode == "status" and count is None and seconds is None:
            await show_security(ctx, service)
            return
        if (
            mode not in ("off", "alerts", "contain")
            or ((count is None) != (seconds is None))
            or (mode == "off" and count is not None)
        ):
            raise UsageError(
                "Use `?security raid alerts|contain [count seconds]`, `off`, or `status`."
            )
        changes = {"raid_mode": mode}
        if mode != "off":
            service.validate_alert_channel(ctx.guild)
        if mode == "contain":
            if not has_permission(ctx.author, "administrator"):
                raise commands.MissingPermissions(["administrator"])
            if not ctx.guild.me.guild_permissions.administrator:
                raise commands.BotMissingPermissions(["administrator"])
        if count is not None:
            if not (2 <= count <= 100 and 5 <= seconds <= 300):
                raise UsageError("Choose 2–100 accounts and a window of 5–300 seconds.")
            changes.update(raid_count=count, raid_seconds=seconds)
        await service.change(ctx.guild.id, changes)
        monitor.windows.pop(ctx.guild.id, None)
        await show_security(ctx, service)

    @security.command(
        name="setup", help="Choose a moderator channel and preview alerts-only setup."
    )
    @staff_command
    async def setup(ctx):
        view = SetupView(ctx, service)
        view.message = await ctx.send(embed=view.embed(), view=view)


class JoinMonitor:
    def __init__(self, service):
        self.service = service
        self.windows = OrderedDict()
        self.last_containment = OrderedDict()
        self.bursts = OrderedDict()

    def burst_recent(self, guild_id, seconds=600):
        """Whether a rapid-join alert fired here recently. Web verification uses it as a review signal."""
        stamp = self.bursts.get(guild_id)
        return stamp is not None and monotonic() - stamp <= seconds

    async def joined(self, member):
        guild = member.guild
        cfg = self.service.config(guild.id)
        if (
            cfg["raid_mode"] not in {"alerts", "contain"}
            or not cfg["alert_channel"]
            or member.bot
        ):
            return
        now = monotonic()
        recent = self.windows.get(guild.id, {})
        recent = {uid: t for uid, t in recent.items() if t > now - cfg["raid_seconds"]}
        recent[member.id] = now
        triggered = len(recent) >= cfg["raid_count"]
        self.service.bounded(
            self.windows, guild.id, {} if triggered else recent, limit=2048
        )
        if not triggered:
            return
        self.service.bounded(self.bursts, guild.id, now, limit=2048)
        result = "Review recent joins."
        if (
            cfg["raid_mode"] == "contain"
            and now - self.last_containment.get(guild.id, -1000)
            >= max(60, cfg["raid_seconds"])
            and not self.service.exempt(guild, member.id, member)
            and 0
            <= (discord.utils.utcnow() - member.created_at).total_seconds()
            < 86400
        ):
            current = self.service.config(guild.id)
            if current == cfg:
                try:
                    self.service.validate_alert_channel(guild)
                    self.service.bounded(
                        self.last_containment, guild.id, now, limit=2048
                    )
                    result = await self.service.quarantine.apply(
                        guild,
                        member.id,
                        "Raid threshold crossed by an account younger than one day",
                    )
                except (
                    commands.CommandError,
                    discord.HTTPException,
                    OSError,
                    RuntimeError,
                ):
                    result = "Containment could not be confirmed. Review the quarantine record."
        await self.service.alert(
            guild,
            "Rapid member joins",
            f"{len(recent)} distinct accounts joined in {cfg['raid_seconds']} seconds. {result}",
            key="join-raid",
        )


async def private_audit(ctx, service, interaction):
    pages = record_pages(ctx, audit_report(ctx, service))
    view = PagesView(ctx, pages) if len(pages) > 1 else None
    if view:
        await interaction.response.send_message(
            embed=view.embed(), ephemeral=True, view=view
        )
        view.message = await interaction.original_response()
    else:
        await interaction.response.send_message(embed=pages[0], ephemeral=True)


class AuditPrompt(discord.ui.LayoutView):
    def __init__(self, ctx, service):
        super().__init__(timeout=120)
        self.ctx = ctx
        self.service = service
        self.message = None
        self.button = discord.ui.Button(
            label="Open private report", style=discord.ButtonStyle.secondary
        )
        self.button.callback = self.open
        self.add_item(
            discord.ui.Container(
                discord.ui.TextDisplay(
                    "### Security audit\nCheck privileged roles, channel overrides and protection settings."
                ),
                discord.ui.Separator(),
                discord.ui.TextDisplay("-# The report opens privately for the requesting administrator."),
                discord.ui.ActionRow(self.button),
                accent_colour=theme.SECURITY,
            )
        )

    async def open(self, interaction):
        if (
            self.is_finished()
            or interaction.guild_id != self.ctx.guild.id
            or interaction.user.id != self.ctx.author.id
            or not has_permission(interaction.user, "administrator")
        ):
            await interaction.response.send_message(
                "This report requires the requesting administrator.", ephemeral=True
            )
            return
        self.stop()
        await private_audit(self.ctx, self.service, interaction)
        await self.on_timeout()

    async def on_timeout(self):
        self.button.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class StaffView(OwnedView):
    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if (
            self.is_finished()
            or interaction.guild_id != self.ctx.guild.id
            or not is_server_owner(self.ctx.guild, interaction.user)
        ):
            await interaction.response.send_message(
                "Only the current server owner can use these controls.",
                ephemeral=True,
            )
            return False
        return True


class LogTestDrive(StaffView):
    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text],
                       placeholder="Choose a private log channel")
    async def channel(self, interaction, select):
        guild = interaction.guild
        channel = guild.get_channel(select.values[0].id)
        problems = []
        if not isinstance(channel, discord.TextChannel):
            problems.append("Select an available text channel in this server.")
        else:
            if channel.permissions_for(guild.default_role).view_channel:
                problems.append("Deny View Channel for @everyone in this channel.")
            permissions = channel.permissions_for(guild.me)
            missing = [name.replace("_", " ").title() for name in ("view_channel", "send_messages", "embed_links")
                       if not getattr(permissions, name)]
            if missing:
                problems.append(f"Give Actualic {', '.join(missing)} in this channel.")
        result = card("Event log preview", "\n".join(problems) if problems else
                      f"{channel.mention} passes the permission checks.\n\n**Example · Member roles changed**\nA moderator added the Events role.")
        field(result, "Test only", "No log was sent and no settings changed.", inline=False)
        await interaction.response.edit_message(embed=result, view=self)


class SetupView(StaffView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service = service
        self.reviewed = deepcopy(service.config(ctx.guild.id))
        self.reviewed_exempt_roles = service.exemption_ids(ctx.guild.id, "roles", self.reviewed)
        self.channel_id = self.reviewed["alert_channel"]
        self.recovery = False
        self.sensitivity = "current"
        self.role_ids = ()
        self.saving = False
        self.apply.disabled = True

    def selected(self, channel_id):
        channel = self.ctx.guild.get_channel(channel_id)
        if not isinstance(channel, discord.TextChannel):
            raise UsageError("Choose an available text channel in this server.")
        self.service.check_alert_permissions(self.ctx.guild, channel)
        me = self.ctx.guild.me
        if not me or not me.guild_permissions.view_audit_log:
            raise UsageError("Give Actualic **View Audit Log**, so it can see who deletes things.")
        if self.recovery and self.reviewed["recovery"] == "off" and not administrator(me):
            raise UsageError("Actualic needs Administrator for deletion recovery. Choose Alerts only to continue without it.")
        return channel

    def changes(self):
        changes = {"alert_channel": self.channel_id}
        if self.reviewed["antinuke"] == "off":
            changes["antinuke"] = "alerts"
        if self.sensitivity != "current":
            from security.protection_rules import preset_changes

            if self.reviewed["antinuke"] == "quarantine":
                raise UsageError("Automatic quarantine is already enabled. Use the Anti-nuke page to review a new preset.")
            changes.update(preset_changes(self.sensitivity))
        if self.reviewed["raid_mode"] == "off":
            changes["raid_mode"] = "alerts"
        if self.recovery and self.reviewed["recovery"] == "off":
            changes["recovery"] = "approval"
        if self.role_ids:
            for role_id in self.role_ids:
                role = self.ctx.guild.get_role(role_id)
                if role is None or role.is_default():
                    raise UsageError("Choose an existing role other than @everyone.")
            changes["exempt_roles"] = sorted(set(self.reviewed["exempt_roles"]) | set(self.role_ids))
            if len(self.reviewed_exempt_roles | set(self.role_ids)) > 100:
                raise UsageError("This would exceed the 100-role exemption limit.")
        return changes

    def embed(self):
        embed = card("Protection setup", "Pick a preset and a private alerts channel. Check the preview before saving.", ctx=self.ctx)
        try:
            channel = self.selected(self.channel_id)
            changes = self.changes()
        except UsageError as error:
            field(embed, "Before you can save", str(error), inline=False)
            self.apply.disabled = True
        else:
            self.apply.disabled = False
            labels = {"off": "Off", "alerts": "Alerts only", "quarantine": "Automatic quarantine",
                      "contain": "Automatic containment", "approval": "Staff review", "auto": "Automatic restoration"}
            lines = []
            for label, key in (("Anti-nuke", "antinuke"), ("Raid protection", "raid_mode"), ("Deletion recovery", "recovery")):
                before = labels.get(self.reviewed[key], self.reviewed[key])
                after = labels.get(changes.get(key, self.reviewed[key]), self.reviewed[key])
                lines.append(f"**{label}** · {before}" if before == after else f"**{label}** · {before} → {after}")
            field(embed, "Staff alerts", channel.mention, inline=False)
            field(embed, "Preview", "\n".join(lines), inline=False)
            window, threshold = (changes.get(key, self.reviewed[key]) for key in ("window", "threshold"))
            field(embed, "When alerts fire",
                  f"{threshold} qualifying audit actions in {window}s, "
                  f"or {self.reviewed['raid_count']} joins in {self.reviewed['raid_seconds']}s.", inline=False)
            if self.role_ids:
                field(embed, "Add exemptions", " ".join(f"<@&{rid}>" for rid in self.role_ids), inline=False)
        return embed

    @discord.ui.select(placeholder="Choose a protection preset", row=0, options=[
        discord.SelectOption(label="Alerts only", value="alerts", default=True,
                             description="Warn staff about raids and destructive changes."),
        discord.SelectOption(label="Alerts and reviewed recovery", value="recovery",
                             description="Also save deleted channels and roles for staff review."),
    ])
    async def preset(self, interaction, select):
        self.recovery = select.values[0] == "recovery"
        for option in select.options:
            option.default = option.value == select.values[0]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text],
        placeholder="Choose the staff alert channel",
        row=1,
    )
    async def choose(self, interaction, select):
        self.channel_id = select.values[0].id
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Optional: add exempt roles",
                       min_values=0, max_values=5, row=2)
    async def exemptions(self, interaction, select):
        self.role_ids = tuple(role.id for role in select.values)
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(placeholder="Anti-nuke sensitivity", row=4, options=[
        discord.SelectOption(label="Keep current sensitivity", value="current", default=True),
        discord.SelectOption(label="Light · 5 actions in 30s", value="light"),
        discord.SelectOption(label="Medium · 3 actions in 20s", value="medium"),
        discord.SelectOption(label="Harsh · first qualifying action", value="harsh"),
    ])
    async def sensitivity_menu(self, interaction, select):
        self.sensitivity = select.values[0]
        for option in select.options:
            option.default = option.value == self.sensitivity
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Test alert", style=discord.ButtonStyle.secondary, row=3)
    async def test_alert(self, interaction, button):
        try:
            changes = self.changes()
            channel = self.selected(self.channel_id)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        threshold = changes.get("threshold", self.reviewed["threshold"])
        await interaction.response.send_message(embed=card(
            "Sample anti-nuke alert",
            f"Staff destination · {channel.mention}\nExample · One moderator made {threshold} qualifying changes. "
            "Actualic would flag this for review.\n\nNo alert was sent and no settings changed.",
        ), ephemeral=True)

    @discord.ui.button(label="Apply setup", style=discord.ButtonStyle.success, row=3)
    async def apply(self, interaction, button):
        if not is_server_owner(interaction.guild, interaction.user):
            await interaction.response.send_message("Only the server owner can apply this setup.", ephemeral=True)
            return
        if self.saving:
            await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        self.saving = True
        try:
            await interaction.response.defer()
            guild = interaction.guild
            selection = self.channel_id, self.recovery, self.role_ids, self.sensitivity
            member = await guild.fetch_member(interaction.user.id)
            require_server_owner(guild, member)
            if self.is_finished() or selection != (self.channel_id, self.recovery, self.role_ids, self.sensitivity):
                raise UsageError("The settings changed while this was open. Check them again before you save.")
            self.selected(self.channel_id)
            await self.service.apply_setup(guild.id, self.reviewed, self.changes(), expected_roles=self.reviewed_exempt_roles)
        except OwnerSettingsRequired:
            await interaction.followup.send("Only the server owner can apply this setup.", ephemeral=True)
            return
        except (UsageError, discord.HTTPException) as error:
            message = str(error) if isinstance(error, UsageError) else "Couldn’t check your current server permissions."
            await interaction.followup.send(message, ephemeral=True)
            return
        finally:
            self.saving = False
        self.stop()
        panel = SecurityPanel(self.ctx, self.service, "home")
        panel.message = interaction.message
        await interaction.edit_original_response(embed=panel.embed(), view=panel)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=3)
    async def cancel(self, interaction, button):
        if self.saving:
            await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(
            content="Setup cancelled.", embed=None, view=None
        )


async def show_security(ctx, service, page="home"):
    require_server_owner(ctx.guild, ctx.author)
    panel = SecurityPanel(ctx, service, page)
    panel.message = await ctx.send(embed=panel.embed(), view=panel)


class SecurityPanel(StaffView):
    """Keep navigation on one message. Only an explicitly labelled action changes settings."""

    def __init__(self, ctx, service, page):
        super().__init__(ctx)
        self.service = service
        self.page = page
        self.last_audit = None
        self.refresh_buttons()

    def add_action(
        self, label, callback, *, row=1, style=discord.ButtonStyle.secondary
    ):
        button = discord.ui.Button(label=label, style=style, row=row)
        button.callback = callback
        self.add_item(button)

    def refresh_buttons(self):
        self.clear_items()
        for page, label in (
            ("home", "Overview"),
            ("antinuke", "Anti-nuke"),
            ("spam", "Spam filter"),
            ("access", "Exemptions"),
        ):

            async def navigate(interaction, destination=page):
                self.page = destination
                await self.refresh(interaction)

            self.add_action(label, navigate, row=0)
            self.children[-1].disabled = self.page == page

        cfg = self.service.config(self.ctx.guild.id)
        if self.page == "home":
            self.add_action(
                "Guided setup", self.setup, style=discord.ButtonStyle.primary
            )
            self.add_action("Run audit", self.audit)
        elif self.page == "antinuke":
            self.add_action("Guided setup", self.setup, style=discord.ButtonStyle.primary)
            self.add_action("Edit threshold", self.threshold)
            if cfg["antinuke"] == "off":
                self.add_action(
                    "Enable alerts only",
                    partial(self.enable_alerts, key="antinuke"),
                    style=discord.ButtonStyle.primary,
                )
            if cfg["antinuke"] != "quarantine":
                self.add_action("Review quarantine", self.quarantine)
        elif self.page == "spam" and cfg["automod"] == "off":
            self.add_action(
                "Enable spam alerts",
                partial(self.enable_alerts, key="automod"),
                style=discord.ButtonStyle.primary,
            )
        if self.page == "spam":
            self.add_item(SpamResponse(self, cfg))

    def embed(self):
        prefix = getattr(self.ctx, "clean_prefix", "?")
        cfg = self.service.config(self.ctx.guild.id)
        if self.page == "home":
            return dashboard(self.ctx, self.service)
        if self.page == "antinuke":
            from security.protection_rules import ACTION_COVERAGE, PRESETS, integration_summary

            modes = {
                "off": "Off",
                "alerts": "Alert staff",
                "quarantine": "Quarantine automatically",
            }
            embed = card(
                "Anti-nuke",
                "Watches for one person deleting channels, categories or roles, or kicking or banning members in quick succession.",
                ctx=self.ctx,
            )
            field(embed, "Current response", f"{modes[cfg['antinuke']]} · {cfg.get('preset', 'custom').title()}")
            field(
                embed,
                "Trigger",
                ("First qualifying action" if cfg.get("preset") == "harsh" else
                 f"**{cfg['threshold']} actions** by the same person in **{cfg['window']} seconds**"),
            )
            coverage = ACTION_COVERAGE if cfg.get("preset") in PRESETS else "Channel/category renames and deletions, role deletions, kicks and bans."
            field(embed, "What counts", f"{coverage}\n{integration_summary(cfg)}", inline=False)
            if cfg["antinuke"] == "quarantine":
                field(embed, "Name recovery",
                      "After containment, Actualic can restore up to five verified channel or category names per incident.",
                      inline=False)
            users = self.service.exemption_ids(self.ctx.guild.id, "users")
            roles = self.service.exemption_ids(self.ctx.guild.id, "roles")
            field(embed, "Exemptions", f"{len(users)} members · {len(roles)} roles. See Exemptions for details.")
            field(
                embed,
                "Change response",
                f"`{prefix}antinuke alerts medium` previews activity without containment. "
                f"`{prefix}antinuke quarantine medium` opens a confirmation. Use light, medium or harsh.",
                inline=False,
            )
            return embed
        if self.page == "spam":
            embed = card(
                "Spam filter",
                "Checks messages for mention spam and repeated text.",
                ctx=self.ctx,
            )
            field(
                embed,
                "Current response",
                spam_response(cfg).capitalize(),
            )
            field(
                embed,
                "Triggers",
                f"**{cfg['mention_limit']} distinct mentions**, an everyone/here ping, or **{cfg['repeat_limit']} matching messages** from one person in **{cfg['repeat_window']} seconds**.",
                inline=False,
            )
            field(
                embed,
                "Change response",
                f"Use the menu below, or `{prefix}automod timeout 30m` for your own timeout length.",
                inline=False,
            )
            return embed
        embed = card(
            "Protection exemptions",
            "Exempt members and roles bypass anti-nuke and message spam rules.",
            ctx=self.ctx,
        )
        for label, items in (
            ("Exempt roles", [f"<@&{v}>" for v in sorted(self.service.exemption_ids(self.ctx.guild.id, "roles"))]),
            ("Exempt members", [f"<@{v}>" for v in sorted(self.service.exemption_ids(self.ctx.guild.id, "users"))]),
            ("Quarantine staff", [f"<@&{v}>" for v in cfg["staff_roles"]]),
        ):
            value = ", ".join(items[:35]) or (
                "Administrators only" if label == "Quarantine staff" else "None"
            )
            if len(items) > 35:
                value += f" (+{len(items)-35} more)"
            field(embed, label, value, inline=False)
        field(
            embed,
            "Change exemptions",
            f"`{prefix}protection exempt add @Role` or `{prefix}protection exempt remove @Member`",
            inline=False,
        )
        return embed

    async def refresh(self, interaction):
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def setup(self, interaction):
        view = SetupView(self.ctx, self.service)
        view.message = interaction.message
        await interaction.response.edit_message(embed=view.embed(), view=view)
        self.stop()

    async def audit(self, interaction):
        now = monotonic()
        if self.last_audit is not None and now - self.last_audit < 5:
            await interaction.response.send_message(
                "Give the audit five seconds before running it again.", ephemeral=True
            )
            return
        self.last_audit = now
        await private_audit(self.ctx, self.service, interaction)

    async def threshold(self, interaction):
        await interaction.response.send_modal(ThresholdModal(self))

    async def enable_alerts(self, interaction, *, key):
        guild = self.ctx.guild
        if not is_server_owner(guild, interaction.user):
            return
        if self.service.config(guild.id)[key] != "off":
            await self.refresh(interaction)
            return
        try:
            if key == "antinuke":
                self.service.validate_antinuke(guild, "alerts")
            else:
                self.service.validate_alert_channel(guild)
        except (UsageError, commands.BotMissingPermissions) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await self.service.change(guild.id, lambda cfg: {key: "alerts"} if cfg[key] == "off" else {})
        await self.refresh(interaction)

    async def quarantine(self, interaction):
        try:
            self.service.validate_antinuke(self.ctx.guild, "quarantine")
        except (UsageError, commands.BotMissingPermissions) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        embed, view = self.service.quarantine_prompt(self.ctx)
        view.message = interaction.message
        await interaction.response.edit_message(embed=embed, view=view)
        self.stop()


class SpamResponse(discord.ui.Select):
    """What happens to spam. Each timeout choice also deletes the message and alerts staff."""

    TIMEOUTS = (600, 3600, 86400)

    def __init__(self, panel, cfg):
        self.panel = panel
        current = f"timeout:{cfg['spam_timeout']}" if cfg["automod"] == "delete" and cfg["spam_timeout"] else cfg["automod"]
        choices = [("off", "Off", "Spam isn't checked"), ("alerts", "Alert staff", "The message stays up"),
                   ("delete", "Delete and alert", "The message goes and staff are told")]
        choices += [(f"timeout:{seconds}", f"Delete and time out for {duration_label(seconds)}", "Staff are told too")
                    for seconds in sorted({*self.TIMEOUTS, cfg["spam_timeout"]} - {0})]
        super().__init__(placeholder="Choose what happens to spam", row=2, options=[
            discord.SelectOption(value=value, label=label, description=about, default=value == current)
            for value, label, about in choices])

    async def callback(self, interaction):
        mode, _, seconds = self.values[0].partition(":")
        try:
            await self.panel.service.set_spam_response(self.panel.ctx.guild, mode, int(seconds or 0))
        except (UsageError, commands.BotMissingPermissions) as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await self.panel.refresh(interaction)


class ThresholdModal(discord.ui.Modal, title="Edit anti-nuke threshold"):
    count = discord.ui.TextInput(
        label="Actions by the same person (1–10)", max_length=2
    )
    seconds = discord.ui.TextInput(label="Time window in seconds (5–60)", max_length=2)

    def __init__(self, panel):
        super().__init__(timeout=120)
        self.panel = panel
        cfg = panel.service.config(panel.ctx.guild.id)
        self.snapshot = (cfg["threshold"], cfg["window"], cfg["antinuke"])
        self.count.default = str(cfg["threshold"])
        self.seconds.default = str(cfg["window"])

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        guild_id = self.panel.ctx.guild.id
        cfg = self.panel.service.config(guild_id)
        if self.snapshot != (cfg["threshold"], cfg["window"], cfg["antinuke"]):
            await interaction.response.send_message(
                "Settings changed while the form was open. Reopen Anti-nuke to review them.",
                ephemeral=True,
            )
            return
        try:
            count, seconds = int(self.count.value), int(self.seconds.value)
            if not 1 <= count <= 10 or not 5 <= seconds <= 60:
                raise ValueError
        except ValueError:
            await interaction.response.send_message(
                "Enter 1–10 actions and 5–60 seconds.", ephemeral=True
            )
            return
        try:
            await self.panel.service.set_threshold(guild_id, count, seconds, reviewed=self.snapshot)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        self.panel.page = "antinuke"
        await self.panel.refresh(interaction)

    async def on_error(self, interaction, error):
        await self.panel.on_error(interaction, error, None)
