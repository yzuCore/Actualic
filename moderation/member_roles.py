import asyncio

import discord
from discord.ext import commands

from core.command_input import MemberReference, RoleReference
from core import application_emojis as icons
from core.command_ui import BriefUsageError, OwnedView, card
from core.theme import SUCCESS, WARNING
from database.data_manager import abandon_intent, confirm_intent, prepare_intent
from moderation.authorization import check_protected_member, has_access, require_moderation_scope, staff_permissions
from security.security_reports import SENSITIVE


def check_roles(guild, actor, target, bot_member, role, *, bot=None):
    if not has_access(bot, guild, actor, "manage_roles", "role"):
        raise commands.MissingPermissions(["manage_roles"])
    if not bot_member.guild_permissions.manage_roles:
        raise commands.BotMissingPermissions(["manage_roles"])
    if role.is_default() or role.managed:
        raise BriefUsageError("Choose a regular server role. Discord manages this role.")
    owner_self = actor.id == guild.owner_id == target.id
    if target.id == bot_member.id or (
        not owner_self and target.id in {guild.owner_id, actor.id}
    ):
        raise BriefUsageError("Choose another member below your role and Actualic’s role.")
    if role.permissions.administrator:
        if actor.id != guild.owner_id or not bot_member.guild_permissions.administrator:
            raise BriefUsageError("Only the server owner can manage an Administrator role through Actualic.")
    elif any(getattr(role.permissions, permission) for permission in (*SENSITIVE, "moderate_members")):
        raise BriefUsageError("Manage roles that grant powerful permissions directly in Discord.")
    access = vars(bot).get("fake_permissions") if bot is not None else None
    if access is not None and actor.id != guild.owner_id and role.id in access.role_ids(guild.id):
        raise BriefUsageError("That role carries fake permissions, so only the server owner can give or remove it here.")
    if actor.id != guild.owner_id and (target.top_role >= actor.top_role or role >= actor.top_role):
        raise BriefUsageError("Both the member and the role must be below your highest role.")
    if role >= bot_member.top_role or (not owner_self and target.top_role >= bot_member.top_role):
        raise BriefUsageError("Both the member and the role must be below Actualic’s highest role.")


def role_signature(role):
    return role.position, role.permissions.value, role.managed


