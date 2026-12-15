"""The blocked word filter."""
import unittest
from types import SimpleNamespace as NS

from security.badwords import FilterPanel, edit_words, find_match, rules
from core.command_ui import UsageError


class BadWordTests(unittest.IsolatedAsyncioTestCase):
    async def test_controls_fit_discord_limits(self):
        panel = FilterPanel(
            NS(guild=NS(id=1), clean_prefix="?"), NS(config=lambda _: {})
        )
        self.assertLessEqual(len(panel.children), 25)
        self.assertIn("Disabled", panel.embed().description)

    def test_priority_words_win_and_exempt_roles_and_channels_are_skipped(self):
        cfg = {
            "normal": {"words": ["violet"], "roles": [3]},
            "priority": {"words": ["violet"], "channels": [7], "substitutions": True},
        }
        self.assertEqual(find_match(cfg, "V10LET!", [3], []), "priority")
        self.assertEqual(find_match(cfg, "VIOLET", [], [7]), "normal")
        self.assertIsNone(find_match(cfg, "violet", [3], [7]))
        self.assertIsNone(find_match(cfg, "ultraviolet"))

    def test_duplicate_edits_do_not_replace_existing_words(self):
        cfg = rules({"normal": {"words": ["violet", "amber"]}}, "normal")
        with self.assertRaises(UsageError):
            edit_words(cfg, "violet", replace="AMBER")
        self.assertEqual(cfg["words"], ["violet", "amber"])

    def test_quarantine_shortcut_uses_same_group_and_checks(self):
        from bot import bot

        group = bot.get_command("quarantine")
        self.assertIs(bot.get_command("q"), group)
        self.assertIs(
            bot.get_command("q release"), bot.get_command("quarantine release")
        )
        self.assertTrue(group.checks)

    async def test_alert_only_never_deletes_or_times_out(self):
        import discord
        from unittest.mock import AsyncMock, Mock
        from security.badwords import BadWords

        actor = Mock(spec=discord.Member)
        actor.id, actor.bot, actor.roles = 2, False, []
        guild = NS(id=10, fetch_member=AsyncMock())
        protection = NS(
            config=lambda _: {
                "badwords": {"enabled": True, "normal": {"words": ["violet"]}}
            },
            alert=AsyncMock(),
        )
        cog = BadWords(NS(protection=protection))
        message = NS(
            id=61,
            guild=guild,
            author=actor,
            webhook_id=None,
            channel=NS(id=20),
            content="VIOLET",
            delete=AsyncMock(),
        )
        self.assertFalse(await cog.enforce(message))
        self.assertFalse(await cog.enforce(message))
        message.delete.assert_not_awaited()
        guild.fetch_member.assert_not_awaited()
        protection.alert.assert_awaited_once()
        self.assertNotIn("VIOLET", str(protection.alert.await_args))

    async def test_warn_action_tells_the_member_in_the_channel_without_the_word(self):
        import discord
        from unittest.mock import AsyncMock, Mock, patch
        from security.badwords import BadWords

        me = NS(id=99, top_role=5, guild_permissions=NS(moderate_members=True))
        actor = Mock(spec=discord.Member)
        actor.id, actor.bot, actor.roles, actor.mention = 2, False, [], "<@2>"
        current = NS(id=2, roles=[], top_role=1, guild_permissions=NS(administrator=False),
                     mention="<@2>", send=AsyncMock())
        cfg = {"badwords": {"enabled": True, "normal": {"words": ["violet"], "action": "warn"}}}
        guild = NS(id=10, owner_id=1, me=me, name="Test", fetch_member=AsyncMock(return_value=current))
        channel = NS(id=20, guild=guild, send=AsyncMock(),
                     permissions_for=lambda _m: NS(manage_messages=True, send_messages=True))
        cog = BadWords(NS(protection=NS(config=lambda _: cfg, alert=AsyncMock())))
        message = NS(id=62, guild=guild, author=actor, webhook_id=None, channel=channel,
                     content="VIOLET", delete=AsyncMock())
        with patch("security.badwords.add_case"):
            await cog.enforce(message)
        text = channel.send.await_args.args[0]
        self.assertIn("<@2>", text)
        self.assertIn("can't say that word here", text)
        self.assertNotIn("violet", text.casefold())
        kwargs = channel.send.await_args.kwargs
        self.assertEqual(kwargs["delete_after"], 10)
        self.assertEqual(kwargs["allowed_mentions"].users, [current])
