import asyncio
import logging
import re
from time import monotonic

import discord
from discord import app_commands
from discord.ext import commands

from community.settings import require_module_access
from core import application_emojis as icons
from core.access import problem
from core.command_input import CategoryReference, MemberReference, TextChannelReference
from core.command_ui import BriefUsageError, card, field, safe
from core.theme import COMMUNITY

MODULE = "voicerooms"
CONFIG = "voicerooms"
ROOMS = "voice_rooms"
DEFAULT_TEMPLATE = "{user}'s room"
ROOM_CAP = 50
CREATE_COOLDOWN = 10.0
RENAMES = (2, 600.0)
EMPTY_GRACE = 1.5
CLEANUP_RETRIES = (60, 600)
ACTION_WINDOW = (6, 20.0)
MAX_ACTIVE_CONTROLS = 4096
LINK = re.compile(r"(?:https?://|discord(?:app)?\.(?:gg|com/invite)|@everyone|@here)", re.I)
REQUIRED = ("view_channel", "connect", "manage_channels", "manage_roles", "move_members")
BOT_ALLOW = discord.PermissionOverwrite(
    view_channel=True, connect=True, manage_channels=True, move_members=True
)

PANEL = {
    "lock": ("Lock", "mod_lock", discord.ButtonStyle.secondary, 0, "only people you let in can join"),
    "unlock": ("Unlock", "mod_unlock", discord.ButtonStyle.secondary, 0, "anyone can join again"),
    "hide": ("Hide", "voice_hide", discord.ButtonStyle.secondary, 0, "take it off the channel list"),
    "reveal": ("Show", "voice_reveal", discord.ButtonStyle.secondary, 0, "put it back on the list"),
    "permit": ("Let in", "voice_permit", discord.ButtonStyle.success, 1, "give someone a way in, even when it's locked"),
    "block": ("Block", "voice_block", discord.ButtonStyle.danger, 1, "keep someone out"),
    "disconnect": ("Disconnect", "mod_kick", discord.ButtonStyle.danger, 1, "remove someone from the call"),
    "transfer": ("Transfer", "voice_transfer", discord.ButtonStyle.secondary, 1, "make someone else the owner"),
    "rename": ("Rename", "voice_rename", discord.ButtonStyle.secondary, 2, "pick a new name"),
    "limit": ("Limit", "voice_limit", discord.ButtonStyle.secondary, 2, "cap how many can join"),
    "claim": ("Claim", "voice_claim", discord.ButtonStyle.secondary, 2, "take over when the owner has left"),
    "info": ("Info", "reply_info", discord.ButtonStyle.secondary, 2, "see who owns it and who can join"),
}
ROWS = ("The door", "People", "Your room")
CONTROLS = "voice-controls"


def clean_name(text, *, template=False):
    text = " ".join(str(text).split())
    limit = 100 if not template else 90
    if not 1 <= len(text) <= limit or LINK.search(text):
        raise BriefUsageError(f"Use 1–{limit} characters, without links, invites or mass mentions.")
    if template and any(token != "user" for token in re.findall(r"\{([^{}]*)\}", text)):
        raise BriefUsageError("The only variable a room name can use is {user}.")
    return text


def room_name(template, member):
    name = (template or DEFAULT_TEMPLATE).replace("{user}", member.display_name)
    return " ".join(name.split())[:100] or f"{member.name}'s room"


def is_moderator(member):
    permissions = member.guild_permissions
    return permissions.administrator or permissions.move_members or permissions.moderate_members


def missing_permissions(guild, place):
    permissions = place.permissions_for(guild.me)
    return [name.replace("_", " ") for name in REQUIRED if not getattr(permissions, name)]


async def controls_channel(guild, category, reason):
    return await guild.create_text_channel(
        CONTROLS, category=category, topic="Manage your voice room.", reason=reason, overwrites={
            guild.default_role: discord.PermissionOverwrite(send_messages=False),
            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                                  read_message_history=True)})


