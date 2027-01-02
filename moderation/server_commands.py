import asyncio
import re
from typing import NamedTuple

import discord
from discord.ext import commands

from core import application_emojis as icons, theme
from core.command_input import is_server_owner, CategoryReference, ChannelReference, MemberOrRoleReference, RoleReference
from core.command_ui import BriefUsageError, RestrictedView, UsageError, card, safe
from moderation.authorization import require_moderation_scope
from security.protection_rules import ACTIONS
from security.security_reports import SENSITIVE

MOST_CHANNELS, MOST_ROLES = 50, 20
PATIENCE = 20
CHANNEL_GONE, ROLE_GONE = ACTIONS[discord.AuditLogAction.channel_delete], ACTIONS[discord.AuditLogAction.role_delete]
RENAMED, ROLE_RENAMED = "Channel/category renamed", "Role renamed"
IDENTITY, GRANTED = "Server identity/security change", "Privileged permissions granted"
OVERWRITTEN, ROLE_CHANGED = "Significant channel permission change", "Role permissions changed"
CATEGORY_MADE, ROLE_MADE = "Category created", "Role created"
ALIASES = {
    "view": "view_channel", "see": "view_channel", "read": "view_channel", "send": "send_messages", "talk": "send_messages",
    "history": "read_message_history", "react": "add_reactions", "reactions": "add_reactions", "files": "attach_files",
    "images": "attach_files", "embeds": "embed_links", "links": "embed_links", "admin": "administrator",
    "manage_server": "manage_guild", "manage_category": "manage_channels", "manage_channel": "manage_channels",
    "manage_role": "manage_roles", "ban": "ban_members", "kick": "kick_members", "timeout": "moderate_members",
    "mute": "mute_members", "deafen": "deafen_members", "move": "move_members", "timeout_members": "moderate_members",
    "mention_all": "mention_everyone", "slash_commands": "use_application_commands", "nicknames": "manage_nicknames",
    "video": "stream", "join": "connect", "audit_log": "view_audit_log",
}
BITS = {**discord.Permissions.VALID_FLAGS, **{name: discord.Permissions.VALID_FLAGS[flag] for name, flag in ALIASES.items()}}
POWERFUL = discord.Permissions(moderate_members=True, **dict.fromkeys(SENSITIVE, True)).value


class Change(NamedTuple):
    target: int
    name: str
    label: str
    check: object
    do: object
    rename: tuple | None = None


def permission_names(text):
    words = re.sub(r"[^a-z]+", " ", text.casefold()).split()
    value, names, at = 0, [], 0
    while at < len(words):
        for size in range(min(5, len(words) - at), 0, -1):
            name = "_".join(words[at:at + size])
            if name in BITS:
                value |= BITS[name]
                names.append(ALIASES.get(name, name).replace("_", " "))
                at += size
                break
        else:
            if words[at] != "and":
                unknown = safe(" ".join(words[at:at + 3]), 60)
                raise BriefUsageError(f"I don't know the permission “{unknown}”. Use Discord's names, such as "
                                      "`view channel`, `send messages` or `manage messages`.")
            at += 1
    if not value:
        raise BriefUsageError("Say which permissions, such as `view channel, send messages`.")
    return value, list(dict.fromkeys(names))


def new_name(text, least=1):
    name = " ".join(text.split())
    if not least <= len(name) <= 100:
        raise BriefUsageError(f"Use a name of {least} to 100 characters.")
    return name


def person(ctx):
    actor = ctx.guild.get_member(ctx.author.id)
    if actor is None:
        raise UsageError("You're no longer in this server.")
    return actor


def need(ctx, permission, place=None):
    for who, problem in ((person(ctx), commands.MissingPermissions), (ctx.guild.me, commands.BotMissingPermissions)):
        rights = place.permissions_for(who) if place is not None else who.guild_permissions
        if not getattr(rights, permission) or (place is not None and not rights.view_channel):
            raise problem([permission])


def reserved(ctx, target):
    quarantine = getattr(ctx.bot.protection, "quarantine", None)
    data = quarantine.state.data.get(str(ctx.guild.id), {}) if quarantine is not None else {}
    used = {data.get("role_id"), data.get("category_id"), *(data.get("category_ids") or ()), *(data.get("room_ids") or ())}
    if target.id in used:
        raise UsageError(f"Quarantine uses **{safe(target.name, 80)}**, so I won't change it here.")


