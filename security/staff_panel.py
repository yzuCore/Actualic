"""The staff setup panel, its verification form and the whole-server verification setup."""

from time import monotonic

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
        if self.selected == "verification" and cfg.get("server") and not active:
            field(embed, "Channels are still hidden", "Verification is off, but channels are still hidden from "
                  f"<@&{cfg.get('unverified')}>. The server owner can put them back with "
                  f"`{self.ctx.clean_prefix}verification undo`.", inline=False)
        if self.selected == "verification" and cfg.get("role"):
            if cfg.get("unverified"):
                field(embed, "Unverified role", f"<@&{cfg['unverified']}>, swapped once they verify")
            field(embed, "Verified role", f"<@&{cfg['role']}>")
            field(embed, "Minimum age", f"{cfg.get('min_days',0)} days")
            from security.web_verification import uses_website

            field(embed, "How members verify", "Account age, then verify.actualic.net" if uses_website(cfg)
                  else "By account age only")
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
                "Every public channel" if cfg.get("server") else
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
        cog = interaction.client.get_cog("WebVerification")
        if cog is None:
            await interaction.response.send_modal(VerificationSetup(self))
            return
        view = ServerVerification(self.ctx, cog, self)
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)
        view.message = await interaction.original_response()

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


def some(channels, limit=8):
    """A short list of channels, with how many more there are."""
    shown = " ".join(channel.mention for channel in channels[:limit])
    return shown + (f" and {len(channels) - limit} more" if len(channels) > limit else "")


def by_name(items, *names):
    return next((item for item in items if item.name.casefold() in names), None)


class AgeForm(discord.ui.Modal, title="Minimum account age"):
    def __init__(self, view):
        super().__init__(timeout=180)
        self.view = view
        self.days = discord.ui.TextInput(max_length=4, default=str(view.days))
        self.add_item(discord.ui.Label(text="Days", description="0 lets accounts of any age in.", component=self.days))

    async def on_submit(self, interaction):
        value = self.days.value.strip()
        if not value.isdecimal() or int(value) > 3650:
            await interaction.response.send_message("Use a number of days from 0 to 3,650.", ephemeral=True)
            return
        self.view.days = int(value)
        await interaction.response.edit_message(embed=self.view.embed(), view=self.view)


