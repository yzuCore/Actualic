import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community import onboarding, server_setup
from community.birthdays import Birthdays
from community.events import LOG_EVENTS, LOG_GROUPS, log_places
from community.confessions import Confessions
from community.onboarding import Onboarding
from community.server_setup import apply_plan, plan, welcome_channel
from community.settings import Community
from community.suggestions import channel_for
from community.voice_rooms import VoiceRooms
from core.command_ui import UsageError
from security.chat_backup import ChatBackup
from security.honeypot_features import Honeypot
from security.security_setup import FullProtectionView, SecurityPanel, full_protection, turn_on_full_protection
from tests.fixtures import ProtectionCase
from tests.support import Guild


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
    guild = NS(id=1, name="Test", owner_id=5, text_channels=[], me=Mock(guild_permissions=NS(**allowed)))
    return bot, guild, cfg


class AboutLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_about_links_to_the_site_support_and_source(self):
        links = [item.url for item in onboarding.info_view(None).children if getattr(item, "url", None)]
        self.assertEqual(links, [onboarding.WEBSITE, onboarding.SUPPORT, "https://github.com/yzuCore/Actualic"])


class SetupScreenTests(unittest.IsolatedAsyncioTestCase):
    async def test_discord_accepts_every_menu_on_the_setup_screen(self):
        bot, guild, _ = bot_with()
        guild.get_channel, guild.categories = lambda _: None, []
        for page in (False, True):
            with patch.object(onboarding, "activity_ready", return_value=page):
                view = onboarding.AutoSetupView(NS(bot=bot, guild=guild, clean_prefix="."), plan(bot, guild))
            view.extras, view.staff = tuple(onboarding.EXTRAS), None
            view.steps.append(server_setup.Step("tickets", "Support tickets", "Off", note="Pick a role"))
            view.arrange()
            rows = view.to_components()
            self.assertEqual(len(rows), 5)
            self.assertTrue(all(len(row["components"]) <= 5 for row in rows))
            for menu in (part for row in rows for part in row["components"] if "placeholder" in part):
                self.assertLessEqual(len(menu["placeholder"]), 150)
                self.assertLessEqual(len(menu.get("options", ())), 25)
                for option in menu.get("options", ()):
                    for text in (option["label"], option["value"], option.get("description") or ""):
                        self.assertLessEqual(len(text), 100, text)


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
        self.assertNotIn("badwords", steps)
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
        guild.owner_id = 6
        with self.assertRaises(UsageError):
            await apply_plan(bot, guild, Mock(id=5), plan(bot, guild))
        self.assertIsNone(cfg["alert_channel"])
        bot.staff_ops.configure.assert_not_awaited()

    async def test_a_setting_changed_after_preview_is_not_overwritten(self):
        bot, guild, cfg = bot_with({"alert_channel": 9})
        guild.get_channel = lambda cid: Mock(spec=discord.TextChannel, id=9, mention="#a") if cid == 9 else None
        steps = plan(bot, guild)
        cfg["antinuke"] = "quarantine"
        await apply_plan(bot, guild, NS(id=5), steps)
        self.assertEqual(cfg["antinuke"], "quarantine")


def chat_backup(bot, root):
    cog = ChatBackup(bot, root)
    cog.cipher = object()
    return cog


class FeatureCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bot, _, _ = bot_with({"antinuke": "alerts"})
        self.bot.community = Community(self.root)
        cogs = {"Suggestions": NS(root=self.root), "VoiceRooms": VoiceRooms(self.bot), "ChatBackup": chat_backup(self.bot, self.root)}
        self.bot.get_cog = cogs.get
        self.guild = Guild()
        self.guild.system_channel = self.guild.rules_channel = self.guild.public_updates_channel = None
        self.guild.text_channels = [self.guild.channel("general")]
        self.guild.text_channels[0].is_news.return_value = False
        self.guild.create_voice_channel = AsyncMock(
            side_effect=lambda name, *, category, reason: self.guild.channel(name, parent=category))
        self.owner = self.guild.members[99]

    def send_panels(self):
        make = self.guild.channel

        def channel(*args, **kwargs):
            made = make(*args, **kwargs)
            made.send = AsyncMock(return_value=NS(id=9000 + made.id, channel=made))
            return made
        self.guild.channel = channel

    async def apply(self, keys, staff=None):
        return await server_setup.apply_extras(self.bot, self.guild, self.owner, keys, staff)