def channel_now(ctx, channel_id, permission="manage_channels", *, deleting=False):
    channel = ctx.guild.get_channel(channel_id)
    if channel is None:
        raise UsageError("That channel isn't in this server any more.")
    need(ctx, permission, channel)
    reserved(ctx, channel)
    if (deleting and not is_server_owner(ctx.guild, ctx.author)
            and ctx.bot.protection.recovery.always_restore(ctx.guild, channel_id)):
        raise UsageError(f"The server owner set {channel.mention} to always come back, so only they can delete it here.")
    return channel


def below(ctx, role):
    actor = person(ctx)
    if actor.id != ctx.guild.owner_id and role >= actor.top_role:
        raise UsageError(f"{role.mention} has to be below your highest role.")
    if role >= ctx.guild.me.top_role:
        raise UsageError(f"{role.mention} has to be below Actualic's highest role.")


def role_now(ctx, role_id, *, whole=True):
    role = ctx.guild.get_role(role_id)
    if role is None:
        raise UsageError("That role isn't in this server any more.")
    need(ctx, "manage_roles")
    require_moderation_scope(ctx, "role", person(ctx))
    reserved(ctx, role)
    if whole and (role.managed or role.is_default()):
        raise UsageError(f"Discord manages {role.mention}, so it can't be changed like this.")
    below(ctx, role)
    return role


def may_change(ctx, value, rights, mine):
    for held, whose in ((rights.value, "You don't"), (mine.value, "Actualic doesn't")):
        if missing := value & ~held:
            names = [name.replace("_", " ") for name, on in discord.Permissions(missing) if on]
            raise UsageError(f"{whose} have {', '.join(names)}, so you can't change that here.")


def caught(ctx, count):
    protection = ctx.bot.protection
    cfg = protection.config(ctx.guild.id)
    if cfg["antinuke"] == "off" or protection.exempt(ctx.guild, ctx.author.id, ctx.author):
        return False, ""
    counted = "one action" if count == 1 else f"{count} actions"
    if cfg["antinuke"] == "quarantine" and count >= cfg["threshold"]:
        return True, (f"\n\n⚠️ **Anti-nuke will quarantine you for this.** It counts as {counted} by you and the limit here is "
                      f"{cfg['threshold']}. Ask the server owner to do it instead.")
    return False, f"\n-# Anti-nuke counts this as {counted} by you."


async def agree(ctx, title, text, label, count, *, ask=True):
    acts, note = caught(ctx, count)
    if not (ask or acts):
        return True, None
    view, answer = RestrictedView(ctx, timeout=30), []
    go = discord.ui.Button(label=label, style=discord.ButtonStyle.danger)
    stop = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary)

    def press(yes):
        async def pressed(interaction):
            await interaction.response.defer()
            if not view.is_finished():
                answer.append(yes)
                view.stop()
        return pressed

    go.callback, stop.callback = press(True), press(False)
    view.add_item(go)
    view.add_item(stop)
    prompt = await ctx.send(embed=card(icons.prefix("mod_warn", title, limit=256), text + note, colour=theme.WARNING),
                            view=view, allowed_mentions=discord.AllowedMentions.none())
    await view.wait()
    if answer == [True]:
        return True, prompt
    await tell(ctx, prompt, "Nothing was changed.", theme.PRIMARY)
    return False, prompt


async def tell(ctx, prompt, text, colour):
    embed = card(None, text, colour=colour)
    try:
        if prompt is not None:
            await prompt.edit(embed=embed, view=None)
        else:
            await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
    except discord.HTTPException:
        pass


