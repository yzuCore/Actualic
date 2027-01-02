import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from security import action_notices, auto_actions
from security.action_notices import UndoButton, post
from security.auto_actions import punish
from tests.test_auto_actions import guild, member


def channel(g, can_send=True):
    return NS(guild=g, send=AsyncMock(), permissions_for=lambda me: NS(send_messages=can_send))


def staff(g, *, admin=False, moderate=False, uid=50):
    return NS(id=uid, guild=g, mention=f"<@{uid}>",
              guild_permissions=NS(administrator=admin, moderate_members=moderate, ban_members=admin))


def interaction(g, user):
    return NS(guild=g, channel=channel(g), user=user, client=Mock(), message=NS(edit=AsyncMock()),
              response=NS(send_message=AsyncMock(), defer=AsyncMock()), followup=NS(send=AsyncMock()))


class NoticeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        for target, name in ((auto_actions, "RUNTIME"),):
            p = patch.object(target, name, Path(tmp.name))
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(auto_actions, "confirm_intent")
        p.start()
        self.addCleanup(p.stop)
        self.bot = Mock()
        self.bot.protection.exempt.return_value = False
        self.bot.protection.staff_channel.return_value = None

    async def test_the_chat_gets_a_line_that_removes_itself_and_staff_get_the_buttons(self):
        g = guild(member(display_name="John *Scamsalot*"))
        room, staff_room = channel(g), channel(g)
        room.id = 5
        self.bot.protection.staff_channel.return_value = staff_room
        await punish(self.bot, g, 11, "timeout", "Scam link", channel=room, label="Scam link")
        self.assertIn("Automod: **Scam link** · muted John \\*Scamsalot\\*", room.send.await_args.args[0])
        self.assertEqual(room.send.await_args.kwargs["delete_after"], 10)
        self.assertNotIn("view", room.send.await_args.kwargs)
        kept = staff_room.send.await_args.kwargs
        self.assertIn("<#5>", kept["embed"].description)
        self.assertEqual(kept["view"].children[0].item.label, "Unmute")
        self.assertNotIn("delete_after", kept)

    async def test_the_buttons_stay_in_the_chat_when_staff_cant_be_told(self):
        g = guild(member())
        for staff_room in (None, channel(g, can_send=False)):
            room = channel(g)
            room.id = 5
            await post(room, 11, "timeout", "Spam", staff=staff_room)
            room.send.assert_awaited_once()
            self.assertIn("view", room.send.await_args.kwargs)

    async def test_kicks_and_bans_are_said_in_the_chat_too(self):
        for action, word in (("kick", "kicked"), ("ban", "banned")):
            g = guild(member(display_name="John"))
            room = channel(g)
            await punish(self.bot, g, 11, action, "Scam link", channel=room, label="Scam link")
            self.assertIn(f"{word} John", room.send.await_args.args[0])
            self.assertEqual(room.send.await_args.kwargs["delete_after"], 10)

    async def test_a_name_that_is_a_link_is_not_repeated(self):
        room = channel(guild(member()))
        for name in ("free at discord.gg/abc", "https://bad.example", "nitro.com"):
            await action_notices.note(room, 11, "ban", "Honeypot", name=name)
            self.assertTrue(room.send.await_args.args[0].endswith("banned a member"))
        await action_notices.note(room, 11, "ban", "Honeypot", name="J.Smith")
        self.assertTrue(room.send.await_args.args[0].endswith("J.Smith"))

    async def test_an_automatic_mute_is_noted_in_the_channel_with_an_undo(self):
        g = guild(member())
        room = channel(g)
        self.assertEqual(await punish(self.bot, g, 11, "timeout", "Image scan: nsfw", seconds=60,
                                      channel=room, label="NSFW image"), "Timed out")
        sent = room.send.await_args.kwargs
        self.assertIn("<@11> was muted: **NSFW image**", sent["embed"].description)
        self.assertEqual(sent["allowed_mentions"].users, False)
        button = sent["view"].children[0].item
        self.assertEqual((button.label, button.custom_id), ("Unmute", "actualic:undo:timeout:11"))

    async def test_a_quarantine_is_noted_and_without_a_label_nothing_is_posted(self):
        g = guild(member())
        room = channel(g)
        self.bot.protection.quarantine.apply = AsyncMock(return_value="Quarantined")
        self.bot.protection.quarantine.active.return_value = {"status": "active", "room_id": 222}
        await punish(self.bot, g, 11, "quarantine", "Scam link", channel=room, label="Scam link")
        self.assertIn("**Reason** · Scam link", room.send.await_args.kwargs["embed"].description)
        self.assertEqual([button.item.label for button in room.send.await_args.kwargs["view"].children],
                         ["Release", "Ban"])
        room.send.reset_mock()
        await punish(self.bot, g, 11, "kick", "Scam link", channel=room)
        await punish(self.bot, g, 11, "timeout", "r", channel=room)
        room.send.assert_not_awaited()

    async def test_nothing_is_posted_where_actualic_cant_talk(self):
        room = channel(guild(member()), can_send=False)
        await post(room, 11, "timeout", "Blocked word")
        room.send.assert_not_awaited()

    async def test_the_button_works_from_its_saved_id_after_a_restart(self):
        match = re.fullmatch(UndoButton.__discord_ui_compiled_template__, "actualic:undo:quarantine:123")
        button = await UndoButton.from_custom_id(None, None, match)
        self.assertEqual((button.action, button.user_id), ("quarantine", 123))

    async def test_members_without_permission_cant_undo(self):
        g = guild(member())
        for action, user in (("timeout", staff(g)), ("quarantine", staff(g, moderate=True))):
            event = interaction(g, user)
            await UndoButton(action, 11).callback(event)
            self.assertIn("Only", event.response.send_message.await_args.args[0])
            event.message.edit.assert_not_awaited()

    async def test_a_moderator_can_unmute(self):
        target = member(is_timed_out=lambda: True)
        g = guild(target)
        event = interaction(g, staff(g, moderate=True))
        await UndoButton("timeout", 11).callback(event)
        target.timeout.assert_awaited_once()
        self.assertIsNone(target.timeout.await_args.args[0])
        self.assertIn("<@11> was unmuted by <@50>", event.message.edit.await_args.kwargs["embed"].description)
        self.assertIsNone(event.message.edit.await_args.kwargs["view"])

    async def test_an_administrator_can_unquarantine(self):
        g = guild(member())
        event = interaction(g, staff(g, admin=True))
        quarantine = event.client.protection.quarantine
        quarantine.active.return_value = {"status": "active", "room_id": 222}
        quarantine.release = AsyncMock(return_value="Quarantine released.")
        await UndoButton("quarantine", 11, 222).callback(event)
        ctx, member_id = quarantine.release.await_args.args
        self.assertEqual((ctx.author.id, member_id), (50, 11))
        self.assertEqual(quarantine.release.await_args.kwargs, {"expected_room": 222, "reviewed": True})
        self.assertIn("released from quarantine by <@50>", event.message.edit.await_args.kwargs["embed"].description)

    async def test_ban_requires_permission_and_a_current_quarantine(self):
        g = guild(member())
        event = interaction(g, staff(g))
        control = UndoButton("ban", 11, 222)
        await control.callback(event)
        self.assertIn("Ban Members", event.response.send_message.await_args.args[0])
        event.user = staff(g, admin=True)
        quarantine = event.client.protection.quarantine
        quarantine.active.return_value = {"status": "active", "room_id": 223}
        await control.callback(event)
        self.assertIn("quarantine has changed", event.response.send_message.await_args.args[0])
        quarantine.active.return_value = {"status": "active", "room_id": 222}
        await control.callback(event)
        reply = event.response.send_message.await_args.kwargs
        self.assertTrue(reply["ephemeral"])
        self.assertEqual([button.label for button in reply["view"].children], ["Confirm ban", "Cancel"])
        g.fetch_member.assert_not_awaited()

    async def test_confirmed_ban_uses_journal_and_keeps_the_quarantine_record(self):
        import asyncio

        target = member()
        g = guild(target)
        actor = staff(g, admin=True)
        from moderation.commands import ban

        actor.top_role = 4
        g.fetch_member.side_effect = lambda uid: actor if uid == actor.id else target
        event = interaction(g, actor)
        quarantine = event.client.protection.quarantine
        quarantine.guard, quarantine.running = asyncio.Lock(), set()
        quarantine.banned = AsyncMock()
        record = {"status": "active", "room_id": 222}
        quarantine.active.return_value = record
        event.client.feature_state.maintenance_check = AsyncMock(return_value=True)
        event.client.get_command.return_value = ban.copy()
        event.client.can_run = AsyncMock(return_value=True)
        event.channel.permissions_for = lambda member: member.guild_permissions
        await UndoButton("ban", 11, 222).callback(event)
        view = event.response.send_message.await_args.kwargs["view"]

        async def journal(ctx, target, label, reason, operation, **kwargs):
            self.assertEqual((kwargs["action"], kwargs["counters"]), ("ban", ("bans",)))
            await operation("audit")

        with (
            patch("moderation.authorization.recheck_removal", new_callable=AsyncMock),
            patch("moderation.authorization.require_moderation_scope"),
            patch("moderation.commands.apply_recorded_action", side_effect=journal),
        ):
            await view.confirm.callback(event)
        g.ban.assert_awaited_once_with(target, reason="audit", delete_message_seconds=0)
        quarantine.banned.assert_awaited_once_with(g, 11, 50)
        quarantine.release.assert_not_called()
        self.assertEqual(quarantine.running, set())
        self.assertIsNone(event.message.edit.await_args.kwargs["view"])

    async def test_ban_rechecks_quarantine_at_dispatch(self):
        import asyncio

        g = guild(member())
        g.ban = AsyncMock()
        event = interaction(g, staff(g, admin=True))
        g.fetch_member.side_effect = lambda uid: event.user if uid == event.user.id else member()
        quarantine = event.client.protection.quarantine
        quarantine.guard, quarantine.running = asyncio.Lock(), set()
        quarantine.active.return_value = {"status": "active", "room_id": 222}
        event.client.feature_state.maintenance_check = AsyncMock(return_value=True)
        event.client.get_command.return_value.can_run = AsyncMock(return_value=True)
        await UndoButton("ban", 11, 222).callback(event)
        view = event.response.send_message.await_args.kwargs["view"]

        async def record(ctx, target, label, reason, operation, **kwargs):
            self.assertEqual((label, kwargs["action"]), ("Banned", "ban"))
            quarantine.active.return_value = {"status": "active", "room_id": 223}
            await operation("audit")

        with (
            patch("moderation.authorization.recheck_removal", new_callable=AsyncMock),
            patch("moderation.authorization.require_moderation_scope"),
            patch("moderation.commands.apply_recorded_action", side_effect=record),
        ):
            await view.confirm.callback(event)
        g.ban.assert_not_awaited()
        self.assertIn("quarantine has changed", event.followup.send.await_args.args[0])

    async def test_undo_says_when_it_was_already_lifted(self):
        g = guild(member())
        event = interaction(g, staff(g, moderate=True))
        await UndoButton("timeout", 11).callback(event)
        self.assertIn("not muted any more", event.followup.send.await_args.args[0])
        event.message.edit.assert_not_awaited()