class FeatureTests(FeatureCase):
    async def test_everything_is_turned_on_with_its_own_channels(self):
        self.send_panels()
        done, failed = await self.apply(tuple(onboarding.EXTRAS), self.guild.mod)
        self.assertEqual((set(done), failed), (set(onboarding.EXTRAS), {}))
        cfg = self.bot.community.config(100)
        for key in set(onboarding.EXTRAS) - {"suggestions", "chatbackup"}:
            self.assertTrue(self.bot.community.enabled(100, key), key)
        log = self.guild.get_channel(cfg["eventlog"]["channel"])
        self.assertIs(log.overwrites[self.guild.default_role].view_channel, False)
        self.assertEqual(self.guild.get_channel(channel_for(self.root, 100)).name, "suggestions")
        self.assertEqual([p["staff"] for p in cfg["panels"].values()], [self.guild.mod.id])
        after = await onboarding.extra_steps(self.bot, self.guild, tuple(onboarding.EXTRAS), self.guild.mod)
        self.assertEqual({step.status for step in after}, {"Already on"})
        count = len(self.guild.channels)
        self.assertEqual(await self.apply(tuple(onboarding.EXTRAS), self.guild.mod), ({}, {}))
        self.assertEqual(len(self.guild.channels), count)

    async def test_the_preview_creates_and_saves_nothing(self):
        before = len(self.guild.channels)
        await onboarding.extra_steps(self.bot, self.guild, tuple(onboarding.EXTRAS), self.guild.mod)
        self.assertEqual(len(self.guild.channels), before)
        self.assertEqual(self.bot.community.config(100), {})

    async def test_saved_settings_are_turned_on_without_being_changed(self):
        mine = dict(channel=self.guild.channels[0].id, emoji="🔥", count=9)
        self.bot.community.change(100, starboard=mine)
        done, _ = await self.apply(("starboard",))
        self.assertIn("your saved settings", done["starboard"])
        self.assertEqual(self.bot.community.config(100)["starboard"], mine)
        self.guild.create_text_channel.assert_not_awaited()

    async def test_tickets_wait_for_a_real_staff_role(self):
        for role in (None, self.guild.default_role):
            step, = await onboarding.extra_steps(self.bot, self.guild, ("tickets",), role)
            self.assertIsNone(step.change)
            self.assertTrue(step.note)

    async def test_a_failure_removes_new_channels_and_spares_the_rest(self):
        refused = discord.Forbidden(NS(status=403, reason="no"), "no")
        self.bot.get_cog("VoiceRooms").publish = AsyncMock(side_effect=refused)
        done, failed = await self.apply(("voicerooms", "levels"))
        self.assertEqual((set(done), set(failed)), ({"levels"}, {"voicerooms"}))
        for channel in self.guild.channels[1:]:
            channel.delete.assert_awaited_once()
        self.assertFalse(self.bot.community.enabled(100, "voicerooms"))

    async def test_a_busy_database_does_not_stop_other_features(self):
        with patch.object(server_setup, "set_suggestion_channel", side_effect=sqlite3.OperationalError("locked")):
            done, failed = await self.apply(("suggestions", "levels"))
        self.assertEqual((set(done), set(failed)), ({"levels"}, {"suggestions"}))
        self.guild.channels[-1].delete.assert_awaited_once()

    async def test_losing_ownership_stops_the_setup_and_cleans_up(self):
        self.guild.create_text_channel.side_effect = lambda name, **kw: (
            setattr(self.guild, "owner_id", 1), self.guild.channel(name))[1]
        with self.assertRaises(UsageError):
            await self.apply(("starboard", "levels"))
        self.guild.channels[-1].delete.assert_awaited_once()
        self.assertEqual(self.bot.community.config(100), {})

    async def test_the_member_guide_lists_only_what_works(self):
        names = [f.name for f in (await onboarding.guide_embed(self.bot, self.guild, "!")).fields]
        self.assertFalse(any("Levels" in name or "Suggestions" in name for name in names))
        await self.apply(("levels", "suggestions"))
        embed = await onboarding.guide_embed(self.bot, self.guild, "!")
        text = " ".join(f.name + f.value for f in embed.fields)
        self.assertIn("!rank", text)
        self.assertIn(self.guild.channels[-1].mention, text)

    def test_every_command_in_the_member_guide_exists(self):
        import re

        base = Path(onboarding.__file__).parents[1]
        files = [base / "bot.py", *(f for folder in ("community", "lastfm", "utilities") for f in (base / folder).glob("*.py"))]
        source = "\n".join(f.read_text(encoding="utf-8") for f in files)
        for *_, text in onboarding.GUIDE:
            for name in re.findall(r"`\{p\}([a-z]+)", text):
                self.assertRegex(source, rf'(async def {name}\(|"{name}")', name)


