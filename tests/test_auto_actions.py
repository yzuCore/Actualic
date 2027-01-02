import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from security import auto_actions
from security.auto_actions import choose, missing_permission, protected, punish
from security.honeypot_features import Honeypot, WARNING, card_text, warning_text
from tests.fixtures import context


def member(**overrides):
    values = dict(
        id=11, bot=False, top_role=1, guild_permissions=NS(administrator=False),
        is_timed_out=lambda: False, timeout=AsyncMock(),
    )
    values.update(overrides)
    return NS(**values)


def guild(target, **perms):
    me = NS(id=7, top_role=5, guild_permissions=NS(
        moderate_members=True, kick_members=True, ban_members=True, manage_roles=True, **perms))
    return NS(id=1, owner_id=99, me=me, fetch_member=AsyncMock(return_value=target),
              kick=AsyncMock(), ban=AsyncMock())


class PunishTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        runtime = patch.object(auto_actions, "RUNTIME", Path(tmp.name))
        runtime.start()
        self.addCleanup(runtime.stop)
        self.bot = Mock()
        self.bot.protection.exempt.return_value = False
        self.confirm = patch.object(auto_actions, "confirm_intent")
        self.confirmed = self.confirm.start()
        self.addCleanup(self.confirm.stop)

    def test_choose_accepts_aliases_and_rejects_unknown(self):
        self.assertEqual(choose("BAN"), "ban")
        self.assertEqual(choose("off"), "alert")
        with self.assertRaises(commands.BadArgument):
            choose("explode")
        with self.assertRaises(commands.BadArgument):
            choose("softban")

    async def test_alert_only_action_never_touches_the_member(self):
        target = member()
        g = guild(target)
        self.assertEqual(await punish(self.bot, g, 11, "alert", "r"), "Alert only")
        g.fetch_member.assert_not_awaited()

    async def test_each_action_is_journaled(self):
        target = member()
        g = guild(target)
        self.assertEqual(await punish(self.bot, g, 11, "kick", "scam"), "Kicked")
        reason = g.kick.await_args.kwargs["reason"]
        self.assertTrue(reason.startswith("scam [Actualic:"))
        self.assertEqual(await punish(self.bot, g, 11, "ban", "scam"), "Banned")
        self.assertEqual(g.ban.await_args.kwargs["delete_message_seconds"], 300)
        self.assertEqual(await punish(self.bot, g, 11, "timeout", "scam", seconds=5), "Timed out")
        self.assertEqual(self.confirmed.call_count, 3)

    async def test_an_image_mute_goes_through_the_timed_roles(self):
        g, mute = guild(member()), AsyncMock(return_value="Image muted")
        self.bot.get_cog.return_value = NS(mute_flagged=mute)
        self.assertEqual(await punish(self.bot, g, 11, "imute", "nsfw", seconds=600), "Image muted")
        self.assertEqual(mute.await_args.args[2:], ("nsfw", 600))
        self.bot.get_cog.return_value = None
        self.assertIn("Not applied", await punish(self.bot, g, 11, "imute", "nsfw"))

    async def test_protected_members_are_never_punished(self):
        for case, why in (
            (dict(bot=True), "is a bot"),
            (dict(id=99), "owns the server"),
            (dict(guild_permissions=NS(administrator=True)), "is an administrator"),
            (dict(top_role=5), "has a role at or above Actualic's"),
        ):
            g = guild(member(**case))
            outcome = await punish(self.bot, g, 11, "ban", "r")
            self.assertEqual(outcome, f"Not applied: the member {why}")
            g.ban.assert_not_awaited()
        self.bot.protection.exempt.return_value = True
        g = guild(member())
        self.assertIn("exempt", await punish(self.bot, g, 11, "kick", "r"))
        g.kick.assert_not_awaited()

    async def test_missing_permission_and_changed_setting_stop_the_action(self):
        g = guild(member(), )
        g.me.guild_permissions.ban_members = False
        self.assertEqual(missing_permission(g, "ban"), "Ban Members")
        self.assertIn("Ban Members", await punish(self.bot, g, 11, "ban", "r"))
        g = guild(member())
        self.assertIn("setting changed", await punish(self.bot, g, 11, "kick", "r", still_authorized=lambda: False))
        g.kick.assert_not_awaited()

    async def test_a_setting_changed_while_the_case_is_written_stops_the_action(self):
        prepare = auto_actions.prepare_intent
        for action, sent in (("timeout", "timeout"), ("kick", "kick"), ("ban", "ban")):
            with self.subTest(action=action):
                target, on = member(), [True]
                g = guild(target)

                def write(*args, **fields):
                    intent = prepare(*args, **fields)
                    self.assertTrue(intent.exists())
                    on[0] = False
                    return intent

                with patch.object(auto_actions, "prepare_intent", write):
                    outcome = await punish(self.bot, g, 11, action, "r", still_authorized=lambda: on[0])
                self.assertEqual(outcome, "Not applied: the setting changed")
                (target.timeout if sent == "timeout" else getattr(g, sent)).assert_not_awaited()
                self.assertEqual(list((auto_actions.RUNTIME / "pending_moderation").iterdir()), [])
        self.confirmed.assert_not_called()

    async def test_an_image_mute_is_told_how_to_check_the_setting(self):
        mute, still = AsyncMock(return_value="Image muted"), lambda: True
        self.bot.get_cog.return_value = NS(mute_flagged=mute)
        await punish(self.bot, guild(member()), 11, "imute", "nsfw", still_authorized=still)
        self.assertIs(mute.await_args.kwargs["still_authorized"], still)

    async def test_departed_member_and_refusal(self):
        g = guild(member())
        g.fetch_member.side_effect = discord.NotFound(Mock(status=404), "gone")
        self.assertIn("left", await punish(self.bot, g, 11, "ban", "r"))
        g = guild(member())
        g.kick.side_effect = discord.Forbidden(Mock(status=403), "no")
        self.assertIn("refused", await punish(self.bot, g, 11, "kick", "r"))

    async def test_quarantine_uses_the_opt_in_feature_name(self):
        g = guild(member())
        self.bot.protection.quarantine.apply = AsyncMock(return_value="done")
        self.bot.protection.quarantine.active.return_value = {"status": "active"}
        self.assertEqual(await punish(self.bot, g, 11, "quarantine", "r", source="scam"), "Quarantined")
        self.assertEqual(self.bot.protection.quarantine.apply.await_args.kwargs["automatic"], "scam")

    def test_protected_reports_none_for_ordinary_member(self):
        self.assertIsNone(protected(guild(member()), member(), self.bot))


class HoneypotActionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.bot = Mock()
        self.bot.protection.alert = AsyncMock()
        self.trap = Honeypot(self.bot, Path(tmp.name))
        self.ctx = context()
        self.warning = NS(author=self.ctx.guild.me, content=WARNING, id=21, edit=AsyncMock())
        self.channel = Mock(id=12, topic=WARNING)
        self.channel.edit = AsyncMock()
        self.channel.fetch_message = AsyncMock(return_value=self.warning)
        self.ctx.guild.get_channel = lambda cid: self.channel if cid == 12 else None
        self.trap.settings.put(self.ctx.guild.id, {"armed": True, "channel": 12, "warning": 21})

    def test_softban_keeps_the_original_warning(self):
        self.assertEqual(warning_text({}), WARNING)
        self.assertIn("automatic kick", warning_text({"action": "kick"}))
        self.assertIn("1d", warning_text({"action": "timeout", "seconds": 86400}))

    async def test_changing_the_action_updates_the_visible_warning_first(self):
        await self.trap.configure(self.ctx, "action", "kick")
        self.warning.edit.assert_awaited_once()
        sent = self.warning.edit.await_args.kwargs
        self.assertIsNone(sent["content"])
        self.assertIn(card_text({"action": "kick"}), [getattr(part, "content", "") for part in sent["view"].walk_children()])
        self.channel.edit.assert_awaited_once_with(topic=warning_text({"action": "kick"}))
        self.assertEqual(self.trap.settings.data[str(self.ctx.guild.id)]["action"], "kick")

    async def test_failed_warning_update_keeps_the_old_action(self):
        self.warning.edit.side_effect = discord.HTTPException(Mock(status=500), "x")
        await self.trap.configure(self.ctx, "action", "ban")
        self.assertNotIn("action", self.trap.settings.data[str(self.ctx.guild.id)])

    async def test_unknown_action_is_rejected(self):
        await self.trap.configure(self.ctx, "action", "nuke")
        self.assertNotIn("action", self.trap.settings.data[str(self.ctx.guild.id)])


if __name__ == "__main__":
    unittest.main()
