"""The help menu, command search and shortcut commands."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from discord.ext import commands

from core.help_catalogue import CATEGORIES
from core.help_ui import HelpView, command_detail
from security.staff_commands import StaffCommands


class HelpAndShortcutTests(unittest.IsolatedAsyncioTestCase):
    async def test_shortcuts_share_cooldown_and_legacy_music_still_exists(self):
        from bot import bot

        old = bot.get_command("music")
        for name in (
            "play",
            "skip",
            "queue",
            "np",
            "pause",
            "resume",
            "loop",
            "join",
            "disconnect",
        ):
            shortcut = bot.get_command(name)
            self.assertIs(shortcut._buckets, old._buckets)
            with self.assertRaises(commands.NoPrivateMessage):
                await shortcut.checks[0](NS(guild=None))
        with patch.object(old, "_callback", new_callable=AsyncMock) as callback:
            ctx = NS()
            await bot.get_command("play").callback(ctx, query="Stay by Rihanna")
            callback.assert_awaited_once_with(ctx, "play", query="Stay by Rihanna")

    async def test_shortcuts_and_groups_are_discoverable_with_custom_prefix(self):
        from bot import bot

        cog = StaffCommands(NS(ops=Mock()))
        self.assertEqual(
            {"staff", "appeals", "scam", "verification", "automation"},
            {cmd.name for cmd in cog.get_commands()},
        )
        self.assertTrue(
            {cmd.name for cmd in cog.get_commands()} <= CATEGORIES["Staff & safety"]
        )
        ctx = NS(clean_prefix="!", author=NS(id=4))
        detail = command_detail(ctx, bot.get_command("np"))
        self.assertEqual(detail.title, "!nowplaying")
        self.assertTrue(any("!np" in f.value for f in detail.fields))
        self.assertIn("!play", HelpView(ctx, bot).embed().fields[0].value)

    async def test_help_legend_and_partial_or_keyword_search(self):
        from bot import bot
        from core.help_ui import search_help

        ctx = NS(clean_prefix="!", author=NS(id=4))
        legend = HelpView(ctx, bot).embed().fields[-1].value
        for text in ("is required", "is optional", "type the brackets", "!roll 2d6"):
            self.assertIn(text, legend)
        self.assertEqual(search_help(ctx, bot, "!nowplay").title, "!nowplaying")
        self.assertEqual(search_help(ctx, bot, "timeout").title, "!mute")  # exact alias
        self.assertIn("`!timeout`", search_help(ctx, bot, "timeout").fields[1].value)
        self.assertEqual(search_help(ctx, bot, "panel").title, "Matching commands")
