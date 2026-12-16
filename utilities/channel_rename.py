"""Renaming channels in bulk, with a preview before anything changes."""

import re

import discord

from core import application_emojis as icons, theme
from core.command_ui import card, OwnedView, safe

CHANNEL_RENAME_TYPES = tuple(
    kind for kind in discord.ChannelType if kind.name in
    {"text", "voice", "category", "news", "stage_voice", "forum", "media"}
)
CHANNEL_EMOJI = re.compile(
    r"<a?:[a-zA-Z0-9_]+:\d+>|[0-9#*]\ufe0f?\u20e3|"
    r"(?:[\U0001f000-\U0001faff\u2600-\u27bf\u231a\u231b\u23e9-\u23fa]"
    r"|[©®™‼⁉Ⓜ↔↕↖↗↘↙↩↪▪▫▶◀◻◼◽◾⬛⬜⭐⭕〰〽㊗㊙]\ufe0f)"
    r"[\ufe0e\ufe0f]?[\U000e0020-\U000e007f]*\u200d?"
)


def without_channel_emojis(name):
    cleaned = CHANNEL_EMOJI.sub("", name)
    return cleaned.strip(" -_|·・│–—") if cleaned != name else name


class ChannelRenamePreview(OwnedView):
    def __init__(self, ctx, plan, skipped=0):
        super().__init__(ctx)
        self.plan = plan
        self.skipped = skipped

    def embed(self):
        lines = [f"**{safe(old, 150)}** → **{safe(new, 150)}**" for _, old, new in self.plan]
        details = "\n".join(lines) or "No selected channels have a usable new name."
        if self.skipped:
            details += f"\n-# {self.skipped} skipped · No change, empty name or missing access."
        return card(icons.prefix("voice_rename", "Review channel renames"), details, colour=theme.WARNING)

    @discord.ui.button(label="Apply renames", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction, button):
        if self.is_finished():
            await interaction.response.send_message("This preview has expired.", ephemeral=True)
            return
        self.stop()
        await interaction.response.defer()
        renamed = skipped = 0
        guild = interaction.guild
        for channel_id, old, new in self.plan:
            if getattr(self.ctx.bot.feature_state, "maintenance_reason", None):
                skipped += 1
                continue
            try:
                member = await guild.fetch_member(interaction.user.id)
                channel = await guild.fetch_channel(channel_id)
                if (channel.type not in CHANNEL_RENAME_TYPES or channel.name != old
                        or not channel.permissions_for(member).manage_channels
                        or not channel.permissions_for(member).view_channel
                        or not channel.permissions_for(guild.me).manage_channels):
                    skipped += 1
                    continue
                await channel.edit(name=new, reason=f"Actualic rename panel · requested by {member.id}")
                renamed += 1
            except discord.HTTPException:
                skipped += 1
        detail = f"Applied `{renamed}` of `{len(self.plan)}` proposed renames."
        if skipped:
            detail += f"\n{skipped} could not be applied. Open a fresh preview to check names and access."
        await interaction.edit_original_response(
            embed=card("Channel renames", detail, colour=theme.WARNING if skipped else theme.SUCCESS),
            view=None,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.is_finished():
            await interaction.response.send_message("This preview has already closed.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(embed=card("Renames cancelled", "Open a new preview to try again."), view=None)


class ChannelNameModal(discord.ui.Modal, title="Rename a channel or category"):
    name_input = discord.ui.TextInput(label="New name", min_length=1, max_length=100)

    def __init__(self, panel, selection):
        super().__init__()
        self.panel = panel
        self.selection = selection

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        await self.panel.preview(interaction, self.selection, self.name_input.value.strip())


class ChannelRenamePanel(OwnedView):
    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Choose channels or categories",
                       channel_types=CHANNEL_RENAME_TYPES, min_values=1, max_values=10)
    async def channels(self, interaction, select):
        await interaction.response.defer()

    @discord.ui.button(label="Rename one", style=discord.ButtonStyle.secondary)
    async def rename(self, interaction, button):
        if len(self.channels.values) != 1:
            await interaction.response.send_message("Select one channel or category first.", ephemeral=True)
            return
        await interaction.response.send_modal(ChannelNameModal(self, tuple(self.channels.values)))

    @discord.ui.button(label="Remove emojis", style=discord.ButtonStyle.primary)
    async def strip(self, interaction, button):
        await self.preview(interaction, tuple(self.channels.values))

    async def preview(self, interaction, selection, proposed=None):
        if self.is_finished() or not selection or proposed == "":
            await interaction.response.send_message(
                "Choose channels on an open panel and enter a name with text.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = interaction.user
        plan = []
        for item in selection:
            channel = interaction.guild.get_channel(item.id)
            if (channel is None or channel.type not in CHANNEL_RENAME_TYPES
                    or not channel.permissions_for(member).view_channel
                    or not channel.permissions_for(member).manage_channels
                    or not channel.permissions_for(interaction.guild.me).manage_channels):
                continue
            new = without_channel_emojis(channel.name) if proposed is None else proposed
            if new and new != channel.name:
                plan.append((channel.id, channel.name, new))
        view = ChannelRenamePreview(self.ctx, plan, len(selection) - len(plan))
        view.message = await interaction.followup.send(embed=view.embed(), view=view if plan else None,
                                                      ephemeral=True, wait=True)
