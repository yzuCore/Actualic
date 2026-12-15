"""The staff setup panel and its verification form."""

import discord

from core import theme
from core.command_ui import OwnedView, UsageError, card, field
from security.ops_policy import MODULES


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
        "New members prove they're real before your channels open.",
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
        if self.selected == "verification" and self.ctx.bot.get_cog("WebVerification") is not None:
            if self.edit_message not in self.children:
                self.add_item(self.edit_message)
        else:
            self.remove_item(self.edit_message)
        embed = card(name, summary, colour=theme.SECURITY)
        field(embed, "Status", "Enabled" if active else "Disabled")
        if cfg.get("channel"):
            field(embed, "Staff channel", f"<#{cfg['channel']}>")
        if self.selected == "verification" and cfg.get("role"):
            field(embed, "Verified role", f"<@&{cfg['role']}>")
            field(embed, "Minimum age", f"{cfg.get('min_days',0)} days")
            from security.web_verification import uses_website

            field(embed, "How members verify", "On verify.actualic.net" if uses_website(cfg) else "`verify` command, by account age only")
            if cfg.get("posted"):
                place = cfg["posted"]
                field(embed, "Verify message", f"https://discord.com/channels/{self.ctx.guild.id}/{place['channel']}/{place['message']}")
            if cfg.get("extra"):
                field(embed, "Also given", " ".join(f"<@&{rid}>" for rid in cfg["extra"]))
            if cfg.get("lobby"):
                field(embed, "Verify channel", f"<#{cfg['lobby']}> (hidden once verified)")
            field(
                embed,
                "Channels it opens",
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
                "Only the server owner can set up verification.",
                ephemeral=True,
            )
            return
        await interaction.response.send_modal(VerificationSetup(self))

    @discord.ui.button(label="Verify message", style=discord.ButtonStyle.secondary)
    async def edit_message(self, interaction, button):
        from security.verify_message import MessageEditor

        await interaction.response.defer(ephemeral=True)
        try:
            await self.current_member(interaction, "verification")
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        editor = MessageEditor(self.ctx, self.ctx.bot.get_cog("WebVerification"))
        editor.message = await interaction.followup.send(embed=editor.preview(), view=editor, ephemeral=True, wait=True)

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
            raise UsageError("These buttons have expired. Run the command again.")
        member = await guild.fetch_member(interaction.user.id)
        if not self.ops.allowed(guild, member, section):
            raise UsageError("Your role isn't allowed to change this. Ask an administrator.")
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


class VerificationSetup(discord.ui.Modal, title="Set up verification"):
    def __init__(self, panel):
        super().__init__(timeout=120)
        self.panel = panel
        self.role = discord.ui.RoleSelect()
        self.gates = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text], min_values=1, max_values=10
        )
        self.days = discord.ui.TextInput(max_length=4, placeholder="7")
        self.add_item(discord.ui.Label(text="Verified role", description="Members get this when they verify.", component=self.role))
        self.add_item(
            discord.ui.Label(
                text="Channels it opens", component=self.gates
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
            "Saved. Press **Enable** to turn verification on, then **Verify message** to post the button.",
            ephemeral=True,
        )
