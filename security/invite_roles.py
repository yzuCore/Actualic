import asyncio
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass

import aiohttp
import discord

from core.permissions import has_permission
from security.auto_actions import punish
from security.invite_links import codes

log = logging.getLogger(__name__)
EVENT = "invite_roles"
GRACE = 15
MOST = 1000
FAILED = (discord.HTTPException, aiohttp.ClientError, OSError, TimeoutError)
MAKER = "Made an invite that gives out roles"
JOINER = "Joined through an invite that gives out roles"


@dataclass
class Flagged:
    guild_id: int
    roles: frozenset
    channel: object
    until: float | None = None


def watch(bot):
    parsers = getattr(getattr(bot, "_connection", None), "parsers", {})
    original = parsers.get("INVITE_CREATE") if isinstance(parsers, dict) else None
    if original is None:
        log.warning("Invites with roles can't be seen with this version of discord.py.")
        return False

    def created(data):
        original(data)
        if data.get("role_ids") and data.get("guild_id"):
            bot.dispatch(EVENT, data)

    parsers["INVITE_CREATE"] = created
    return True


class InviteRoles:
    def __init__(self, bot, service):
        self.bot, self.service = bot, service
        self.flagged = OrderedDict()
        self.blocked = OrderedDict()
        self.checking = asyncio.Lock()

    def mode(self, guild_id):
        return self.service.config(guild_id).get("invite_roles", "off")

    def trusted(self, guild, user_id):
        return user_id is not None and (user_id in (guild.owner_id, self.bot.user.id)
                                        or user_id in self.service.exemption_ids(guild.id, "users"))

    async def existing(self, guild):
        try:
            invites = await self.bot.http.invites_from(guild.id)
        except FAILED:
            return None
        found = []
        for invite in invites:
            roles = invite.get("role_ids") or [role["id"] for role in invite.get("roles") or ()]
            if roles:
                found.append({**invite, "guild_id": guild.id, "role_ids": roles,
                              "channel_id": (invite.get("channel") or {}).get("id")})
        return found

    async def catch_up(self):
        async with self.checking:
            for guild in list(self.bot.guilds):
                since = self.service.config(guild.id).get("invite_roles_since")
                if since is None or self.mode(guild.id) in ("off", "alert"):
                    continue
                for invite in await self.existing(guild) or ():
                    made = discord.utils.parse_time(invite.get("created_at"))
                    if made is not None and made.timestamp() >= since and invite["code"] not in self.blocked:
                        await self.created(invite, missed=True)

    async def created(self, data, missed=False):
        guild = self.bot.get_guild(int(data["guild_id"]))
        if guild is None or (mode := self.mode(guild.id)) == "off":
            return
        code = data["code"]
        maker = int(data["inviter"]["id"]) if data.get("inviter") else None
        channel = guild.get_channel(int(data.get("channel_id") or 0))
        entry = Flagged(guild.id, frozenset(map(int, data["role_ids"])), channel)
        if self.trusted(guild, maker):
            return
        deleted = False
        if mode != "alert":
            self.service.bounded(self.flagged, code, entry, limit=MOST)
            self.service.bounded(self.blocked, code, guild.id, limit=MOST)
            deleted = await self.delete(code, entry)
        if missed:
            uses = data.get("uses") or 0
            outcome = ("Actualic found it after a restart, so nobody was punished. "
                       + (f"**It was used {uses:,} time{'s' if uses != 1 else ''}. Check who joined**" if uses
                          else "Nobody had used it"))
        else:
            outcome = await self.act(guild, maker, mode, channel) if maker else "Discord didn't say who made it"
        roles = " ".join(f"<@&{role}>" for role in sorted(entry.roles)[:10])
        await self.service.alert(
            guild, "Invite that gives out roles",
            f"{f'<@{maker}>' if maker else 'Someone'} made an invite that gives {roles}.\n"
            + ("" if mode == "alert" else "The invite was deleted.\n" if deleted
               else "**The invite couldn't be deleted. Remove it in Server Settings > Invites.**\n")
            + f"{outcome}.",
            key=("invite-roles", maker or code, deleted, missed),
            incident_context={"actor": maker} if maker else None,
        )

    async def delete(self, code, entry):
        try:
            await self.bot.delete_invite(code, reason="Actualic: invites that give out roles aren't allowed here")
        except discord.NotFound:
            pass
        except FAILED:
            return False
        entry.until = time.monotonic() + GRACE
        return True

    async def act(self, guild, maker, mode, channel):
        cfg = self.service.config(guild.id)
        member = guild.get_member(maker)
        if mode == "timeout" and member is not None and has_permission(member, "administrator"):
            return "Not timed out: Discord doesn't allow that for administrators"
        return await punish(
            self.bot, guild, maker, mode, MAKER, seconds=cfg.get("invite_roles_seconds", 86400),
            source="invite roles", channel=channel, label="Invite that gives out roles", owner_rule=True,
            still_authorized=lambda: self.mode(guild.id) == mode,
        )

    def gone(self, code):
        entry = self.flagged.get(code)
        if entry is not None and entry.until is None:
            entry.until = time.monotonic() + GRACE

    async def posted(self, message):
        guild = message.guild
        if guild is None or not (self.flagged or self.blocked) or message.author.id == self.bot.user.id:
            return
        for code in codes(message):
            if self.blocked.get(code) != guild.id or self.mode(guild.id) in ("off", "alert"):
                continue
            self.service.bounded(self.service.deleted, message.id, time.monotonic())
            try:
                await message.delete()
            except discord.NotFound:
                pass
            except FAILED:
                log.warning("A message with a refused invite couldn't be deleted.")
            return

    async def joined(self, member):
        held = {role.id for role in member.roles}
        now = time.monotonic()
        for code, entry in list(self.flagged.items()):
            if entry.until is not None and entry.until < now:
                self.flagged.pop(code, None)
            elif entry.guild_id == member.guild.id and entry.roles & held:
                await self.contain(member, entry)
                return

    async def contain(self, member, entry):
        guild = member.guild
        if self.mode(guild.id) in ("off", "alert"):
            return
        given = [role for role in member.roles if role.id in entry.roles]
        try:
            await member.remove_roles(*given, reason="Actualic: given by an invite that isn't allowed here")
            removed = True
        except FAILED:
            removed = False
        outcome = await punish(
            self.bot, guild, member.id, "quarantine", JOINER, source="invite roles", channel=entry.channel,
            label="Joined through an invite that gives out roles",
            still_authorized=lambda: self.mode(guild.id) not in ("off", "alert"),
        )
        await self.service.alert(
            guild, "Joined through an invite that gives out roles",
            f"{member.mention} · {outcome}." + ("" if removed else "\n**Their new role couldn't be removed.**"),
            key=("invite-roles-join", member.id), incident_context={"target": member.id},
        )


def install_invite_roles(bot, service):
    guard = InviteRoles(bot, service)
    watch(bot)

    async def deleted(invite):
        guard.gone(invite.code)

    async def edited(before, after):
        if before.content != after.content:
            await guard.posted(after)

    bot.add_listener(guard.created, f"on_{EVENT}")
    bot.add_listener(guard.posted, "on_message")
    bot.add_listener(edited, "on_message_edit")
    bot.add_listener(guard.joined, "on_member_join")
    bot.add_listener(deleted, "on_invite_delete")
    bot.add_listener(guard.catch_up, "on_ready")
    return guard