class LogChannelTests(FeatureCase):
    def setUp(self):
        super().setUp()
        self.send_panels()

    async def log_with(self, *choice):
        done, failed = await server_setup.apply_extras(self.bot, self.guild, self.owner, ("logging",), None, choice or None)
        self.assertEqual(failed, {})
        saved = self.bot.community.config(100).get("eventlog", {})
        return done, {self.guild.get_channel(place).name: set(names) for place, names in log_places(saved).items()}

    async def test_each_kind_of_log_gets_a_private_channel_in_one_category(self):
        _, places = await self.log_with()
        self.assertEqual(places, {name: set(kinds) for name, _, kinds in LOG_GROUPS.values()})
        rooms = [channel for channel in self.guild.channels if channel.name in places]
        self.assertEqual({room.category.name for room in rooms}, {"Logs"})
        for room in (*rooms, rooms[0].category):
            self.assertIs(room.overwrites[self.guild.default_role].view_channel, False)

    async def test_two_channels_share_every_event_between_them(self):
        _, places = await self.log_with("two")
        self.assertEqual(set(places), {"member-log", "server-log"})
        self.assertEqual(places["member-log"], {"edit", "delete", "join", "leave"})
        self.assertEqual(places["member-log"] | places["server-log"], LOG_EVENTS)

    async def test_one_channel_needs_no_category(self):
        _, places = await self.log_with("one")
        self.assertEqual(places, {"server-log": LOG_EVENTS})
        self.guild.create_category.assert_not_awaited()

    async def test_picking_some_logs_leaves_the_others_off(self):
        _, places = await self.log_with("roles", "messages")
        self.assertEqual(places, {"message-log": {"edit", "delete"}, "role-log": {"role"}})

    async def test_an_existing_log_only_moves_when_the_owner_chooses(self):
        await self.log_with("one")
        count = len(self.guild.channels)
        self.assertEqual((await self.log_with())[0], {})
        self.assertEqual((await self.log_with("one"))[0], {})
        self.assertEqual(len(self.guild.channels), count)
        done, places = await self.log_with("two")
        self.assertIn("logging", done)
        self.assertEqual(set(places), {"member-log", "server-log"})
        self.assertEqual((await self.log_with("two"))[0], {})

    async def test_the_menu_shows_the_channels_before_making_them(self):
        ctx = NS(bot=self.bot, guild=self.guild, author=self.owner, clean_prefix="!")
        view = onboarding.AutoSetupView(ctx, plan(self.bot, self.guild))
        self.assertNotIn(view.log_menu, view.children)
        click = NS(guild=self.guild, response=AsyncMock(), edit_original_response=AsyncMock())
        count = len(self.guild.channels)
        await view.choose(click, ("logging",), None, False, ("two",))
        self.assertIn(view.log_menu, view.children)
        shown = str(click.edit_original_response.await_args.kwargs["embed"].to_dict())
        self.assertIn("#member-log, #server-log", shown)
        self.assertEqual(len(self.guild.channels), count)


