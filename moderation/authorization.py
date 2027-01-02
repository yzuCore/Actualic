import discord
from discord.ext import commands
from core.command_input import is_server_owner
from core.command_ui import UsageError
from core.own_commands import as_owner
from core.permissions import has_permission


def given_access(bot, guild, member, action):
    access = vars(bot).get("fake_permissions") if bot is not None else None
    return access is not None and guild is not None and access.granted(guild, member, action)


def owner_or_shared(bot, guild, member, command):
    from moderation.fake_permissions import SHARED

    if guild is None or member is None:
        return False
    name = (command.root_parent or command).name
    return member.id == guild.owner_id or as_owner(member) or (name in SHARED and given_access(bot, guild, member, name))


def has_access(bot, guild, member, permission, action):
    return has_permission(member, permission) or given_access(bot, guild, member, action)


def staff_permissions(action, **perms):
    real = commands.has_permissions(**perms).predicate

    async def predicate(ctx):
        return given_access(getattr(ctx, "bot", None), ctx.guild, ctx.author, action) or await real(ctx)

    predicate.perms = perms
    return commands.check(predicate)


def blocked_target(guild, actor, member):
    if member.id == guild.me.id:
        return "actualic"
    if member.id == actor.id:
        return "yourself"
    if member.id == guild.owner_id:
        return "owner"
    if actor.id != guild.owner_id and member.top_role >= actor.top_role:
        return "same role" if member.top_role == actor.top_role else "higher role"
    return "above actualic" if member.top_role >= guild.me.top_role else None


def target_problem(guild, actor, member):
    fault = blocked_target(guild, actor, member)
    if fault is None:
        return None
    if fault == "actualic":
        return "You can't do that to me."
    if fault == "yourself":
        return "You can't do that to yourself."
    if fault == "owner":
        return f"{member.mention} owns this server, so nobody can do that to them."
    theirs = f"{member.mention}'s highest role, {member.top_role.mention},"
    if fault == "same role":
        return f"{theirs} is the same as yours. Yours has to be higher."
    if fault == "higher role":
        return f"{theirs} is above yours, {actor.top_role.mention}."
    return f"{theirs} isn't below Actualic's. Move Actualic's role above it in Server Settings > Roles."


def check_protected_member(ctx, target_id):
    protection = vars(ctx.bot).get("protection") if getattr(ctx, "bot", None) is not None else None
    if protection and not is_server_owner(ctx.guild, ctx.author) and target_id in protection.config(ctx.guild.id).get("protected_members", ()):
        raise UsageError("Only the server owner can moderate this protected member.")


async def check_target(ctx, member):
    if member.id == ctx.guild.me.id and getattr(getattr(ctx, "command", None), "name", None) in {"kick", "ban"}:
        await ctx.send("Nice try.", as_written=True)
        return False
    if problem := target_problem(ctx.guild, ctx.author, member):
        await ctx.send(f"⚠️ {problem}")
        return False
    return True


def require_moderation_scope(ctx, command, actor):
    from security.ops_policy import MODERATION_SCOPES, moderation_allowed

    if not ctx.guild or command not in MODERATION_SCOPES:
        return
    current_bot = getattr(ctx, "bot", None)
    if getattr(current_bot, "staff_ops_unavailable", False) is True:
        raise UsageError(
            "Moderation is paused, because Actualic couldn't load this server's staff permissions. Try again in a minute."
        )
    from moderation.fake_permissions import COMMANDS

    if command in COMMANDS and given_access(current_bot, ctx.guild, actor, COMMANDS[command]):
        return
    ops = getattr(current_bot, "staff_ops", None)
    if ops is not None and not moderation_allowed(
        ctx.guild, actor, command, ops.config(ctx.guild)
    ):
        raise UsageError(
            "This server chooses which staff can use each moderation command, and your role can't use this one. Ask an administrator."
        )


def check_timeout_target(member):
    if has_permission(member, "administrator"):
        raise UsageError(
            "Discord doesn't let anyone time out a member who has Administrator."
        )


