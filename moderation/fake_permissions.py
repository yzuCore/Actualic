"""Fake permissions: the server owner lets a role or member moderate through Actualic, with limits.

They never get the real Discord permission, so they can only act through Actualic's commands. Every
command still checks role order, protected members and second approvals. Reaching a limit stops the
action, ends the person's access at once, and then quarantines them.

Someone who also has the real permission can act in Discord itself, where Actualic can't block anything. The
audit log shows what they did, so it counts towards the same limits and they're quarantined all the same.
"""

import asyncio
import logging
import sqlite3
from collections import namedtuple
from time import monotonic, time

import discord
from discord.ext import commands

from core import theme
from core.command_input import MemberReference, duration_label, duration_seconds, is_server_owner, require_server_owner
from core.command_ui import OwnedView, UsageError, card, field, safe
from core.modules import Module
from database.storage import _connection

log = logging.getLogger(__name__)

Action = namedtuple("Action", "label commands limit")
Limit = namedtuple("Limit", "count seconds hour")
ACTIONS = {
    "ban": Action("Ban and unban", "ban, unban", Limit(5, 15, 20)),
    "kick": Action("Kick", "kick", Limit(5, 15, 20)),
    "timeout": Action("Time out", "mute, unmute, timeoutlist", Limit(8, 30, 40)),
    "warn": Action("Warn and see cases", "warn, mw, cases, casefind", Limit(10, 30, 60)),
    "purge": Action("Purge messages", "purge", Limit(5, 60, 20)),
    "nickname": Action("Change nicknames", "nickname", Limit(10, 60, 60)),
    "role": Action("Give and remove roles", "role", Limit(5, 60, 40)),
}
# Which access each command needs. Anything not listed here always needs the real permission.
COMMANDS = {
    "ban": "ban", "unban": "ban", "kick": "kick", "mute": "timeout", "unmute": "timeout", "timeoutlist": "timeout",
    "warn": "warn", "mw": "warn", "cases": "warn", "casefind": "warn", "purge": "purge", "nickname": "nickname",
    "role": "role",
}
PERMISSIONS = {
    "ban": "ban_members", "kick": "kick_members", "timeout": "moderate_members", "warn": "manage_messages",
    "purge": "manage_messages", "nickname": "manage_nicknames", "role": "manage_roles",
}
STOPPED = ("You've reached the server's limit, so that wasn't done and your staff access has been stopped. "
           "Only the server owner can give it back.")