class FoundChannelTests(FeatureCase):
    def have(self, name, *, private=False, category=None):
        hidden = {self.guild.default_role: discord.PermissionOverwrite(view_channel=not private)}
        channel = self.guild.channel(name, parent=category, overwrites=hidden)
        channel.is_news.return_value = False
        self.guild.text_channels.append(channel)
        return channel

    def test_names_are_recognised_with_fonts_and_symbols(self):
        fancy, plain_logs = self.have("📜┃𝗺𝗼𝗱-𝗹𝗼𝗴𝘀", private=True), self.have("logs", private=True)
        stars, _, _ = self.have("⭐-starboard"), self.have("staff-suggestions"), self.have("ticket-0001")
        for slot, expected in (("mod-log", [fancy]), ("server-log", [plain_logs]), ("starboard", [stars]),
                               ("suggestions", []), ("tickets", []), ("role-log", [])):
            self.assertEqual(server_setup.suitable(self.guild, slot), expected, slot)

    async def test_logs_use_a_private_channel_and_never_a_public_one(self):
        staff = self.guild.channel("Staff", overwrites={self.guild.default_role: discord.PermissionOverwrite(view_channel=False)},
                                   category=True)
        mine, public = self.have("mod-logs", private=True, category=staff), self.have("message-logs")
        done, failed = await self.apply(("logging",))
        self.assertEqual(failed, {})
        places = log_places(self.bot.community.config(100)["eventlog"])
        self.assertEqual(set(places[mine.id]), {"ban", "kick", "mute"})
        self.assertNotIn(public.id, places)
        self.assertIn(mine.mention, done["logging"])
        self.guild.create_category.assert_not_awaited()
        self.assertIs(self.guild.channels[-1].category, staff)

    async def test_what_the_owner_picks_beats_what_was_found(self):
        found, other = self.have("starboard"), self.have("best-of")
        step, = await onboarding.extra_steps(self.bot, self.guild, ("starboard",))
        self.assertIn(found.mention, step.change)
        await server_setup.apply_extras(self.bot, self.guild, self.owner, ("starboard",), places={"starboard": other.id})
        self.assertEqual(self.bot.community.config(100)["starboard"]["channel"], other.id)
        self.guild.create_text_channel.assert_not_awaited()

    async def test_a_picked_channel_that_went_away_is_explained(self):
        done, failed = await server_setup.apply_extras(self.bot, self.guild, self.owner, ("starboard", "levels"),
                                                       places={"starboard": 12345, "levels": "new"})
        self.assertEqual(set(done), {"levels"})
        self.assertIn("still there", failed["starboard"])

    async def test_level_ups_go_in_their_channel(self):
        levels = self.have("level-ups")
        done, _ = await self.apply(("levels",))
        self.assertIn(levels.mention, done["levels"])
        self.assertEqual(self.bot.community.config(100)["level_channel"], levels.id)

    async def test_the_menu_refuses_a_public_channel_for_logs(self):
        ctx = NS(bot=self.bot, guild=self.guild, author=self.owner, clean_prefix="!")
        view = onboarding.AutoSetupView(ctx, plan(self.bot, self.guild))
        click = NS(guild=self.guild, response=AsyncMock(), followup=AsyncMock(), edit_original_response=AsyncMock())
        await view.choose(click, ("logging",), None, False, ("one",))
        public, private = self.have("chatter"), self.have("records", private=True)
        picker = onboarding.PlacesView(click, view)
        picker.slot = "server-log"
        await picker.set(click, public.id)
        self.assertIn("Everyone can see", click.response.send_message.await_args.args[0])
        self.assertEqual(view.places, {})
        await picker.set(click, private.id)
        self.assertIn(private.mention, next(step.change for step in view.steps if step.key == "logging"))


    async def test_a_hello_never_lands_in_a_channel_made_for_something_else(self):
        self.guild.text_channels.clear()
        self.have("serverbackup"), self.have("bot-commands"), self.have("testing")
        self.assertIsNone(welcome_channel(self.guild))
        odd = self.have("bananas")
        self.assertIs(welcome_channel(self.guild), odd)
        step, = await onboarding.extra_steps(self.bot, self.guild, ("welcome",))
        self.assertIn("a new channel", step.change)
        await self.apply(("welcome",))
        made = self.guild.get_channel(self.bot.community.config(100)["welcome"]["channel"])
        self.assertEqual(made.name, "welcome")
        self.assertIs(made.overwrites[self.guild.default_role].send_messages, False)

    def test_the_category_helps_choose_the_best_channel(self):
        hidden = {self.guild.default_role: discord.PermissionOverwrite(view_channel=False)}
        shown = {self.guild.default_role: discord.PermissionOverwrite(view_channel=True)}
        logs = self.guild.channel("📁 Logs", category=True, overwrites=hidden)
        old = self.guild.channel("Archive", category=True, overwrites=shown)
        levels = self.guild.channel("Levels", category=True, overwrites=shown)
        self.have("welcome", category=old)
        messages, hello = self.have("messages", private=True, category=logs), self.have("welcome-in")
        ranks = self.have("ranks", category=levels)
        for slot, expected in (("message-log", messages), ("welcome", hello), ("goodbye", hello), ("levels", ranks),
                               ("birthdays", self.guild.text_channels[0]), ("starboard", None)):
            self.assertIs(server_setup.best_fit(self.guild, slot), expected, slot)

    async def test_new_channels_join_the_categories_already_there(self):
        self.send_panels()
        hidden = {self.guild.default_role: discord.PermissionOverwrite(view_channel=False)}
        shown = {self.guild.default_role: discord.PermissionOverwrite(view_channel=True)}
        places = {name: self.guild.channel(name, category=True, overwrites=hidden if name in ("Staff", "Tickets") else shown)
                  for name in ("Staff", "Tickets", "Voice channels", "Community")}
        step, = await onboarding.extra_steps(self.bot, self.guild, ("logging",))
        self.assertIn("under **Staff**", step.change)
        done, failed = await self.apply(("logging", "tickets", "voicerooms", "starboard"), self.guild.mod)
        self.assertEqual((len(done), failed), (4, {}))
        self.guild.create_category.assert_not_awaited()
        where = {channel.name: channel.category for channel in self.guild.channels if channel.category}
        self.assertIs(where["mod-log"], places["Staff"])
        self.assertIs(where["starboard"], places["Community"])
        self.assertIs(where["Join to create"], places["Voice channels"])

    async def test_a_failure_never_removes_a_category_that_was_there(self):
        self.send_panels()
        voice = self.guild.channel("Voice", category=True,
                                   overwrites={self.guild.default_role: discord.PermissionOverwrite(view_channel=True)})
        refused = discord.Forbidden(NS(status=403, reason="no"), "no")
        self.bot.get_cog("VoiceRooms").publish = AsyncMock(side_effect=refused)
        _, failed = await self.apply(("voicerooms",))
        self.assertIn("voicerooms", failed)
        voice.delete.assert_not_awaited()
        self.guild.channels[-1].delete.assert_awaited_once()


