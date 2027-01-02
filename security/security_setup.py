from functools import partial
from copy import deepcopy
from time import monotonic, time

import discord
from discord.ext import commands

from core import application_emojis as icons, theme
from core.command_input import OwnerSettingsRequired, duration_label, is_server_owner, require_server_owner
from security.protection_common import administrator
from core.command_ui import card, field, OwnedView, PagesView, record_pages, usage_text, UsageError
from core.permissions import has_permission
from security.security_reports import audit_report, dashboard, spam_response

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
        discord.SelectOption(label="Harsh · first qualifying action", value="harsh", description="Recommended"),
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
            "Actualic would tell staff.\n-# Just a sample. Nothing was sent or changed.",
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


FULL_SWITCHES = ("alert_webhooks", "alert_bots", "contain_integrations", "guard_integrations",
                 "alert_escalation", "alert_overwrites", "alert_longwindow", "alert_server_changes")


def full_protection(cfg, level=None):
    from security.protection_rules import RECOMMENDED, preset_changes, untouched

    wanted = {"antinuke": "quarantine", "raid_mode": "contain", "recovery": "auto", "automod": "delete",
              **dict.fromkeys(FULL_SWITCHES, True)}
    if cfg.get("antinuke") != "quarantine" and (level or untouched(cfg)):
        wanted.update(preset_changes(level or RECOMMENDED))
    if cfg.get("invite_roles", "off") in ("off", "alert"):
        wanted.update(invite_roles="quarantine", invite_roles_since=int(time()))
    return {key: value for key, value in wanted.items() if cfg.get(key) != value}


def full_protection_lines(cfg):
    after = dict(cfg, **full_protection(cfg))
    trigger = ("the first time they do it" if after["preset"] == "harsh" else
               f"after {after['threshold']} times in {after['window']} seconds")
    return (
        f"**Anti-nuke** · Quarantines anyone deleting channels or roles, or kicking and banning, {trigger}",
        "**New bots** · Quarantined, with whoever added them",
        "**New webhooks** · Deleted, and whoever made them is quarantined",
        "**Invites that give roles** · Deleted, and whoever made one is quarantined",
        "**Raids** · Accounts under a day old are quarantined during a wave of joins",
        "**Deleted channels and roles** · Brought back on their own",
        "**Spam** · Deleted",
        "**Risky permission and server changes** · Reported to staff",
    )


def roles_above(guild):
    top = guild.me.top_role
    return [role for role in guild.roles if role.position >= top.position and role.id != top.id and not role.is_default()]


def protection_next_steps(guild, prefix):
    steps = []
    if above := roles_above(guild):
        shown = " ".join(f"<@&{role.id}>" for role in above[:5]) + (f" and {len(above) - 5} more" if len(above) > 5 else "")
        steps.append("**Move Actualic's role to the top** in Server Settings > Roles. "
                     f"It can't stop anyone with {shown}.")
    steps.append(f"**Trust the bots you rely on**, or they can be quarantined too: `{prefix}trustbots`. "
                 f"Before you add a new one, turn the guard off with `{prefix}protection integrations guard off`.")
    steps.append("**Test it** with an account that isn't yours. You and anyone exempt are never stopped, "
                 f"so check the Exemptions page in `{prefix}antinuke` first.")
    steps.append(f"**If it catches the wrong person**, use `{prefix}quarantine release @Member`.")
    return steps


async def turn_on_full_protection(service, guild, actor, level=None):
    from community.server_setup import create_alert_channel, private_alert_channel

    require_server_owner(guild, await guild.fetch_member(actor.id))
    if not administrator(guild.me):
        raise UsageError("Actualic needs Administrator to quarantine people and bring channels back.")
    channel = private_alert_channel(guild, service)
    if channel is None:
        channel = await create_alert_channel(guild, actor)
        require_server_owner(guild, await guild.fetch_member(actor.id))
        await service.change(guild.id, {"alert_channel": channel.id})
    service.validate_antinuke(guild, "quarantine")
    await service.change(guild.id, partial(full_protection, level=level))
    return channel