def install(bot, root):
    @bot.group(case_insensitive=True, invoke_without_command=True, help="Give a member a role or confirm removing a role they already have.")
    @commands.guild_only()
    @staff_permissions("role", manage_roles=True)
    async def role(ctx, member: MemberReference = None, selected: RoleReference = None):
        if member is None or selected is None:
            await ctx.send(f"Use `{ctx.clean_prefix}role @Member @Role`.")
            return
        target, chosen = await current(ctx, member, selected)
        adding = chosen.id not in {item.id for item in target.roles}
        if adding and not chosen.permissions.administrator:
            await change(ctx, member, selected, adding=True, checked=(target, chosen))
            return
        view = ConfirmRole(ctx, target, chosen, adding)
        title = "Grant Administrator?" if adding else "Remove role?"
        detail = (f"Give {chosen.mention} to {target.mention}? This role bypasses channel restrictions."
                  if adding else f"Remove {chosen.mention} from {target.mention}?")
        view.message = await ctx.send(
            embed=card(title, detail, colour=WARNING),
            view=view, allowed_mentions=discord.AllowedMentions.none(),
        )

    class ConfirmRole(OwnedView):
        def __init__(self, ctx, member, selected, adding):
            super().__init__(ctx)
            self.member = member
            self.selected = selected
            self.adding = adding
            self.remove.label = "Grant Administrator" if adding else "Remove"
            self.remove.emoji = icons.icon("mod_warn", "⚠️")

        @discord.ui.button(label="Remove", style=discord.ButtonStyle.danger)
        async def remove(self, interaction, button):
            if self.is_finished() or interaction.guild_id != self.ctx.guild.id:
                await interaction.response.send_message("Open a new role confirmation.", ephemeral=True)
                return
            if bot.feature_state.data.get("maintenance"):
                await interaction.response.send_message("Actualic is undergoing maintenance.", ephemeral=True)
                return
            self.stop()
            await interaction.response.defer()
            try:
                await change(self.ctx, self.member, self.selected, adding=self.adding,
                             reply=interaction.followup.send, confirmed=True)
            except (commands.CommandError, discord.HTTPException) as error:
                from core.command_input import send_command_error
                from types import SimpleNamespace
                await send_command_error(SimpleNamespace(command=self.ctx.command, clean_prefix=self.ctx.clean_prefix,
                                                          send=interaction.followup.send), error)
            finally:
                if self.message:
                    try:
                        await self.message.edit(view=None)
                    except discord.HTTPException:
                        pass

    async def current(ctx, member, selected):
        guild = ctx.guild
        try:
            actor, target, bot_member, roles = await asyncio.gather(
                guild.fetch_member(ctx.author.id), guild.fetch_member(member.id),
                guild.fetch_member(bot.user.id), guild.fetch_roles(),
            )
        except discord.NotFound:
            raise BriefUsageError("The member or staff account is no longer in this server.") from None
        live = {item.id: item for item in roles}
        if selected.id not in live:
            raise BriefUsageError("That role no longer exists.")
        if {item.id: role_signature(item) for item in guild.roles} != {
            item.id: role_signature(item) for item in roles
        }:
            raise BriefUsageError("The server’s roles just changed. Try again in a moment.")
        chosen = live[selected.id]
        require_moderation_scope(ctx, "role", actor)
        check_protected_member(ctx, target.id)
        check_roles(guild, actor, target, bot_member, chosen, bot=bot)
        return target, chosen


    async def change(ctx, member, selected, *, adding, checked=None, reply=None, confirmed=False):
        guild = ctx.guild
        send = reply or ctx.send
        target, chosen = checked or await current(ctx, member, selected)
        if adding and chosen.permissions.administrator and not confirmed:
            raise BriefUsageError(f"Use {ctx.clean_prefix}role @Member @Role to confirm granting Administrator.")
        if (chosen.id in {item.id for item in target.roles}) == adding:
            await send("They already have that role." if adding else "They don’t have that role.")
            return
        label = "Role added" if adding else "Role removed"
        intent = await asyncio.to_thread(
            prepare_intent, root, guild_id=guild.id, member=target.id, moderator=ctx.author.id,
            severity="low", action="role_add" if adding else "role_remove",
            reason=f"{label}: {chosen.name} ({chosen.id})", counters=(),
        )
        try:
            target, chosen = await current(ctx, member, selected)
            if adding and chosen.permissions.administrator and not confirmed:
                raise BriefUsageError("That role gives Administrator now. Run the command again to confirm.")
            if (chosen.id in {item.id for item in target.roles}) == adding:
                raise BriefUsageError("The member’s roles changed. Check their roles before trying again.")
            modify = target.add_roles if adding else target.remove_roles
            await modify(chosen, reason=f"Actualic staff role change [Actualic:{intent.stem}]")
        except (commands.UserInputError, commands.CheckFailure, discord.Forbidden, discord.NotFound):
            await asyncio.to_thread(abandon_intent, intent)
            raise
        _, issue = await asyncio.to_thread(confirm_intent, intent)
        text = f"{chosen.mention} {'added to' if adding else 'removed from'} {target.mention}."
        if issue:
            text += f"\n{issue}"
        embed = card(label, text, colour=WARNING if issue else SUCCESS)
        embed.remove_footer()
        embed.timestamp = None
        await send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @role.command(name="add", help="Give a member a role by mention, exact name or ID.")
    @commands.max_concurrency(1, per=commands.BucketType.guild)
    async def add(ctx, member: MemberReference, selected: RoleReference):
        await change(ctx, member, selected, adding=True)

    @role.command(name="remove", help="Remove a role from a member by mention, exact name or ID.")
    @commands.max_concurrency(1, per=commands.BucketType.guild)
    async def remove(ctx, member: MemberReference, selected: RoleReference):
        await change(ctx, member, selected, adding=False)