# Undoing something or looking something up never counts towards a limit.
UNCOUNTED = {"unban", "unmute", "timeoutlist", "cases", "casefind"}
MAX_GRANTS = 50
HOUR = 3600


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fake_permissions (
        guild INTEGER, kind TEXT, target INTEGER, actions TEXT NOT NULL, updated INTEGER NOT NULL,
        PRIMARY KEY(guild, kind, target)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS fake_permission_limits (
        guild INTEGER, action TEXT, count INTEGER NOT NULL, seconds INTEGER NOT NULL, hour INTEGER NOT NULL,
        PRIMARY KEY(guild, action)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS fake_permission_stops (
        guild INTEGER, member INTEGER, action TEXT NOT NULL, stopped INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def run(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        return work(db)


def load(root):
    def work(db):
        grants = {(guild, kind, target): frozenset(actions.split()) & ACTIONS.keys() for guild, kind, target, actions in
                  db.execute("SELECT guild,kind,target,actions FROM fake_permissions")}
        limits = {(guild, action): Limit(*rest) for guild, action, *rest in
                  db.execute("SELECT guild,action,count,seconds,hour FROM fake_permission_limits")}
        stops = {(guild, member) for guild, member in db.execute("SELECT guild,member FROM fake_permission_stops")}
        return grants, limits, stops
    return run(root, work)


def save_grant(root, guild, kind, target, actions):
    def work(db):
        if actions:
            db.execute("INSERT OR REPLACE INTO fake_permissions VALUES (?,?,?,?,?)",
                       (guild, kind, target, " ".join(sorted(actions)), int(time())))
        else:
            db.execute("DELETE FROM fake_permissions WHERE guild=? AND kind=? AND target=?", (guild, kind, target))
    run(root, work)


def save_limit(root, guild, action, limit):
    run(root, lambda db: db.execute("INSERT OR REPLACE INTO fake_permission_limits VALUES (?,?,?,?,?)",
                                    (guild, action, *limit)))


def save_stop(root, guild, member, action):
    def work(db):
        if action:
            db.execute("INSERT OR REPLACE INTO fake_permission_stops VALUES (?,?,?,?)", (guild, member, action, int(time())))
        else:
            db.execute("DELETE FROM fake_permission_stops WHERE guild=? AND member=?", (guild, member))
    run(root, work)


def forget_member(db, member):
    # A stop stays, like other moderation records, so erasing a profile can't undo it.
    prepare(db)
    db.execute("DELETE FROM fake_permissions WHERE kind='member' AND target=?", (member,))


def forget_guild(root, guild):
    def work(db):
        for table in ("fake_permissions", "fake_permission_limits", "fake_permission_stops"):
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))
    run(root, work)


def parse_actions(words):
    """Action names from what someone typed, such as "ban, kick" or "all"."""
    names = [word for word in " ".join(words).replace(",", " ").casefold().split()]
    if names == ["all"]:
        return frozenset(ACTIONS)
    unknown = [name for name in names if name not in ACTIONS]
    if unknown or not names:
        raise UsageError("Choose from: " + ", ".join(f"`{name}`" for name in ACTIONS) + ", or `all`.")
    return frozenset(names)


def make_limit(count, seconds, hour):
    if not 2 <= count <= 100:
        raise UsageError("Choose a limit from 2 to 100.")
    if not seconds or not 5 <= seconds <= HOUR:
        raise UsageError("Choose a time from 5 seconds to 1 hour, such as `15s` or `5m`.")
    if not count <= hour <= 500:
        raise UsageError("The hourly limit has to be at least the short limit, and 500 at most.")
    return Limit(count, seconds, hour)


def describe_limit(limit):
    return f"{limit.count} in {duration_label(limit.seconds)} · {limit.hour} an hour"


def target_problem(guild, target):
    """Why a role or member can't be given access, or None."""
    if isinstance(target, discord.Role) or hasattr(target, "managed"):
        if target.id == guild.id:
            return "@everyone can't have staff access. Choose another role."
        if target.managed:
            return "A bot or integration manages that role. Choose a role you created."
        return None
    if target.bot:
        return "Bots can't use Actualic's commands."
    if target.id == guild.owner_id:
        return "You own the server, so you already have every permission."
    return None


def root_name(command):
    """role for "role add" and "role remove" too, so a subcommand can't avoid the limit."""
    return (command.root_parent or command).name


def counted(command, args, message=None):
    """(action, what to count) for a command that counts towards a limit, or None.

    Bans and kicks count people, so trying someone again after a mistake is one. Everything else counts each
    use: five roles taken from one person is five."""
    name = root_name(command)
    if name not in COMMANDS or name in UNCOUNTED:
        return None
    given = list(args)
    first = given[0] if given else None
    if first is None:
        return None
    action = COMMANDS[name]
    if name == "mw":  # A severe warning bans, and the others time the member out.
        action = "ban" if str(given[1]).casefold() == "severe" else "timeout"
    person = str(getattr(first, "id", first)).strip("<@!>").casefold()
    return action, person, person if action in ("ban", "kick") else f"use {message}"


def logged_actions(entry):
    """(action, what to count) for each limited thing an audit log entry shows somebody doing in Discord."""
    kinds = discord.AuditLogAction
    target = getattr(entry.target, "id", None)
    if entry.action == kinds.ban:
        return [("ban", str(target))]
    if entry.action == kinds.kick:
        return [("kick", str(target))]
    if entry.action == kinds.message_bulk_delete:
        return [("purge", f"log {entry.id}")]
    if entry.action == kinds.role_delete:
        return [("role", f"log {entry.id}")]
    if entry.action == kinds.member_role_update:
        before = {role.id for role in getattr(entry.before, "roles", None) or ()}
        after = {role.id for role in getattr(entry.after, "roles", None) or ()}
        return [("role", f"log {entry.id} {role}") for role in sorted(before ^ after)]
    if entry.action == kinds.member_update and target != entry.user_id:
        found = []
        if getattr(entry.after, "timed_out_until", None) is not None:
            found.append(("timeout", f"log {entry.id}"))
        if hasattr(entry.after, "nick"):
            found.append(("nickname", f"log {entry.id}"))
        return found
    return []


class Panel(OwnedView):
    """The owner's setup panel."""

    def __init__(self, cog, ctx):
        super().__init__(ctx)
        self.cog, self.target, self.note = cog, None, None
        self.rebuild()

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if is_server_owner(self.ctx.guild, interaction.user):
            return True
        await interaction.response.send_message("Only the server owner can change these settings.", ephemeral=True)
        return False

    def rebuild(self):
        self.clear_items()
        guild = self.ctx.guild
        who = discord.ui.MentionableSelect(placeholder="Choose a role or member", row=0)
        who.callback = self.chose_target
        self.add_item(who)
        if self.target is not None:
            current = self.cog.grants.get(self.cog.key(guild, self.target), ())
            access = discord.ui.Select(placeholder="Choose what they can do", min_values=0, max_values=len(ACTIONS), row=1, options=[
                discord.SelectOption(label=action.label, value=name, description=action.commands, default=name in current)
                for name, action in ACTIONS.items()])
            access.callback = self.chose_access
            self.add_item(access)
        limits = discord.ui.Select(placeholder="Change a limit", row=2, options=[
            discord.SelectOption(label=action.label, value=name, description=describe_limit(self.cog.limit(guild.id, name)))
            for name, action in ACTIONS.items()])
        limits.callback = self.chose_limit
        self.add_item(limits)
        stopped = [member for server, member in self.cog.stops if server == guild.id][:25]
        if stopped:
            restore = discord.ui.Select(placeholder="Give access back to someone who was stopped", row=3, options=[
                discord.SelectOption(label=getattr(guild.get_member(member), "display_name", f"Member {member}")[:100],
                                     value=str(member)) for member in stopped])
            restore.callback = self.chose_restore
            self.add_item(restore)

    async def refresh(self, interaction, note):
        self.note = note
        self.rebuild()
        await interaction.response.edit_message(embed=self.cog.overview(self.ctx, note), view=self)

    async def chose_target(self, interaction):
        target = interaction.data["values"][0]
        guild = self.ctx.guild
        target = guild.get_role(int(target)) or guild.get_member(int(target))
        if target is None:
            return await self.refresh(interaction, "That role or member isn't in this server any more.")
        if problem := target_problem(guild, target):
            self.target = None
            return await self.refresh(interaction, problem)
        self.target = target
        await self.refresh(interaction, f"Now choose what {target.mention} can do. Choose nothing to remove their access.")

    async def chose_access(self, interaction):
        actions = frozenset(interaction.data.get("values", ())) & ACTIONS.keys()
        try:
            await self.cog.set_grant(self.ctx.guild, self.target, actions)
        except UsageError as error:
            return await self.refresh(interaction, str(error))
        await self.refresh(interaction, f"Saved. {self.target.mention} " + (
            "can use: " + ", ".join(ACTIONS[name].label.lower() for name in ACTIONS if name in actions) + "."
            if actions else "has no access."))

    async def chose_limit(self, interaction):
        await interaction.response.send_modal(LimitModal(self, interaction.data["values"][0]))

    async def chose_restore(self, interaction):
        member = int(interaction.data["values"][0])
        await self.cog.restore(self.ctx.guild.id, member)
        await self.refresh(interaction, f"<@{member}> can use their access again. This doesn't release them from quarantine.")


class LimitModal(discord.ui.Modal):
    def __init__(self, panel, action):
        super().__init__(title=f"Limit: {ACTIONS[action].label}"[:45], timeout=300)
        self.panel, self.action = panel, action
        now = panel.cog.limit(panel.ctx.guild.id, action)
        self.count = discord.ui.TextInput(label="Stop them at this many", default=str(now.count), max_length=3)
        self.seconds = discord.ui.TextInput(label="Within this time", default=duration_label(now.seconds), max_length=12)
        self.hour = discord.ui.TextInput(label="Stop them at this many in an hour", default=str(now.hour), max_length=3)
        for item in (self.count, self.seconds, self.hour):
            self.add_item(item)

    async def on_submit(self, interaction):
        guild = self.panel.ctx.guild
        if not is_server_owner(guild, interaction.user):
            await interaction.response.send_message("Only the server owner can change these settings.", ephemeral=True)
            return
        try:
            if not (self.count.value.isdecimal() and self.hour.value.isdecimal()):
                raise UsageError("Use whole numbers for the limits.")
            limit = make_limit(int(self.count.value), duration_seconds(self.seconds.value, maximum=HOUR), int(self.hour.value))
        except UsageError as error:
            return await self.panel.refresh(interaction, str(error))
        await self.panel.cog.set_limit(guild.id, self.action, limit)
        await self.panel.refresh(interaction, f"Saved. **{ACTIONS[self.action].label}** stops at {describe_limit(limit)}.")


class FakePermissions(commands.Cog, name="Fake permissions"):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.grants, self.limits, self.stops, self.used = {}, {}, set(), {}

    async def cog_load(self):
        self.grants, self.limits, self.stops = await asyncio.to_thread(load, self.root)
        # Commands find this through the bot. Without it, only real Discord permissions count.
        self.bot.fake_permissions = self
        self.bot.before_invoke(self.guard)

    async def cog_unload(self):
        self.bot.fake_permissions = None

    @staticmethod
    def key(guild, target):
        return guild.id, "role" if hasattr(target, "managed") else "member", target.id

    def limit(self, guild_id, action):
        return self.limits.get((guild_id, action), ACTIONS[action].limit)

    def granted(self, guild, member, action):
        """Whether the owner has given this member this access, and it hasn't been stopped."""
        return (guild.id, member.id) not in self.stops and self.was_given(guild, member, action)

    def was_given(self, guild, member, action):
        """Whether the owner gave them this access, even if it has since been stopped."""
        return action in self.grants.get((guild.id, "member", member.id), ()) or any(
            action in self.grants.get((guild.id, "role", role.id), ()) for role in member.roles)

    def role_ids(self, guild_id):
        return {target for guild, kind, target in self.grants if guild == guild_id and kind == "role"}

    async def set_grant(self, guild, target, actions):
        if actions and (problem := target_problem(guild, target)):
            raise UsageError(problem)
        key = self.key(guild, target)
        if actions and key not in self.grants and sum(1 for server, *_ in self.grants if server == guild.id) >= MAX_GRANTS:
            raise UsageError(f"Up to {MAX_GRANTS} roles and members can have access. Remove one first.")
        if not actions:
            self.grants.pop(key, None)  # Access ends even if saving fails.
        await asyncio.to_thread(save_grant, self.root, *key, actions)
        if actions:
            self.grants[key] = frozenset(actions)

    async def set_limit(self, guild_id, action, limit):
        await asyncio.to_thread(save_limit, self.root, guild_id, action, limit)
        self.limits[guild_id, action] = limit

    async def restore(self, guild_id, member_id):
        found = (guild_id, member_id) in self.stops
        await asyncio.to_thread(save_stop, self.root, guild_id, member_id, None)
        self.stops.discard((guild_id, member_id))
        for key in [key for key in self.used if key[:2] == (guild_id, member_id)]:
            del self.used[key]
        return found

    def reached(self, guild_id, member_id, action, target, now):
        """Count one action. True when it reaches a limit, so it must not happen.

        Nothing here waits, so commands sent together can't slip past."""
        limit = self.limit(guild_id, action)
        used = self.used.setdefault((guild_id, member_id, action), {})
        for old in [name for name, when in used.items() if now - when >= HOUR]:
            del used[old]
        used[target] = now
        return sum(1 for when in used.values() if now - when < limit.seconds) >= limit.count or len(used) >= limit.hour

    async def guard(self, ctx):
        """Runs before every command: counts what people with fake permissions do, and stops them at a limit."""
        guild, member = ctx.guild, ctx.author
        if guild is None or ctx.command is None or root_name(ctx.command) not in COMMANDS:
            return
        if (guild.id, member.id) in self.stops and not getattr(ctx.permissions, PERMISSIONS[COMMANDS[root_name(ctx.command)]]):
            # Commands sent together can pass their first check before the stop lands.
            raise UsageError(STOPPED)
        start = 2 if ctx.command.cog is not None else 1
        given = [*ctx.args[start:], *ctx.kwargs.values()]
        found = counted(ctx.command, given, ctx.message.id)
        if found is None or member.id == guild.owner_id:
            return
        action, person, target = found
        if person == str(member.id) or not self.was_given(guild, member, action):
            return
        if self.reached(guild.id, member.id, action, target, monotonic()):
            self.stops.add((guild.id, member.id))
            self.used.pop((guild.id, member.id, action), None)
            await self.stop_member(guild, member, action)
            raise UsageError(STOPPED)

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry):
        """Counts what people with access do in Discord itself, using a real permission they also have."""
        guild = entry.guild
        if entry.user_id in (None, guild.owner_id, self.bot.user and self.bot.user.id):
            return
        member = guild.get_member(entry.user_id)
        if member is None or member.bot or (discord.utils.utcnow() - entry.created_at).total_seconds() > 60:
            return
        tripped = None
        for action, target in logged_actions(entry):
            if self.was_given(guild, member, action) and self.reached(guild.id, member.id, action, target, monotonic()):
                tripped = action
        if tripped:
            self.stops.add((guild.id, member.id))
            self.used.pop((guild.id, member.id, tripped), None)
            await self.stop_member(guild, member, tripped, blocked=False)

    def real_permissions(self, guild):
        """Roles and members with access whose real Discord permissions let them skip Actualic."""
        found = []
        for (server, kind, target), actions in self.grants.items():
            item = None if server != guild.id else guild.get_role(target) if kind == "role" else guild.get_member(target)
            if item is None:
                continue
            real = item.permissions if kind == "role" else item.guild_permissions
            if real.administrator or any(getattr(real, PERMISSIONS[action]) for action in actions):
                found.append(f"<@&{target}>" if kind == "role" else f"<@{target}>")
        return found

    async def stop_member(self, guild, member, action, *, blocked=True):
        """Save the stop, quarantine them and tell the owner. Their access has already ended."""
        from security.auto_actions import punish

        try:
            await asyncio.to_thread(save_stop, self.root, guild.id, member.id, action)
        except (sqlite3.Error, OSError, RuntimeError):
            log.warning("A fake permission stop couldn't be saved; it lasts until the next restart.")
        label = ACTIONS[action].label
        limit = describe_limit(self.limit(guild.id, action))
        outcome = await punish(self.bot, guild, member.id, "quarantine", f"Reached the fake permission limit for: {label}",
                               source="fake permissions", owner_rule=True)
        text = (f"{member.mention} reached the limit for **{label.lower()}** ({limit}). "
                + ("The last one was blocked and their access has been stopped." if blocked else
                   "They did it in Discord itself, so Actualic couldn't block it. Their access has been stopped.")
                + f"\n\n**Quarantine** · {outcome}\n**Give access back** · "
                f"`fakepermissions restore {member.id}`")
        protection = getattr(self.bot, "protection", None)
        try:
            if protection is not None and protection.config(guild.id).get("alert_channel"):
                await protection.alert(guild, "Fake permission limit reached", text, key=("fake-permissions", member.id),
                                       incident_context={"actor": member.id})
                return
            owner = guild.get_member(guild.owner_id)
            if owner is not None:
                await owner.send(embed=card(f"Limit reached in {safe(guild.name, 80)}", text, colour=theme.SECURITY))
        except (discord.HTTPException, OSError, RuntimeError, TimeoutError):
            log.warning("Couldn't tell the server owner about a fake permission limit.")

    def overview(self, ctx, note=None):
        guild = ctx.guild
        embed = card("Fake permissions", "Let people moderate through Actualic without giving them the real Discord permission. "
                     "If someone reaches a limit, Actualic blocks the action, stops their access and quarantines them.",
                     colour=theme.SECURITY)
        if note:
            field(embed, "Update", note, inline=False)
        lines = []
        for (server, kind, target), actions in sorted(self.grants.items(), key=lambda item: item[0][1:], reverse=True):
            if server == guild.id:
                names = ", ".join(ACTIONS[name].label.lower() for name in ACTIONS if name in actions)
                lines.append((f"<@&{target}>" if kind == "role" else f"<@{target}>") + f" · {names}")
        shown = lines[:10] + ([f"And {len(lines) - 10} more."] if len(lines) > 10 else [])
        field(embed, "Who has access", "\n".join(shown) or "Nobody yet. Choose a role or member below.", inline=False)
        field(embed, "Limits", "\n".join(f"**{action.label}** · {describe_limit(self.limit(guild.id, name))}"
                                         for name, action in ACTIONS.items()), inline=False)
        if real := self.real_permissions(guild):
            field(embed, "Also have the real permission", ", ".join(real[:10]) + "\nThey can act in Discord without Actualic. "
                  "It still counts and they're still quarantined, but only after the fact. Remove the real permission "
                  "so Actualic can block it.", inline=False)
        stopped = [f"<@{member}>" for server, member in self.stops if server == guild.id]
        if stopped:
            field(embed, "Stopped", ", ".join(stopped[:20]), inline=False)
        embed.set_footer(text="Server owner only · Through Actualic, they can only act on members below their own highest role")
        return embed

    @commands.group(name="fakepermissions", aliases=["fakeperms", "fakeperm"], invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def fakepermissions(self, ctx):
        """Let a role or member moderate through Actualic, with limits. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        view = Panel(self, ctx)
        view.message = await ctx.send(embed=self.overview(ctx), view=view, allowed_mentions=discord.AllowedMentions.none())

    async def reply(self, ctx, title, text, colour=theme.SUCCESS):
        await ctx.send(embed=card(title, text, colour=colour), allowed_mentions=discord.AllowedMentions.none())

    @fakepermissions.command(name="give", aliases=["add"])
    @commands.guild_only()
    async def give(self, ctx, target: discord.Role | discord.Member, *actions: str):
        """Give a role or member access, such as ban and kick, or all. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        both = parse_actions(actions) | self.grants.get(self.key(ctx.guild, target), frozenset())
        await self.set_grant(ctx.guild, target, both)
        await self.reply(ctx, "Access given", f"{target.mention} can use: "
                         + ", ".join(ACTIONS[name].label.lower() for name in ACTIONS if name in both) + ".")

    @fakepermissions.command(name="remove", aliases=["take"])
    @commands.guild_only()
    async def remove(self, ctx, target: discord.Role | discord.Member, *actions: str):
        """Take access away, or all of it if you don't say which. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        left = self.grants.get(self.key(ctx.guild, target), frozenset()) - parse_actions(actions or ("all",))
        await self.set_grant(ctx.guild, target, left)
        await self.reply(ctx, "Access removed", f"{target.mention} " + (
            "can still use: " + ", ".join(ACTIONS[name].label.lower() for name in ACTIONS if name in left) + "."
            if left else "has no access."), theme.NEUTRAL)

    @fakepermissions.command(name="limit")
    @commands.guild_only()
    async def limit_command(self, ctx, action: str, count: int, duration: str, hour: int = None):
        """Choose how many of something is too many, and how many in an hour. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        (name, *more) = parse_actions((action,))
        if more:
            raise UsageError("Choose one action at a time.")
        hour = max(count, self.limit(ctx.guild.id, name).hour) if hour is None else hour
        limit = make_limit(count, duration_seconds(duration, maximum=HOUR), hour)
        await self.set_limit(ctx.guild.id, name, limit)
        await self.reply(ctx, "Limit saved", f"**{ACTIONS[name].label}** stops at {describe_limit(limit)}.")

    @fakepermissions.command(name="restore")
    @commands.guild_only()
    async def restore_command(self, ctx, member: MemberReference):
        """Give access back to someone who reached a limit. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        if await self.restore(ctx.guild.id, member.id):
            await self.reply(ctx, "Access restored", f"{member.mention} can use their access again. If they're in "
                             f"quarantine, release them with `{ctx.clean_prefix}quarantine release`.")
        else:
            await self.reply(ctx, "Nothing to restore", f"{member.mention}'s access hasn't been stopped.", theme.NEUTRAL)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        if self.grants.pop((role.guild.id, "role", role.id), None):
            await asyncio.to_thread(save_grant, self.root, role.guild.id, "role", role.id, ())

    @commands.Cog.listener()
    async def on_member_remove(self, member):
        if self.grants.pop((member.guild.id, "member", member.id), None):
            await asyncio.to_thread(save_grant, self.root, member.guild.id, "member", member.id, ())

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.grants = {key: value for key, value in self.grants.items() if key[0] != guild.id}
        self.limits = {key: value for key, value in self.limits.items() if key[0] != guild.id}
        self.stops = {key for key in self.stops if key[0] != guild.id}
        self.used = {key: value for key, value in self.used.items() if key[0] != guild.id}


MODULE = Module(
    name="fake-permissions",
    title="Fake permissions",
    summary="Let people moderate through Actualic, with limits the server owner sets.",
    category="Staff & safety",
    cogs=(lambda ctx: FakePermissions(ctx.bot, ctx.runtime),),
    background=True,
    files=("moderation/fake_permissions.py",),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