async def carry_out(ctx, changes):
    protection, done, refused, silent = ctx.bot.protection, [], [], []
    quarantine = getattr(protection, "quarantine", None)
    reason = f"Asked for by {ctx.author} ({ctx.author.id})"
    for number, change in enumerate(changes):
        if quarantine is not None and quarantine.active(ctx.guild.id, ctx.author.id):
            return done, refused, silent, "Anti-nuke stopped this, because you're in quarantine."
        try:
            target = change.check()
        except UsageError as error:
            return done, refused, silent, str(error)
        except commands.CheckFailure:
            return done, refused, silent, "You or Actualic don't have permission for the rest."
        try:
            async with asyncio.timeout(PATIENCE):
                after = await change.do(target, reason)
        except discord.HTTPException:
            refused.append(change.name)
            continue
        except TimeoutError:
            silent.append(change.name)
            after = None
        else:
            done.append(change.name)
        rename = change.rename and (change.rename[0], getattr(after, "name", None) or change.rename[1])
        await protection.attribute(ctx.guild, ctx.author.id, change.label, change.target, change.name,
                                   f"chat-{ctx.message.id}-{number}", rename=rename)
    return done, refused, silent, None


async def work(ctx, changes, said, prompt=None):
    done, refused, silent, stopped = await carry_out(ctx, changes)
    lines = [icons.prefix("reply_success", said)] if len(done) == len(changes) else []
    if not lines and done:
        lines.append(f"Done: {listed(done)}.")
    if refused:
        lines.append(f"Discord refused {listed(refused)}. It won't delete a Community server's rules channel, "
                     "and it only allows a channel two renames in ten minutes.")
    if silent:
        lines.append(f"Discord didn't answer about {listed(silent)}, so check whether it happened.")
    if stopped:
        lines.append(stopped + ("" if done or silent else " Nothing was changed."))
    await tell(ctx, prompt, "\n".join(lines), theme.SUCCESS if len(done) == len(changes) else theme.WARNING)


def listed(names, most=15):
    shown = ", ".join(f"**{safe(name, 60)}**" for name in names[:most])
    return shown + (f" and {len(names) - most} more" if len(names) > most else "")


def unique(items, most, what):
    found = list({item.id: item for item in items}.values())
    if not found:
        raise BriefUsageError(f"Say which {what}, with spaces between them.")
    if len(found) > most:
        raise BriefUsageError(f"Choose up to {most} {what} at a time.")
    return found


def deletions(ctx, channels):
    found = sorted(channels, key=lambda channel: (isinstance(channel, discord.CategoryChannel), channel.id == ctx.channel.id))
    changes = [Change(channel.id, channel.name, CHANNEL_GONE, lambda place=channel.id: channel_now(ctx, place, deleting=True),
                      lambda place, reason: place.delete(reason=reason)) for channel in found]
    for change in changes:
        change.check()
    return changes


def renaming(ctx, target, name, check, label):
    return Change(target.id, name, label, check, lambda place, reason: place.edit(name=name, reason=reason),
                  (target.name, name) if label == RENAMED else None)


def overwriting(ctx, place, target, mode, permissions):
    mode = mode.casefold()
    if mode not in ("allow", "deny", "reset"):
        raise BriefUsageError("Choose `allow`, `deny` or `reset`, then the permissions.")
    value, names = permission_names(permissions)
    if outside := value & ~discord.Permissions.all_channel().value:
        names = [name.replace("_", " ") for name, on in discord.Permissions(outside) if on]
        raise BriefUsageError(f"Channels don't have {', '.join(names)}. Give that to a role with `role perms`.")

    def check():
        channel, guild = channel_now(ctx, place.id, "manage_roles"), ctx.guild
        whole = guild.get_role(target.id) or guild.get_member(target.id)
        if whole is None:
            raise UsageError("That role or member isn't in this server any more.")
        if hasattr(whole, "managed"):
            reserved(ctx, whole)
            if not whole.is_default():
                below(ctx, whole)
        else:
            if whole.id in (guild.owner_id, guild.me.id):
                raise UsageError("Choose a role, or a member who isn't the owner or Actualic.")
            if whole.id != ctx.author.id:
                below(ctx, whole.top_role)
            if ctx.bot.protection.quarantine.active(guild.id, whole.id):
                raise UsageError("They're in quarantine, so I won't change what they can see.")
        may_change(ctx, value, channel.permissions_for(person(ctx)), channel.permissions_for(guild.me))
        return channel, whole

    async def do(found, reason):
        channel, whole = found
        allow, deny = (side.value & ~value for side in channel.overwrites_for(whole).pair())
        overwrite = discord.PermissionOverwrite.from_pair(discord.Permissions(allow | (value if mode == "allow" else 0)),
                                                          discord.Permissions(deny | (value if mode == "deny" else 0)))
        await channel.set_permissions(whole, overwrite=None if overwrite.is_empty() else overwrite, reason=reason)

    check()
    words = {"allow": "can now", "deny": "can't", "reset": "is back to the usual for"}[mode]
    return (Change(place.id, place.name, OVERWRITTEN, check, do),
            f"{target.mention} {words} {', '.join(names)} in {place.mention}.", mode == "allow" and bool(value & POWERFUL))