class ChatBackupSetupTests(FeatureCase):
    async def test_it_covers_the_server_and_restores_by_itself(self):
        cog = self.bot.get_cog("ChatBackup")
        done, failed = await self.apply(("chatbackup",))
        self.assertEqual((set(done), failed), ({"chatbackup"}, {}))
        self.assertTrue(cog.server_on(100))
        self.assertIn(100, cog.autorestore)
        self.assertEqual(await self.apply(("chatbackup",)), ({}, {}))

    async def test_without_a_key_it_says_why_and_keeps_nothing(self):
        cog = self.bot.get_cog("ChatBackup")
        cog.cipher = None
        step, = await onboarding.extra_steps(self.bot, self.guild, ("chatbackup",))
        self.assertIsNone(step.change)
        self.assertIn("encryption key", step.note)
        self.assertEqual(await self.apply(("chatbackup",)), ({}, {}))
        self.assertFalse(cog.server_on(100) or cog.autorestore)

    def test_restores_wait_for_staff_unless_chat_backup_is_chosen(self):
        for saved, restore, change in (("off", False, "Staff approve each restore"), ("off", True, server_setup.COME_BACK),
                                       ("approval", True, server_setup.COME_BACK), ("approval", False, None), ("auto", True, None)):
            self.bot.protection.config.side_effect = lambda _: dict(
                antinuke="off", automod="off", recovery=saved, raid_mode="off", alert_channel=None, badwords={})
            step = next(step for step in plan(self.bot, self.guild, restore=restore) if step.key == "recovery")
            self.assertEqual(step.change, change, (saved, restore))


