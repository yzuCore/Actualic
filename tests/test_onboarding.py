"""The welcome message and setup for a new server."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from community import onboarding
from community.onboarding import Onboarding, apply_plan, plan, welcome_channel
from core.command_ui import UsageError
from tests.fixtures import ProtectionCase


def perms(**values):
    base = dict(view_channel=True, send_messages=True, embed_links=True)
    base.update(values)
    return NS(**base)


def text_channel(name, position, *, news=False, allowed=True):
    channel = Mock(spec=discord.TextChannel)
    channel.name, channel.position, channel.category = name, position, None
    channel.is_news.return_value = news
    channel.permissions_for.return_value = perms(send_messages=allowed)
    channel.mention = f"#{name}"
    return channel


class WelcomeChannelTests(unittest.TestCase):
    def guild(self, channels, *, system=None, rules=None, updates=None):
        return NS(me=object(), text_channels=channels, system_channel=system,
                  rules_channel=rules, public_updates_channel=updates)

    def test_rules_announcement_and_news_channels_are_skipped(self):
        rules = text_channel("server-rules", 0)
        announce = text_channel("announcements", 1)
        news = text_channel("chat-feed", 2, news=True)
        designated = text_channel("read-me", 3)
        general = text_channel("general", 4)
        guild = self.guild([rules, announce, news, designated, general], rules=designated)
        self.assertIs(welcome_channel(guild), general)

    def test_system_channel_is_used_unless_it_is_unsuitable(self):
        general, system = text_channel("general", 0), text_channel("lobby", 5)
        self.assertIs(welcome_channel(self.guild([general, system], system=system)), system)
        rules = text_channel("rules", 0)
        self.assertIs(welcome_channel(self.guild([rules, general], system=rules)), general)

    def test_no_writable_channel_means_no_welcome(self):
        self.assertIsNone(welcome_channel(self.guild([text_channel("general", 0, allowed=False)])))


def bot_with(config=None, *, words=None, scam=None, music=False, me_perms=None):
    cfg = dict(antinuke="off", automod="off", recovery="off", raid_mode="off", alert_channel=None)
    cfg.update(config or {})
    protection = Mock()
    protection.config.side_effect = lambda gid: dict(cfg, badwords=words or {})
    protection.update = Mock(side_effect=lambda gid, **c: cfg.update(c))
    protection.apply_setup = AsyncMock(side_effect=lambda gid, reviewed, changes: cfg.update(changes))
    protection.check_alert_permissions = Mock()
    staff = Mock()
    staff.config.return_value = {"scam": scam or {}}
    staff.configure = AsyncMock()
    community = Mock()
    community.enabled.side_effect = lambda gid, module: music
    community.guild_prefix.return_value = "!"
    badwords = Mock()
    badwords.config.side_effect = lambda gid: words or {}
    badwords.change = AsyncMock()
    bot = NS(protection=protection, staff_ops=staff, community=community, user=None,
             get_cog=lambda name: badwords if name == "BadWords" else None)
    allowed = dict(manage_channels=True, manage_messages=True, view_audit_log=True, connect=True, speak=True)
    allowed.update(me_perms or {})
    guild = NS(id=1, name="Test", owner_id=5, me=Mock(guild_permissions=NS(**allowed)))
    return bot, guild, cfg


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def test_preview_groups_changes_and_uses_server_prefix(self):
        bot, guild, _ = bot_with()
        guild.get_channel = lambda _: None
        embed = onboarding.setup_embed(guild, plan(bot, guild), prefix=".")
        self.assertIn(".setup", embed.footer.text)
        self.assertTrue(any(f.name.startswith("Proposed changes") for f in embed.fields))
        self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))

    def test_existing_settings_are_reported_not_changed(self):
        bot, guild, _ = bot_with({"antinuke": "quarantine", "automod": "alerts", "recovery": "auto",
                                  "raid_mode": "contain", "alert_channel": 9},
                                 words={"enabled": True}, scam={"enabled": True}, music=True)
        channel = Mock(spec=discord.TextChannel, mention="#alerts")
        guild.get_channel = lambda cid: channel if cid == 9 else None
        steps = plan(bot, guild)
        self.assertFalse([s.key for s in steps if s.change])
        self.assertIn("Already quarantine", next(s.status for s in steps if s.key == "antinuke"))

    def test_missing_permissions_are_explained_instead_of_planned(self):
        bot, guild, _ = bot_with(me_perms={"manage_channels": False, "view_audit_log": False})
        guild.get_channel = lambda cid: None
        steps = {s.key: s for s in plan(bot, guild)}
        self.assertIsNone(steps["alerts"].change)
        self.assertIn("Manage Channels", steps["alerts"].note)
        self.assertNotIn("badwords", steps)  # Nowhere to send alerts yet.
        self.assertEqual(steps["music"].change, "On")

    async def test_apply_creates_a_private_channel_and_only_alerts(self):
        bot, guild, cfg = bot_with()
        created = Mock(spec=discord.TextChannel, id=77, mention="#actualic-alerts")
        guild.get_channel = lambda cid: created if cid == 77 else None
        guild.create_text_channel = AsyncMock(return_value=created)
        guild.default_role = object()
        owner = Mock(id=5)
        guild.fetch_member = AsyncMock(return_value=owner)
        steps = plan(bot, guild)
        done = await apply_plan(bot, guild, owner, steps)
        overwrites = guild.create_text_channel.await_args.kwargs["overwrites"]
        self.assertFalse(overwrites[guild.default_role].view_channel)
        self.assertEqual(cfg["alert_channel"], 77)
        self.assertEqual((cfg["antinuke"], cfg["raid_mode"]), ("alerts", "alerts"))
        self.assertEqual((cfg["automod"], cfg["recovery"]), ("delete", "approval"))
        bot.staff_ops.configure.assert_awaited_once_with(guild, owner, "scam", {"enabled": True, "channel": "77"})
        self.assertNotIn("punish", bot.staff_ops.configure.await_args.args[3])
        self.assertEqual(set(done), {"alerts", "antinuke", "automod", "recovery", "raid", "badwords", "scam", "music"})
        bot.community.set_module.assert_called_once_with(1, "music", True)

    def test_saved_punishing_rules_are_shown_and_left_off(self):
        bot, guild, _ = bot_with({"alert_channel": 9}, words={"normal": {"action": "timeout"}},
                                 scam={"punish": "timeout"})
        guild.get_channel = lambda cid: Mock(spec=discord.TextChannel, id=9, mention="#a") if cid == 9 else None
        steps = {s.key: s for s in plan(bot, guild)}
        self.assertIsNone(steps["badwords"].change)
        self.assertIn("time members out", steps["badwords"].note)
        self.assertIsNone(steps["scam"].change)
        self.assertIn("punish members", steps["scam"].note)

    def test_saved_delete_actions_are_previewed(self):
        bot, guild, _ = bot_with({"alert_channel": 9}, words={"priority": {"action": "delete"}},
                                 scam={"mode": "delete"})
        guild.get_channel = lambda cid: Mock(spec=discord.TextChannel, id=9, mention="#a") if cid == 9 else None
        steps = {s.key: s for s in plan(bot, guild)}
        self.assertEqual(steps["badwords"].change, "On, deleting matches and alerting staff")
        self.assertEqual(steps["scam"].change, "On, deleting scam links and alerting staff")

    async def test_rules_made_punishing_after_the_preview_are_not_turned_on(self):
        bot, guild, _ = bot_with({"alert_channel": 9})
        guild.get_channel = lambda cid: Mock(spec=discord.TextChannel, id=9, mention="#a") if cid == 9 else None
        steps = plan(bot, guild)
        bot.get_cog("BadWords").config.side_effect = lambda gid: {"normal": {"action": "warn"}}
        bot.staff_ops.config.return_value = {"scam": {"punish": "kick"}}
        done = await apply_plan(bot, guild, Mock(id=5), steps)
        bot.get_cog("BadWords").change.assert_not_awaited()
        bot.staff_ops.configure.assert_not_awaited()
        self.assertNotIn("badwords", done)
        self.assertNotIn("scam", done)

    async def test_ownership_is_rechecked_before_settings_are_written(self):
        bot, guild, cfg = bot_with()
        created = Mock(spec=discord.TextChannel, id=77, mention="#actualic-alerts")
        guild.get_channel = lambda cid: created if cid == 77 else None
        guild.create_text_channel = AsyncMock(return_value=created)
        guild.default_role = object()
        guild.fetch_member = AsyncMock(return_value=Mock(id=5))
        guild.owner_id = 6  # Ownership moved while the channel was being created.
        with self.assertRaises(UsageError):
            await apply_plan(bot, guild, Mock(id=5), plan(bot, guild))
        self.assertIsNone(cfg["alert_channel"])
        bot.staff_ops.configure.assert_not_awaited()

    async def test_a_setting_changed_after_preview_is_not_overwritten(self):
        bot, guild, cfg = bot_with({"alert_channel": 9})
        guild.get_channel = lambda cid: Mock(spec=discord.TextChannel, id=9, mention="#a") if cid == 9 else None
        steps = plan(bot, guild)
        cfg["antinuke"] = "quarantine"  # The owner changed it elsewhere meanwhile.
        await apply_plan(bot, guild, NS(id=5), steps)
        self.assertEqual(cfg["antinuke"], "quarantine")


class MentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot, self.guild, _ = bot_with()
        self.bot.user = NS(id=42)
        self.guild.me = NS(display_avatar=None)
        self.cog = Onboarding(self.bot)

    def message(self, content):
        channel = Mock(id=3)
        channel.permissions_for.return_value = perms()
        return NS(author=NS(bot=False), content=content, guild=self.guild, channel=channel, reply=AsyncMock())

    async def test_a_bare_mention_gets_the_info_card_once_per_cooldown(self):
        first = self.message("<@42>")
        await self.cog.on_message(first)
        embed = first.reply.await_args.kwargs["embed"]
        self.assertIn("`!`", embed.description)  # Custom prefixes are respected.
        self.assertIn("actualic.net", "".join(f.value for f in embed.fields))
        second = self.message("<@!42>")
        await self.cog.on_message(second)
        second.reply.assert_not_awaited()

    async def test_mentions_inside_other_text_are_ignored(self):
        message = self.message("hey <@42> play something")
        await self.cog.on_message(message)
        message.reply.assert_not_awaited()

    def test_setup_refuses_administrators_who_are_not_the_owner(self):
        with self.assertRaises(UsageError):
            onboarding.owner_check(NS(owner_id=5), NS(id=6, guild_permissions=NS(administrator=True)))


if __name__ == "__main__":
    unittest.main()


class DashboardConnectionTests(unittest.TestCase):
    def test_online_needs_a_live_gateway(self):
        from dashboard.server import connection

        def bot(ready=True, closed=False, latency=0.085):
            return NS(is_ready=lambda: ready, is_closed=lambda: closed, latency=latency)

        self.assertEqual(connection(bot()), {"online": True, "latency": 85})
        self.assertEqual(connection(bot(latency=float("inf"))), {"online": False, "latency": None})
        self.assertEqual(connection(bot(latency=float("nan"))), {"online": False, "latency": None})
        self.assertFalse(connection(bot(closed=True))["online"])
        self.assertFalse(connection(bot(ready=False))["online"])


class StarterTests(ProtectionCase):
    def setUp(self):
        super().setUp()
        self.bot.protection = self.service
        self.bot.get_guild = lambda gid: self.guild if gid == 100 else None
        self.guild.owner = self.guild.members[99]
        self.cog = Onboarding(self.bot)

    def settings(self):
        cfg = self.service.config(100)
        return cfg["antinuke"], cfg["automod"], cfg["recovery"]

    async def test_existing_server_is_told_a_week_before_anything_changes(self):
        self.service.update(100, automod="off")  # The owner chose this, so it stays.
        await self.cog.check_starter(self.guild, 1000)
        self.channel.send.assert_awaited_once()
        self.assertEqual(self.settings(), ("off", "off", "off"))
        await self.cog.check_starter(self.guild, 1000 + onboarding.STARTER_NOTICE - 1)
        self.assertEqual(self.settings(), ("off", "off", "off"))
        await self.cog.check_starter(self.guild, 1000 + onboarding.STARTER_NOTICE)
        self.assertEqual(self.settings(), ("alerts", "off", "approval"))
        self.assertEqual(self.channel.send.await_count, 2)
        await self.cog.check_starter(self.guild, 10**9)
        self.assertEqual(self.channel.send.await_count, 2)

    async def test_nothing_changes_when_the_notice_cannot_be_delivered(self):
        self.channel.send.side_effect = discord.Forbidden(NS(status=403, reason="no"), "no")
        for now in (1000, 10**9):
            await self.cog.check_starter(self.guild, now)
        self.assertEqual(self.settings(), ("off", "off", "off"))

    async def test_only_the_owner_can_answer_and_no_is_remembered(self):
        await self.cog.check_starter(self.guild, 1000)
        button = onboarding.StarterButton("off", 100)
        click = NS(client=self.bot, user=self.guild.members[1], response=AsyncMock(), edit_original_response=AsyncMock())
        await button.callback(click)
        self.assertNotIn("antinuke", self.service.state.data["100"])
        click.user = self.guild.members[99]
        await button.callback(click)
        await self.cog.check_starter(self.guild, 10**9)
        self.assertEqual(self.settings(), ("off", "off", "off"))
        self.assertEqual(self.service.state.data["100"]["starter"], "declined")

    async def test_a_new_server_starts_protected_with_a_private_alert_channel(self):
        self.service.state.mutate(100, lambda _: None)
        await self.cog.begin(self.guild, "?")
        created = self.guild.get_channel(self.service.config(100)["alert_channel"])
        self.assertIs(created.overwrites[self.guild.default_role].view_channel, False)
        self.assertEqual(self.settings(), ("alerts", "delete", "approval"))
        created.send.assert_awaited_once()