def install(bot):
    manages_channels, manages_roles = commands.has_permissions(manage_channels=True), commands.has_permissions(manage_roles=True)
    one = commands.max_concurrency(1, per=commands.BucketType.member)

    async def delete_all(ctx, channels, title, text, label):
        changes = deletions(ctx, channels)
        go, prompt = await agree(ctx, title, text, label, len(changes))
        if go:
            await work(ctx, changes, f"Deleted {listed([change.name for change in changes])}.", prompt)

    @bot.command(aliases=["massdeletechannels"], require_var_positional=True)
    @commands.guild_only()
    @manages_channels
    @one
    async def massdelete(ctx, *channels: ChannelReference):
        """Delete several channels for good, after asking. Each one counts towards anti-nuke as a deletion by you."""
        found = unique(channels, MOST_CHANNELS, "channels")
        if any(isinstance(channel, discord.CategoryChannel) for channel in found):
            raise BriefUsageError(f"Use `{ctx.clean_prefix}category delete` for a category and what's in it.")
        what = "1 channel" if len(found) == 1 else f"{len(found)} channels"
        await delete_all(ctx, found, f"Delete {what}?", f"{listed([channel.name for channel in found], 40)}\n\n"
                         "They'll be gone for good, with everything in them.", f"Delete {what}")

    async def rename(ctx, place, name):
        name = new_name(name)
        change = renaming(ctx, place, name, lambda: channel_now(ctx, place.id), RENAMED)
        change.check()
        go, prompt = await agree(ctx, f"Rename {place.name}?"[:200], f"It'll be called **{safe(name, 100)}**.",
                                 "Rename", 1, ask=False)
        if go:
            await work(ctx, [change], f"**{safe(place.name, 100)}** is now **{safe(name, 100)}**.", prompt)

    async def permissions(ctx, place, target, mode, wanted):
        change, said, powerful = overwriting(ctx, place, target, mode, wanted)
        go, prompt = await agree(ctx, "Change these permissions?", said, "Change them", 1, ask=powerful)
        if go:
            await work(ctx, [change], said, prompt)

    async def how(ctx):
        group = ctx.command
        rows = [f"`{ctx.clean_prefix}{part.qualified_name}` · {part.short_doc}"
                for part in sorted(group.commands, key=lambda part: part.name)]
        await ctx.send(embed=card(icons.prefix("reply_help", f"{group.name.capitalize()} commands"), "\n".join(rows)))

    @bot.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @manages_channels
    async def category(ctx):
        """Make, rename or delete a category, or change who can use it. Each change counts towards anti-nuke."""
        await how(ctx)

    @category.command(name="create", aliases=["make", "new"])
    @commands.guild_only()
    @manages_channels
    @one
    async def create_category(ctx, *, name: str):
        """Make a category."""
        name = new_name(name)

        def check():
            need(ctx, "manage_channels")
            return ctx.guild

        check()
        change = Change(ctx.guild.id, name, CATEGORY_MADE, check,
                        lambda guild, reason: guild.create_category(name, reason=reason))
        go, prompt = await agree(ctx, "Make this category?", f"**{safe(name, 100)}**", "Make it", 1, ask=False)
        if go:
            await work(ctx, [change], f"Made the category **{safe(name, 100)}**.", prompt)

    @category.command(name="rename")
    @commands.guild_only()
    @manages_channels
    @one
    async def rename_category(ctx, category: CategoryReference, *, name: str):
        """Rename a category."""
        await rename(ctx, category, name)

    @category.command(name="delete", aliases=["remove"])
    @commands.guild_only()
    @manages_channels
    @one
    async def delete_category(ctx, *, category: CategoryReference):
        """Delete a category and every channel in it, after asking."""
        inside = list(category.channels)
        what = f"{len(inside)} channel{'' if len(inside) == 1 else 's'} in it"
        await delete_all(ctx, [*inside, category], f"Delete {category.name}?"[:200],
                         f"**{safe(category.name, 100)}** and the {what} will be gone for good.\n\n"
                         f"{listed([channel.name for channel in inside], 40)}\n"
                         f"-# To keep the channels, use {ctx.clean_prefix}delete with the category's name.", "Delete it all")

    @category.command(name="perms", aliases=["permissions"])
    @commands.guild_only()
    @manages_roles
    @one
    async def category_permissions(ctx, category: CategoryReference, target: MemberOrRoleReference, mode: str, *, rights: str):
        """Allow, deny or reset permissions for a role or member in a category, and in channels that follow it."""
        await permissions(ctx, category, target, mode, rights)

    @bot.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @manages_channels
    async def channel(ctx):
        """Rename a channel, or change who can use it. Each change counts towards anti-nuke."""
        await how(ctx)

    @channel.command(name="rename")
    @commands.guild_only()
    @manages_channels
    @one
    async def rename_channel(ctx, channel: ChannelReference, *, name: str):
        """Rename a channel."""
        await rename(ctx, channel, name)

    @channel.command(name="perms", aliases=["permissions"])
    @commands.guild_only()
    @manages_roles
    @one
    async def channel_permissions(ctx, channel: ChannelReference, target: MemberOrRoleReference, mode: str, *, rights: str):
        """Allow, deny or reset permissions for a role or member in a channel."""
        await permissions(ctx, channel, target, mode, rights)

    install_server(bot, one)
    install_roles(bot.get_command("role"), manages_roles, one)