class SetupPanelTests(FeatureCase):
    def click(self):
        return NS(guild=self.guild, channel=self.guild.channels[0], user=self.owner, response=AsyncMock(),
                  followup=AsyncMock(), edit_original_response=AsyncMock())

    def panel(self):
        ctx = NS(bot=self.bot, guild=self.guild, author=self.owner, clean_prefix="!")
        return onboarding.AutoSetupView(ctx, plan(self.bot, self.guild))

    async def test_picking_support_asks_for_a_staff_role_then_applies(self):
        self.send_panels()
        self.bot.protection.quarantine_prompt = Mock()
        view = self.panel()
        self.assertNotIn(view.staff_role, view.children)
        await view.choose(self.click(), onboarding.PRESETS["support"][2], None)
        self.assertIn(view.staff_role, view.children)
        self.assertTrue(next(o for o in view.kind.options if o.value == "support").default)
        await view.choose(self.click(), view.extras, self.guild.mod)
        self.assertTrue(next(step for step in view.steps if step.key == "tickets").change)
        done = self.click()
        await view.apply.callback(done)
        embed = done.edit_original_response.await_args.kwargs["embed"]
        self.assertIn("complete", embed.title)
        self.assertLessEqual(len(embed), 6000)
        self.assertTrue(self.bot.community.enabled(100, "tickets"))
        self.assertNotIn(view.apply, view.children)
        self.assertFalse(onboarding.APPLYING)

    async def test_a_second_panel_cannot_apply_at_the_same_time(self):
        view, click = self.panel(), self.click()
        with patch.object(onboarding, "APPLYING", {100}):
            await view.apply.callback(click)
        click.response.send_message.assert_awaited_once()
        click.edit_original_response.assert_not_awaited()

    async def test_the_guide_is_posted_once_for_members(self):
        view, click = self.panel(), self.click()
        await view.guide.callback(click)
        self.guild.channels[0].send.assert_awaited_once()
        self.assertTrue(view.guide.disabled)


class EverythingCase(ProtectionCase):
    def setUp(self):
        super().setUp()
        make = self.guild.channel

        def channel(*args, **kwargs):
            made = make(*args, **kwargs)
            made.send = AsyncMock(return_value=NS(id=9000 + made.id, channel=made))
            return made

        self.guild.channel = channel
        self.guild.system_channel = self.guild.rules_channel = self.guild.public_updates_channel = None
        general = channel("general")
        general.is_news.return_value = False
        self.guild.text_channels = [general]
        self.guild.create_voice_channel = AsyncMock(
            side_effect=lambda name, *, category, reason: self.guild.channel(name, parent=category))
        self.guild.create_text_channel = AsyncMock(
            side_effect=lambda name, *, overwrites=None, **_: self.guild.channel(name, overwrites=overwrites))
        self.owner = self.guild.members[99]
        self.bot.protection, self.bot.community = self.service, Community(self.root)
        self.bot.staff_ops = None
        self.bot.honeypot = Honeypot(self.bot, self.root)
        cogs = {"Suggestions": NS(root=self.root), "VoiceRooms": VoiceRooms(self.bot), "ChatBackup": chat_backup(self.bot, self.root),
                "Confessions": Confessions(self.bot, self.root), "Birthdays": Birthdays(self.bot, self.root)}
        self.bot.get_cog = cogs.get
        self.ctx = NS(bot=self.bot, guild=self.guild, author=self.owner, clean_prefix=".")

    def click(self, user=None):
        return NS(guild=self.guild, guild_id=self.guild.id, channel=self.guild.channels[0], user=user or self.owner,
                  message=None, response=AsyncMock(), followup=AsyncMock(), edit_original_response=AsyncMock())


