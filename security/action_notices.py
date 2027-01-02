import logging
import re
from types import SimpleNamespace

import discord
from discord.ext import commands

from community.slurs import has_slur
from core import theme
from core.application_emojis import icon, prefix
from core.command_ui import OwnedView, UsageError, card, safe
from core.permissions import confirm_permission, has_permission

log = logging.getLogger(__name__)

WORDS = {
    "quarantine": ("quarantined", "Release", "released from quarantine"),
    "timeout": ("muted", "Unmute", "unmuted"),
}

DONE = {"quarantine": "quarantined", "timeout": "muted", "imute": "image muted", "kick": "kicked", "ban": "banned", "softban": "softbanned",
        "delete": "deleted a message from"}
NOTE_SECONDS = 10
LINKED = re.compile(r"://|\bwww\.|\.gg/|\w\.(?:com|net|org|gg|io|co|me|xyz|ru|link|app|tv|uk)\b", re.IGNORECASE)


def notice_embed(member_id, action, label):
    done = WORDS[action][0]
    if action == "quarantine":
        return discord.Embed(
            title=prefix("security_panic", "Member quarantined", limit=256),
            description=(
                f"<@{member_id}>\n**Reason** · {discord.utils.escape_markdown(label)}"
            ),
            colour=theme.SECURITY,
        )
    return discord.Embed(
        description=prefix("reply_success", f"<@{member_id}> was {done}: **{discord.utils.escape_markdown(label)}**"),
        colour=theme.SECURITY,
    )


def can_undo(member, action):
    perms = member.guild_permissions
    if member.id == member.guild.owner_id or perms.administrator:
        return True
    return action == "timeout" and perms.moderate_members


class UndoButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"actualic:undo:(?P<action>quarantine|timeout|ban):(?P<user>\d+)(?::(?P<room>\d+))?"):
    def __init__(self, action, user_id, room_id=None):
        self.action, self.user_id, self.room_id = action, user_id, room_id
        custom_id = f"actualic:undo:{action}:{user_id}"
        if room_id is not None:
            custom_id += f":{room_id}"
        super().__init__(discord.ui.Button(
            label="Ban" if action == "ban" else WORDS[action][1],
            style=discord.ButtonStyle.danger if action == "ban" else discord.ButtonStyle.secondary,
            custom_id=custom_id,
            emoji=icon("mod_ban" if action == "ban" else "mod_unlock"),
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        room = match["room"]
        return cls(match["action"], int(match["user"]), int(room) if room else None)

    async def callback(self, interaction):
        if self.action == "ban":
            await self.confirm_ban(interaction)
            return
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
        embed = discord.Embed(colour=theme.SECURITY)
        embed.description = prefix(
            "reply_success", f"<@{self.user_id}> was {WORDS[self.action][2]} by {interaction.user.mention}.")
        try:
            await interaction.message.edit(embed=embed, view=None)
        except discord.HTTPException:
            pass
        await interaction.followup.send("Done.", ephemeral=True)

    async def release(self, interaction):
        quarantine = interaction.client.protection.quarantine
        record = quarantine.active(interaction.guild.id, self.user_id)
        if not record:
            return "They're not in quarantine any more."
        ctx = SimpleNamespace(guild=interaction.guild, author=interaction.user)
        result = await quarantine.release(
            ctx, self.user_id, expected_room=self.room_id, reviewed=self.room_id is not None,
        )
        if not result.startswith("Quarantine released."):
            return result
        return None

    async def confirm_ban(self, interaction):
        guild = interaction.guild
        if guild is None or not has_permission(interaction.user, "ban_members"):
            await interaction.response.send_message("You need Ban Members to do this.", ephemeral=True)
            return
        quarantine = interaction.client.protection.quarantine
        record = quarantine.active(guild.id, self.user_id)
        if self.room_id is None or not record or record.get("room_id") != self.room_id or record.get("status") != "active":
            await interaction.response.send_message("This quarantine has changed. Open its current notice.", ephemeral=True)
            return
        view = ConfirmQuarantineBan(interaction, self.user_id, self.room_id)
        await interaction.response.send_message(
            embed=card("Ban this member?", f"<@{self.user_id}> will be removed from the server.",
                       colour=theme.WARNING),
            view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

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


class RoomButton(discord.ui.DynamicItem[discord.ui.Button],
                 template=r"actualic:qroom:(?P<action>archive|delete):(?P<room>\d+)"):
    def __init__(self, action, room_id):
        self.action, self.room_id = action, room_id
        super().__init__(discord.ui.Button(
            label="Move to archive" if action == "archive" else "Delete",
            style=discord.ButtonStyle.secondary if action == "archive" else discord.ButtonStyle.danger,
            custom_id=f"actualic:qroom:{action}:{room_id}",
        ))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["action"], int(match["room"]))

    async def callback(self, interaction):
        guild, room = interaction.guild, interaction.channel
        if guild is None or not can_undo(interaction.user, "quarantine"):
            await interaction.response.send_message("Only an administrator can do this.", ephemeral=True)
            return
        await interaction.response.defer()
        quarantine = interaction.client.protection.quarantine
        problem = None
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if not has_permission(actor, "administrator"):
                problem = "Only an administrator can do this."
            elif room is None or room.id != self.room_id:
                problem = "This button belongs to another channel."
            elif not await (quarantine.archive_room if self.action == "archive" else quarantine.delete_room)(guild, room, actor):
                problem = "Someone is being held here, so the channel was left alone."
            elif self.action == "archive":
                await interaction.message.edit(
                    embed=card("Archived", f"Moved here by {actor.mention}. Only staff can see it.", colour=theme.SECURITY),
                    view=room_view(self.room_id, archived=True), allowed_mentions=discord.AllowedMentions.none())
        except discord.NotFound:
            return
        except (discord.HTTPException, OSError):
            problem = "That didn't work. Check Actualic can manage this channel, then try again."
        if problem:
            await interaction.followup.send(problem, ephemeral=True)


def room_view(room_id, *, archived=False):
    view = discord.ui.View(timeout=None)
    for action in ("delete",) if archived else ("archive", "delete"):
        view.add_item(RoomButton(action, room_id))
    return view


class ConfirmQuarantineBan(OwnedView):
    def __init__(self, interaction, user_id, room_id):
        super().__init__(SimpleNamespace(author=interaction.user))
        self.user_id, self.room_id = user_id, room_id
        self.notice = interaction.message

    @discord.ui.button(label="Confirm ban", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        from moderation.authorization import recheck_removal, require_moderation_scope
        from moderation.commands import apply_recorded_action

        if self.is_finished():
            await interaction.response.send_message("This confirmation expired. Open the notice again.", ephemeral=True)
            return
        self.stop()
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild, bot = interaction.guild, interaction.client

        async def send(*args, **kwargs):
            kwargs["allowed_mentions"] = discord.AllowedMentions.none()
            return await interaction.followup.send(*args, **kwargs, ephemeral=True)

        command = bot.get_command("ban")
        channel = interaction.channel
        ctx = SimpleNamespace(
            guild=guild, channel=channel, bot=bot,
            author=interaction.user, command=command, send=send,
            permissions=channel.permissions_for(interaction.user),
            bot_permissions=channel.permissions_for(guild.me),
        )
        quarantine = bot.protection.quarantine
        key = guild.id, self.user_id
        try:
            if not await bot.feature_state.maintenance_check(ctx):
                return
            if not await command.can_run(ctx):
                raise UsageError("You can’t use Ban here.")
            target = await guild.fetch_member(self.user_id)
            await recheck_removal(ctx, target, "ban")

            async def remove(audit_reason):
                await recheck_removal(ctx, target, "ban")
                actor = await confirm_permission(guild, ctx.author.id, "ban_members")
                require_moderation_scope(ctx, "ban", actor)
                async with quarantine.guard:
                    record = quarantine.active(*key)
                    if (key in quarantine.running or not record or record.get("room_id") != self.room_id
                            or record.get("status") != "active"):
                        raise UsageError("This quarantine has changed. Open its current notice.")
                    saved_roles = (guild.get_role(role_id) for role_id in record.get("roles", ()))
                    if any(role is not None and (
                        role >= guild.me.top_role or (actor.id != guild.owner_id and role >= actor.top_role)
                    ) for role in saved_roles):
                        raise UsageError("A saved quarantine role is above your role or Actualic’s role.")
                    quarantine.running.add(key)
                try:
                    try:
                        current_target = await guild.fetch_member(self.user_id)
                    except discord.NotFound:
                        raise UsageError("This member is no longer in the server.") from None
                    await guild.ban(current_target, reason=audit_reason, delete_message_seconds=0)
                finally:
                    quarantine.running.discard(key)

            await apply_recorded_action(
                ctx, target, "Banned", "Banned from the quarantine notice", remove,
                severity="high", action="ban", counters=("bans",), removal=True,
            )
        except commands.BotMissingPermissions:
            await send("Actualic needs Ban Members to ban this member.")
            return
        except commands.MissingPermissions:
            await send("You need Ban Members to ban this member.")
            return
        except commands.CommandError as error:
            await send(str(error) or "You can’t use Ban here.")
            return
        except (discord.HTTPException, OSError, RuntimeError):
            await send("Actualic couldn’t confirm the ban. Check the server’s ban list before retrying.")
            return
        try:
            await self.notice.edit(
                embed=discord.Embed(description=f"<@{self.user_id}> was banned by {interaction.user.mention}.",
                                    colour=theme.SECURITY),
                view=None, allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            pass
        try:
            await quarantine.banned(guild, self.user_id, ctx.author.id)
        except OSError:
            log.warning("A banned member's quarantine channel couldn't be marked as finished.")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Ban cancelled.", embed=None, view=None)


def notice_view(action, member_id, room_id=None):
    view = discord.ui.View(timeout=None)
    view.add_item(UndoButton(action, member_id, room_id))
    if action == "quarantine" and room_id is not None:
        view.add_item(UndoButton("ban", member_id, room_id))
    return view


def shown_name(name, member_id):
    if not name:
        return f"<@{member_id}>"
    if LINKED.search(name) or has_slur(name):
        return "a member"
    return safe(name, 64)


async def note(channel, member_id, action, label, *, name=None):
    if channel is None or not channel.permissions_for(channel.guild.me).send_messages:
        return
    text = f"Automod: **{safe(label, 100)}** · {DONE[action]} {shown_name(name, member_id)}"
    try:
        await channel.send(prefix("security_panic", text), delete_after=NOTE_SECONDS, suppress_embeds=True,
                           allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        log.warning("Automatic action note couldn't be posted.")


async def post_buttons(channel, member_id, action, label, *, room_id=None, caught_in=None):
    if channel is None or not channel.permissions_for(channel.guild.me).send_messages:
        return False
    embed = notice_embed(member_id, action, label)
    if caught_in is not None:
        embed.description += f"\n**Channel** · <#{caught_in.id}>"
    view = notice_view(action, member_id, room_id)
    try:
        await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        return True
    except discord.HTTPException:
        log.warning("Automatic action buttons couldn't be posted.")
        return False
    finally:
        view.stop()


async def post(channel, member_id, action, label, *, room_id=None, name=None, staff=None):
    if action in WORDS:
        if staff is None or staff == channel:
            await post_buttons(channel, member_id, action, label, room_id=room_id)
            return
        if not await post_buttons(staff, member_id, action, label, room_id=room_id, caught_in=channel):
            await post_buttons(channel, member_id, action, label, room_id=room_id)
            return
    await note(channel, member_id, action, label, name=name)