async def quieten(panel, card_id=None):
    guild = panel.guild
    everyone = panel.overwrites_for(guild.default_role)
    if everyone.send_messages is False:
        return ""
    if panel.name != CONTROLS and panel.last_message_id not in (None, card_id):
        return f" Members can still type in {panel.mention}, because it has messages in it."
    everyone.send_messages = False
    mine = panel.overwrites_for(guild.me)
    mine.update(view_channel=True, send_messages=True, embed_links=True)
    try:
        await panel.set_permissions(guild.me, overwrite=mine, reason="Voice rooms setup")
        await panel.set_permissions(guild.default_role, overwrite=everyone, reason="Voice rooms setup")
    except discord.HTTPException:
        return f" Members can still type in {panel.mention}: Actualic needs Manage Permissions there to stop that."
    return " Members can't type in there any more, so the controls stay at the top."


def gate_targets(room, category):
    roles = {room.guild.default_role}
    for overwrites in (room.overwrites, getattr(category, "overwrites", {}) or {}):
        roles.update(target for target in overwrites if isinstance(target, discord.Role))
    return roles


class RenameLimiter:
    def __init__(self, uses=RENAMES[0], window=RENAMES[1], clock=monotonic):
        self.uses, self.window, self.clock, self.history = uses, window, clock, {}

    def wait(self, channel_id):
        now = self.clock()
        recent = [t for t in self.history.get(channel_id, ()) if now - t < self.window]
        self.history[channel_id] = recent
        return 0 if len(recent) < self.uses else int(self.window - (now - recent[0])) + 1

    def use(self, channel_id):
        self.history.setdefault(channel_id, []).append(self.clock())


