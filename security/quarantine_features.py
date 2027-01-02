import asyncio
import copy
import re
from collections import defaultdict
from uuid import uuid4
from datetime import datetime, timedelta
import discord
from discord.ext import commands
from core import theme
from core.application_emojis import prefix
from core.command_ui import card, field, safe, OwnedView, UsageError


def member_reason(reason):
    reason = re.sub(r"\s*\[Actualic:[^\]]*\]", "", reason)
    if "honeypot" in reason.casefold():
        return "You posted in a channel that catches spam accounts."
    if reason.startswith("Image scan"):
        return "An image you posted was flagged by image scanning."
    if reason.startswith("Raid threshold"):
        return "Your new account joined during a raid."
    if latest := re.search(r"latest: ([^,;]+)", reason):
        return f"Anti-nuke stopped a {latest.group(1).strip()}."
    if reason.startswith("Added a bot"):
        return "You added a bot without approval."
    if reason.startswith("Added a webhook"):
        return "You created a webhook without approval."
    if reason.startswith("Unapproved bot added"):
        return "This bot was added without approval."
    if staff := re.match(r"Administrator \d+: ?(.*)", reason, re.S):
        text = staff.group(1).strip()
        return safe(text, 300) if text else "A staff member placed you here."
    return safe(reason, 300)
from security.protection_common import (
    StateFile,
    administrator,
    private_overwrites,
    compatible_private_overwrites,
)

DANGEROUS = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "ban_members",
    "kick_members",
    "manage_webhooks",
    "moderate_members",
)


def synced_parent(channel):
    if getattr(channel, "permissions_synced", False) is True:
        return channel.category
    return None


def access_snapshot(channel, member):
    overwrite = channel.overwrites_for(member)
    return dict(
        view=overwrite.view_channel,
        send=overwrite.send_messages,
        existed=member in channel.overwrites,
    )


def blocks_access(channel, member):
    overwrite = channel.overwrites_for(member)
    return overwrite.view_channel is False and overwrite.send_messages is False


def let_in(channel, member, roles):
    own = channel.overwrites_for(member).view_channel
    return own is True or (own is None and any(channel.overwrites_for(role).view_channel is True for role in roles))


def shut(channel, role, ours=()):
    if role is not None and channel.overwrites_for(role).view_channel is False:
        return True
    return channel.id in ours and channel.overwrites_for(channel.guild.default_role).view_channel is False


async def deny_access(channel, member):
    overwrite = channel.overwrites_for(member)
    if overwrite.view_channel is False and overwrite.send_messages is False:
        return
    overwrite.view_channel = False
    overwrite.send_messages = False
    await channel.set_permissions(
        member, overwrite=overwrite, reason="Maintain Actualic quarantine access"
    )