def install_server(bot, one):
    manages_server = commands.has_permissions(manage_guild=True)

    def server(ctx):
        need(ctx, "manage_guild")
        return ctx.guild

    @bot.command(aliases=["setservername", "renameserver"])
    @commands.guild_only()
    @manages_server
    @one
    async def servername(ctx, *, name: str):
        """Rename the server. Counts towards anti-nuke."""
        name = new_name(name, least=2)
        server(ctx)
        change = Change(ctx.guild.id, name, IDENTITY, lambda: server(ctx),
                        lambda guild, reason: guild.edit(name=name, reason=reason))
        go, prompt = await agree(ctx, "Rename the server?", f"It'll be called **{safe(name, 100)}**.", "Rename it", 1, ask=False)
        if go:
            await work(ctx, [change], f"The server is now called **{safe(name, 100)}**.", prompt)

    @bot.command(aliases=["setserverpfp", "serverpfp"])
    @commands.guild_only()
    @manages_server
    @one
    async def setservericon(ctx, source: str = None):
        """Change the server's picture to one you attach or reply to, or type off to remove it. Counts towards anti-nuke."""
        from community.persona_custom import fit
        from utilities import linked_images
        from utilities.message_effects import reply_message

        server(ctx)
        picture = None
        if (source or "").casefold() not in ("off", "remove", "none"):
            message = ctx.message if any(linked_images.find(ctx.message)) else await reply_message(ctx)
            async with asyncio.timeout(PATIENCE):
                picture = await linked_images.read(message)
            picture = await asyncio.to_thread(fit, picture, "avatar")
        change = Change(ctx.guild.id, ctx.guild.name, IDENTITY, lambda: server(ctx),
                        lambda guild, reason: guild.edit(icon=picture, reason=reason))
        words = "The server has a new picture." if picture else "The server's picture is gone."
        go, prompt = await agree(ctx, "Change the server's picture?", "Everyone here will see it.", "Change it", 1, ask=False)
        if go:
            await work(ctx, [change], words, prompt)


