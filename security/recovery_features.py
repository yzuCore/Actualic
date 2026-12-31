import asyncio
import copy
import time
from collections import OrderedDict

import discord
from discord.ext import commands

from core.command_ui import UsageError, card, safe
from security.protection_common import StateFile, administrator, encode_overwrites

SUPPORTED = {"text", "news", "voice", "stage_voice", "forum", "media", "category"}
BLOCKED = (discord.HTTPException, OSError, RuntimeError, ValueError, TypeError)


def snapshot(obj):
    if isinstance(obj, discord.Role):
        if obj.managed or obj.is_default():
            return None
        return dict(
            kind="role",
            name=obj.name,
            position=obj.position,
            permissions=obj.permissions.value,
            colour=obj.colour.value,
            hoist=obj.hoist,
            mentionable=obj.mentionable,
        )
    kind = obj.type.name
    if kind not in SUPPORTED:
        return None
    data = dict(
        kind=kind,
        name=obj.name,
        position=obj.position,
        parent=obj.category_id,
        synced=obj.permissions_synced,
        overwrites=encode_overwrites(obj),
    )
    if kind == "category":
        data["nsfw"] = obj.nsfw
        data["children"] = [c.id for c in obj.channels]
        return data
    data["nsfw"] = obj.nsfw
    if kind in {"voice", "stage_voice"}:
        data.update(
            bitrate=obj.bitrate,
            user_limit=obj.user_limit,
            rtc_region=obj.rtc_region,
            video=obj.video_quality_mode.value,
        )
    else:
        data.update(
            topic=obj.topic,
            slowmode_delay=obj.slowmode_delay,
            default_auto_archive_duration=obj.default_auto_archive_duration,
            default_thread_slowmode_delay=obj.default_thread_slowmode_delay,
        )
    if kind in {"forum", "media"}:
        data["tags"] = [
            dict(
                name=t.name,
                moderated=t.moderated,
                emoji=str(t.emoji) if t.emoji else None,
            )
            for t in obj.available_tags
        ]
        data["sort"] = obj.default_sort_order.value if obj.default_sort_order else None
        data["layout"] = obj.default_layout.value
        data["reaction"] = (
            str(obj.default_reaction_emoji) if obj.default_reaction_emoji else None
        )
    return data


NOTICES_APART = 3
NOTICE_WAIT = 20
KINDS = {"role": "role", "category": "category", "news": "announcement channel", "stage_voice": "stage channel"}
PENDING_DAYS = 30