class VoiceRooms(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.logger = logging.getLogger(__name__)
        self.created = {}
        self.renames = RenameLimiter()
        self.guild_locks = {}
        self.room_locks = {}
        self.cleanups = {}
        self.presses = {}

    @property
    def service(self):
        return self.bot.community

    def config(self, guild_id):
        return self.service.config(guild_id).get(CONFIG, {})

    def rooms(self, guild_id):
        return {int(k): v for k, v in self.service.config(guild_id).get(ROOMS, {}).items()}

    def guild_lock(self, guild_id):
        return self.guild_locks.setdefault(guild_id, asyncio.Lock())

    def room_lock(self, channel_id):
        return self.room_locks.setdefault(channel_id, asyncio.Lock())

    async def remember(self, guild_id, channel_id, owner_id):
        await self.service.change_entries(guild_id, ROOMS, set_values={str(channel_id): owner_id})

    async def forget(self, guild_id, *channel_ids):
        await self.service.change_entries(guild_id, ROOMS, remove=[str(i) for i in channel_ids])
        for channel_id in channel_ids:
            self.room_locks.pop(channel_id, None)
            self.renames.history.pop(channel_id, None)

    async def cog_load(self):
        self.bot.add_view(PanelView(self))

    def current_room(self, member):
        guild = member.guild
        if not self.service.enabled(guild.id, MODULE) or not self.config(guild.id):
            raise BriefUsageError("Voice rooms are turned off in this server.")
        channel = getattr(getattr(member, "voice", None), "channel", None)
        if channel is None or channel.id not in self.rooms(guild.id):
            raise BriefUsageError("Join your voice room first, then try again.")
        return channel

    def authorise(self, member, action):
        room = self.current_room(member)
        owner_id = self.rooms(member.guild.id)[room.id]
        if action == "info":
            return room
        if action == "claim":
            if owner_id == member.id:
                raise BriefUsageError("You already own this room.")
            if any(m.id == owner_id for m in room.members):
                raise BriefUsageError("The owner is still here. Ask them to transfer the room.")
            return room
        if owner_id != member.id:
            raise BriefUsageError("Only the room owner can do that.")
        return room

    def check_target(self, room, owner, target, action):
        if target.bot or target.id == owner.id:
            raise BriefUsageError("Choose another member.")
        if action in {"block", "disconnect"} and is_moderator(target):
            raise BriefUsageError("Server moderators can't be blocked or disconnected from rooms.")
        if action in {"disconnect", "transfer"} and target not in room.members:
            raise BriefUsageError("That member isn't in your room.")

    def throttle(self, member):
        now = monotonic()
        key = (member.guild.id, member.id)
        if key not in self.presses and len(self.presses) >= MAX_ACTIVE_CONTROLS:
            self.presses = {
                actor: times for actor, times in self.presses.items()
                if now - times[-1] < ACTION_WINDOW[1]
            }
            if len(self.presses) >= MAX_ACTIVE_CONTROLS:
                raise BriefUsageError("Voice room controls are busy. Try again shortly.")
        recent = [t for t in self.presses.get(key, ()) if now - t < ACTION_WINDOW[1]]
        if len(recent) >= ACTION_WINDOW[0]:
            raise BriefUsageError("Slow down a little, then try again.")
        self.presses[key] = recent + [now]

    async def run(self, member, action, value=None):
        room = self.authorise(member, action)
        self.throttle(member)
        async with self.room_lock(room.id):
            member = room.guild.get_member(member.id) or member
            room = self.authorise(member, action)
            if room.guild.get_channel(room.id) is None:
                raise BriefUsageError("This room no longer exists.")
            return await getattr(self, f"do_{action}")(room, member, value)

    async def gate(self, room, permission, closed):
        category = room.category
        for role in gate_targets(room, category):
            original = getattr(category.overwrites_for(role), permission) if category else None
            value = False if closed else (original if role in getattr(category, "overwrites", {}) else None)
            current = room.overwrites_for(role)
            if getattr(current, permission) == value:
                continue
            setattr(current, permission, value)
            await room.set_permissions(role, overwrite=None if current.is_empty() else current,
                                       reason="Voice room setting")

    async def do_lock(self, room, member, _):
        await self.gate(room, "connect", True)
        return "Room locked. Only members you let in can join."

    async def do_unlock(self, room, member, _):
        await self.gate(room, "connect", False)
        return "Room unlocked."

    async def do_hide(self, room, member, _):
        await self.gate(room, "view_channel", True)
        return "Room hidden. Only members you let in can see it."

    async def do_reveal(self, room, member, _):
        await self.gate(room, "view_channel", False)
        return "Room visible again."

    async def do_rename(self, room, member, value):
        name = clean_name(value)
        wait = self.renames.wait(room.id)
        if wait:
            raise BriefUsageError(f"Discord allows two renames every ten minutes. Try again in {wait} seconds.")
        self.renames.use(room.id)
        await room.edit(name=name, reason="Voice room rename")
        return f"Room renamed to **{safe(name, 100)}**."

    async def do_limit(self, room, member, value):
        try:
            limit = int(str(value).strip())
        except ValueError:
            limit = -1
        if not 0 <= limit <= 99:
            raise BriefUsageError("Choose a limit from 0 to 99. 0 removes the limit.")
        await room.edit(user_limit=limit, reason="Voice room limit")
        return "Member limit removed." if limit == 0 else f"Member limit set to {limit}."

    async def do_permit(self, room, member, target):
        self.check_target(room, member, target, "permit")
        await room.set_permissions(target, view_channel=True, connect=True, reason="Voice room access")
        return f"{target.mention} can now see and join your room."

    async def do_block(self, room, member, target):
        self.check_target(room, member, target, "block")
        await room.set_permissions(target, view_channel=False, connect=False, reason="Voice room block")
        if target in room.members:
            await target.move_to(None, reason="Blocked from a voice room")
        return f"{target.mention} is blocked from your room."

    async def do_disconnect(self, room, member, target):
        self.check_target(room, member, target, "disconnect")
        await target.move_to(None, reason="Disconnected by the voice room owner")
        return f"{target.mention} was disconnected."

    async def do_claim(self, room, member, _):
        await self.hand_over(room, member)
        return "You now own this room."

    async def do_transfer(self, room, member, target):
        self.check_target(room, member, target, "transfer")
        await self.hand_over(room, target)
        return f"{target.mention} now owns this room."

    async def hand_over(self, room, new_owner):
        previous = self.rooms(room.guild.id).get(room.id)
        await room.set_permissions(new_owner, view_channel=True, connect=True, reason="Voice room owner")
        await self.remember(room.guild.id, room.id, new_owner.id)
        old = room.guild.get_member(previous) if previous else None
        if old is not None and old.id != new_owner.id:
            overwrite = room.overwrites_for(old)
            if overwrite.view_channel and overwrite.connect:
                await room.set_permissions(old, overwrite=None, reason="Voice room owner changed")

    async def do_info(self, room, member, _):
        owner_id = self.rooms(room.guild.id).get(room.id)
        everyone = room.overwrites_for(room.guild.default_role)
        embed = card("Voice room", ctx=None, colour=COMMUNITY)
        embed.description = icons.prefix("voice_room", room.mention)
        field(embed, "Owner", f"<@{owner_id}>" if owner_id else "Unknown")
        field(embed, "Members", f"{len(room.members)}" + (f" of {room.user_limit}" if room.user_limit else ""))
        field(embed, "Access", ", ".join(filter(None, (
            "locked" if everyone.connect is False else "open",
            "hidden" if everyone.view_channel is False else "visible",
        ))))
        return embed

    @commands.Cog.listener()
    async def on_voice_state_update(self, member, before, after):
        if member.bot or before.channel == after.channel:
            return
        guild = member.guild
        rooms = self.rooms(guild.id)
        if before.channel is not None and before.channel.id in rooms:
            self.schedule_cleanup(before.channel)
        hub = self.config(guild.id).get("hub")
        if after.channel is not None and after.channel.id == hub:
            try:
                await self.create_room(member, after.channel)
            except (discord.HTTPException, OSError, RuntimeError):
                self.logger.warning("Voice room creation failed in guild %s.", guild.id)

    async def create_room(self, member, hub):
        guild = member.guild
        if not self.service.enabled(guild.id, MODULE):
            return None
        now = monotonic()
        key = (guild.id, member.id)
        if now - self.created.get(key, -CREATE_COOLDOWN) < CREATE_COOLDOWN:
            return None
        async with self.guild_lock(guild.id):
            cfg = self.config(guild.id)
            category = hub.category
            if cfg.get("hub") != hub.id or category is None or missing_permissions(guild, category):
                return None
            rooms = self.rooms(guild.id)
            if len(rooms) >= ROOM_CAP:
                return None
            if member.voice is None or member.voice.channel != hub:
                return None
            existing = next((guild.get_channel(cid) for cid, owner in rooms.items() if owner == member.id), None)
            if existing is not None and guild.get_channel(existing.id) is not None:
                await member.move_to(existing, reason="Back to their voice room")
                return existing
            self.created[key] = now
            room = await guild.create_voice_channel(
                room_name(cfg.get("template"), member), category=category,
                reason=f"Voice room for member {member.id}",
            )
            try:
                await self.remember(guild.id, room.id, member.id)
            except (OSError, RuntimeError):
                await room.delete(reason="Voice room could not be saved")
                raise
            try:
                await room.set_permissions(guild.me, overwrite=BOT_ALLOW, reason="Voice room upkeep")
                await room.set_permissions(member, view_channel=True, connect=True, reason="Voice room owner")
            except discord.HTTPException:
                self.schedule_cleanup(room)
                raise
        try:
            await member.move_to(room, reason="Created their voice room")
        except discord.HTTPException:
            pass
        self.schedule_cleanup(room)
        return room

    def schedule_cleanup(self, channel):
        task = self.cleanups.get(channel.id)
        if task is None or task.done():
            self.cleanups[channel.id] = asyncio.create_task(self.cleanup(channel.guild, channel.id))

    async def cleanup(self, guild, channel_id, grace=EMPTY_GRACE):
        for wait in (grace, *CLEANUP_RETRIES):
            await asyncio.sleep(wait)
            if await self.remove_if_empty(guild, channel_id):
                return

    async def remove_if_empty(self, guild, channel_id):
        async with self.room_lock(channel_id):
            channel = guild.get_channel(channel_id)
            if channel_id not in self.rooms(guild.id):
                return True
            if channel is None:
                await self.forget(guild.id, channel_id)
                return True
            if any(not m.bot for m in channel.members):
                return True
            try:
                await channel.delete(reason="Voice room empty")
            except discord.NotFound:
                pass
            except discord.HTTPException:
                self.logger.warning("Empty voice room could not be deleted in guild %s.", guild.id)
                return False
            await self.forget(guild.id, channel_id)
            return True

    async def reconcile(self, guild):
        if guild.unavailable:
            return
        for channel_id in list(self.rooms(guild.id)):
            channel = guild.get_channel(channel_id)
            if channel is None:
                await self.forget(guild.id, channel_id)
            elif not any(not m.bot for m in channel.members):
                self.schedule_cleanup(channel)

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            try:
                await self.reconcile(guild)
            except (OSError, RuntimeError):
                self.logger.warning("Voice rooms could not be checked in guild %s.", guild.id)

    @commands.Cog.listener()
    async def on_guild_available(self, guild):
        await self.reconcile(guild)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        guild = channel.guild
        if channel.id in self.rooms(guild.id):
            await self.forget(guild.id, channel.id)
        cfg = self.config(guild.id)
        if channel.id == cfg.get("hub"):
            await asyncio.to_thread(self.service.change, guild.id, **{CONFIG: dict(cfg, hub=None)})

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for channel_id in self.rooms(guild.id):
            self.room_locks.pop(channel_id, None)
        self.guild_locks.pop(guild.id, None)
        self.created = {k: v for k, v in self.created.items() if k[0] != guild.id}
        self.presses = {k: v for k, v in self.presses.items() if k[0] != guild.id}

    async def reply(self, ctx, result):
        if isinstance(result, discord.Embed):
            await ctx.send(embed=result, ephemeral=True)
        else:
            await ctx.send(icons.prefix("reply_success", result), ephemeral=True,
                           allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_group(name="voice", aliases=["vc"], invoke_without_command=True, fallback="info")
    @commands.guild_only()
    @commands.cooldown(4, 10, commands.BucketType.member)
    async def voice(self, ctx):
        """Show your voice room, or manage it with the subcommands."""
        await self.reply(ctx, await self.run(ctx.author, "info"))

    @voice.command(name="setup")
    @commands.guild_only()
    @app_commands.describe(panel="Where the room controls go. Leave it empty for a new read-only channel",
                           category="Where new rooms go. Leave it empty to use the same category")
    async def setup_rooms(
        self, ctx, panel: TextChannelReference = None, *, category: CategoryReference = None
    ):
        """Server owner: post the room controls in a channel you name, or in a new one members can't type in."""
        require_module_access(ctx.guild, ctx.author)
        guild = ctx.guild
        panel = panel or guild.get_channel(self.config(guild.id).get("panel_channel") or 0)
        if panel is None:
            return await self.set_up_new(ctx, category)
        category = category or panel.category
        if category is None:
            raise BriefUsageError(
                f"{panel.mention} isn't in a category. Name one for the rooms: "
                f"`{ctx.clean_prefix}voice setup {panel.mention} <category>`."
            )
        if category.guild != guild or panel.guild != guild:
            raise BriefUsageError("Choose a category and channel in this server.")
        missing = missing_permissions(guild, category)
        posting = panel.permissions_for(guild.me)
        if missing:
            raise BriefUsageError("Actualic needs these permissions in that category: " + ", ".join(missing) + ".")
        if not (posting.send_messages and posting.embed_links):
            raise BriefUsageError("Actualic needs Send Messages and Embed Links in the controls channel.")
        require_module_access(guild, await guild.fetch_member(ctx.author.id))
        note = await quieten(panel, self.config(guild.id).get("panel_message"))
        hub = await self.publish(guild, panel, category)
        await self.set_up_reply(ctx, hub, panel, note)

    async def set_up_reply(self, ctx, hub, panel, note=""):
        state = ("" if self.service.enabled(ctx.guild.id, MODULE) else
                 f" The module is off. Turn it on with `{ctx.clean_prefix}modules {MODULE} on`.")
        await ctx.send(icons.prefix("reply_success", f"Voice rooms are set up. Join {hub.mention} to make one. "
                                                     f"The controls are in {panel.mention}.{state}{note}"))

    async def set_up_new(self, ctx, category):
        guild = ctx.guild
        missing = (missing_permissions(guild, category) if category else
                   [name.replace("_", " ") for name in REQUIRED if not getattr(guild.me.guild_permissions, name)])
        if missing:
            raise BriefUsageError("Actualic needs these permissions: " + ", ".join(missing) + ".")
        require_module_access(guild, await guild.fetch_member(ctx.author.id))
        made = []
        try:
            if category is None:
                made.append(category := await guild.create_category("Voice rooms", reason="Voice rooms setup"))
            made.append(panel := await controls_channel(guild, category, "Voice rooms setup"))
            hub = await self.publish(guild, panel, category)
        except discord.HTTPException:
            for channel in reversed(made):
                try:
                    await channel.delete(reason="Voice rooms setup couldn't finish")
                except discord.HTTPException:
                    pass
            raise
        await self.set_up_reply(ctx, hub, panel)

    async def publish(self, guild, panel, category):
        async with self.guild_lock(guild.id):
            cfg = dict(self.config(guild.id))
            hub = guild.get_channel(cfg.get("hub") or 0)
            if isinstance(hub, discord.VoiceChannel):
                if hub.category != category:
                    await hub.edit(category=category, reason="Voice rooms setup")
            else:
                hub = await guild.create_voice_channel("Join to create", category=category,
                                                       reason="Voice rooms setup")
            message = await panel.send(embed=panel_embed(hub), view=PanelView(self))
            old = cfg.get("panel_channel"), cfg.get("panel_message")
            cfg.update(hub=hub.id, panel_channel=panel.id, panel_message=message.id)
            cfg.setdefault("template", DEFAULT_TEMPLATE)
            await asyncio.to_thread(self.service.change, guild.id, **{CONFIG: cfg})
        if all(old) and old[1] != message.id:
            previous = guild.get_channel(old[0])
            if previous is not None:
                try:
                    await previous.get_partial_message(old[1]).delete()
                except discord.HTTPException:
                    pass
        return hub

    @voice.command(name="template")
    @commands.guild_only()
    @app_commands.describe(name="Such as {user}'s room. {user} becomes the creator's name")
    async def template(self, ctx, *, name: str):
        """Server owner: set the name for new rooms. {user} is the creator's display name."""
        require_module_access(ctx.guild, ctx.author)
        name = clean_name(name, template=True)
        require_module_access(ctx.guild, await ctx.guild.fetch_member(ctx.author.id))
        cfg = self.config(ctx.guild.id)
        if not cfg:
            raise BriefUsageError(f"Set up voice rooms first with `{ctx.clean_prefix}voice setup`.")
        await asyncio.to_thread(self.service.change, ctx.guild.id, **{CONFIG: dict(cfg, template=name)})
        await ctx.send(icons.prefix("reply_success", f"New rooms will be called “{safe(name, 100)}”."))

    @voice.command(name="disable")
    @commands.guild_only()
    async def disable(self, ctx):
        """Server owner: remove the Join to create channel and controls. Existing rooms close when empty."""
        require_module_access(ctx.guild, ctx.author)
        guild = ctx.guild
        require_module_access(guild, await guild.fetch_member(ctx.author.id))
        async with self.guild_lock(guild.id):
            cfg = self.config(guild.id)
            await asyncio.to_thread(self.service.set_module, guild.id, MODULE, False)
            await asyncio.to_thread(self.service.change, guild.id, **{CONFIG: {}})
        for channel_id, message_id in ((cfg.get("hub"), None), (cfg.get("panel_channel"), cfg.get("panel_message"))):
            channel = guild.get_channel(channel_id or 0)
            try:
                if channel is not None and message_id:
                    await channel.get_partial_message(message_id).delete()
                elif channel is not None:
                    await channel.delete(reason="Voice rooms turned off")
            except discord.HTTPException:
                pass
        for channel_id in self.rooms(guild.id):
            channel = guild.get_channel(channel_id)
            if channel is not None:
                self.schedule_cleanup(channel)
        await ctx.send(icons.prefix("reply_success", "Voice rooms are off. Existing rooms close when they empty."))

    async def member_action(self, ctx, action, value=None):
        await self.reply(ctx, await self.run(ctx.author, action, value))

    @voice.command()
    @commands.guild_only()
    async def lock(self, ctx):
        """Only members you let in can join your room."""
        await self.member_action(ctx, "lock")

    @voice.command()
    @commands.guild_only()
    async def unlock(self, ctx):
        """Let anyone who can see your room join it."""
        await self.member_action(ctx, "unlock")

    @voice.command()
    @commands.guild_only()
    async def hide(self, ctx):
        """Hide your room from everyone you haven't let in."""
        await self.member_action(ctx, "hide")

    @voice.command()
    @commands.guild_only()
    async def reveal(self, ctx):
        """Make your room visible again."""
        await self.member_action(ctx, "reveal")

    @voice.command()
    @commands.guild_only()
    @app_commands.describe(name="Your room's new name")
    async def rename(self, ctx, *, name: str):
        """Rename your room. Discord allows two renames every ten minutes."""
        await self.member_action(ctx, "rename", name)

    @voice.command()
    @commands.guild_only()
    @app_commands.describe(count="Most members at once, up to 99. 0 is no limit")
    async def limit(self, ctx, count: commands.Range[int, 0, 99]):
        """Set how many members can join your room, from 0 (no limit) to 99."""
        await self.member_action(ctx, "limit", count)

    @voice.command(aliases=["allow"])
    @commands.guild_only()
    @app_commands.describe(member="Who to let in")
    async def permit(self, ctx, member: MemberReference):
        """Let a member see and join your room, even when it's locked or hidden."""
        await self.member_action(ctx, "permit", member)

    @voice.command()
    @commands.guild_only()
    @app_commands.describe(member="Who to keep out")
    async def block(self, ctx, member: MemberReference):
        """Stop a member seeing or joining your room, and disconnect them."""
        await self.member_action(ctx, "block", member)

    @voice.command(aliases=["kick"])
    @commands.guild_only()
    @app_commands.describe(member="Someone in your room")
    async def disconnect(self, ctx, member: MemberReference):
        """Disconnect a member from your room."""
        await self.member_action(ctx, "disconnect", member)

    @voice.command()
    @commands.guild_only()
    async def claim(self, ctx):
        """Take over a room whose owner has left."""
        await self.member_action(ctx, "claim")

    @voice.command()
    @commands.guild_only()
    @app_commands.describe(member="The new owner. They have to be in the room")
    async def transfer(self, ctx, member: MemberReference):
        """Give your room to another member in it."""
        await self.member_action(ctx, "transfer", member)


def panel_embed(hub):
    embed = card(
        "Your own voice room",
        f"Join {hub.mention} and Actualic makes you a room. Run it from here. It closes when everyone has left.",
        colour=COMMUNITY,
    )
    for row, heading in enumerate(ROWS):
        field(embed, heading, "\n".join(
            icons.prefix(emoji, f"**{label}** · {about}")
            for label, emoji, _, place, about in PANEL.values() if place == row), inline=False)
    picture = getattr(icons.icon("voice_room"), "url", None)
    if picture:
        embed.set_thumbnail(url=picture)
    embed.set_footer(text="Be in your room when you press a button")
    embed.timestamp = None
    return embed


class PanelView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog
        for action, (label, emoji, style, row, _) in PANEL.items():
            button = discord.ui.Button(label=label, emoji=icons.icon(emoji), style=style, row=row,
                                       custom_id=f"actualic:voice:{action}")
            button.callback = self.callback_for(action)
            self.add_item(button)

    def callback_for(self, action):
        async def callback(interaction):
            await self.press(interaction, action)
        return callback

    async def press(self, interaction, action):
        member = interaction.user
        if not isinstance(member, discord.Member):
            await interaction.response.send_message("Use these controls in a server.", ephemeral=True)
            return
        try:
            if reason := problem(self.cog.bot, member.guild, member, None, f"voice {action}"):
                raise BriefUsageError(reason)
            self.cog.authorise(member, action)
            if action == "rename":
                await interaction.response.send_modal(ValueModal(self.cog, "rename"))
                return
            if action == "limit":
                await interaction.response.send_modal(ValueModal(self.cog, "limit"))
                return
            if action in {"permit", "block", "disconnect", "transfer"}:
                await interaction.response.send_message(
                    f"Choose who to {PANEL[action][0].lower()}.", view=TargetView(self.cog, member, action),
                    ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            result = await self.cog.run(member, action)
            await send_result(interaction, result)
        except BriefUsageError as error:
            await send_error(interaction, str(error))
        except discord.HTTPException:
            await send_error(interaction, "Discord didn't accept that change. Try again shortly.")


async def send_result(interaction, result):
    kwargs = {"embed": result} if isinstance(result, discord.Embed) else {
        "content": icons.prefix("reply_success", result), "allowed_mentions": discord.AllowedMentions.none()}
    if interaction.response.is_done():
        await interaction.followup.send(ephemeral=True, **kwargs)
    else:
        await interaction.response.send_message(ephemeral=True, **kwargs)


async def send_error(interaction, text):
    text = icons.prefix("reply_error", text)
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


class ValueModal(discord.ui.Modal):
    def __init__(self, cog, action):
        super().__init__(title="Rename your room" if action == "rename" else "Set a member limit", timeout=120)
        self.cog, self.action = cog, action
        self.value = discord.ui.TextInput(
            label="New name" if action == "rename" else "Member limit (0 for none)",
            max_length=100 if action == "rename" else 2,
        )
        self.add_item(self.value)

    async def on_submit(self, interaction):
        try:
            await interaction.response.defer(ephemeral=True, thinking=True)
            await send_result(interaction, await self.cog.run(interaction.user, self.action, self.value.value))
        except BriefUsageError as error:
            await send_error(interaction, str(error))
        except discord.HTTPException:
            await send_error(interaction, "Discord didn't accept that change. Try again shortly.")


class TargetView(discord.ui.View):
    def __init__(self, cog, owner, action):
        super().__init__(timeout=60)
        self.cog, self.owner, self.action = cog, owner, action
        select = discord.ui.UserSelect(placeholder="Choose a member", min_values=1, max_values=1)
        select.callback = self.chosen
        self.select = select
        self.add_item(select)

    async def interaction_check(self, interaction):
        return interaction.user.id == self.owner.id

    async def chosen(self, interaction):
        target = self.select.values[0]
        if not isinstance(target, discord.Member):
            target = interaction.guild.get_member(target.id)
        try:
            if target is None:
                raise BriefUsageError("That member isn't in this server.")
            await interaction.response.defer(ephemeral=True, thinking=True)
            await send_result(interaction, await self.cog.run(interaction.user, self.action, target))
        except BriefUsageError as error:
            await send_error(interaction, str(error))
        except discord.HTTPException:
            await send_error(interaction, "Discord didn't accept that change. Try again shortly.")
        self.stop()