class EverythingTests(EverythingCase):
    async def chosen(self):
        view = onboarding.AutoSetupView(self.ctx, plan(self.bot, self.guild))
        await view.choose(self.click(), tuple(onboarding.EXTRAS), self.guild.mod, True)
        return view

    async def test_choosing_literally_everything_only_shows_a_preview(self):
        before = len(self.guild.channels), self.service.config(100), self.bot.community.config(100)
        view = await self.chosen()
        self.assertEqual((len(self.guild.channels), self.service.config(100), self.bot.community.config(100)), before)
        shown = onboarding.setup_embed(self.guild, view.steps, prefix=".", everything=True)
        self.assertIn("acts on people by itself", shown.description)
        self.assertLessEqual(len(shown), 6000)
        self.assertTrue(next(option for option in view.kind.options if option.value == onboarding.LITERALLY).default)

    async def test_applying_it_turns_on_every_feature_and_says_what_is_next(self):
        view, click = await self.chosen(), self.click()
        await view.apply.callback(click)
        click.followup.send.assert_not_awaited()
        result, guide = click.edit_original_response.await_args.kwargs["embeds"]
        self.assertLessEqual(len(result) + len(guide), 6000)
        self.assertEqual([name for name, on in self.bot.community.module_status(100).items() if not on], [])
        self.assertEqual(full_protection(self.service.config(100)), {})
        self.assertEqual([step.key for step in server_setup.more_steps(self.bot, self.guild) if step.status != "Already on"], ["images"])
        self.assertIn("trustbots", guide.description)
        count = len(self.guild.channels)
        self.assertEqual(await server_setup.apply_more(self.bot, self.guild, self.owner, server_setup.MORE), ({}, {}))
        self.assertEqual(len(self.guild.channels), count)

    async def test_ordinary_everything_still_never_punishes(self):
        view = onboarding.AutoSetupView(self.ctx, plan(self.bot, self.guild))
        await view.choose(self.click(), tuple(onboarding.EXTRAS), self.guild.mod)
        await view.apply.callback(self.click())
        cfg = self.service.config(100)
        self.assertEqual((cfg["antinuke"], cfg["raid_mode"], cfg.get("guard_integrations")), ("alerts", "alerts", None))
        self.assertEqual(cfg["recovery"], "auto")
        self.assertFalse(server_setup.more_ready(self.bot, self.guild, "honeypot"))

    async def test_the_recommended_threshold_is_used_and_explained(self):
        step = next(step for step in plan(self.bot, self.guild) if step.key == "antinuke")
        self.assertEqual((step.choice, step.change), ("harsh", "Alerts only, the first time it happens"))
        full = next(step for step in server_setup.more_steps(self.bot, self.guild) if step.key == "fullprotection")
        self.assertIn("one ban or channel rename", full.change)
        await apply_plan(self.bot, self.guild, self.owner, plan(self.bot, self.guild))
        cfg = self.service.config(100)
        self.assertEqual((cfg["antinuke"], cfg["preset"], cfg["threshold"]), ("alerts", "harsh", 1))

    async def test_a_chosen_threshold_wins_over_the_recommended_one(self):
        await apply_plan(self.bot, self.guild, self.owner, plan(self.bot, self.guild, "light"))
        self.assertEqual(self.service.config(100)["threshold"], 5)
        self.assertEqual(full_protection({"antinuke": "alerts", "preset": "custom", "threshold": 9, "window": 9})
                         .get("threshold"), None)
        self.assertEqual(full_protection({}, "medium")["threshold"], 3)

    def test_chosen_presets_and_spam_timeouts_are_kept(self):
        self.service.update(100, antinuke="quarantine", preset="harsh", threshold=1, window=30, automod="delete", spam_timeout=600)
        changes = full_protection(self.service.config(100))
        self.assertFalse({"antinuke", "preset", "threshold", "window", "automod", "spam_timeout"} & set(changes))
        self.assertTrue(changes["guard_integrations"])

    async def test_set_up_everything_on_the_antinuke_page_works_in_one_go(self):
        panel = SecurityPanel(self.ctx, self.service, "antinuke")
        self.assertIn("Set up everything", [getattr(item, "label", None) for item in panel.children])
        view, click = FullProtectionView(self.ctx, self.service), self.click()
        self.assertIn("Quarantines anyone", view.embed().description)
        await view.confirm.callback(click)
        self.assertEqual(full_protection(self.service.config(100)), {})
        self.assertIn("What to do next", str(click.edit_original_response.await_args.kwargs["embed"].to_dict()))
        panel = SecurityPanel(self.ctx, self.service, "antinuke")
        self.assertNotIn("Set up everything", [getattr(item, "label", None) for item in panel.children])

    async def test_only_the_owner_can_turn_on_full_protection(self):
        before = self.service.config(100)
        view, click = FullProtectionView(self.ctx, self.service), self.click(self.guild.members[1])
        self.assertFalse(await view.interaction_check(click))
        with self.assertRaises(discord.ext.commands.CommandError):
            await turn_on_full_protection(self.service, self.guild, self.guild.members[1])
        self.assertEqual(self.service.config(100), before)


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
        self.assertIn("`!`", embed.description)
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

    async def test_joining_a_server_makes_no_channel_and_changes_no_settings(self):
        self.service.state.mutate(100, lambda _: None)
        self.guild.create_text_channel = AsyncMock()
        self.bot.get_cog = lambda name: NS(returned=AsyncMock(return_value=False))
        with patch.object(onboarding, "welcome_channel", lambda guild: self.channel):
            await self.cog.on_guild_join(self.guild)
        self.channel.send.assert_awaited_once()
        self.guild.create_text_channel.assert_not_awaited()
        self.assertEqual(self.settings(), ("off", "off", "off"))
        self.assertFalse(self.service.state.data.get("100"))

    async def test_coming_back_says_so_and_puts_the_look_back(self):
        for worked in (True, False):
            cog = NS(returned=AsyncMock(return_value=True), restore=AsyncMock(return_value=worked))
            self.bot.get_cog = lambda name, cog=cog: cog
            with patch.object(onboarding, "welcome_channel", lambda guild: self.channel):
                await self.cog.on_guild_join(self.guild)
            cog.restore.assert_awaited_once_with(self.guild)
            embed = self.channel.send.await_args.kwargs["embed"]
            self.assertIn("Good to be back", embed.title)
            self.assertIn("settings are back", embed.description)
            self.assertEqual("couldn't put my look back" in embed.description, not worked)
            self.assertNotIn("Get set up", [field.name for field in embed.fields])

    def test_nothing_runs_on_a_timer_or_at_startup_to_turn_protection_on(self):
        from discord.ext import tasks

        self.assertFalse([name for name, value in vars(Onboarding).items() if isinstance(value, tasks.Loop)])
        self.assertEqual({name for name, _ in self.cog.get_listeners()}, {"on_guild_join", "on_message"})

    async def test_only_the_owner_can_answer_and_no_is_remembered(self):
        button = onboarding.StarterButton("off", 100)
        click = NS(client=self.bot, user=self.guild.members[1], response=AsyncMock(), edit_original_response=AsyncMock())
        await button.callback(click)
        self.assertNotIn("antinuke", self.service.state.data["100"])
        click.user = self.guild.members[99]
        await button.callback(click)
        self.assertEqual(self.settings(), ("off", "off", "off"))
        self.assertEqual(self.service.state.data["100"]["starter"], "declined")

    async def test_owner_pressing_yes_on_an_old_notice_makes_a_private_alert_channel(self):
        self.service.state.mutate(100, lambda _: None)
        click = NS(client=self.bot, user=self.guild.members[99], response=AsyncMock(), edit_original_response=AsyncMock())
        await onboarding.StarterButton("on", 100).callback(click)
        created = self.guild.get_channel(self.service.config(100)["alert_channel"])
        self.assertIs(created.overwrites[self.guild.default_role].view_channel, False)
        self.assertEqual(self.settings(), ("alerts", "delete", "approval"))