class Recovery:
    def __init__(self, service, root):
        self.service = service
        self.state = StateFile(root / "recovery_state.json")
        self.evidence = OrderedDict()
        self.running = set()
        self.own_deletions = OrderedDict()
        self.notice_delay = 3.0
        self.pending_notices = set()
        self.unsent = {}

    def records(self, guild):
        return self.state.data.get(str(guild.id), {})

    def save(self, guild, old_id, record):
        def update(current):
            records = current or {}
            records[str(old_id)] = record
            completed = sorted(
                (
                    key
                    for key, value in records.items()
                    if value["state"] in ("restored", "dismissed")
                ),
                key=lambda key: records[key].get("observed", 0),
            )
            for key in completed[:-500]:
                del records[key]
            stale = time.time() - PENDING_DAYS * 86400
            for key in [k for k, v in records.items() if v["state"] == "pending" and v.get("observed", 0) < stale]:
                del records[key]
            return records

        self.state.mutate(guild.id, update)

    def mode(self, guild):
        return self.service.config(guild.id)["recovery"]

    def always_restore(self, guild, channel_id):
        cog = getattr(self.service.bot, "get_cog", lambda _: None)("ChatBackup")
        return bool(cog and cog.always_restore(guild.id, channel_id))

    async def notice(self, guild, old_id, message):
        await self.service.alert(
            guild, "Deletion recovery", message, key=("recovery", old_id, message[:32])
        )

    async def deleted(self, obj):
        guild = obj.guild
        if (self.mode(guild) == "off" and not self.always_restore(guild, obj.id)) or str(obj.id) in self.records(guild):
            return
        if len(self.records(guild)) >= 1000:
            await self.notice(
                guild,
                obj.id,
                "Recovery capacity reached. Review or dismiss existing cases before more can be recorded.",
            )
            return
        resources = self.service.quarantine.state.data.get(str(guild.id), {})
        ids = (
            set(resources.get("room_ids", []))
            | set(resources.get("category_ids", []))
            | {resources.get("role_id"), resources.get("category_id")}
        )
        if (guild.id, obj.id) in self.own_deletions:
            return
        if obj.id in ids:
            await self.notice(
                guild,
                obj.id,
                f"**{safe(obj.name, 100)}**, which quarantine uses, was deleted. Review active cases with `.q status` before changing private room access.",
            )
            return
        data = snapshot(obj)
        if data is None:
            return
        if "overwrites" in data:
            for uid, case in self.service.quarantine.records(guild.id).items():
                prior = case["overwrites"].get(str(obj.id))
                item = next(
                    (
                        v
                        for v in data["overwrites"]
                        if not v["role"] and v["id"] == int(uid)
                    ),
                    None,
                )
                if item and prior:
                    ow = discord.PermissionOverwrite.from_pair(
                        discord.Permissions(item["allow"]),
                        discord.Permissions(item["deny"]),
                    )
                    if ow.view_channel is False:
                        ow.view_channel = prior["view"]
                    if ow.send_messages is False:
                        ow.send_messages = prior["send"]
                    if ow.is_empty() and not prior["existed"]:
                        data["overwrites"].remove(item)
                    else:
                        item["allow"], item["deny"] = [v.value for v in ow.pair()]
        record = dict(
            snapshot=data, state="pending", observed=time.time(), mode=self.mode(guild)
        )
        await asyncio.to_thread(self.save, guild, obj.id, record)
        if await self.try_auto(guild, obj.id):
            return
        task = asyncio.create_task(self.notice_later(
            guild, obj.id, KINDS.get(data["kind"], f"{data['kind']} channel"), obj.name,
        ))
        self.pending_notices.add(task)
        task.add_done_callback(self.pending_notices.discard)

    async def notice_later(self, guild, old_id, kind, name):
        waiting = self.unsent.setdefault(guild.id, {})
        waiting[old_id] = (kind, safe(name, 100), time.monotonic())
        await asyncio.sleep(self.notice_delay)
        if old_id not in waiting:
            return
        now = time.monotonic()
        if old_id != next(reversed(waiting)) and now - next(iter(waiting.values()))[2] < NOTICE_WAIT:
            return
        ready = {key: waiting.pop(key) for key, item in list(waiting.items()) if key == old_id or now - item[2] >= self.notice_delay}
        if not waiting:
            self.unsent.pop(guild.id, None)
        records = self.records(guild)
        ready = {key: item for key, item in ready.items() if records.get(str(key), {}).get("state") == "pending"}
        if len(ready) > NOTICES_APART:
            names = [f"{'@' if kind == 'role' else '#' if kind != 'category' else ''}{name}" for kind, name, _ in ready.values()]
            more = f" and {len(names) - 15} more" if len(names) > 15 else ""
            await self.notice(guild, next(iter(ready)), f"**{len(names)} channels and roles were deleted**\n"
                              f"{', '.join(names[:15])}{more}\n\n`.protection recovery status` shows them all, with how to bring each one back.")
            return
        for key, (kind, name, _) in ready.items():
            by = self.evidence.get((guild.id, key))
            who = f" by <@{by[0]}>" if by else ""
            await self.notice(guild, key, f"The {kind} **{name}** was deleted{who}.\n\n`.protection restore {key}` brings it back\n"
                                          f"`.protection dismiss {key}` leaves it deleted")

    async def own_deletion(self, guild, target):
        self.service.bounded(self.own_deletions, (guild.id, target), time.monotonic(), limit=2048)
        record = self.records(guild).get(str(target))
        if record and record["state"] == "pending":
            await asyncio.to_thread(self.save, guild, target,
                                    dict(record, state="dismissed", dismissed_reason="Deleted by Actualic"))

    async def audit(self, entry):
        if entry.action not in (
            discord.AuditLogAction.channel_delete,
            discord.AuditLogAction.role_delete,
        ):
            return
        target = getattr(entry.target, "id", None)
        always = self.always_restore(entry.guild, target)
        if (self.mode(entry.guild) == "off" and not always) or not target or not entry.user_id:
            return
        if (
            entry.created_at < self.service.started
            or not -5
            <= (discord.utils.utcnow() - entry.created_at).total_seconds()
            <= 30
        ):
            return
        me = self.service.bot.user
        if me is not None and entry.user_id == me.id:
            await self.own_deletion(entry.guild, target)
            return
        if self.mode(entry.guild) != "auto" and not always:
            return
        key = (entry.guild.id, target)
        self.service.bounded(
            self.evidence,
            key,
            (entry.user_id, entry.action, time.monotonic()),
            limit=2048,
        )
        await self.try_auto(entry.guild, target)

    async def try_auto(self, guild, old_id):
        key = (guild.id, old_id)
        evidence = self.evidence.get(key)
        record = self.records(guild).get(str(old_id))
        always = self.always_restore(guild, old_id)
        if (
            not evidence
            or not record
            or record["state"] != "pending"
            or (not always and (record["mode"] != "auto" or self.mode(guild) != "auto"))
        ):
            return False
        actor_id, action, when = self.evidence.pop(key)
        if time.monotonic() - when > 30 or time.time() - record["observed"] > 30:
            return False
        if (action == discord.AuditLogAction.role_delete) != (
            record["snapshot"]["kind"] == "role"
        ):
            return False
        try:
            actor = await guild.fetch_member(actor_id)
        except discord.HTTPException:
            return False
        always = always and record["snapshot"]["kind"] != "role" and self.always_restore(guild, old_id)
        if not always and (self.service.exempt(guild, actor_id, actor) or self.mode(guild) != "auto"):
            return False
        if (
            sum(
                r.get("auto_at", 0) > time.time() - 60
                for r in self.records(guild).values()
            )
            >= 5
        ):
            return False
        result = await self.restore(guild, old_id, automatic=True)
        await self.notice(guild, old_id, f"{result}\nDeleted by <@{actor_id}>")
        return True

    def replacement(self, guild, old_id):
        seen = set()
        records = self.records(guild)
        while old_id and old_id not in seen:
            seen.add(old_id)
            record = records.get(str(old_id), {})
            if not record.get("new_id"):
                break
            old_id = record["new_id"]
        return old_id

    def channel_options(self, guild, data):
        parent = None
        if data["parent"]:
            parent = guild.get_channel(self.replacement(guild, data["parent"]))
            if not isinstance(parent, discord.CategoryChannel):
                raise UsageError(
                    "Restore the original category first, then retry this channel."
                )
        acl = {}
        if parent and data["synced"]:
            acl = dict(parent.overwrites)
            if any(
                not isinstance(k, discord.Role)
                and getattr(k, "type", None) is discord.Role
                for k in acl
            ):
                raise UsageError(
                    "A role this category used has been deleted. Restore that role first."
                )
        else:
            for item in data["overwrites"]:
                if item["role"]:
                    target = guild.get_role(self.replacement(guild, item["id"]))
                    if target is None:
                        raise UsageError(
                            f"Restore permission role `{item['id']}` first, then retry."
                        )
                else:
                    target = discord.Object(id=item["id"], type=discord.User)
                acl[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(item["allow"]),
                    discord.Permissions(item["deny"]),
                )
        options = dict(position=data["position"], overwrites=acl)
        kind = data["kind"]
        if kind == "category":
            return options
        options.update(category=parent, nsfw=data["nsfw"])
        if kind in ("voice", "stage_voice"):
            options.update(
                bitrate=min(data["bitrate"], int(guild.bitrate_limit)),
                user_limit=data["user_limit"],
                rtc_region=data["rtc_region"],
                video_quality_mode=discord.VideoQualityMode(data["video"]),
            )
        else:
            for name in (
                "topic",
                "slowmode_delay",
                "default_auto_archive_duration",
                "default_thread_slowmode_delay",
            ):
                options[name] = data[name]
        if kind in ("text", "news"):
            options["news"] = kind == "news"
        elif kind in ("forum", "media"):
            options.update(
                media=kind == "media",
                available_tags=[discord.ForumTag(**tag) for tag in data["tags"]],
            )
            if data["sort"] is not None:
                options["default_sort_order"] = discord.ForumOrderType(data["sort"])
            if kind == "forum":
                options["default_layout"] = discord.ForumLayoutType(data["layout"])
            if data["reaction"]:
                options["default_reaction_emoji"] = data["reaction"]
        return options

    async def restore(self, guild, old_id, *, automatic=False, reviewer=None):
        key = (guild.id, old_id)
        if key in self.running:
            return "Restoration is already in progress for this object."
        self.running.add(key)
        try:
            return await self._restore(
                guild, old_id, automatic=automatic, reviewer=reviewer
            )
        finally:
            self.running.discard(key)

    async def _restore(self, guild, old_id, *, automatic, reviewer):
        record = copy.deepcopy(self.records(guild).get(str(old_id)))
        if not record:
            return "No saved deletion with that ID in this server."
        if record["state"] != "pending":
            return f"This case is {record['state']}. Check the server before taking further action."
        always = automatic and record["snapshot"]["kind"] != "role" and self.always_restore(guild, old_id)
        if not always and (self.mode(guild) == "off" or (automatic and self.mode(guild) != "auto")):
            return "Recovery is disabled for this action. Check `.protection recovery`."
        if not automatic and not administrator(reviewer):
            return "An administrator must approve restoration."
        data = record["snapshot"]
        kind = data["kind"]
        if not administrator(guild.me):
            return "Actualic needs Administrator to recreate objects with their saved access settings."
        if kind == "role":
            if data["position"] >= guild.me.top_role.position or (
                reviewer
                and reviewer.id != guild.owner_id
                and data["position"] >= reviewer.top_role.position
            ):
                return "Role hierarchy prevents restoring this role."
            options = dict(
                colour=discord.Colour(data["colour"]),
                hoist=data["hoist"],
                mentionable=data["mentionable"],
                permissions=discord.Permissions.none(),
            )
            create = guild.create_role
        else:
            try:
                options = self.channel_options(guild, data)
            except UsageError as error:
                return str(error)
            create = getattr(
                guild,
                {
                    "category": "create_category",
                    "text": "create_text_channel",
                    "news": "create_text_channel",
                    "voice": "create_voice_channel",
                    "stage_voice": "create_stage_channel",
                    "forum": "create_forum",
                    "media": "create_forum",
                }[kind],
            )
        record["state"] = "creating"
        if automatic:
            record["auto_at"] = time.time()
        await asyncio.to_thread(self.save, guild, old_id, record)
        reason = f"Actualic recovery of {old_id} " + (
            "(automatic)" if automatic else f"approved by {reviewer.id}"
        )
        try:
            if kind == "role":
                obj = await create(name=data["name"], reason=reason, **options)
            else:
                manager = self.service.quarantine
                async with manager.guard:
                    still_always = automatic and self.always_restore(guild, old_id)
                    if not still_always and (self.mode(guild) == "off" or (
                        automatic and self.mode(guild) != "auto"
                    )):
                        record["state"] = "pending"
                        await asyncio.to_thread(self.save, guild, old_id, record)
                        return "Recovery settings changed. The case is pending review."
                    if any(gid == guild.id for gid, _ in manager.releasing):
                        record["state"] = "pending"
                        await asyncio.to_thread(self.save, guild, old_id, record)
                        return f"Quarantine changes are in progress. Retry `.protection restore {old_id}` after they finish."
                    prior_access = {}
                    acl = options["overwrites"]
                    for uid, case in manager.records(guild.id).items():
                        target = next(
                            (k for k in acl if k.id == int(uid)),
                            discord.Object(id=int(uid), type=discord.User),
                        )
                        ow = copy.copy(acl.get(target, discord.PermissionOverwrite()))
                        prior_access[uid] = dict(
                            view=ow.view_channel,
                            send=ow.send_messages,
                            existed=target in acl,
                        )
                        if data.get("synced") and data.get("parent"):
                            prior = case["overwrites"].get(str(options["category"].id))
                            if prior:
                                prior_access[uid] = prior
                        ow.view_channel = False
                        ow.send_messages = False
                        acl[target] = ow
                    obj = await create(name=data["name"], reason=reason, **options)
                    for uid, prior in prior_access.items():
                        case = copy.deepcopy(manager.active(guild.id, int(uid)))
                        if case:
                            case["overwrites"][str(obj.id)] = prior
                            await manager.save_member(guild.id, int(uid), case)
        except discord.HTTPException as error:
            if error.status in {400, 401, 403, 404}:
                record["state"] = "pending"
                await asyncio.to_thread(self.save, guild, old_id, record)
                return f"Discord refused creation (code {error.code}). Check permissions or channel limits and retry `.protection restore {old_id}`."
            return f"Creation result uncertain. Inspect the server and case `{old_id}` before continuing."
        except OSError, TimeoutError:
            return f"Connection interrupted. Review case `{old_id}` for a possible replacement."
        record.update(new_id=obj.id, state="review")
        await asyncio.to_thread(self.save, guild, old_id, record)
        try:
            if kind == "role":
                await obj.edit(position=data["position"], reason=reason)
                perms = discord.Permissions(data["permissions"])
                if not (perms.value & discord.Permissions.elevated().value):
                    await obj.edit(permissions=perms, reason=reason)
            elif kind == "category":
                if data.get("nsfw"):
                    await obj.edit(nsfw=True, reason=reason)
                for child_id in data["children"]:
                    child = guild.get_channel(child_id)
                    if child and child.category_id in (None, old_id):
                        await child.edit(
                            category=obj, sync_permissions=False, reason=reason
                        )
        except BLOCKED:
            return f"Created {obj.mention}. Finishing its settings failed. Check it before dismissing case `{old_id}`."
        record["state"] = "restored"
        await asyncio.to_thread(self.save, guild, old_id, record)
        if isinstance(obj, discord.TextChannel) and hasattr(self.service.bot, "dispatch"):
            self.service.bot.dispatch("actualic_channel_restored", guild, old_id, obj.id)
        message_recovery = getattr(self.service.bot, "get_cog", lambda _: None)(
            "MessageRecovery"
        )
        if (
            message_recovery
            and isinstance(obj, discord.TextChannel)
            and not obj.is_nsfw()
        ):
            from security.recovery_store import transfer_policy

            async with message_recovery.guild_guard(guild.id):
                await asyncio.to_thread(
                    transfer_policy, message_recovery.root, guild.id, old_id, obj.id
                )
        ops = getattr(self.service.bot, "staff_ops", None)
        if ops:
            await ops.incident(guild, "Discord resource restored", subject=obj.id)
        result = f"Brought back {obj.mention} ({kind}{'' if kind in ('role', 'category') else ' channel'})."
        if kind == "role":
            result += " Review channel overrides and member assignments before assigning the role."
            if data["permissions"] & discord.Permissions.elevated().value:
                result += " Set the privileged role's permissions after review."
        return result


