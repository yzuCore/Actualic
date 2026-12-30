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

    async def test_only_the_loading_emoji_may_be_animated(self):
        entries = [SimpleNamespace(name=name, id=number, available=True, animated=True)
                   for number, name in ((1, "shazam_loading"), (2, "mod_warn"))]
        app = SimpleNamespace(application_id=1, fetch_application_emojis=AsyncMock(return_value=entries))
        with patch.object(icons, "MAPPINGS", {"1": {"shazam_loading": 1, "mod_warn": 2}}), \
             patch.object(icons, "ASSET_NAMES", {}), patch.object(icons, "_active", {}):
            await icons.activate(app)
            self.assertEqual((icons.icon("shazam_loading"), icons.icon("mod_warn")), (entries[0], None))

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
            self.assertEqual(styled.colour.value, theme.SECURITY)
            saved = discord.Embed(title="Saved", colour=theme.SUCCESS)
            styled = icons.decorate_embed(saved, "starboard")
            self.assertEqual(styled.title, "<:starboard_star:2> Saved")
            general = discord.Embed(title="Greeting saved", colour=theme.SUCCESS)
            styled = icons.decorate_embed(general, "greeting")
            self.assertEqual(styled.title, "<:starboard_star:2> Greeting saved")
            self.assertEqual(styled.colour.value, icons.ACCENTS["starboard_star"])
            for colour in (theme.ERROR, theme.WARNING):
                problem = discord.Embed(title="Couldn't save", colour=colour)
                self.assertIs(icons.decorate_embed(problem, "badwords"), problem)
            already = discord.Embed(title="<:x:3> Done", colour=theme.SUCCESS)
            self.assertEqual(icons.decorate_embed(already, "greeting").title, "<:x:3> Done")
        with patch.object(icons, "_active", {}):
            plain = discord.Embed(title="Bad word filter", colour=theme.SECURITY)
            self.assertEqual(icons.decorate_embed(plain, "badwords").title, "Bad word filter")

    def test_the_colour_follows_the_emoji(self):
        from core import theme
        from core.command_ui import card

        self.assertEqual((theme.SUCCESS, theme.ERROR, theme.WARNING, theme.SECURITY), tuple(
            icons.ACCENTS[name] for name in ("reply_success", "reply_error", "mod_warn", "security_panic")))
        for text, colour in (("⚠️ Careful", theme.WARNING), ("❌ No", theme.ERROR), ("✅ Done", theme.SUCCESS)):
            self.assertEqual(card(None, text).colour.value, colour)
            self.assertEqual(card(text).colour.value, colour)
        self.assertEqual(card("Queue", "3 songs").colour.value, 0x9D3FFD)
        self.assertEqual(card("⚠️ Careful", colour=0x123456).colour.value, 0x123456)
        with patch.object(icons, "_active", {"music_play": "<:music_play:1>", "mod_ban": "<:mod_ban:2>",
                                             "reply_info": "<:reply_info:3>"}):
            played = icons.decorate_embed(discord.Embed(title="Now playing"), "play")
            self.assertEqual(played.colour.value, icons.ACCENTS["music_play"])
            artwork = icons.decorate_embed(discord.Embed(title="Now playing", colour=0x123456), "play")
            self.assertEqual(artwork.colour.value, 0x123456)
            for text in ("<:reply_info:3> Not yet", "## <:reply_info:3> Not yet"):
                self.assertEqual(card(None, text, colour=theme.NEUTRAL).colour.value, 0x60D9FA)
            told = icons.lead(discord.Embed(description="Not yet", colour=theme.PRIMARY), "honeypot")
            self.assertEqual((told.description, told.colour.value), ("<:reply_info:3> Not yet", 0x60D9FA))
            other = icons.decorate_embed(discord.Embed(title="🎲 Dice", colour=theme.PRIMARY), "play")
            self.assertEqual(other.colour.value, theme.PRIMARY)
            banned = icons.decorate_embed(discord.Embed(title="Banned"), "ban")
        self.assertEqual(banned.colour.value, icons.ACCENTS["mod_ban"])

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