class QuarantineManager:
    def __init__(self, bot, root, settings):
        self.bot, self.settings = bot, settings
        self.state = StateFile(root / "quarantine_state.json")
        self.guard = asyncio.Lock()
        self.permission_slots = asyncio.Semaphore(4)
        self.shutting = defaultdict(asyncio.Lock)
        self.running = set()
        self.releasing = set()

    async def restrict_access(self, channel, member):
        async with self.permission_slots:
            await deny_access(channel, member)

    async def restrict_many(self, channels, target):
        for categories in (True, False):
            jobs = [c for c in channels if isinstance(c, discord.CategoryChannel) == categories]
            for offset in range(0, len(jobs), 4):
                results = await asyncio.gather(*(self.restrict_access(c, target) for c in jobs[offset:offset + 4]),
                                               return_exceptions=True)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result

    def own_channels(self, guild_id):
        data = self.state.data.get(str(guild_id), {})
        return {*data.get("category_ids", ()), *data.get("room_ids", ())}

    async def shut_channels(self, guild, role):
        async with self.shutting[guild.id]:
            ours = self.own_channels(guild.id)
            await self.restrict_many(
                [c for c in guild.channels if synced_parent(c) is None and not shut(c, role, ours)], role)

    async def keep(self, member):
        record = self.active(member.guild.id, member.id)
        if (record is None or record["status"] in ("prepared", "releasing", "release_partial")
                or (member.guild.id, member.id) in self.running):
            return
        role = member.guild.get_role(record.get("role_id") or 0)
        if role is not None and role not in member.roles:
            await member.add_roles(role, reason="Still in Actualic quarantine. Use quarantine release to let them out")
        await self.restrict_all(member.guild)

    async def restrict_all(self, guild):
        for channel in sorted(guild.channels, key=lambda c: not isinstance(c, discord.CategoryChannel)):
            await self.restrict_channel(channel)

    def records(self, guild_id):
        return self.state.data.get(str(guild_id), {}).get("members", {})

    def active(self, guild_id, member_id):
        return self.records(guild_id).get(str(member_id))

    def validate(self, guild, member, cleared=()):
        if not administrator(guild.me):
            raise commands.CheckFailure(
                "Quarantine requires Administrator for the bot to restrict and verify channel access."
            )
        cached_ids = {role.id for role in member.roles if role != guild.default_role}
        raw_ids = set(getattr(member, "_roles", cached_ids))
        if raw_ids != cached_ids:
            raise commands.CheckFailure(
                "Member roles are not fully cached. Quarantine was refused to avoid losing an incomplete role snapshot."
            )
        if (
            member.id in (guild.owner_id, guild.me.id)
            or member.top_role >= guild.me.top_role
        ):
            raise commands.CheckFailure(
                "The owner, this bot, and members at or above the bot role cannot be quarantined."
            )
        if any(
            getattr(guild.default_role.permissions, flag, False) for flag in DANGEROUS
        ):
            raise commands.CheckFailure(
                "@everyone grants moderation powers that removing roles cannot contain. An administrator must fix that first."
            )
        if any(
            role.managed
            and role.id not in cleared
            and any(getattr(role.permissions, flag, False) for flag in DANGEROUS)
            for role in member.roles
        ):
            raise commands.CheckFailure(
                "A managed role grants powers the bot cannot remove. Quarantine was refused; an administrator must intervene."
            )

    async def save_member(self, guild_id, member_id, record):
        updated = copy.deepcopy(record)

        def change(data):
            data = data or {}
            members = data.setdefault("members", {})
            if updated is None:
                members.pop(str(member_id), None)
                return data
            previous = members.get(str(member_id), {})
            updated["overwrites"] = dict(
                previous.get("overwrites", {}), **updated.get("overwrites", {})
            )
            members[str(member_id)] = updated
            return data

        await asyncio.to_thread(self.state.mutate, guild_id, change)

    def check_requester(self, guild, actor, member):
        if not administrator(actor):
            raise commands.CheckFailure(
                "You need Administrator to quarantine a member."
            )
        if actor.id == member.id or (
            actor.id != guild.owner_id and member.top_role >= actor.top_role
        ):
            raise commands.CheckFailure(
                "Choose a different member whose highest role is below yours."
            )

    async def apply(self, guild, member_id, reason, *, requester_id=None, still_authorized=None, automatic=None,
                    owner_rule=False, clear_bot_role=False, cleared=()):
        key = (guild.id, member_id)
        if key in self.running:
            return "Quarantine is already being processed for this member."
        self.running.add(key)
        try:
            return await self._apply(guild, member_id, reason, requester_id, still_authorized, automatic, owner_rule,
                                     clear_bot_role, cleared)
        finally:
            self.running.discard(key)

    async def stop_bot(self, guild, member, own_roles, reason):
        record = {
            "status": "partial", "reason": reason[:1000], "requested_by": None, "overwrites": {},
            "room_id": None, "role_id": None,
            "roles": [r.id for r in member.roles if r != guild.default_role and not r.managed],
            "managed_permissions": {str(r.id): r.permissions.value for r in own_roles},
        }
        await self.save_member(guild.id, member.id, record)
        done = 0
        try:
            for role in own_roles:
                await role.edit(permissions=discord.Permissions.none(), reason="Actualic quarantine: " + reason[:400])
                done += 1
        except discord.HTTPException:
            if not done:
                await self.save_member(guild.id, member.id, None)
            raise
        if record["roles"]:
            await member.edit(roles=[r for r in member.roles if r.managed and r != guild.default_role],
                              reason="Actualic quarantine: " + reason[:400])
        return record

    def loose_roles(self, member, record):
        return [r for r in member.roles if r != member.guild.default_role and not r.managed and r.id != record.get("role_id")]

    async def loose(self, guild, member_id):
        record, member = self.active(guild.id, member_id), guild.get_member(member_id)
        if not record or (guild.id, member_id) in self.running or member is None or not self.loose_roles(member, record):
            return False
        try:
            return bool(self.loose_roles(await guild.fetch_member(member_id), record))
        except discord.NotFound:
            return False

    async def hold(self, guild, member_id, reason, *, still_authorized):
        key = (guild.id, member_id)
        if key in self.running:
            return "Quarantine is already being processed for this member."
        self.running.add(key)
        try:
            async with self.guard:
                record = copy.deepcopy(self.active(guild.id, member_id))
                member = await guild.fetch_member(member_id)
                if record is None or self.settings.exempt(guild, member_id, member):
                    return "This member is exempt or was released; no quarantine applied."
                self.validate(guild, member, {int(i) for i in record.get("managed_permissions", {})})
                extra = self.loose_roles(member, record)
                record["roles"] = list(dict.fromkeys([*record["roles"], *(r.id for r in extra)]))
                if record["status"] != "active":
                    record["status"] = "partial"
                if not still_authorized():
                    return "Protection settings changed; no member roles were changed."
                await self.save_member(guild.id, member_id, record)
                marker = guild.get_role(record.get("role_id") or 0)
                await member.edit(
                    roles=[r for r in member.roles if r.managed and r != guild.default_role] + ([marker] if marker else []),
                    reason="Actualic quarantine: " + reason[:400])
            return f"{member.mention} was already in quarantine but had roles again, so they were removed."
        finally:
            self.running.discard(key)

    async def _apply(self, guild, member_id, reason, requester_id, still_authorized, automatic=None, owner_rule=False,
                     clear_bot_role=False, cleared=()):
        async with self.guard:
            if self.active(guild.id, member_id):
                return "A quarantine record already exists; review it before another attempt."
            member = await guild.fetch_member(member_id)
            if requester_id is not None:
                actor = await guild.fetch_member(requester_id)
                self.check_requester(guild, actor, member)
            elif automatic is None and self.settings.config(guild.id)["antinuke"] != "quarantine":
                return "Automatic quarantine was disabled; no action applied."
            own_roles = [r for r in member.roles if r.managed and r != guild.default_role and r.permissions.value
                         ] if clear_bot_role and member.bot else []
            cleared = {*cleared, *(r.id for r in own_roles)}
            self.validate(guild, member, cleared)
            if (requester_id != guild.owner_id and not owner_rule and member_id in
                    self.settings.config(guild.id).get("protected_members", ())):
                raise commands.CheckFailure("Only the server owner can quarantine this protected member.")
            if not owner_rule and self.settings.exempt(guild, member_id, member):
                return "This member is exempt; no quarantine applied."
            stopped = None
            if own_roles:
                if still_authorized is not None and not still_authorized():
                    return "Protection settings changed; no member roles were changed."
                stopped = await self.stop_bot(guild, member, own_roles, reason)
            halted = "Protection settings changed after this bot's permissions were cleared. Release it to give them back."
            data = copy.deepcopy(self.state.data.get(str(guild.id), {}))
            if data.get("staff_pending"):
                raise commands.CheckFailure(
                    "A staff-access change is incomplete. Finish it before enabling more quarantines."
                )
            staff = [
                guild.get_role(i)
                for i in self.settings.config(guild.id).get("staff_roles", [])
            ]
            staff = [r for r in staff if r is not None and r != guild.default_role]
            category_acl = private_overwrites(guild, staff)
            category = guild.get_channel(data.get("category_id", 0))
            if category:
                try:
                    category = await guild.fetch_channel(category.id)
                except discord.NotFound:
                    category = None
                if not isinstance(category, discord.CategoryChannel):
                    category = None
            if category is None or len(category.channels) >= 50:
                category = await guild.create_category(
                    "Quarantine",
                    overwrites=category_acl,
                    reason="Actualic quarantine rooms",
                )
            role = guild.get_role(data.get("role_id", 0))
            if role is None:
                role = next(
                    (
                        r
                        for r in guild.roles
                        if r.name.casefold() == "quarantined"
                        and not r.managed
                        and r.permissions.value == 0
                        and r < guild.me.top_role
                    ),
                    None,
                )
            if role is None:
                role = await guild.create_role(
                    name="Quarantined",
                    permissions=discord.Permissions.none(),
                    reason="Actualic quarantine marker",
                )
            if role.managed or role.permissions.value != 0 or role >= guild.me.top_role:
                raise commands.CheckFailure(
                    "The quarantine role is unsafe or above the bot. No member roles were changed."
                )
            def register_resources(resources):
                resources = resources or {}
                resources.update(category_id=category.id, role_id=role.id)
                resources["category_ids"] = sorted(
                    set(resources.get("category_ids", [])) | {category.id}
                )
                return resources

            await asyncio.to_thread(self.state.mutate, guild.id, register_resources)
            member = await guild.fetch_member(member_id)
            if requester_id is not None:
                actor = await guild.fetch_member(requester_id)
                self.check_requester(guild, actor, member)
            elif automatic is None and self.settings.config(guild.id)["antinuke"] != "quarantine":
                return halted if stopped else "Automatic quarantine was disabled; no action applied."
            self.validate(guild, member, cleared)
            if not owner_rule and self.settings.exempt(guild, member_id, member):
                return halted if stopped else "This member became exempt; no quarantine applied."
            if still_authorized is not None and not still_authorized():
                return halted if stopped else "Protection settings changed; no member roles were changed."
            channels = list(guild.channels)
            snapshot, retained = {}, [r for r in member.roles if r.managed and r != guild.default_role]
            for channel in channels:
                if not let_in(channel, member, retained):
                    continue
                prior = access_snapshot(channel, member)
                parent = synced_parent(channel)
                if parent is not None:
                    prior["parent"] = str(parent.id)
                snapshot[str(channel.id)] = prior
            record = {
                "status": "prepared",
                "reason": reason[:1000],
                "requested_by": requester_id,
                "roles": [
                    r.id
                    for r in member.roles
                    if r != guild.default_role and not r.managed
                ],
                "overwrites": snapshot,
                "room_id": None,
                "role_id": role.id,
            }
            if stopped:
                record.update(roles=stopped["roles"], managed_permissions=stopped["managed_permissions"])
            await self.save_member(guild.id, member_id, record)
            if still_authorized is not None and not still_authorized():
                if stopped:
                    await self.save_member(guild.id, member_id, {**record, "status": "partial"})
                    return halted
                await self.save_member(guild.id, member_id, None)
                return "Protection settings changed; no member roles were changed."
            await member.edit(
                roles=retained + [role], reason="Actualic quarantine: " + reason[:400]
            )
            record["status"] = "roles_removed"
            await self.save_member(guild.id, member_id, record)
        try:
            await self.shut_channels(guild, role)
            await self.restrict_many(
                [c for c in channels if str(c.id) in snapshot and "parent" not in snapshot[str(c.id)]], member)
            if hasattr(guild, "fetch_channels"):
                repaired, ours = False, self.own_channels(guild.id)

                def kept_out(channel):
                    return blocks_access(channel, member) or (
                        shut(channel, role, ours) and not let_in(channel, member, retained))

                for channel in await guild.fetch_channels():
                    if kept_out(channel):
                        continue
                    repaired = True
                    if not shut(channel, role, ours):
                        await self.restrict_access(channel, role)
                    if not let_in(channel, member, retained):
                        continue
                    key = str(channel.id)
                    prior = self.active(guild.id, member_id)["overwrites"].get(key)
                    record["overwrites"][key] = dict(
                        prior or access_snapshot(channel, member)
                    )
                    record["overwrites"][key].pop("parent", None)
                    await self.save_member(guild.id, member_id, record)
                    await self.restrict_access(channel, member)
                if repaired and any(
                    not kept_out(channel)
                    for channel in await guild.fetch_channels()
                ):
                    raise RuntimeError(
                        "Discord did not confirm all quarantine restrictions."
                    )
            room_acl = private_overwrites(guild, staff)
            room_acl[member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
            for other_id in self.records(guild.id):
                other = guild.get_member(int(other_id))
                if other is not None and other.id != member_id:
                    room_acl[other] = discord.PermissionOverwrite(
                        view_channel=False, send_messages=False
                    )
            slug = (
                re.sub(r"[^a-z0-9-]+", "-", member.display_name.casefold()).strip("-")[
                    :20
                ]
                or "member"
            )
            async with self.guard:
                room = await guild.create_text_channel(
                    f"q-{slug}-{str(member_id)[-4:]}",
                    category=category,
                    overwrites=room_acl,
                    reason="Actualic private quarantine room",
                )

                def register_room(registry):
                    registry = registry or {}
                    registry["room_ids"] = sorted(
                        set(registry.get("room_ids", [])) | {room.id}
                    )
                    return registry

                await asyncio.to_thread(self.state.mutate, guild.id, register_room)
                record.update(room_id=room.id, status="active")
                await self.save_member(guild.id, member_id, record)
            embed = card(
                prefix("security_panic", "You’re in quarantine", limit=256),
                f"**{member_reason(reason)}**\n\n"
                f"Your roles in **{safe(guild.name, 100)}** are saved and your access is paused "
                f"while staff take a look. Talk to them in {room.mention}.",
                colour=theme.SECURITY,
            )
            if member.bot:
                embed.title = prefix("security_panic", "This bot is in quarantine", limit=256)
                embed.description = (f"**{member_reason(reason)}**\n\n{member.mention} can't use its roles or its own role's "
                                     "permissions while staff take a look.")
            embed.remove_footer()
            from security.action_notices import notice_view

            notice_failed = False
            view = notice_view("quarantine", member_id, room.id)
            room_embed = embed.copy()
            room_embed.description += "\n\n**Release** restores saved access. **Ban** opens a confirmation."
            try:
                await room.send(embed=room_embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                notice_failed = True
            finally:
                view.stop()
            try:
                if not member.bot:
                    await asyncio.wait_for(
                        member.send(
                            embed=embed, allowed_mentions=discord.AllowedMentions.none()
                        ),
                        5,
                    )
            except discord.HTTPException, OSError, asyncio.TimeoutError:
                pass
            ops = getattr(self.bot, "staff_ops", None)
            if ops and requester_id is not None:
                await ops.incident(
                    guild, "Quarantine applied", actor=requester_id, subject=member_id
                )
            result = f"Quarantined {member.mention}. Quarantine channel: {room.mention}."
            if stopped:
                result += " Its own role's permissions were cleared and come back if you release it."
            return result + (" Could not post the notice." if notice_failed else "")
        except discord.HTTPException, OSError, RuntimeError, asyncio.CancelledError:
            record["status"] = "partial"
            await self.save_member(guild.id, member_id, record)
            raise

    async def release(self, ctx, member_id, *, expected_room=None, reviewed=False):
        key = (ctx.guild.id, member_id)
        async with self.guard:
            if key in self.running:
                raise commands.CheckFailure(
                    "This member is being processed. Wait for completion before release."
                )
            self.running.add(key)
            self.releasing.add(key)
        try:
            return await self._release(
                ctx, member_id, expected_room=expected_room, reviewed=reviewed
            )
        except (
            discord.HTTPException,
            OSError,
            commands.CheckFailure,
            asyncio.CancelledError,
        ) as error:
            active = self.active(ctx.guild.id, member_id)
            started = active and active.get("status") in {
                "releasing",
                "release_partial",
            }
            saved = False
            if started:
                try:
                    await self.save_member(
                        ctx.guild.id, member_id, {**active, "status": "release_partial"}
                    )
                    saved = True
                except OSError:
                    pass
            if isinstance(error, (commands.CheckFailure, asyncio.CancelledError)):
                raise
            if started:
                message = "Release is incomplete. Retry after checking Discord permissions and role hierarchy."
                if not saved:
                    message += " The release status could not be saved. The prior snapshot was retained."
            else:
                message = "Release could not start. Check Discord access or try again shortly."
            raise UsageError(message) from None
        finally:
            self.running.discard(key)
            self.releasing.discard(key)

    async def _release(self, ctx, member_id, *, expected_room=None, reviewed=False):
        guild = ctx.guild
        actor = await guild.fetch_member(ctx.author.id)
        if not administrator(actor) or not administrator(guild.me):
            raise commands.CheckFailure(
                "An administrator and a bot with Administrator are required."
            )
        data = copy.deepcopy(self.state.data.get(str(guild.id), {}))
        members = dict(data.get("members", {}))
        record = members.get(str(member_id))
        if reviewed and record and record.get("room_id") != expected_room:
            raise commands.CheckFailure(
                "The quarantine changed. Open the records again before releasing."
            )
        if record is None:
            return "No quarantine record was found."
        member = await guild.fetch_member(member_id)
        if (
            member.id == guild.owner_id
            or member.top_role >= guild.me.top_role
            or (actor.id != guild.owner_id and member.top_role >= actor.top_role)
        ):
            raise commands.CheckFailure("A role here is too high for you or Actualic to change, so nothing was released.")
        restored = [guild.get_role(i) for i in record["roles"]]
        restored = [r for r in restored if r is not None and not r.managed]
        for role in restored:
            if role >= guild.me.top_role or (
                actor.id != guild.owner_id and role >= actor.top_role
            ):
                raise commands.CheckFailure(
                    "A saved role is above the requester or bot. No restoration was attempted."
                )
        record["status"] = "releasing"
        await self.save_member(guild.id, member_id, record)
        conflicts = set(record.get("release_conflicts", ()))
        completed = set(record.get("release_channels", ()))

        async def checkpoint(*steps):
            completed.update(steps)
            record["release_channels"] = sorted(completed)
            record["release_conflicts"] = sorted(conflicts)
            await self.save_member(guild.id, member_id, record)

        restores = []
        for channel_id, prior in record["overwrites"].items():
            if channel_id in completed:
                continue
            channel = guild.get_channel(int(channel_id))
            if channel is None:
                continue
            parent = synced_parent(channel)
            if parent is not None and prior.get("parent") == str(parent.id):
                continue
            restores.append((channel, prior))
        restores.sort(key=lambda pair: isinstance(pair[0], discord.CategoryChannel))
        async def restore_one(channel, prior):
            overwrite = channel.overwrites_for(member)
            before = overwrite.pair()
            for key, attr in (("view", "view_channel"), ("send", "send_messages")):
                current = getattr(overwrite, attr)
                if current is False or current == prior[key]:
                    setattr(overwrite, attr, prior[key])
                else:
                    conflicts.add(channel.id)
            if overwrite.pair() != before or (
                overwrite.is_empty()
                and not prior["existed"]
                and member in channel.overwrites
            ):
                await channel.set_permissions(
                    member,
                    overwrite=(
                        None
                        if overwrite.is_empty() and not prior["existed"]
                        else overwrite
                    ),
                    reason=f"Actualic quarantine release by {actor.id}",
                )
            return str(channel.id)

        for categories in (False, True):
            phase = [(channel, prior) for channel, prior in restores
                     if isinstance(channel, discord.CategoryChannel) == categories]
            for offset in range(0, len(phase), 4):
                outcomes = await asyncio.gather(
                    *(restore_one(*job) for job in phase[offset:offset + 4]),
                    return_exceptions=True,
                )
                await checkpoint(*(step for step in outcomes if isinstance(step, str)))
                for outcome in outcomes:
                    if isinstance(outcome, BaseException):
                        raise outcome
        room = guild.get_channel(record.get("room_id", 0))
        if room and "review_room" not in completed:
            overwrite = room.overwrites_for(member)
            before = overwrite.pair()
            overwrite.view_channel = False
            overwrite.send_messages = False
            overwrite.read_message_history = False
            if overwrite.pair() != before:
                await room.set_permissions(
                    member,
                    overwrite=overwrite,
                    reason="Keep quarantine channel available to staff",
                )
            await checkpoint("review_room")
        member = await guild.fetch_member(member_id)
        actor = await guild.fetch_member(ctx.author.id)
        bot_member = await guild.fetch_member(guild.me.id)
        if (
            not administrator(actor)
            or not administrator(bot_member)
            or member.top_role >= bot_member.top_role
            or (actor.id != guild.owner_id and member.top_role >= actor.top_role)
        ):
            raise commands.CheckFailure(
                "Permissions changed during release. Review the saved record before retrying."
            )
        restored = [role for role_id in record["roles"]
                    if (role := guild.get_role(role_id)) is not None and not role.managed]
        for role in restored:
            if role >= bot_member.top_role or (
                actor.id != guild.owner_id and role >= actor.top_role
            ):
                raise commands.CheckFailure(
                    "A role was moved while this was running. Check the role order, then try again."
                )
        current = [
            r
            for r in member.roles
            if r != guild.default_role and r.id != record["role_id"]
        ]
        roles = {r.id: r for r in current + restored}
        if set(roles) != {
            role.id for role in member.roles if role != guild.default_role
        }:
            await member.edit(
                roles=list(roles.values()),
                reason=f"Actualic quarantine release by {actor.id}",
            )
        for role_id, value in record.get("managed_permissions", {}).items():
            role = guild.get_role(int(role_id))
            if role is not None and role.managed and role < bot_member.top_role:
                await role.edit(permissions=discord.Permissions(value),
                                reason=f"Actualic quarantine release by {actor.id}")

        archive_id = uuid4().hex

        def finish(data):
            snapshot = data["members"].pop(str(member_id))
            data.setdefault("released", {})[archive_id] = {
                **snapshot,
                "member_id": member_id,
                "status": "released",
                "released_at": discord.utils.utcnow().isoformat(),
            }
            return self.retain_releases(data)

        await asyncio.to_thread(self.state.mutate, guild.id, finish)
        ops = getattr(self.bot, "staff_ops", None)
        if ops:
            await ops.incident(
                guild, "Quarantine released", actor=actor.id, subject=member_id
            )
        asked = await self.ask_about_room(room, f"<@{member_id}> was released by <@{actor.id}>.")
        return (
            "Quarantine released. Available roles and permissions were restored. The quarantine channel is now staff-only."
            + (f" Choose whether to keep it in {room.mention}." if asked else "")
            + (
                " Some manually changed overwrites were preserved; review them."
                if conflicts
                else ""
            )
        )

    async def ask_about_room(self, room, happened):
        if room is None or self.is_archived(room):
            return False
        from security.action_notices import room_view

        view = room_view(room.id)
        try:
            await room.send(
                embed=card("What should happen to this channel?",
                           f"{happened}\n\n**Archive** keeps the messages where only staff can see them. "
                           "**Delete** removes the channel for good.", colour=theme.SECURITY),
                view=view, allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            return False
        finally:
            view.stop()

    async def banned(self, guild, member_id, actor_id):
        record = self.active(guild.id, member_id)
        if record is None:
            return
        await self.save_member(guild.id, member_id, {**record, "banned": True})
        await self.ask_about_room(guild.get_channel(record.get("room_id") or 0),
                                  f"<@{member_id}> was banned by <@{actor_id}>.")

    def old_rooms(self, guild):
        data = self.state.data.get(str(guild.id), {})
        in_use = {record.get("room_id") for member_id, record in data.get("members", {}).items()
                  if not record.get("banned") or guild.get_member(int(member_id)) is not None}
        rooms = (guild.get_channel(room) for room in data.get("room_ids", ()) if room not in in_use)
        return sorted((room for room in rooms if room is not None), key=lambda room: room.id)

    def is_archived(self, room):
        data = self.state.data.get(str(room.guild.id), {})
        return room.category_id is not None and room.category_id in data.get("archive_ids", ())

    async def delete_room(self, guild, room, actor):
        if room.id not in {old.id for old in self.old_rooms(guild)}:
            return False
        recovery = getattr(self.settings, "recovery", None)
        if recovery is not None:
            await recovery.own_deletion(guild, room.id)
        await room.delete(reason=f"Old quarantine channel removed by {actor.id}")

        def forget(data):
            data = data or {}
            data["room_ids"] = [saved for saved in data.get("room_ids", ()) if saved != room.id]
            return data

        await asyncio.to_thread(self.state.mutate, guild.id, forget)
        return True

    async def archive_room(self, guild, room, actor):
        if room.id not in {old.id for old in self.old_rooms(guild)}:
            return False
        if self.is_archived(room):
            return True
        staff = [role for role_id in self.settings.config(guild.id)["staff_roles"] if (role := guild.get_role(role_id))]
        wanted = private_overwrites(guild, staff)
        archive = None
        for saved in self.state.data.get(str(guild.id), {}).get("archive_ids", ()):
            category = guild.get_channel(saved)
            if category is not None and len(category.channels) < 50 and compatible_private_overwrites(category, wanted):
                archive = category
                break
        if archive is None:
            archive = await guild.create_category("Quarantine archive", overwrites=wanted,
                                                  reason=f"Quarantine archive requested by {actor.id}")

            def remember(data):
                data = data or {}
                for key in ("archive_ids", "category_ids"):
                    data[key] = sorted({*data.get(key, ()), archive.id})
                return data

            await asyncio.to_thread(self.state.mutate, guild.id, remember)
        await room.edit(category=archive, overwrites=wanted, reason=f"Quarantine channel archived by {actor.id}")
        return True

    def retention_days(self, guild_id):
        return self.state.data.get(str(guild_id), {}).get("release_retention_days", 0)

    def retain_releases(self, data):
        days = data.get("release_retention_days", 0)
        if not isinstance(days, (int, float)) or not 0 < days <= 3650:
            return data
        cutoff = discord.utils.utcnow() - timedelta(days=days)
        for key, record in list(data.get("released", {}).items()):
            if not isinstance(record, dict) or record.get("status") != "released":
                continue
            try:
                released = datetime.fromisoformat(record.get("released_at", ""))
                if released.tzinfo is not None and released < cutoff:
                    del data["released"][key]
            except ValueError, TypeError:
                continue
        return data

    async def prune_releases(self, guild_id, *, days=None):
        if days is None and not self.retention_days(guild_id):
            return

        def update(data):
            data = data or {}
            if days is not None:
                data["release_retention_days"] = days
            return self.retain_releases(data)

        await asyncio.to_thread(self.state.mutate, guild_id, update)

    async def configure_staff(self, guild, role_ids):
        async with self.guard:
            if any(key[0] == guild.id for key in self.running):
                raise commands.CheckFailure(
                    "Wait for current quarantine operations to finish before changing staff access."
                )
            if not administrator(guild.me):
                raise commands.BotMissingPermissions(["administrator"])
            data = copy.deepcopy(self.state.data.get(str(guild.id), {}))
            pending = data.get("staff_pending")
            if pending and pending["new"] != role_ids:
                raise commands.BadArgument(
                    "Finish the pending staff-role change by retrying the same command first."
                )
            if pending is None:
                pending = {
                    "old": self.settings.config(guild.id)["staff_roles"],
                    "new": role_ids,
                }
                await asyncio.to_thread(
                    self.state.mutate, guild.id, lambda saved: dict(saved or {}, staff_pending=pending)
                )
            old_roles = [guild.get_role(i) for i in pending["old"]]
            new_roles = [guild.get_role(i) for i in pending["new"]]
            old_roles = [r for r in old_roles if r is not None]
            new_roles = [r for r in new_roles if r is not None]
            channel_ids = set(data.get("category_ids", [])) | set(
                data.get("room_ids", [])
            )
            active_rooms = {
                r.get("room_id"): int(uid)
                for uid, r in data.get("members", {}).items()
                if r["status"] not in {"releasing", "release_partial"}
            }
            for channel_id in channel_ids:
                channel = guild.get_channel(channel_id)
                if channel is None:
                    continue
                expected_old = private_overwrites(guild, old_roles)
                expected_new = private_overwrites(guild, new_roles)
                owner = guild.get_member(active_rooms.get(channel_id))
                if owner is not None:
                    allowed = discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True
                    )
                    expected_old[owner] = allowed
                    expected_new[owner] = allowed
                if not (
                    compatible_private_overwrites(channel, expected_old)
                    or compatible_private_overwrites(channel, expected_new)
                ):
                    raise commands.CheckFailure(
                        "A quarantine room has unexpected permission changes. Review it before retrying the staff change."
                    )
                overwrites = dict(channel.overwrites)
                for role in old_roles:
                    overwrites.pop(role, None)
                for role in new_roles:
                    overwrites[role] = discord.PermissionOverwrite(
                        view_channel=True, send_messages=True, read_message_history=True
                    )
                await channel.edit(
                    overwrites=overwrites,
                    reason="Update configured quarantine staff access",
                )
            await self.settings.change(guild.id, {"staff_roles": role_ids})
            await asyncio.to_thread(
                self.state.mutate, guild.id,
                lambda saved: {key: value for key, value in (saved or {}).items() if key != "staff_pending"},
            )

    async def restrict_channel(self, channel):
        if not isinstance(
            channel,
            (
                discord.TextChannel,
                discord.VoiceChannel,
                discord.CategoryChannel,
                discord.ForumChannel,
                discord.StageChannel,
            ),
        ):
            return
        async with self.guard:
            data = copy.deepcopy(self.state.data.get(str(channel.guild.id), {}))
            members, ours, done = data.get("members", {}), self.own_channels(channel.guild.id), set()
            for member_id, record in members.items():
                if record["status"] in (
                    "releasing",
                    "prepared",
                ) or channel.id == record.get("room_id"):
                    continue
                member = channel.guild.get_member(int(member_id))
                if member is None:
                    continue
                role = channel.guild.get_role(record.get("role_id") or 0)
                held = [r for r in member.roles if r != channel.guild.default_role and r != role]
                beaten = let_in(channel, member, held)
                if blocks_access(channel, member) or (shut(channel, role, ours) and not beaten):
                    continue
                if role is not None and role.id not in done and not shut(channel, role, ours):
                    await self.restrict_access(channel, role)
                    done.add(role.id)
                if role is not None and not beaten:
                    continue
                key = str(channel.id)
                if record["status"] == "release_partial" and key in record.get(
                    "release_channels", ()
                ):
                    continue
                if key not in record["overwrites"]:
                    parent = synced_parent(channel)
                    parent_key = str(parent.id) if parent is not None else None
                    parent_prior = record["overwrites"].get(parent_key)
                    if parent_prior is not None and blocks_access(channel, member):
                        prior = {**parent_prior, "parent": parent_key}
                    else:
                        prior = access_snapshot(channel, member)
                    record["overwrites"][key] = prior
                    await self.save_member(channel.guild.id, int(member_id), record)
                await self.restrict_access(channel, member)


class ManualQuarantineView(OwnedView):
    def __init__(self, ctx, manager, member, reason):
        super().__init__(ctx)
        self.manager, self.member_id, self.reason = manager, member.id, reason
        self.used = False
        if member.bot:
            self.confirm.label = "Quarantine bot"

    async def consume(self, interaction):
        if not await self.interaction_check(interaction):
            return False
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation has expired or was already used.", ephemeral=True
            )
            return False
        self.used = True
        self.stop()
        for button in self.children:
            button.disabled = True
        await interaction.response.edit_message(view=self)
        return True

    @discord.ui.button(label="Quarantine member", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not await self.consume(interaction):
            return
        try:
            reason = f"Administrator {interaction.user.id}: {self.reason}"
            result = await self.manager.apply(
                self.ctx.guild, self.member_id, reason, requester_id=interaction.user.id, clear_bot_role=True
            )
        except commands.CheckFailure as error:
            result = str(error)
        except discord.HTTPException, OSError, RuntimeError:
            result = f"Could not finish quarantine. Review `.q status` and <@{self.member_id}> before retrying."
        await interaction.followup.send(
            result, allowed_mentions=discord.AllowedMentions.none()
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if await self.consume(interaction):
            await interaction.followup.send("Quarantine cancelled.", ephemeral=True)