async def recheck_removal(ctx, target, command, *, severity_warning=False, approving=False):
    guild = ctx.guild
    current_bot = None if approving else getattr(ctx, "bot", None)
    try:
        actor = await guild.fetch_member(ctx.author.id)
    except discord.NotFound:
        raise UsageError(
            "You no longer have permission to moderate this server."
        ) from None
    try:
        member = await guild.fetch_member(target.id)
    except discord.NotFound:
        if command != "ban":
            raise UsageError("That member has already left the server.") from None
        member = None
    permission = {"ban": "ban_members", "kick": "kick_members"}[command]
    if not has_access(current_bot, guild, actor, permission, command):
        raise UsageError(
            "You no longer have permission to do that, so nothing was done."
        )
    if severity_warning:
        if not has_access(current_bot, guild, actor, "manage_messages", "warn"):
            raise UsageError("You no longer have Manage Messages, so nothing was done.")
        require_moderation_scope(ctx, "mw", actor)
    require_moderation_scope(ctx, command, actor)
    if member and (problem := target_problem(guild, actor, member)):
        raise UsageError(problem)


async def approve_removal(ctx, target, action, reason):
    if action not in {"ban", "kick"}:
        return None
    import asyncio
    from types import SimpleNamespace
    from core.command_ui import card, safe

    guild, bot = ctx.guild, getattr(ctx, "bot", None)
    protection = vars(bot).get("protection") if bot is not None else None
    if not protection or not protection.config(guild.id).get("independent_removal"):
        return None
    channel = guild.get_channel(protection.config(guild.id).get("alert_channel") or 0)
    if channel is None:
        raise UsageError("Set a private security alerts channel before requesting approval.")
    protection.check_alert_permissions(guild, channel)
    requester = await guild.fetch_member(ctx.author.id)
    if not channel.permissions_for(requester).view_channel:
        raise UsageError("You need access to the private security alerts channel to request approval.")
    severity_warning = ctx.command.name == "mw"
    await recheck_removal(ctx, target, action, severity_warning=severity_warning)
    waiting = vars(bot).setdefault("moderation_approval_guilds", set())
    if guild.id in waiting:
        raise UsageError("This server already has a pending approval. Wait for it to finish.")
    waiting.add(guild.id)

    class Approval(discord.ui.View):
        def __init__(self):
            super().__init__(timeout=90)
            self.approver = None
            self.lock = asyncio.Lock()

        @discord.ui.button(label="Approve", style=discord.ButtonStyle.danger)
        async def approve(self, interaction, button):
            if interaction.guild_id != guild.id or interaction.user.id in {ctx.author.id, target.id}:
                await interaction.response.send_message("A different moderator must approve this action.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            async with self.lock:
                if self.is_finished():
                    await interaction.followup.send("This request expired.", ephemeral=True)
                    return
                other = SimpleNamespace(guild=guild, bot=bot, author=interaction.user)
                try:
                    protection.check_alert_permissions(guild, channel)
                    await recheck_removal(other, target, action, severity_warning=severity_warning, approving=True)
                    approver = await guild.fetch_member(interaction.user.id)
                    if not channel.permissions_for(approver).view_channel:
                        raise UsageError("You need permission to view the private approval channel.")
                    if not protection.config(guild.id).get("independent_removal"):
                        raise UsageError("The approval setting changed. Run the command again.")
                    if self.is_finished():
                        raise UsageError("This request expired.")
                except (UsageError, discord.HTTPException) as error:
                    await interaction.followup.send(str(error) if isinstance(error, UsageError) else
                                                    "Couldn’t confirm your permissions.", ephemeral=True)
                    return
                self.approver = other
                self.stop()
                await interaction.followup.send("Approval recorded. Actualic will recheck permissions before acting.", ephemeral=True)

    view = Approval()
    message = None
    try:
        await ctx.send("Requesting approval in the private security alerts channel.")
        protection.check_alert_permissions(guild, channel)
        message = await channel.send(embed=card(
            f"Approve {action}?", f"Requested by <@{ctx.author.id}> for <@{target.id}>.\n"
            + safe(reason, 400)), view=view, allowed_mentions=discord.AllowedMentions.none())
        await view.wait()
        if view.approver is None:
            raise UsageError("Nobody approved this in time, so nothing was done.")
        return view.approver
    finally:
        view.stop()
        waiting.discard(guild.id)
        if message is not None:
            try:
                await message.edit(view=None)
            except discord.HTTPException:
                pass
