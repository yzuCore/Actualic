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
              guild_permissions=NS(administrator=admin, moderate_members=moderate))


def interaction(g, user):
    return NS(guild=g, user=user, client=Mock(), message=NS(edit=AsyncMock()),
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
        self.bot.protection.quarantine.active.return_value = {"status": "active"}
        await punish(self.bot, g, 11, "quarantine", "Scam link", channel=room, label="Scam link")
        self.assertIn("was quarantined: **Scam link**", room.send.await_args.kwargs["embed"].description)
        self.assertEqual(room.send.await_args.kwargs["view"].children[0].item.label, "Unquarantine")
        room.send.reset_mock()
        await punish(self.bot, g, 11, "kick", "Scam link", channel=room, label="Scam link")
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
        quarantine.active.return_value = {"status": "active"}
        quarantine.release = AsyncMock(return_value="Quarantine released.")
        await UndoButton("quarantine", 11).callback(event)
        ctx, member_id = quarantine.release.await_args.args
        self.assertEqual((ctx.author.id, member_id), (50, 11))
        self.assertIn("unquarantined by <@50>", event.message.edit.await_args.kwargs["embed"].description)

    async def test_undo_says_when_it_was_already_lifted(self):
        g = guild(member())
        event = interaction(g, staff(g, moderate=True))
        await UndoButton("timeout", 11).callback(event)
        self.assertIn("not muted any more", event.followup.send.await_args.args[0])
        event.message.edit.assert_not_awaited()
