"""Message recovery's status and settings panels."""

import asyncio
import sqlite3
from time import time

import discord

from core import application_emojis as icons
from core.command_ui import OwnedView, UsageError
from security.recovery_store import (
    recovery_retention,
    configure,
    scope_policy,
    consent,
    recording_details,
    test_roundtrip,
)


class RecoveryStatusView(OwnedView):
    def __init__(self, ctx, service, choices, *, admin=False, personal=False, available=True, auto=False):
        super().__init__(ctx)
        self.service = service
        self.test.emoji = icons.icon("recovery_restore", "🔎")
        if not personal:
            self.remove_item(self.auto_on)
            self.remove_item(self.auto_off)
            self.remove_item(self.erase)
            if not admin:
                self.remove_item(self.retention)
                self.remove_item(self.enable)
                self.remove_item(self.disable)
            else:
                self.enable.disabled = available
                self.disable.disabled = not available
                select = discord.ui.ChannelSelect(
                    placeholder="Channel and category settings",
                    row=2,
                    channel_types=[
                        discord.ChannelType.text,
                        discord.ChannelType.news,
                        discord.ChannelType.category,
                    ],
                )

                async def edit_scope(interaction):
                    target = select.values[0]
                    await interaction.response.send_modal(
                        RecoverySettings(self, target.id, target.type)
                    )

                select.callback = edit_scope
                self.add_item(select)
        else:
            self.remove_item(self.personal)
            self.remove_item(self.retention)
            self.remove_item(self.enable)
            self.remove_item(self.disable)
            self.auto_on.disabled = auto
            self.auto_off.disabled = not auto
            if choices:
                selector = discord.ui.Select(
                    placeholder="Retrieve from a restored channel",
                    options=choices,
                    row=0,
                )
                selector.callback = lambda interaction: self.retrieve(
                    interaction, selector
                )
                self.add_item(selector)

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("This panel has expired. Run `?recovermessages` in this server for a new one.", ephemeral=True)
            return False
        if self.service.bot.feature_state.data.get("maintenance"):
            await interaction.response.send_message("Actualic is undergoing maintenance.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="My recovery", row=1, style=discord.ButtonStyle.primary)
    async def personal(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.followup.send(
                "Open this panel in the server where you used the command.",
                ephemeral=True,
            )
            return
        await self.service.show_status(self.ctx, personal=interaction)

    async def update_switch(self, interaction, mode):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.service.bot.get_guild(self.ctx.guild.id)
        if guild is None or interaction.guild_id != guild.id or self.is_finished():
            await interaction.followup.send("This panel has expired. Run `?recovermessages` in this server for a new one.", ephemeral=True)
            return
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if mode == "auto":
                if not self.service.bot.intents.message_content:
                    raise UsageError("This copy of Actualic isn't allowed to read messages, so it can't save them automatically.")
                async with self.service.guild_guard(guild.id):
                    await asyncio.to_thread(consent, self.service.root, guild.id, actor.id, True, int(time()))
            else:
                await self.service.change_availability(guild, actor, mode == "enable")
        except (UsageError, discord.HTTPException, sqlite3.Error, OSError):
            await interaction.followup.send("This setting could not be changed. Check your permissions and Discord Message Content access.", ephemeral=True)
            return
        if mode == "auto":
            await self.service.show_status(self.ctx, personal=interaction)
        else:
            await interaction.followup.send("Message recovery enabled." if mode == "enable" else "New captures are paused.", ephemeral=True)
            if self.message:
                await self.service.show_status(self.ctx, message=self.message)

    @discord.ui.button(label="Enable auto-save", style=discord.ButtonStyle.success, row=1)
    async def auto_on(self, interaction, button):
        await self.update_switch(interaction, "auto")

    @discord.ui.button(label="Disable auto-save", row=1)
    async def auto_off(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, -3))

    @discord.ui.button(label="Erase my copies", style=discord.ButtonStyle.danger, row=1)
    async def erase(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, -3))

    @discord.ui.button(label="Default retention", row=1)
    async def retention(self, interaction, button):
        await interaction.response.send_modal(RecoverySettings(self, 0))

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success, row=0)
    async def enable(self, interaction, button):
        await self.update_switch(interaction, "enable")

    @discord.ui.button(label="Disable", row=0)
    async def disable(self, interaction, button):
        await self.update_switch(interaction, "disable")

    @discord.ui.button(label="Test recovery", row=3)
    async def test(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
            await interaction.followup.send("This panel has expired. Run `?recovermessages` for a new one.", ephemeral=True)
            return
        channel = interaction.channel
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            await interaction.followup.send("Message recovery doesn't cover this channel. Try the test in one it does.", ephemeral=True)
            return
        guild = interaction.guild
        days, _, _ = await asyncio.to_thread(recording_details, self.service.root, guild.id,
                                             interaction.user.id, int(time()), channel.id, channel.category_id)
        problem = self.service.recording_block(guild, channel, days)
        try:
            passed = await asyncio.to_thread(test_roundtrip, days or 3)
        except (sqlite3.Error, OSError):
            passed = False
        detail = "Capture, storage and author-only retrieval passed in an isolated test." if passed else "The recovery storage test failed."
        if problem:
            detail += f"\nRecording in this channel: {problem}"
        else:
            detail += "\nThis channel can capture opted-in messages."
        await interaction.followup.send(detail + "\nNo Discord message or saved copy was changed.", ephemeral=True)

    async def retrieve(self, interaction, selector):
        await interaction.response.defer(ephemeral=True, thinking=True)
        source, destination = map(int, selector.values[0].split(":"))
        guild = self.service.bot.get_guild(self.ctx.guild.id)
        if guild is None:
            await interaction.followup.send(
                "Actualic isn't in that server any more.", ephemeral=True
            )
            return

        class RetrievalContext:
            author = interaction.user
            channel = discord.Object(id=destination)

            async def send(self, text):
                await interaction.followup.send(text, ephemeral=True)

        ctx = RetrievalContext()
        ctx.guild = guild
        try:
            await self.service.read.callback(self.service, ctx, str(source))
        except (UsageError, discord.HTTPException) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not verify access or deliver your copies."
                ),
                ephemeral=True,
            )