def install_roles(role, manages_roles, one):
    @role.command(name="create", aliases=["make", "new"])
    @commands.guild_only()
    @manages_roles
    @one
    async def create_role(ctx, *, name: str):
        """Make a role with no permissions. Start with a colour such as #9d3ffd if you like."""
        colour = re.match(r"#([0-9a-fA-F]{6})\s+(?=\S)", name)
        name = new_name(name[colour.end():] if colour else name)
        shade = discord.Colour(int(colour[1], 16)) if colour else discord.Colour.default()

        def check():
            need(ctx, "manage_roles")
            require_moderation_scope(ctx, "role", person(ctx))
            return ctx.guild

        check()
        change = Change(ctx.guild.id, name, ROLE_MADE, check, lambda guild, reason: guild.create_role(
            name=name, colour=shade, permissions=discord.Permissions.none(), reason=reason))
        go, prompt = await agree(ctx, "Make this role?", f"**{safe(name, 100)}**", "Make it", 1, ask=False)
        if go:
            await work(ctx, [change], f"Made **{safe(name, 100)}**, with no permissions yet.\n"
                       f"-# {ctx.clean_prefix}role perms changes what it can do", prompt)

    @role.command(name="rename")
    @commands.guild_only()
    @manages_roles
    @one
    async def rename_role(ctx, selected: RoleReference, *, name: str):
        """Rename a role."""
        name = new_name(name)
        change = renaming(ctx, selected, name, lambda: role_now(ctx, selected.id), ROLE_RENAMED)
        change.check()
        go, prompt = await agree(ctx, "Rename this role?", f"{selected.mention} will be called **{safe(name, 100)}**.",
                                 "Rename", 1, ask=False)
        if go:
            await work(ctx, [change], f"**{safe(selected.name, 100)}** is now **{safe(name, 100)}**.", prompt)

    async def several(ctx, roles, label, do, *, whole, title, text, button, said):
        found = unique(roles, MOST_ROLES, "roles")
        changes = [Change(item.id, item.name, label, lambda target=item.id: role_now(ctx, target, whole=whole), do)
                   for item in found]
        for change in changes:
            change.check()
        names = listed([item.name for item in found], 20)
        go, prompt = await agree(ctx, title, f"{names}\n\n{text}", button, len(changes))
        if go:
            await work(ctx, changes, f"{said} {names}.", prompt)

    @role.command(name="delete", require_var_positional=True)
    @commands.guild_only()
    @manages_roles
    @one
    async def delete_roles(ctx, *roles: RoleReference):
        """Delete one or more roles for good, after asking."""
        await several(ctx, roles, ROLE_GONE, lambda item, reason: item.delete(reason=reason), whole=True,
                      title="Delete these roles?", text="Everyone who has them loses them.", button="Delete", said="Deleted")

    @role.command(name="strip", require_var_positional=True)
    @commands.guild_only()
    @manages_roles
    @one
    async def strip_roles(ctx, *roles: RoleReference):
        """Take every permission away from one or more roles, after asking."""
        await several(ctx, roles, ROLE_CHANGED,
                      lambda item, reason: item.edit(permissions=discord.Permissions.none(), reason=reason),
                      whole=False, title="Take every permission away?",
                      text="People keep the roles, but they won't do anything server-wide. Channel permissions stay as they are.",
                      button="Take them away", said="No permissions left on")

    @role.command(name="perms", aliases=["permissions"])
    @commands.guild_only()
    @manages_roles
    @one
    async def role_permissions(ctx, selected: RoleReference, mode: str, *, rights: str):
        """Allow or remove permissions on a role. You can only change ones you have yourself."""
        mode = {"allow": "allow", "add": "allow", "remove": "remove", "deny": "remove"}.get(mode.casefold())
        if mode is None:
            raise BriefUsageError("Choose `allow` or `remove`, then the permissions.")
        value, names = permission_names(rights)
        granted = mode == "allow" and bool(value & POWERFUL)

        def check():
            item, actor = role_now(ctx, selected.id, whole=False), person(ctx)
            if mode == "allow" and value & discord.Permissions(administrator=True).value and actor.id != ctx.guild.owner_id:
                raise UsageError("Only the server owner can give a role Administrator here.")
            may_change(ctx, value, actor.guild_permissions, ctx.guild.me.guild_permissions)
            return item

        def do(item, reason):
            now = item.permissions.value
            return item.edit(permissions=discord.Permissions(now | value if mode == "allow" else now & ~value), reason=reason)

        check()
        said = f"{selected.mention} {'can now' if mode == 'allow' else 'can no longer'} {', '.join(names)}."
        change = Change(selected.id, selected.name, GRANTED if granted else ROLE_CHANGED, check, do)
        go, prompt = await agree(ctx, "Give this role more power?" if granted else "Change this role?", said,
                                 "Change it", 1, ask=granted)
        if go:
            await work(ctx, [change], said, prompt)