def install_recovery(bot, root, service, protection):
    recovery = Recovery(service, root)
    bot.add_listener(recovery.deleted, "on_guild_channel_delete")
    bot.add_listener(recovery.deleted, "on_guild_role_delete")
    bot.add_listener(recovery.audit, "on_audit_log_entry_create")

    @protection.command(
        name="recovery",
        help="Choose off, approval or auto. With no mode, show saved deletions and their IDs.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def mode(ctx, mode: str = "status", page: int = 1):
        mode = mode.casefold()
        guild = ctx.guild
        if mode in ("off", "approval", "auto"):
            if mode != "off":
                service.validate_alert_channel(guild)
                if not administrator(guild.me):
                    raise commands.BotMissingPermissions(["administrator"])
            await service.change(guild.id, {"recovery": mode})
        elif mode != "status":
            raise UsageError("Choose `.protection recovery approval`, `auto` or `off`.")
        records = list(reversed(recovery.records(guild).items()))
        pages = max(1, (len(records) + 7) // 8)
        if not 1 <= page <= pages:
            raise UsageError(f"Choose a page from 1 to {pages}.")
        rows = []
        for key, r in records[(page - 1) * 8 : page * 8]:
            replacement = f" → `{r['new_id']}`" if r.get("new_id") else ""
            rows.append(
                f"`{key}` {safe(r['snapshot']['name'],60)} ({r['snapshot']['kind']}) • {r['state']}{replacement}"
            )
        current = recovery.mode(guild)
        states = {
            "off": "Recovery is off.",
            "approval": "Deleted channels and roles are saved for staff review.",
            "auto": "Verified deletions can be restored automatically, up to five per minute. Role assignments require review.",
        }
        prefix = ctx.clean_prefix
        details = "\n".join(rows) or "No saved deletions."
        if rows:
            details += f"\n\n`{prefix}protection restore <ID>` · `{prefix}protection dismiss <ID>`"
        if pages > 1:
            details += f"\nPage {page}/{pages} · `{prefix}protection recovery status <page>`"
        await ctx.send(embed=card("Deletion recovery", f"{states[current]}\n\n{details}", ctx=ctx))

    @protection.command(
        name="restore",
        help="Approve one saved deletion by its old ID from .protection recovery.",
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def restore(ctx, old_id: int):
        reviewer = await ctx.guild.fetch_member(ctx.author.id)
        await ctx.send(await recovery.restore(ctx.guild, old_id, reviewer=reviewer))

    @protection.command(
        name="dismiss", help="Close a recovery case without creating another object."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def dismiss(ctx, old_id: int):
        if (ctx.guild.id, old_id) in recovery.running:
            raise UsageError(
                "Restoration is in progress. Wait for the result before dismissing this case."
            )
        record = recovery.records(ctx.guild).get(str(old_id))
        if not record or record["state"] in ("restored", "dismissed"):
            raise UsageError("Choose an open case from `.protection recovery`.")
        await asyncio.to_thread(
            recovery.save, ctx.guild, old_id, dict(record, state="dismissed")
        )
        cog = bot.get_cog("MessageRecovery")
        if cog:
            from security.recovery_store import configure as configure_messages

            async with cog.guild_guard(ctx.guild.id):
                await asyncio.to_thread(
                    configure_messages, cog.root, ctx.guild.id, old_id, 0
                )
        await ctx.send(f"✅ Closed recovery case `{old_id}`.")

    return recovery