class RecoverySettings(discord.ui.Modal, title="Message recovery settings"):
    value = discord.ui.TextInput(label="Value", max_length=32)

    def __init__(self, view, scope, channel_type=None):
        super().__init__(timeout=90)
        self.view, self.scope, self.channel_type = view, scope, channel_type
        self.value.label = (
            "Type ERASE to turn auto-save off and purge"
            if scope == -3
            else (
                "Type on or off (off erases your copies)"
                if scope == -2
                else (
                    "Type on or off"
                    if scope == -1
                    else (
                        "Retention, e.g. 7d, 30d or forever"
                        if scope == 0
                        else "Retention, forever, exclude or inherit"
                    )
                )
            )
        )

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.view.service.bot.get_guild(self.view.ctx.guild.id)
        if (
            guild is None
            or interaction.guild_id != guild.id
            or interaction.user.id != self.view.ctx.author.id
        ):
            return
        service = self.view.service
        if self.view.is_finished() or service.bot.feature_state.data.get("maintenance"):
            await interaction.followup.send(
                "Reopen the recovery panel when available.", ephemeral=True
            )
            return
        value = self.value.value.strip().casefold()
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if self.scope >= -1 and not actor.guild_permissions.administrator:
                raise UsageError("You need Administrator to do that.")
            async with service.guild_guard(guild.id):
                if self.scope in {-3, -2}:
                    if (self.scope == -3 and value != "erase") or (
                        self.scope == -2 and value not in {"on", "off"}
                    ):
                        raise UsageError("That doesn't match the confirmation on the form. Type it exactly as shown.")
                    if value == "on" and not service.bot.intents.message_content:
                        raise UsageError(
                            "This copy of Actualic isn't allowed to read messages, so it can't save them automatically."
                        )
                    await asyncio.to_thread(
                        consent,
                        service.root,
                        guild.id,
                        actor.id,
                        value == "on",
                        int(time()),
                    )
                elif self.scope == -1:
                    if value not in {"on", "off"}:
                        raise UsageError("Choose on or off.")
                    await asyncio.to_thread(
                        scope_policy, service.root, guild.id, -1, int(value == "on")
                    )
                else:
                    days = recovery_retention(value, inherit=self.scope != 0)
                    if self.scope == 0:
                        await asyncio.to_thread(
                            scope_policy, service.root, guild.id, 0, days
                        )
                    else:
                        target = await guild.fetch_channel(self.scope)
                        if isinstance(target, discord.CategoryChannel):
                            await asyncio.to_thread(
                                scope_policy,
                                service.root,
                                guild.id,
                                target.id,
                                None if days == -1 else days,
                            )
                        elif isinstance(target, discord.TextChannel) and (
                            days in {-1, 0} or not target.is_nsfw()
                        ):
                            await asyncio.to_thread(
                                configure, service.root, guild.id, target.id, days
                            )
                        else:
                            raise UsageError("Message recovery can't cover that one. Choose another channel or category.")
        except (UsageError, discord.HTTPException, sqlite3.Error, OSError) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not save the recovery setting."
                ),
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Recovery settings saved.", ephemeral=True
        )
        if self.scope == -3:
            await service.show_status(self.view.ctx, personal=interaction)
        elif self.view.message:
            await service.show_status(self.view.ctx, message=self.view.message)