class ServerVerification(OwnedView):
    """Choose the two roles and the verify channel, see what will change, then set up the whole server."""

    def __init__(self, ctx, cog, panel=None):
        super().__init__(ctx)
        self.cog, self.panel, self.updated = cog, panel, 0.0
        guild, cfg = ctx.guild, cog.settings(ctx.guild)

        def saved(key, find):
            return find(int(cfg[key])) if cfg.get(key) else None
        self.waiting = saved("unverified", guild.get_role) or by_name(guild.roles, "unverified", "not verified")
        self.verified = saved("role", guild.get_role) or by_name(guild.roles, "verified")
        self.channel = saved("lobby", guild.get_channel) or by_name(guild.text_channels, "verify", "verification", "gate")
        self.days = cfg.get("min_days", 7)
        self.show_choices()
        if panel is None:
            self.remove_item(self.some_channels)

    def show_choices(self):
        """Keep the menus showing what's chosen when the message is redrawn."""
        kinds = discord.SelectDefaultValueType
        for menu, chosen, kind in ((self.pick_waiting, self.waiting, kinds.role), (self.pick_verified, self.verified, kinds.role),
                                   (self.pick_channel, self.channel, kinds.channel)):
            menu.default_values = [discord.SelectDefaultValue(id=chosen.id, type=kind)] if chosen else []

    def plan(self):
        """What will change. New roles don't exist yet, so @everyone stands in for what they'd see."""
        guild = self.ctx.guild
        stand_in = guild.default_role
        return self.cog.access_plan(guild, self.waiting or stand_in, self.verified or stand_in,
                                    self.channel.id if self.channel else 0)

    def warnings(self):
        guild = self.ctx.guild
        out = []
        given = self.ctx.bot.community.config(guild.id).get("autorole", {}).get("roles", [])
        for role in filter(None, map(guild.get_role, given)):
            if role != self.waiting and any(c.overwrites_for(role).view_channel is True for c in guild.channels):
                out.append(f"{role.mention} is given to everyone who joins and opens channels of its own, which beats "
                           "Unverified. Move it to the extra roles people get when they verify.")
        if "MEMBER_VERIFICATION_GATE_ENABLED" in guild.features:
            out.append("New members get Unverified once they've agreed to your rules screen. Until then they can look "
                       "at public channels but not post.")
        return out

    def embed(self):
        from security.web_verification import configured, uses_website

        p, plan = self.ctx.clean_prefix, self.plan()
        embed = card("Set up verification", "New members see one channel until they verify. Choose the roles and channel, "
                     "check what will change, then press **Set it up**.", colour=theme.SECURITY)
        field(embed, "Unverified role", self.waiting.mention if self.waiting else "Actualic makes one")
        field(embed, "Verified role", self.verified.mention if self.verified else "Actualic makes one")
        field(embed, "Verify channel", self.channel.mention if self.channel else "Actualic makes #verify")
        website = uses_website(self.cog.settings(self.ctx.guild))
        field(embed, "How members verify", "\n".join(filter(None, (
            f"**1.** Send `{p}verify`, or press the Verify button",
            f"**2.** Their account is at least {self.days:,} days old" if self.days else "**2.** Any account age is fine",
            "**3.** A quick check and Discord sign-in on verify.actualic.net" if website else None,
            f"**{4 if website else 3}.** Unverified comes off, Verified goes on"))), inline=False)
        field(embed, "What changes", "\n".join(filter(None, (
            f"🔒 Hidden from Unverified: **{len(plan['hidden'])}** channels, and their categories",
            f"🔓 Opened to Verified: **{len(plan['opened'])}** public channels",
            f"➖ Not opened to Verified: **{len(plan['private'])}** private or staff channels" if plan["private"] else None,
        ))), inline=False)
        if plan["blocked"]:
            field(embed, "Actualic can't change these", f"{some(plan['blocked'])}\nGive Actualic View Channel and Manage "
                  "Permissions there first, or new members will still see them.", inline=False)
        if warnings := self.warnings():
            field(embed, "Worth knowing", "\n".join("• " + line for line in warnings), inline=False)
        if not configured():
            field(embed, "Account age only for now", "This copy of Actualic isn't connected to verify.actualic.net, "
                  "so members are checked by account age.", inline=False)
        embed.set_footer(text=f"Members already here keep their access · {p}verification undo puts everything back")
        return embed

    async def redraw(self, interaction):
        self.show_choices()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Unverified role (empty: Actualic makes one)",
                       min_values=0, row=0)
    async def pick_waiting(self, interaction, select):
        self.waiting = self.ctx.guild.get_role(select.values[0].id) if select.values else None
        await self.redraw(interaction)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Verified role (empty: Actualic makes one)",
                       min_values=0, row=1)
    async def pick_verified(self, interaction, select):
        self.verified = self.ctx.guild.get_role(select.values[0].id) if select.values else None
        await self.redraw(interaction)

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Verify channel (empty: Actualic makes one)",
                       channel_types=[discord.ChannelType.text], min_values=0, row=2)
    async def pick_channel(self, interaction, select):
        self.channel = self.ctx.guild.get_channel(select.values[0].id) if select.values else None
        await self.redraw(interaction)

    @discord.ui.button(label="Set it up", style=discord.ButtonStyle.success, row=3)
    async def apply(self, interaction, button):
        self.timeout = None  # A big server can take longer than the buttons normally last.
        await interaction.response.edit_message(
            embed=card("Setting up verification", "Changing channel permissions. Big servers take a few minutes.",
                       colour=theme.SECURITY), view=None)

        async def progress(done, total):
            if monotonic() - self.updated < 5:
                return
            self.updated = monotonic()
            filled = round(done / max(total, 1) * 12)
            await self.show(interaction, card("Setting up verification", f"`{'█' * filled}{'░' * (12 - filled)}` "
                                              f"{done} of {total} changes checked", colour=theme.SECURITY))
        try:
            member = await self.ctx.guild.fetch_member(interaction.user.id)
            result = await self.cog.set_up_server(self.ctx.guild, member, waiting=self.waiting, verified=self.verified,
                                                  channel=self.channel, days=self.days, progress=progress)
        except (UsageError, ValueError) as error:
            embed = self.embed()
            embed.insert_field_at(0, name="Nothing was changed", value=str(error)[:1024], inline=False)
            self.timeout = 180
            await self.show(interaction, embed, self)
            return
        except discord.HTTPException:
            embed = self.embed()
            embed.insert_field_at(0, name="It didn't finish", value="Discord refused a change. Check Actualic has Manage Roles "
                                  "and Manage Channels, and that its role is above both of these, then try again.", inline=False)
            self.timeout = 180
            await self.show(interaction, embed, self)
            return
        self.stop()
        await self.show(interaction, self.finished(result))
        if self.panel is not None and self.panel.message and not self.panel.is_finished():
            try:
                await self.panel.message.edit(embed=self.panel.embed(), view=self.panel)
            except discord.HTTPException:
                pass

    async def show(self, interaction, embed, view=None):
        """Progress and the result. A slow setup can outlast the interaction, so a failed edit isn't an error."""
        try:
            await interaction.edit_original_response(embed=embed, view=view)
        except discord.HTTPException:
            if self.message:
                try:
                    await self.message.edit(embed=embed, view=view)
                except discord.HTTPException:
                    pass

    def finished(self, result):
        p, plan = self.ctx.clean_prefix, result["plan"]
        unsure = list(dict.fromkeys(plan["blocked"] + result["failed"]))
        embed = card("Verification is on", f"New members get {result['waiting'].mention} and only see "
                     f"{result['channel'].mention}. Verifying swaps it for {result['verified'].mention}.",
                     colour=theme.WARNING if unsure or result["notes"] else theme.SUCCESS)
        field(embed, "Hidden until verified", f"{len([c for c in plan['hidden'] if c not in result['failed']])} channels")
        field(embed, "Opened to Verified", f"{len([c for c in plan['opened'] if c not in unsure])} channels")
        if unsure:
            field(embed, "Still needs you", f"{some(unsure)}\nActualic couldn't change these, so new members may still see "
                  f"them. Give it View Channel and Manage Permissions there, then run `{p}verification server` again.",
                  inline=False)
        if result["notes"]:
            field(embed, "Also", "\n".join("• " + note for note in result["notes"]), inline=False)
        field(embed, "Try it", f"Give yourself {result['waiting'].mention} on a second account and send `{p}verify`.\n"
              f"`{p}verification embed` changes the message. `{p}verification undo` puts every channel back.", inline=False)
        return embed

    @discord.ui.button(label="Minimum age", style=discord.ButtonStyle.secondary, row=3)
    async def age(self, interaction, button):
        await interaction.response.send_modal(AgeForm(self))

    @discord.ui.button(label="Only some channels", style=discord.ButtonStyle.secondary, row=3)
    async def some_channels(self, interaction, button):
        await interaction.response.send_modal(VerificationSetup(self.panel))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=3)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(embed=card("Set up verification", "Nothing was changed."), view=None)


class VerificationSetup(discord.ui.Modal, title="Set up verification"):
    def __init__(self, panel):
        super().__init__(timeout=120)
        self.panel = panel
        self.role = discord.ui.RoleSelect()
        self.gates = discord.ui.ChannelSelect(
            channel_types=[discord.ChannelType.text], min_values=1, max_values=25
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
