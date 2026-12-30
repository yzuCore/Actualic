import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from discord.ext import commands

from core.help_catalogue import CATEGORIES
from core.help_ui import HelpLayout, search_commands
from security.staff_commands import StaffCommands
from tests.fixtures import menu_text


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
        page = menu_text(HelpLayout(ctx, bot, query="np"))
        self.assertTrue(page.startswith("## !nowplaying\n"))
        self.assertIn("`!np`", page)
        self.assertIn("`!play`", menu_text(HelpLayout(ctx, bot)))

    async def test_a_command_page_shows_its_usage_and_search_finds_part_of_a_name(self):
        from bot import bot

        ctx = NS(clean_prefix="!", author=NS(id=4))
        page = menu_text(HelpLayout(ctx, bot, query="timeout"))
        for text in ("## !mute", "```\n!mute <member>", "`<needed>` `[optional]`", "`!timeout`", "**Example** `!mute"):
            self.assertIn(text, page)
        self.assertEqual([c.name for c in search_commands(ctx, bot, "!nowplay")], ["nowplaying"])
        self.assertGreater(len(search_commands(ctx, bot, "panel")), 1)
        self.assertIn("matches for **panel**", menu_text(HelpLayout(ctx, bot, query="panel")))
        self.assertIn("Nothing matches", menu_text(HelpLayout(ctx, bot, query="zzzz")))
