"""The Unverified and Verified roles: who sees which channels, and swapping one role for the other."""

import asyncio
import logging

import discord

from security.web_verification_store import access_forget, access_rows, access_save

log = logging.getLogger(__name__)
REASON = "Actualic verification"
SETTLE_SECONDS = 1.5  # Channels that follow their category pick up its change by themselves.
VERIFY_CHANNEL_ACCESS = {"view_channel": True, "read_message_history": True, "send_messages": True}


def waiting_role(guild, settings):
    """The server's Unverified role, if it uses one."""
    return guild.get_role(int(settings["unverified"])) if settings.get("unverified") else None


async def swap_roles(ops, guild, member, role, settings, reason):
    """Give the verified role and any extras, then take Unverified away. In that order, so a failure locks nobody out."""
    await member.add_roles(*ops.verification_roles(guild, role, settings), reason=reason)
    await drop_waiting(member, settings, reason)


async def drop_waiting(member, settings, reason=REASON):
    """Take the Unverified role off someone who's verified. Returns whether they had it."""
    waiting = waiting_role(member.guild, settings) if settings.get("unverified") else None
    if waiting is None or waiting not in member.roles:
        return False
    await member.remove_roles(waiting, reason=reason)
    return True


def can_change(guild, channel):
    perms = channel.permissions_for(guild.me)
    voice = isinstance(channel, (discord.VoiceChannel, discord.StageChannel))
    return perms.view_channel and perms.manage_roles and (perms.connect or not voice)


def wanted_access(guild, channel, waiting, verified, verify_channel, protected=frozenset()):
    """What each role should have in one channel: [(role, {permission: value})]."""
    if channel.id == verify_channel:
        return [(waiting, dict(VERIFY_CHANNEL_ACCESS))]  # Hiding it from Verified is the `lobby` setting.
    out = [(waiting, {"view_channel": False})]
    public = channel.permissions_for(guild.default_role).view_channel
    if public and channel.id not in protected and getattr(channel, "category_id", None) not in protected:
        out.append((verified, {"view_channel": True}))
    return out


def plan_access(guild, waiting, verified, verify_channel, protected=frozenset(), leave=frozenset()):
    """Everything a whole-server setup would change, without changing it.

    A channel is private when @everyone can't see it. Those are never opened to Verified. `leave` holds
    quarantine's own channels, which check their permissions themselves.
    """
    categories = [c for c in guild.channels if isinstance(c, discord.CategoryChannel)]
    others = [c for c in guild.channels if not isinstance(c, discord.CategoryChannel)]
    others.sort(key=lambda channel: channel.id != verify_channel)  # The verify channel opens before anything closes.
    plan = {"changes": [], "hidden": [], "opened": [], "private": [], "blocked": []}
    first = [c for c in others if c.id == verify_channel]
    for channel in first + categories + [c for c in others if c.id != verify_channel]:
        if channel.id in leave or getattr(channel, "category_id", None) in leave:
            continue
        is_category = isinstance(channel, discord.CategoryChannel)
        roles = wanted_access(guild, channel, waiting, verified, verify_channel, protected)
        if channel.id != verify_channel and not is_category:
            plan["opened" if len(roles) == 2 else "private"].append(channel)
        if not can_change(guild, channel):
            if len(roles) == 2 or channel.id == verify_channel:
                plan["blocked"].append(channel)  # New members could still see it.
            continue
        if channel.id != verify_channel and not is_category:
            plan["hidden"].append(channel)
        plan["changes"].extend((channel, role, wanted) for role, wanted in roles)
    return plan


async def apply_access(root, guild, changes, progress=None):
    """Make the planned changes, saving what was there first. Returns the channels Discord refused."""
    failed, was_category = [], False
    for number, (channel, role, wanted) in enumerate(changes):
        is_category = isinstance(channel, discord.CategoryChannel)
        if was_category and not is_category:
            await asyncio.sleep(SETTLE_SECONDS)
        was_category = is_category
        overwrite = channel.overwrites_for(role)
        before = {name: getattr(overwrite, name) for name in wanted}
        after = {name: value for name, value in wanted.items() if before[name] is not value}
        if progress is not None:
            await progress(number, len(changes))
        if not after:
            continue
        await asyncio.to_thread(access_save, root, guild.id, channel.id, role.id, before, after)
        overwrite.update(**after)
        try:
            await channel.set_permissions(role, overwrite=overwrite, reason=REASON)
        except discord.NotFound:
            continue
        except discord.HTTPException:
            log.warning("A verification permission change failed.")
            failed.append(channel)
    return list(dict.fromkeys(failed))


async def restore_access(root, guild):
    """Put back every permission that's still how Actualic left it. Returns (channels restored, channels refused)."""
    rows = await asyncio.to_thread(access_rows, root, guild.id)
    restored, failed, was_category = set(), set(), False

    def order(item):
        return not isinstance(guild.get_channel(item[0][0]), discord.CategoryChannel)
    for (channel_id, role_id), saved in sorted(rows.items(), key=order):
        channel, role = guild.get_channel(channel_id), guild.get_role(role_id)
        if channel is not None and role is not None:
            is_category = isinstance(channel, discord.CategoryChannel)
            if was_category and not is_category:
                await asyncio.sleep(SETTLE_SECONDS)
            was_category = is_category
            overwrite = channel.overwrites_for(role)
            back = {name: prior for name, (prior, value) in saved.items() if getattr(overwrite, name) is value}
            overwrite.update(**back)
            try:
                if back:
                    await channel.set_permissions(role, overwrite=None if overwrite.is_empty() else overwrite, reason=REASON)
                    restored.add(channel_id)
            except discord.NotFound:
                pass
            except discord.HTTPException:
                failed.add(channel_id)
                continue
        await asyncio.to_thread(access_forget, root, guild.id, channel_id, role_id)
    return len(restored), len(failed)
