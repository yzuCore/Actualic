"""The bot's own emojis and the plain titles used without them."""
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord

from core import application_emojis as icons


class ApplicationEmojiTests(unittest.IsolatedAsyncioTestCase):
    async def test_load_checks_application_and_exact_id(self):
        emoji = discord.PartialEmoji(name="lastfm_loved", id=123456789012345678)
        emoji = SimpleNamespace(
            name="fixture_loved", id=emoji.id, available=True, animated=False
        )
        app = SimpleNamespace(
            application_id=1, fetch_application_emojis=AsyncMock(return_value=[emoji])
        )
        with patch.object(
            icons,
            "MAPPINGS",
            {"1": {"lastfm_loved": emoji.id}, "2": {"lastfm_loved": 9}},
        ), patch.object(icons, "ASSET_NAMES", {"1": {"lastfm_loved": "fixture_loved"}}), patch.object(icons, "_active", {}):
            await icons.activate(app)
            self.assertIs(icons.icon("lastfm_loved"), emoji)
            app.application_id = 2
            await icons.activate(app)
            self.assertEqual(icons.icon("lastfm_loved", "❤️"), "❤️")

    def test_rendering_keeps_copy_and_respects_limits(self):
        emoji = discord.PartialEmoji(name="mod_warn", id=123456789012345678)
        with patch.object(icons, "_active", {"mod_warn": emoji}):
            self.assertEqual(
                icons.replace_leading("⚠️ Slow down"), f"{emoji} Slow down"
            )
            self.assertEqual(
                icons.replace_leading("⚠️ Slow down", limit=10), "⚠️ Slow down"
            )
            self.assertEqual(icons.replace_leading("quote ⚠️"), "quote ⚠️")
            self.assertEqual(icons.prefix("reply_info", "Info"), "Info")

    def test_accent_has_fallback_and_preserves_warning_and_source(self):
        from core import theme

        embed = discord.Embed(title="Server information", colour=theme.PRIMARY)
        with patch.object(icons, "_active", {}):
            styled = icons.decorate_embed(embed, "serverinfo")
            self.assertEqual(styled.title, "⭐ Server information")
            self.assertEqual(styled.colour.value, icons.ACCENTS["starboard_star"])
            self.assertEqual(embed.title, "Server information")
            embed.colour = theme.WARNING
            self.assertIs(icons.decorate_embed(embed, "serverinfo"), embed)

    def test_every_command_gets_a_custom_icon_without_losing_meaning(self):
        from core import theme

        fake = {"security_panic": "<:security_panic:1>", "starboard_star": "<:starboard_star:2>"}
        with patch.object(icons, "_active", fake):
            panel = discord.Embed(title="Bad word filter", colour=theme.SECURITY)
            styled = icons.decorate_embed(panel, "badwords")
            self.assertEqual(styled.title, "<:security_panic:1> Bad word filter")
            self.assertEqual(styled.colour.value, theme.SECURITY)  # Security colour kept.
            saved = discord.Embed(title="Saved", colour=theme.SUCCESS)
            styled = icons.decorate_embed(saved, "starboard")
            self.assertEqual(styled.title, "<:starboard_star:2> Saved")
            general = discord.Embed(title="Greeting saved", colour=theme.SUCCESS)
            styled = icons.decorate_embed(general, "greeting")  # Community category icon.
            self.assertEqual(styled.title, "<:starboard_star:2> Greeting saved")
            self.assertEqual(styled.colour.value, theme.SUCCESS)  # Category icons don't recolour.
            for colour in (theme.ERROR, theme.WARNING):
                problem = discord.Embed(title="Couldn't save", colour=colour)
                self.assertIs(icons.decorate_embed(problem, "badwords"), problem)
            already = discord.Embed(title="<:x:3> Done", colour=theme.SUCCESS)
            self.assertEqual(icons.decorate_embed(already, "greeting").title, "<:x:3> Done")
        with patch.object(icons, "_active", {}):
            plain = discord.Embed(title="Bad word filter", colour=theme.SECURITY)
            self.assertEqual(icons.decorate_embed(plain, "badwords").title, "Bad word filter")  # No stock emoji.

    def test_false_zero_and_latency_keep_their_meaning(self):
        from core.command_ui import clipped, safe
        from core.theme import SUCCESS

        self.assertEqual(clipped(0), "0")
        self.assertEqual(safe(False), "False")
        embed = discord.Embed(title="Connection status", colour=SUCCESS)
        self.assertIs(icons.decorate_embed(embed, "ping"), embed)



class PlainTitleTests(unittest.TestCase):
    def test_content_titles_get_no_category_icon(self):
        from core.application_emojis import category_icon

        for command in ("bible", "quran", "search", "avatar", "userinfo"):
            self.assertIsNone(category_icon(command), command)
        self.assertEqual(category_icon("timestamp"), "diag_uptime")