class FullProtectionView(StaffView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service, self.busy = service, False

    def embed(self):
        cfg = self.service.config(self.ctx.guild.id)
        embed = card(icons.prefix("security_panic", "Set up everything"),
                     "This acts on people by itself, including your staff and other bots. "
                     "You and anyone exempt are skipped.\n\n" + "\n".join(full_protection_lines(cfg)),
                     colour=theme.SECURITY)
        if not administrator(self.ctx.guild.me):
            self.confirm.disabled = True
            field(embed, "Before you can", "Actualic needs Administrator.", inline=False)
        elif self.service.staff_channel(self.ctx.guild) is None:
            field(embed, "Alerts", "Actualic makes a private #actualic-alerts channel.", inline=False)
        return embed

    @discord.ui.button(label="Turn it all on", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if self.busy:
            await interaction.response.send_message("Already being set up.", ephemeral=True)
            return
        self.busy = True
        guild = self.ctx.guild
        await interaction.response.defer()
        try:
            channel = await turn_on_full_protection(self.service, guild, interaction.user)
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(usage_text(self.ctx, str(error)), ephemeral=True)
            self.busy = False
            return
        except discord.HTTPException, OSError:
            await interaction.followup.send("Couldn't finish that. Check Actualic's permissions and try again.", ephemeral=True)
            self.busy = False
            return
        self.stop()
        embed = card(icons.prefix("reply_success", "Everything is on"), f"Alerts go to {channel.mention}.", colour=theme.SUCCESS)
        field(embed, "What to do next", "\n".join(
            f"{number}. {step}" for number, step in enumerate(protection_next_steps(guild, self.ctx.clean_prefix), 1)), inline=False)
        await interaction.edit_original_response(embed=embed, view=None)

    @discord.ui.button(label="Back", style=discord.ButtonStyle.secondary)
    async def back(self, interaction, button):
        panel = SecurityPanel(self.ctx, self.service, "antinuke")
        panel.message = interaction.message
        self.stop()
        await interaction.response.edit_message(embed=panel.embed(), view=panel)


class SecurityPanel(StaffView):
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
            self.add_item(ProtectionSwitch(self, cfg))
        elif self.page == "antinuke":
            if full_protection(cfg):
                self.add_action("Set up everything", self.everything, style=discord.ButtonStyle.success)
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
        prefix = getattr(self.ctx, "clean_prefix", ".")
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

            users = self.service.exemption_ids(self.ctx.guild.id, "users")
            roles = self.service.exemption_ids(self.ctx.guild.id, "roles")
            field(embed, "Exemptions", f"{len(users)} members · {len(roles)} roles")
            field(
                embed,
                "Change response",
                f"`{prefix}antinuke alerts medium` only tells staff. `{prefix}antinuke quarantine medium` stops them too.\n"
                "Choose light, medium or harsh.",
                inline=False,
            )
            return embed
        if self.page == "spam":
            embed = card(
                "Spam filter",
                None,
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
                f"**{cfg['mention_limit']} mentions**, an everyone or here ping, or **{cfg['repeat_limit']} matching messages** in **{cfg['repeat_window']} seconds**.",
                inline=False,
            )
            return embed
        embed = card(
            "Protection exemptions",
            "These skip the anti-nuke and spam rules.",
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

    async def everything(self, interaction):
        view = FullProtectionView(self.ctx, self.service)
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


class ProtectionSwitch(discord.ui.Select):
    NAMES = {"antinuke": ("Anti-nuke", "Tell staff about mass deletions, kicks and bans"),
             "automod": ("Spam filter", "Tell staff about spam"),
             "raid_mode": ("Join alerts", "Tell staff when many accounts join at once"),
             "recovery": ("Channel recovery", "Save deleted channels so staff can restore them")}

    def __init__(self, panel, cfg):
        self.panel = panel
        options = [discord.SelectOption(value=key, label=f"Turn {'on' if cfg[key] == 'off' else 'off'} {name}",
                                        description=about if cfg[key] == "off" else None,
                                        emoji="🟢" if cfg[key] == "off" else "🔴")
                   for key, (name, about) in self.NAMES.items()]
        if any(cfg[key] != "off" for key in self.NAMES):
            options.append(discord.SelectOption(value="all", label="Turn everything off", emoji="⛔"))
        self.turning_on = {key for key in self.NAMES if cfg[key] == "off"}
        super().__init__(placeholder="Turn a protection on or off", row=2, options=options)

    async def callback(self, interaction):
        panel, guild, choice = self.panel, self.panel.ctx.guild, self.values[0]
        if not is_server_owner(guild, interaction.user):
            await interaction.response.send_message("Only the server owner can change this.", ephemeral=True)
            return
        try:
            if choice == "all":
                changes = dict.fromkeys(self.NAMES, "off")
            elif choice in self.turning_on:
                if choice == "antinuke":
                    panel.service.validate_antinuke(guild, "alerts")
                else:
                    panel.service.validate_alert_channel(guild)
                if choice == "recovery" and not administrator(guild.me):
                    raise commands.BotMissingPermissions(["administrator"])
                changes = {choice: "approval" if choice == "recovery" else "alerts"}
            else:
                changes = {choice: "off"}
        except (UsageError, commands.BotMissingPermissions) as error:
            await interaction.response.send_message(usage_text(panel.ctx, str(error)), ephemeral=True)
            return
        on = choice in self.turning_on
        await panel.service.change(guild.id, lambda cfg: {
            key: mode for key, mode in changes.items() if not on or cfg[key] == "off"})
        await panel.refresh(interaction)


class SpamResponse(discord.ui.Select):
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
