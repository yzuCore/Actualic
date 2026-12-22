"""Features must not do things nobody asked for, including to each other.

Turning on image checks once posted a notice in a rules channel, which made the sticky message there move.
These tests run features together, as they are in a real server.
"""
import ast
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community.server_setup import for_reading, welcome_channel
from core.command_ui import BriefUsageError
from moderation import sticky as sticky_module
from security import image_safety
from tests.fixtures import PROJECT, CommunityCase

# Every function that can make a channel or role, and who starts it. Adding one here is a decision:
# it must begin with a person asking for it, never with a join, a restart or a timer.
MAKERS = {
    "community/panels.py Panel.open_ticket": "a member presses Open ticket",
    "community/server_setup.py create_private_channel": "the owner confirms automatic setup",
    "community/server_setup.py read_only_channel": "the owner confirms automatic setup",
    "community/server_setup.py build_extra": "the owner confirms automatic setup",
    "community/voice_rooms.py VoiceRooms.create_room": "a member joins Join to create",
    "community/voice_rooms.py VoiceRooms.publish": "staff set up voice rooms",
    "security/honeypot_features.py Honeypot.configure": "staff run honeypot",
    "security/panic.py PanicService.announce_lockdown": "staff confirm panic",
    "security/quarantine_features.py QuarantineManager._apply": "someone is quarantined",
    "security/quarantine_features.py QuarantineManager.archive_room": "staff release or archive",
    "security/web_verification.py WebVerification.set_up_server": "the owner confirms verification setup",
    "moderation/archive_features.py ArchiveManager.run": "staff confirm an archive",
}
MAKING = {"create_text_channel", "create_voice_channel", "create_category", "create_category_channel", "create_role",
          "create_forum", "create_stage_channel"}


def callers(names):
    """Where shipped code calls any of these, as "file Class.function"."""
    found = set()
    for folder in ("community", "core", "lastfm", "moderation", "security", "utilities"):
        for path in (PROJECT / folder).rglob("*.py"):
            def walk(node, inside, place=path.relative_to(PROJECT).as_posix()):
                for child in ast.iter_child_nodes(node):
                    if isinstance(child, ast.Call):
                        name = getattr(child.func, "attr", getattr(child.func, "id", ""))
                        if name in names:
                            found.add(f"{place} {'.'.join(inside)}")
                    named = isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                    walk(child, [*inside, child.name] if named else inside, place)

            walk(ast.parse(path.read_text(encoding="utf-8")), [])
    return found


class NothingStartsByItselfTests(CommunityCase):
    def test_everything_that_makes_channels_or_roles_is_on_the_list(self):
        self.assertEqual(callers(MAKING), set(MAKERS))

    def test_protection_only_starts_from_the_owners_own_button(self):
        self.assertEqual(callers({"start_protection"}), {"community/onboarding.py StarterButton.callback"})
        self.assertEqual(callers({"apply_plan", "apply_extras"}), {"community/onboarding.py AutoSetupView.apply"})


class ImageNoticeTests(CommunityCase):
    """Image checks and a sticky message in the same server."""

    def setUp(self):
        super().setUp()
        self.sticky = sticky_module.install(self.bot)
        self.bot._connection.user = NS(id=1, bot=True)
        self.posted = self.bot.extra_events["on_message"][-1]
        public = {self.guild.default_role: discord.PermissionOverwrite(view_channel=True)}
        self.rules = self.guild.channel("rules", overwrites=public)
        self.general = self.guild.channel("general", overwrites=public)
        self.staff = self.guild.channel("staff")
        self.guild.rules_channel = self.guild.system_channel = self.rules
        self.guild.public_updates_channel = None
        self.guild.text_channels = [self.rules, self.general, self.staff]
        self.sent = []
        for number, channel in enumerate(self.guild.text_channels):
            channel.is_news.return_value = False
            channel.last_message_id = 10 + number
            channel.send = AsyncMock(side_effect=self.sender(channel))
            channel.get_partial_message = lambda number: NS(delete=AsyncMock())
        self.sticky.records[self.rules.id] = {"message": "Discord Guidelines", "message_id": 5, "guild_id": self.guild.id}
        self.svc.change(self.guild.id, **{image_safety.CONFIG: {
            "enabled": True, "review": self.staff.id, "channels": [self.general.id]}})
        self.cog = image_safety.ImageSafety(self.bot, NS(classify=Mock(), available=lambda: True))
        for name, value in (("QUIET", 0.01), ("LONGEST", 0.05)):
            patcher = patch.object(sticky_module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sender(self, channel):
        async def send(*args, **kwargs):
            """Discord tells Actualic about its own messages, so the sticky hears about this one."""
            self.sent.append(channel.name)
            channel.last_message_id += 100
            await self.posted(NS(id=channel.last_message_id, channel=channel, author=self.bot.user))
            return NS(id=channel.last_message_id)
        return send

    async def cover_server(self, **where):
        text = await self.cog.set_scope(self.guild, self.guild.owner_id, True, **where)
        while self.sticky.tasks:
            await asyncio.gather(*self.sticky.tasks)
            await asyncio.sleep(0)
        return text

    def scope(self):
        return self.cog.config(self.guild.id).get("scope")

    async def test_checking_the_server_leaves_the_rules_channel_and_its_sticky_alone(self):
        text = await self.cover_server(here=self.general)
        self.assertEqual(self.sent, ["general"])
        self.assertIn(self.general.mention, text)
        self.assertEqual(self.sticky.records[self.rules.id]["message_id"], 5)
        self.assertEqual(self.scope(), "server")

    async def test_it_asks_for_a_channel_instead_of_choosing_one(self):
        for here in (self.staff, self.rules, None):
            with self.subTest(here=getattr(here, "name", None)), self.assertRaisesRegex(BriefUsageError, "Choose a channel"):
                await self.cover_server(here=here)
        self.assertEqual(self.sent, [])
        self.assertNotEqual(self.scope(), "server")

    async def test_the_channel_the_owner_names_gets_one_notice(self):
        await self.cover_server(chosen=self.general, here=self.staff)
        self.assertEqual(await self.cover_server(chosen=self.general, here=self.staff), "The whole server is checked.")
        self.assertEqual(self.sent, ["general"])

    async def test_the_owner_can_still_choose_the_rules_channel(self):
        await self.cover_server(chosen=self.rules, here=self.staff)
        self.assertEqual(self.sent[0], "rules")


class ChoosingChannelsTests(CommunityCase):
    """Messages Actualic starts itself go where people chat, or nowhere."""

    def test_welcomes_and_announcements_skip_channels_meant_for_reading(self):
        guild = self.guild
        guild.rules_channel = guild.public_updates_channel = None
        channels = {name: guild.channel(name) for name in ("rules", "announcements", "guidelines", "general")}
        for channel in channels.values():
            channel.is_news.return_value = False
        guild.text_channels = list(channels.values())
        guild.system_channel = channels["rules"]
        self.assertTrue(for_reading(guild, channels["rules"]))
        self.assertIs(welcome_channel(guild), channels["general"])
        guild.text_channels.remove(channels["general"])
        self.assertIsNone(welcome_channel(guild))
