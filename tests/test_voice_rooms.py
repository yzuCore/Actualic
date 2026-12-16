"""Voice rooms that members create for themselves."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community import voice_rooms as vr
from community.settings import Community
from core.command_input import owner_settings_only
from core.command_ui import BriefUsageError


def role(rid, name="role"):
    item = Mock(spec=discord.Role)
    item.id, item.name = rid, name
    return item


class Place:
    """A voice channel or category with real permission overwrite semantics."""

    def __init__(self, cid, guild, category=None, overwrites=None):
        self.id, self.guild, self.category = cid, guild, category
        self.overwrites = dict(overwrites or {})
        self.members, self.user_limit, self.name = [], 0, f"room {cid}"
        self.edit = AsyncMock()
        self.delete = AsyncMock(side_effect=self.removed)
        self.mention = f"<#{cid}>"

    async def removed(self, **_):
        self.guild.channels.pop(self.id, None)

    def overwrites_for(self, target):
        allow, deny = self.overwrites.get(target, discord.PermissionOverwrite()).pair()
        return discord.PermissionOverwrite.from_pair(allow, deny)

    async def set_permissions(self, target, *, overwrite=discord.utils.MISSING, reason=None, **values):
        if overwrite is discord.utils.MISSING:
            overwrite = self.overwrites_for(target)
            overwrite.update(**values)
        if overwrite is None:
            self.overwrites.pop(target, None)
        else:
            self.overwrites[target] = overwrite

    def permissions_for(self, member):
        return discord.Permissions.all()


class Guild:
    def __init__(self):
        self.id, self.owner_id, self.unavailable = 10, 1, False
        self.default_role = role(10, "@everyone")
        self.me = Mock(id=999, bot=True)
        self.channels, self.member_map = {}, {}
        self.next_id = 500
        self.create_voice_channel = AsyncMock(side_effect=self.create)

    async def create(self, name, *, category=None, reason=None):
        self.next_id += 1
        room = Place(self.next_id, self, category, category.overwrites if category else None)
        room.name = name
        self.channels[room.id] = room
        return room

    def get_channel(self, cid):
        return self.channels.get(cid)

    def get_member(self, mid):
        return self.member_map.get(mid)


def member(guild, mid, *, moderator=False, bot=False):
    item = Mock(spec=discord.Member)
    item.id, item.bot, item.guild = mid, bot, guild
    item.display_name = item.name = f"member{mid}"
    item.mention = f"<@{mid}>"
    item.voice = None
    item.guild_permissions = discord.Permissions(move_members=moderator)
    item.move_to = AsyncMock()
    guild.member_map[mid] = item
    return item


def join(person, channel):
    if person.voice and person.voice.channel and person in person.voice.channel.members:
        person.voice.channel.members.remove(person)
    person.voice = NS(channel=channel) if channel else None
    if channel:
        channel.members.append(person)


class VoiceRoomTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.svc = Community(Path(self.tmp.name))
        self.cog = vr.VoiceRooms(NS(community=self.svc))
        self.guild = Guild()
        self.members_role = role(20, "Members")
        self.category = Place(100, self.guild, overwrites={
            self.guild.default_role: discord.PermissionOverwrite(connect=False),
            self.members_role: discord.PermissionOverwrite(connect=True, view_channel=True),
        })
        self.hub = Place(200, self.guild, self.category)
        self.guild.channels.update({100: self.category, 200: self.hub})
        self.svc.change(self.guild.id, voicerooms=dict(hub=200, template="{user}'s room"))
        self.svc.set_module(self.guild.id, "voicerooms", True)
        self.owner = member(self.guild, 2)
        self.guest = member(self.guild, 3)
        self.moderator = member(self.guild, 4, moderator=True)

    async def make_room(self, person=None):
        person = person or self.owner
        join(person, self.hub)
        person.move_to.side_effect = lambda channel, **_: join(person, channel)
        with patch.object(vr.VoiceRooms, "schedule_cleanup"):
            return await self.cog.create_room(person, self.hub)

    async def test_joining_the_hub_creates_an_owned_room_and_moves_the_member(self):
        room = await self.make_room()
        self.assertEqual(room.name, "member2's room")
        self.assertIs(room.category, self.category)
        self.assertEqual(self.cog.rooms(self.guild.id), {room.id: self.owner.id})
        self.owner.move_to.assert_awaited_once()
        self.assertIn(self.owner, room.members)
        # The owner gets access only, never channel-management permissions.
        owner_access = room.overwrites[self.owner]
        self.assertTrue(owner_access.connect and owner_access.view_channel)
        self.assertIsNone(owner_access.manage_channels)
        self.assertIsNone(owner_access.manage_roles)
        # Category permissions are inherited.
        self.assertIs(room.overwrites[self.guild.default_role].connect, False)

    async def test_module_off_cooldown_cap_and_existing_room(self):
        self.svc.set_module(self.guild.id, "voicerooms", False)
        self.assertIsNone(await self.make_room())
        self.svc.set_module(self.guild.id, "voicerooms", True)
        first = await self.make_room()
        # Rejoining the hub sends an owner back to their room instead of making another.
        self.cog.created.clear()
        self.assertIs(await self.make_room(), first)
        self.assertEqual(len(self.cog.rooms(self.guild.id)), 1)
        # A second room within the cooldown is refused.
        # Within the cooldown a member can't start another room.
        other = member(self.guild, 7)
        self.assertIsNotNone(await self.make_room(other))
        self.assertIsNone(await self.make_room(other))
        # The server cap holds.
        with patch.object(vr, "ROOM_CAP", len(self.cog.rooms(self.guild.id))):
            self.assertIsNone(await self.make_room(member(self.guild, 9)))

    async def test_only_the_owner_controls_the_room_and_moderators_are_protected(self):
        room = await self.make_room()
        join(self.guest, room)
        join(self.moderator, room)
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.guest, "lock")
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "disconnect", self.moderator)
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "block", self.owner)
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "transfer", member(self.guild, 30))
        # Someone outside any room gets a clear refusal (stale panel presses land here).
        outsider = member(self.guild, 31)
        with self.assertRaisesRegex(BriefUsageError, "Join your voice room"):
            self.cog.authorise(outsider, "lock")
        await self.cog.run(self.owner, "disconnect", self.guest)
        self.guest.move_to.assert_awaited_with(None, reason="Disconnected by the voice room owner")

    async def test_lock_and_hide_close_every_role_and_unlock_restores_the_category(self):
        room = await self.make_room()
        await self.cog.run(self.owner, "lock")
        self.assertIs(room.overwrites[self.guild.default_role].connect, False)
        # A role allow would otherwise beat the @everyone deny.
        self.assertIs(room.overwrites[self.members_role].connect, False)
        self.assertTrue(room.overwrites[self.owner].connect)
        await self.cog.run(self.owner, "unlock")
        self.assertIs(room.overwrites[self.members_role].connect, True)
        self.assertIs(room.overwrites[self.guild.default_role].connect, False)
        await self.cog.run(self.owner, "hide")
        self.assertIs(room.overwrites[self.members_role].view_channel, False)
        self.assertIs(room.overwrites[self.guild.default_role].view_channel, False)
        await self.cog.run(self.owner, "reveal")
        self.assertIs(room.overwrites[self.members_role].view_channel, True)
        self.assertIsNone(room.overwrites[self.guild.default_role].view_channel)
        await self.cog.run(self.owner, "permit", self.guest)
        self.assertTrue(room.overwrites[self.guest].connect)
        await self.cog.run(self.owner, "block", self.guest)
        self.assertIs(room.overwrites[self.guest].connect, False)

    async def test_claim_transfer_and_recheck_after_waiting(self):
        room = await self.make_room()
        join(self.guest, room)
        with self.assertRaisesRegex(BriefUsageError, "still here"):
            await self.cog.run(self.guest, "claim")
        await self.cog.run(self.owner, "transfer", self.guest)
        self.assertEqual(self.cog.rooms(self.guild.id)[room.id], self.guest.id)
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "lock")
        join(self.guest, None)
        await self.cog.run(self.owner, "claim")
        self.assertEqual(self.cog.rooms(self.guild.id)[room.id], self.owner.id)
        # Authority is checked again once the room lock is free.
        lock = self.cog.room_lock(room.id)
        await lock.acquire()
        pending = asyncio.create_task(self.cog.run(self.owner, "lock"))
        await asyncio.sleep(0)
        await self.cog.remember(self.guild.id, room.id, self.guest.id)
        lock.release()
        with self.assertRaisesRegex(BriefUsageError, "Only the room owner"):
            await pending

    async def test_rename_and_limit_validation_and_rate_limits(self):
        room = await self.make_room()
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "rename", "join discord.gg/abc")
        with self.assertRaises(BriefUsageError):
            await self.cog.run(self.owner, "limit", "120")
        await self.cog.run(self.owner, "limit", "5")
        room.edit.assert_awaited_with(user_limit=5, reason="Voice room limit")
        await self.cog.run(self.owner, "rename", "Study")
        await self.cog.run(self.owner, "rename", "Study 2")
        with self.assertRaisesRegex(BriefUsageError, "two renames"):
            await self.cog.run(self.owner, "rename", "Study 3")
        with patch.object(vr, "ACTION_WINDOW", (1, 20.0)):
            self.cog.presses.clear()
            await self.cog.run(self.owner, "info")
            with self.assertRaisesRegex(BriefUsageError, "Slow down"):
                await self.cog.run(self.owner, "info")
        with self.assertRaises(BriefUsageError):
            vr.clean_name("{server} room", template=True)
        self.assertEqual(vr.clean_name("  Late   night ", template=True), "Late night")

    async def test_empty_rooms_close_and_restart_reconciles(self):
        room = await self.make_room()
        await self.cog.cleanup(self.guild, room.id, grace=0)
        room.delete.assert_not_awaited()
        join(self.owner, None)
        await self.cog.cleanup(self.guild, room.id, grace=0)
        room.delete.assert_awaited_once()
        self.assertEqual(self.cog.rooms(self.guild.id), {})
        # After a restart, vanished rooms are forgotten and empty ones are closed.
        await self.cog.remember(self.guild.id, 4040, self.owner.id)
        second = await self.make_room(self.guest)
        join(self.guest, None)
        scheduled = []
        with patch.object(vr.VoiceRooms, "schedule_cleanup", lambda _, channel: scheduled.append(channel)):
            await self.cog.reconcile(self.guild)
        self.assertNotIn(4040, self.cog.rooms(self.guild.id))
        self.assertEqual(scheduled, [second])

    async def test_an_empty_room_discord_would_not_delete_is_tried_again(self):
        room = await self.make_room()
        join(self.owner, None)
        room.delete.side_effect = [discord.HTTPException(NS(status=503, reason="Unavailable"), "fixture"), None]
        with patch.object(vr, "CLEANUP_RETRIES", (0,)), self.assertLogs("community.voice_rooms", level="WARNING"):
            await self.cog.cleanup(self.guild, room.id, grace=0)
        self.assertEqual(room.delete.await_count, 2)
        self.assertEqual(self.cog.rooms(self.guild.id), {})

    async def test_a_room_that_could_not_be_saved_is_not_left_behind(self):
        with patch.object(self.cog, "remember", AsyncMock(side_effect=OSError())), self.assertRaises(OSError):
            await self.make_room()
        self.assertEqual(set(self.guild.channels), {100, 200})

    async def test_panel_is_persistent_and_never_falls_back_to_standard_emoji(self):
        with patch.object(vr.icons, "_active", {}):
            view = vr.PanelView(self.cog)
        self.assertIsNone(view.timeout)
        ids = [item.custom_id for item in view.children]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertTrue(all(i.startswith("actualic:voice:") for i in ids))
        for item in view.children:
            self.assertTrue(item.label)
            self.assertIsNone(item.emoji)
        self.assertLessEqual(max(item.row for item in view.children), 4)
        # Every emoji the panel uses is an Actualic application emoji name.
        for _, emoji, _, _ in vr.PANEL.values():
            self.assertRegex(emoji, r"^(?:mod|voice|reply)_[a-z]+$")
        # A press from someone outside a room gets a private refusal and changes nothing.
        outsider = member(self.guild, 40)
        interaction = NS(user=outsider, response=NS(is_done=lambda: False, send_message=AsyncMock()))
        await view.press(interaction, "lock")
        args, kwargs = interaction.response.send_message.await_args
        self.assertTrue(kwargs["ephemeral"])
        self.assertIn("Join your voice room", args[0])

    def test_setup_commands_are_owner_settings(self):
        group = vr.VoiceRooms.voice
        names = {c.qualified_name: c for c in group.walk_commands()}
        for name in ("voice setup", "voice template", "voice disable"):
            self.assertTrue(owner_settings_only(names[name]), name)
        for name in ("voice lock", "voice claim", "voice rename"):
            self.assertFalse(owner_settings_only(names[name]), name)

    async def test_setup_uses_the_controls_channels_category_unless_one_is_named(self):
        self.svc.change(self.guild.id, voicerooms={})
        owner = member(self.guild, self.guild.owner_id)
        self.guild.fetch_member = AsyncMock(return_value=owner)
        panel = Place(300, self.guild, self.category)
        panel.send = AsyncMock(return_value=NS(id=900))
        self.guild.channels[300] = panel
        ctx = NS(guild=self.guild, author=owner, clean_prefix="?", send=AsyncMock())
        setup = vr.VoiceRooms.setup_rooms.callback
        # ?voice setup #controls
        await setup(self.cog, ctx, panel)
        hub = self.guild.create_voice_channel.await_args
        self.assertEqual(hub.args[0], "Join to create")
        self.assertIs(hub.kwargs["category"], self.category)
        # ?voice setup #controls Voice channels  (a different category, no quotes needed)
        other = Place(101, self.guild)
        self.guild.channels[101] = other
        with patch.object(vr.discord, "VoiceChannel", Place):  # The fake hub counts as a voice channel.
            await setup(self.cog, ctx, panel, category=other)
        made = self.guild.channels[self.cog.config(self.guild.id)["hub"]]
        made.edit.assert_awaited_with(category=other, reason="Voice rooms setup")
        # A controls channel outside any category needs one named.
        loose = Place(301, self.guild)
        with self.assertRaisesRegex(BriefUsageError, "isn't in a category"):
            await setup(self.cog, ctx, loose)
        params = list(vr.VoiceRooms.setup_rooms.clean_params.values())
        self.assertEqual([p.name for p in params], ["panel", "category"])
        self.assertEqual(params[1].kind, params[1].KEYWORD_ONLY)  # Takes the rest of the line.


if __name__ == "__main__":
    unittest.main()
