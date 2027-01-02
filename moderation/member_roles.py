import asyncio
import logging
import re
from time import monotonic, time

import discord
from discord.ext import commands, tasks

from core.command_input import MemberReference, RoleReference, duration_label, duration_seconds
from core import application_emojis as icons
from core.command_ui import BriefUsageError, OwnedView, card
from core.theme import SUCCESS, WARNING
from database.data_manager import abandon_intent, confirm_intent, prepare_intent
from database.storage import _connection
from moderation.authorization import (check_protected_member, check_target, has_access, require_moderation_scope,
                                      staff_permissions)
from moderation.commands import apply_recorded_action, has_image
from moderation.reason_templates import expand_reason
from security.security_reports import SENSITIVE


log = logging.getLogger(__name__)
IMUTE = "imute"
IMAGE_RIGHTS = ("attach_files", "embed_links", "use_external_stickers")
LONGEST = 365 * 86_400
STICKY_DAYS = 90
RETRY, GIVE_UP = 600, 7 * 86_400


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


    async def change(ctx, member, selected, *, adding, checked=None, reply=None, confirmed=False, note=""):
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
        text = f"{chosen.mention} {'added to' if adding else 'removed from'} {target.mention}{note}."
        if issue:
            text += f"\n{issue}"
        await send(embed=card(None, text, colour=WARNING if issue else SUCCESS),
                   allowed_mentions=discord.AllowedMentions.none())

    @role.command(name="add", help="Give a member a role by mention, exact name or ID.")
    @commands.max_concurrency(1, per=commands.BucketType.guild)
    async def add(ctx, member: MemberReference, selected: RoleReference):
        await change(ctx, member, selected, adding=True)

    @role.command(name="remove", help="Remove a role from a member by mention, exact name or ID.")
    @commands.max_concurrency(1, per=commands.BucketType.guild)
    async def remove(ctx, member: MemberReference, selected: RoleReference):
        await change(ctx, member, selected, adding=False)

    @bot.command(name="temprole", help="Give a member a role for a while. Example: .temprole @member @role 7d")
    @commands.guild_only()
    @staff_permissions("role", manage_roles=True)
    @commands.max_concurrency(1, per=commands.BucketType.guild)
    async def temprole(ctx, member: MemberReference, selected: RoleReference, duration: str):
        seconds = duration_seconds(duration, maximum=LONGEST)
        if not seconds or seconds < 60:
            raise BriefUsageError("Choose a time from 1 minute to 1 year, such as `2h`, `7d` or `4w`.")
        timers = bot.get_cog("TimedRoles")
        if timers is None:
            raise BriefUsageError("Timed roles aren't working right now. Try again in a minute.")
        target, chosen = await current(ctx, member, selected)
        if chosen.id == timers.imute_id(ctx.guild.id):
            raise BriefUsageError(f"Use `{ctx.clean_prefix}imute @member {duration}` for that role.")
        ends = int(time()) + seconds
        had, key = chosen.id in {item.id for item in target.roles}, (ctx.guild.id, target.id, chosen.id)
        earlier = timers.ends.get(key)
        await timers.keep(key, ends)
        note = f" until <t:{ends}:f> (<t:{ends}:R>)"
        if had:
            text = f"{target.mention} already had {chosen.mention}. They'll keep it{note}."
            await ctx.send(embed=card(None, text, colour=SUCCESS),
                           allowed_mentions=discord.AllowedMentions.none())
            return
        try:
            await change(ctx, member, selected, adding=True, checked=(target, chosen), note=note)
        except (commands.CommandError, discord.HTTPException):
            await timers.keep(key, earlier) if earlier else await timers.drop(key)
            raise


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS role_timers (
        guild INTEGER, member INTEGER, role INTEGER, ends INTEGER, PRIMARY KEY(guild, member, role)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS sticky_roles (
        guild INTEGER, member INTEGER, roles TEXT NOT NULL, left_at INTEGER NOT NULL, PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def load(root):
    with _connection(root) as db:
        prepare(db)
        return {(guild, member, role): ends for guild, member, role, ends in db.execute("SELECT * FROM role_timers")}


def save(root, key, ends):
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR REPLACE INTO role_timers VALUES (?,?,?,?)", (*key, ends))


def delete(root, key):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM role_timers WHERE guild=? AND member=? AND role=?", key)


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM role_timers WHERE guild=?", (guild,))
        db.execute("DELETE FROM sticky_roles WHERE guild=?", (guild,))


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM sticky_roles WHERE member=?", (member,))


def saved_roles(db, member):
    prepare(db)
    return [{"guild_id": guild, "role_ids": roles.split(), "left": left} for guild, roles, left in db.execute(
        "SELECT guild, roles, left_at FROM sticky_roles WHERE member=? ORDER BY guild", (member,))]


def remember_roles(root, guild, member, roles):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM sticky_roles WHERE guild=? AND member=?", (guild, member))
        if roles:
            db.execute("INSERT INTO sticky_roles VALUES (?,?,?,?)", (guild, member, " ".join(map(str, roles)), int(time())))


def remembered_roles(root, guild, member):
    with _connection(root) as db:
        prepare(db)
        row = db.execute("SELECT roles FROM sticky_roles WHERE guild=? AND member=? AND left_at>?",
                         (guild, member, int(time()) - STICKY_DAYS * 86_400)).fetchone()
        return [int(role) for role in row[0].split()] if row else []


def forget_old_roles(root):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM sticky_roles WHERE left_at<=?", (int(time()) - STICKY_DAYS * 86_400,))


def forget_sticky(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM sticky_roles WHERE guild=?", (guild,))


class TimedRoles(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.ends = {}
        self.later = {}
        self.locks = {}
        self.tidied = 0

    async def cog_load(self):
        self.ends = await asyncio.to_thread(load, self.root)
        self.expire.start()

    async def cog_unload(self):
        self.expire.cancel()

    async def keep(self, key, ends):
        await asyncio.to_thread(save, self.root, key, ends)
        self.ends[key] = ends
        self.later.pop(key, None)

    async def drop(self, key):
        await asyncio.to_thread(delete, self.root, key)
        self.ends.pop(key, None)
        self.later.pop(key, None)

    async def while_kept(self, key, ends, work):
        known, earlier = key in self.ends, self.ends.get(key)
        await self.keep(key, ends)
        try:
            await work
        except BaseException:
            await self.keep(key, earlier) if known else await self.drop(key)
            raise

    async def set_up(self, guild):
        if not guild.me.guild_permissions.manage_roles:
            raise BriefUsageError("Actualic needs Manage Roles to image mute people.")
        try:
            return await self.block_everywhere(guild, await self.ensure_role(guild))
        except discord.Forbidden:
            raise BriefUsageError("Discord refused. Check that Actualic has Manage Roles.") from None

    async def mute_flagged(self, guild, member, reason, seconds, *, still_authorized=None):
        from security.auto_actions import journaled

        role = self.imute_role(guild)
        if role is None or role >= guild.me.top_role:
            return "Not applied: the imute role is missing or above Actualic's. Choose image mute again to fix it"
        if role in member.roles:
            return "Already image muted"
        await self.while_kept((guild.id, member.id, role.id), int(time()) + int(seconds), journaled(
            guild, member, "imute", reason, (), lambda audit: member.add_roles(role, reason=audit),
            still_authorized=still_authorized))
        return "Image muted"

    async def lift_flagged(self, guild, member, until, reason):
        from security.auto_actions import journaled

        role = self.imute_role(guild)
        key = (guild.id, member.id, role.id if role else 0)
        if role is None or role not in member.roles or abs((self.ends.get(key) or 0) - until) > 2:
            return False
        await journaled(guild, member, "iunmute", reason, (), lambda audit: member.remove_roles(role, reason=audit))
        await self.drop(key)
        return True

    def quarantined(self, guild_id, member_id):
        manager = getattr(getattr(self.bot, "protection", None), "quarantine", None)
        return manager is not None and bool(manager.active(guild_id, member_id))

    @tasks.loop(seconds=20)
    async def expire(self):
        if not self.bot.is_ready():
            return
        now = time()
        if now - self.tidied > 3600:
            self.tidied = now
            await asyncio.to_thread(forget_old_roles, self.root)
        for key, ends in list(self.ends.items()):
            if ends is not None and max(ends, self.later.get(key, 0)) <= now:
                try:
                    await self.finish(key, now - ends > GIVE_UP)
                except Exception:  # noqa: BLE001
                    self.later[key] = now + RETRY
                    log.warning("A timed role couldn't be removed. It will be tried again.")

    async def finish(self, key, last_try=False):
        guild_id, member_id, role_id = key
        guild = self.bot.get_guild(guild_id)
        if not last_try:
            if guild is None or getattr(guild, "unavailable", False) or self.quarantined(guild_id, member_id):
                self.later[key] = time() + RETRY
                return
            role = guild.get_role(role_id)
            try:
                member = guild.get_member(member_id) or await guild.fetch_member(member_id)
            except discord.NotFound:
                member = None
            if role is not None and member is not None and role in member.roles:
                await member.remove_roles(role, reason="Its time ended")
        await self.drop(key)

    def imute_id(self, guild_id):
        return self.bot.community.config(guild_id).get("imute_role")

    def imute_role(self, guild):
        return guild.get_role(self.imute_id(guild.id) or 0)

    async def ensure_role(self, guild):
        async with self.locks.setdefault(guild.id, asyncio.Lock()):
            role = self.imute_role(guild)
            if role is None:
                role = next((item for item in guild.roles if item.name.casefold() == IMUTE and not item.managed
                             and not item.permissions.value and item < guild.me.top_role), None)
                role = role or await guild.create_role(name=IMUTE, permissions=discord.Permissions.none(),
                                                       reason="Members with this role can't post images")
                await asyncio.to_thread(self.bot.community.change, guild.id, imute_role=role.id)
            if role >= guild.me.top_role:
                raise BriefUsageError(f"Move Actualic's role above {role.mention} in Server Settings > Roles.")
            return role

    async def block_images(self, channel, role):
        overwrite = channel.overwrites_for(role)
        if all(getattr(overwrite, right) is False for right in IMAGE_RIGHTS):
            return
        overwrite.update(**dict.fromkeys(IMAGE_RIGHTS, False))
        await channel.set_permissions(role, overwrite=overwrite, reason="Members with the imute role can't post images")

    async def block_everywhere(self, guild, role):
        refused = 0
        places = [*guild.categories, *(channel for channel in guild.channels
                                       if not isinstance(channel, discord.CategoryChannel)
                                       and not getattr(channel, "permissions_synced", False))]
        for channel in places:
            try:
                await self.block_images(channel, role)
            except discord.HTTPException:
                refused += 1
        return refused

    @commands.command(name="imute", aliases=["imagemute"])
    @commands.guild_only()
    @staff_permissions("timeout", moderate_members=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def imute(self, ctx, member: MemberReference, duration: str = None, *, reason: str = ""):
        """Stop a member posting images and GIFs. Add a time, or leave it out to keep it on. Example: .imute @member 2h Spam"""
        seconds = duration and duration_seconds(duration, maximum=LONGEST)
        if duration and not seconds:
            if re.match(r"\d", duration):
                raise BriefUsageError("Use a time like `10m`, `2h` or `7d`, up to 1 year.")
            reason = f"{duration} {reason}".strip()
        reason = expand_reason(ctx.bot, ctx.guild, reason or "No reason provided.")
        if not await check_target(ctx, member):
            return
        check_protected_member(ctx, member.id)
        try:
            role = await self.ensure_role(ctx.guild)
            ends = int(time()) + seconds if seconds else None
            key = (ctx.guild.id, member.id, role.id)
            await self.while_kept(key, ends, apply_recorded_action(
                ctx, member, "Image muted", reason,
                lambda audit_reason: member.add_roles(role, reason=audit_reason),
                severity="low", action="imute", counters=(),
                duration=f"{duration_label(seconds)} · ends <t:{ends}:R>" if ends else "Until staff lift it",
                case_reason=f"Image muted{f' for {duration_label(seconds)}' if ends else ''}. {reason}"))
            if refused := await self.block_everywhere(ctx.guild, role):
                await ctx.send(f"Discord wouldn't let me set the role up in {refused} channel{'s' * (refused != 1)}. I'll delete "
                               "their images there instead, if I have Manage Messages.")
        except discord.Forbidden:
            raise BriefUsageError("Discord refused. Actualic needs Manage Roles, and a role above theirs.") from None

    @commands.command(name="iunmute", aliases=["unimute", "imageunmute"])
    @commands.guild_only()
    @staff_permissions("timeout", moderate_members=True)
    @commands.bot_has_guild_permissions(manage_roles=True)
    async def iunmute(self, ctx, member: MemberReference, *, reason: str = "No reason provided."):
        """Let a member post images and GIFs again."""
        reason = expand_reason(ctx.bot, ctx.guild, reason)
        if not await check_target(ctx, member):
            return
        role = self.imute_role(ctx.guild)
        if role is None or role not in member.roles:
            raise BriefUsageError(f"{member.mention} isn't image muted.")
        try:
            await apply_recorded_action(
                ctx, member, "Image mute lifted", reason,
                lambda audit_reason: member.remove_roles(role, reason=audit_reason),
                severity="low", action="iunmute", counters=(), case_reason=f"Image mute lifted. {reason}")
        except discord.Forbidden:
            raise BriefUsageError("Discord refused. Actualic needs Manage Roles, and a role above theirs.") from None
        await self.drop((ctx.guild.id, member.id, role.id))

    async def remove_image(self, message):
        guild = message.guild
        if guild is None or not (message.attachments or message.embeds or getattr(message, "message_snapshots", ())
                                 or "://" in (message.content or "")):
            return
        role_id = self.imute_id(guild.id)
        if not role_id or all(role.id != role_id for role in getattr(message.author, "roles", ())):
            return
        if not has_image(message, links=message.channel.permissions_for(message.author).embed_links):
            return
        if (protection := getattr(self.bot, "protection", None)) is not None:
            protection.bounded(protection.deleted, message.id, monotonic())
        try:
            await message.delete()
        except discord.HTTPException:
            log.info("An image from an image muted member couldn't be deleted.")

    @commands.Cog.listener()
    async def on_message(self, message):
        await self.remove_image(message)

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        await self.remove_image(after)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        role = self.imute_role(channel.guild)
        if role is not None:
            try:
                await self.block_images(channel, role)
            except discord.HTTPException:
                log.info("The imute role couldn't be set up in a new channel.")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        role = self.imute_role(member.guild)
        if role is not None and (member.guild.id, member.id, role.id) in self.ends:
            try:
                await member.add_roles(role, reason="Still image muted")
            except discord.HTTPException:
                log.warning("An image mute couldn't be put back.")
        await self.give_back(member)

    def sticky(self, guild_id):
        return bool(self.bot.community.config(guild_id).get("sticky_roles"))

    def verification(self, guild):
        ops = getattr(self.bot, "staff_ops", None)
        if ops is None or not ops.enabled(guild, "verification"):
            return None, set()
        cfg = ops.config(guild).get("verification", {})
        decided = {int(role) for role in (cfg.get("role"), cfg.get("unverified"), *(cfg.get("extra") or ())) if role}
        return guild.get_role(int(cfg.get("role") or 0)), decided

    def may_return(self, guild, role):
        from community.auto_role import role_problem

        return (role is not None and role.id not in self.verification(guild)[1] and role.id != self.imute_id(guild.id)
                and role_problem(guild, None, role, access=getattr(self.bot, "fake_permissions", None)) is None)

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        guild = member.guild
        if member.bot or not self.sticky(guild.id) or self.quarantined(guild.id, member.id):
            return
        gate, _ = self.verification(guild)
        if member.pending or gate is not None and gate not in member.roles:
            return
        timed = {role for (place, who, role) in self.ends if (place, who) == (guild.id, member.id)}
        roles = [role.id for role in member.roles if role.id not in timed and self.may_return(guild, role)]
        await asyncio.to_thread(remember_roles, self.root, guild.id, member.id, roles)

    async def give_back(self, member):
        guild = member.guild
        if member.bot or not self.sticky(guild.id) or member.pending or self.quarantined(guild.id, member.id):
            return
        panic = getattr(self.bot, "panic_service", None)
        gate, _ = self.verification(guild)
        if (gate is not None and gate not in member.roles or panic is not None and panic.record(guild.id).get("active")
                or self.bot.feature_state.data.get("maintenance") or not guild.me.guild_permissions.manage_roles):
            return
        saved = await asyncio.to_thread(remembered_roles, self.root, guild.id, member.id)
        now = time()
        saved += [role for (place, who, role), ends in self.ends.items() if (place, who) == (guild.id, member.id) and ends and ends > now]
        roles = [role for role in map(guild.get_role, dict.fromkeys(saved)) if self.may_return(guild, role) and role not in member.roles]
        try:
            if roles:
                await member.add_roles(*roles, reason="Sticky roles: they had these when they left")
        except discord.HTTPException:
            log.warning("Sticky roles couldn't be given back.")
            return
        await asyncio.to_thread(remember_roles, self.root, guild.id, member.id, ())

    @commands.command(name="stickyroles")
    @commands.guild_only()
    @commands.has_permissions(manage_guild=True, manage_roles=True)
    async def stickyroles(self, ctx, mode: str = ""):
        """Give people their roles back when they leave and rejoin. Use on or off."""
        mode, on = mode.casefold(), self.sticky(ctx.guild.id)
        if mode not in ("", "on", "off"):
            raise BriefUsageError(f"Use `{ctx.clean_prefix}stickyroles on` or `{ctx.clean_prefix}stickyroles off`.")
        if mode == "on" and not ctx.guild.me.guild_permissions.manage_roles:
            raise BriefUsageError("Actualic needs Manage Roles to give roles back.")
        if mode:
            on = mode == "on"
            await asyncio.to_thread(self.bot.community.change, ctx.guild.id, sticky_roles=on or None)
            if not on:
                await asyncio.to_thread(forget_sticky, self.root, ctx.guild.id)
                await ctx.send("✅ Sticky roles are off, and the saved roles are deleted.")
                return
        rules = (f"People who leave and come back within {STICKY_DAYS} days get their roles back. Staff roles, roles with powerful "
                 "permissions and roles above Actualic's aren't given back.")
        if on:
            await ctx.send(f"✅ Sticky roles are on. {rules}")
        else:
            await ctx.send(f"Sticky roles are off. {rules}\nTurn it on with `{ctx.clean_prefix}stickyroles on`.")

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        old, new = {role.id for role in before.roles}, {role.id for role in after.roles}
        if old == new:
            return
        place, imute = (after.guild.id, after.id), self.imute_id(after.guild.id)
        if imute in new - old and (*place, imute) not in self.ends:
            await self.keep((*place, imute), None)
        for role_id in old - new:
            if (*place, role_id) in self.ends and not self.quarantined(*place):
                await self.drop((*place, role_id))
        gate = self.verification(after.guild)[0] if new - old and self.sticky(after.guild.id) else None
        if gate is not None and gate.id in new - old:
            await self.give_back(after)

    @commands.Cog.listener("on_member_update")
    async def accepted_rules(self, before, after):
        if before.pending and not after.pending:
            await self.give_back(after)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.ends = {key: ends for key, ends in self.ends.items() if key[0] != guild.id}
