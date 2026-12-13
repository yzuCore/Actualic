"""A short note in the channel when Actualic mutes or quarantines a member automatically.

Staff can undo it from the note. The button is a dynamic item, so it still works after a restart.
"""

import logging
from types import SimpleNamespace

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import icon, prefix

log = logging.getLogger(__name__)

WORDS = {
    "quarantine": ("quarantined", "Unquarantine", "unquarantined"),
    "timeout": ("muted", "Unmute", "unmuted"),
}


def notice_embed(member_id, action, label):
    done = WORDS[action][0]
    return discord.Embed(
        description=prefix("reply_success", f"<@{member_id}> was {done}: **{discord.utils.escape_markdown(label)}**"),
        colour=theme.SECURITY,
    )


def can_undo(member, action):
    perms = member.guild_permissions
    if member.id == member.guild.owner_id or perms.administrator:
        return True
    # Releasing a quarantine restores roles, so it needs an administrator, as ?quarantine release does.
    return action == "timeout" and perms.moderate_members


class UndoButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"actualic:undo:(?P<action>quarantine|timeout):(?P<user>\d+)"):
    def __init__(self, action, user_id):
        self.action, self.user_id = action, user_id
        super().__init__(discord.ui.Button(
            label=WORDS[action][1], style=discord.ButtonStyle.secondary,
            custom_id=f"actualic:undo:{action}:{user_id}", emoji=icon("mod_unlock")))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["user"]))

    async def callback(self, interaction):
        guild = interaction.guild
        if guild is None or not can_undo(interaction.user, self.action):
            needed = "an administrator" if self.action == "quarantine" else "a moderator"
            await interaction.response.send_message(f"Only {needed} can do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            problem = await (self.release(interaction) if self.action == "quarantine" else self.unmute(interaction))
        except (discord.HTTPException, commands.CommandError) as error:
            problem = str(error) if isinstance(error, commands.CommandError) else "Discord refused the change."
        if problem:
            await interaction.followup.send(problem, ephemeral=True)
            return
        embed = notice_embed(self.user_id, self.action, "undone")
        embed.description = prefix(
            "reply_success", f"<@{self.user_id}> was {WORDS[self.action][2]} by {interaction.user.mention}.")
        try:
            await interaction.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        await interaction.followup.send("Done.", ephemeral=True)

    async def release(self, interaction):
        quarantine = interaction.client.protection.quarantine
        if not quarantine.active(interaction.guild.id, self.user_id):
            return "They're not in quarantine any more."
        ctx = SimpleNamespace(guild=interaction.guild, author=interaction.user)
        await quarantine.release(ctx, self.user_id)
        return None

    async def unmute(self, interaction):
        from security.auto_actions import journaled

        guild = interaction.guild
        if not guild.me.guild_permissions.moderate_members:
            return "Actualic needs Moderate Members to unmute."
        member = await guild.fetch_member(self.user_id)
        if not member.is_timed_out():
            return "They're not muted any more."
        await journaled(guild, member, "unmute", f"Automatic mute undone by {interaction.user.id}", (),
                        lambda audit: member.timeout(None, reason=audit))
        return None


async def post(channel, member_id, action, label):
    """Post the note in the channel the member was caught in. Never raises."""
    if channel is None or action not in WORDS:
        return
    guild = channel.guild
    if not channel.permissions_for(guild.me).send_messages:
        return
    view = discord.ui.View(timeout=None)
    view.add_item(UndoButton(action, member_id))
    try:
        await channel.send(embed=notice_embed(member_id, action, label), view=view,
                           allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        log.warning("Automatic action note couldn't be posted.")
    finally:
        view.stop()  # The dynamic item handles clicks; no view needs to stay in memory.
