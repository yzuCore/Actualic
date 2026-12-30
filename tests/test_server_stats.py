from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from PIL import Image

from community import levels, server_stats, stats_card
from community.server_stats import Count, Stats, read_board, read_server
from core.command_ui import BriefUsageError, UsageError
from database.storage import _connection
from tests.fixtures import CommunityCase

TODAY = 20_000


class StatsCase(CommunityCase):
    def setUp(self):
        super().setUp()
        levels.LevelStore(self.root).create()
        self.svc.change(self.guild.id, modules={"levels": True}, insights=True)
        self.guild.name, self.guild.icon, self.guild.member_count = "Harbour Lounge", None, 40
        self.general, self.hidden = self.guild.channel("general"), self.guild.channel("hidden")
        for member in (4, 5):
            self.guild.members[member].display_avatar = None
        clock = patch.object(server_stats, "today", return_value=TODAY)
        clock.start()
        self.addCleanup(clock.stop)
        self.cog = Stats(self.bot, self.root)
        self.cog.face = AsyncMock(return_value=None)
        typing = MagicMock(__aenter__=AsyncMock(), __aexit__=AsyncMock(return_value=False))
        self.ctx = NS(guild=self.guild, author=self.guild.members[5], channel=self.general, clean_prefix=".", send=AsyncMock(),
                      typing=lambda: typing, bot=self.bot)

    def xp(self, *rows):
        with _connection(self.root) as db:
            db.executemany("INSERT INTO activity_daily VALUES(?,?,?,?)", [(guild, TODAY - ago, member, xp) for guild, ago, member, xp in rows])

    def hours(self, *rows):
        with _connection(self.root) as db:
            db.executemany("INSERT INTO community_insights VALUES(?,?,?,?,?)",
                           [(self.guild.id, (TODAY - ago) * 24 + hour, kind, channel, count) for ago, hour, kind, channel, count in rows])

    async def words(self, name, text=""):
        self.ctx.send.reset_mock()
        await getattr(Stats, name).callback(self.cog, self.ctx, **{{"stats": "days", "server": "days", "member": "member", "channel": "channel",
                                                                    "compare": "who", "leaderboard": "what"}[name]: text})
        sent = self.ctx.send.await_args.kwargs
        self.assertFalse(sent["allowed_mentions"].users)
        with Image.open(sent["file"].fp) as picture:
            self.assertEqual(picture.size, (1200, 675))
        return sent["file"].description


class CountingTests(StatsCase):
    def test_changes_compare_full_days_and_need_the_whole_period_before(self):
        days = {TODAY - ago: 10 for ago in range(8, 15)} | {TODAY - ago: 20 for ago in range(1, 8)} | {TODAY: 1}
        self.assertEqual(Count(days, TODAY - 14).change(7), 1.0)
        self.assertIsNone(Count(days, TODAY - 13).change(7))
        self.assertIsNone(Count({}, TODAY - 60).change(7))
        self.assertEqual(Count(days, TODAY - 14).total(7), 121)

    def test_other_servers_are_never_counted(self):
        self.xp((self.guild.id, 0, 5, 30), (999, 0, 5, 5000), (999, 0, 4, 5000))
        self.assertEqual(read_server(self.root, self.guild.id)["xp"].total(7), 30)
        self.assertEqual(read_board(self.root, self.guild.id, "members", 7), [(5, 30)])

    def test_reading_works_before_anything_has_been_counted(self):
        with _connection(self.root) as db:
            for table in ("activity_daily", "community_insights", "activity"):
                db.execute(f"DROP TABLE {table}")
        self.assertEqual(read_server(self.root, 1)["messages"].total(30), 0)
        self.assertEqual(server_stats.read_member(self.root, 1, 2)[1:], (0, None))
        self.assertEqual(read_board(self.root, 1, "channels", 7), [])


class CommandTests(StatsCase):
    async def test_the_server_picture_shows_only_what_is_being_counted(self):
        self.xp((self.guild.id, 1, 5, 30), (self.guild.id, 1, 4, 20))
        self.hours((1, 3, "messages", self.general.id, 12), (1, 3, "joins", 0, 2), (1, 4, "voice_minutes", 0, 150))
        words = await self.words("stats")
        for part in ("last 7 days", "Messages: 12", "In voice: 2h", "Joined: 2", "XP earned: 50", "Active members: 2"):
            self.assertIn(part, words)
        self.svc.change(self.guild.id, insights=False)
        words = await self.words("server", "30")
        self.assertIn("last 30 days", words)
        self.assertNotIn("Messages", words)
        self.svc.change(self.guild.id, modules={"levels": False})
        with self.assertRaisesRegex(UsageError, "insights on"):
            await self.words("server")

    async def test_a_members_picture_has_their_xp_level_and_days(self):
        self.xp((self.guild.id, 0, 5, 30), (self.guild.id, 3, 5, 50))
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES(?,?,?,1)", (self.guild.id, 5, 420))
        words = await self.words("member")
        for part in ("XP earned: 80", "Active days: 2", "Best day: 50 XP", "Level: 4"):
            self.assertIn(part, words)
        with self.assertRaisesRegex(UsageError, "7 or 30"):
            await self.words("member", "14")

    async def test_a_channel_someone_cannot_see_stays_out_of_every_picture(self):
        self.hours((0, 9, "messages", self.general.id, 6), (0, 9, "messages", self.hidden.id, 60))
        self.hidden.permissions_for = lambda member: discord.Permissions.none()
        self.assertIn("Busiest hour: 09:00", await self.words("channel"))
        self.assertNotIn("hidden", await self.words("leaderboard", "channels"))
        with patch.object(server_stats.TextChannelReference, "convert", AsyncMock(return_value=self.hidden)):
            with self.assertRaisesRegex(BriefUsageError, "you can see"):
                await self.words("channel", "#hidden")

    async def test_two_members_or_two_periods_can_be_compared(self):
        self.xp(*((self.guild.id, ago, 5, 10) for ago in range(15)), *((self.guild.id, ago, 4, 20) for ago in range(7)))
        self.hours(*((ago, 9, "messages", self.general.id, 5 if ago < 8 else 3) for ago in range(16)))
        with patch.object(server_stats.MemberReference, "convert", AsyncMock(side_effect=[self.guild.members[5], self.guild.members[4]])):
            words = await self.words("compare", "@a @b")
        self.assertIn("70 XP", words)
        self.assertIn("140 XP", words)
        words = await self.words("compare")
        self.assertIn("Last 7 full days: 35 messages", words)
        self.assertIn("The 7 days before: 21 messages", words)

    async def test_people_who_left_are_not_on_the_leaderboard(self):
        self.xp((self.guild.id, 0, 5, 30), (self.guild.id, 0, 123456, 900))
        self.assertTrue((await self.words("leaderboard")).endswith(f"{self.guild.members[5].display_name}: 30"))
        with self.assertRaisesRegex(UsageError, "members or channels"):
            await self.words("leaderboard", "emojis")

    async def test_the_buttons_switch_between_a_week_and_a_month(self):
        self.xp((self.guild.id, 20, 5, 500), (self.guild.id, 0, 5, 30))
        await self.words("member")
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertTrue(view.week.disabled)
        press = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        await view.month.callback(press)
        self.assertIn("XP earned: 530", press.edit_original_response.await_args.kwargs["attachments"][0].description)
        self.assertTrue(view.month.disabled)
        self.assertFalse(view.week.disabled)


class DrawingTests(StatsCase):
    def test_number_lines_are_round_and_reach_the_top(self):
        for peak in (0, 1, 2, 3, 4, 5, 9, 10, 11, 19, 26, 99, 100, 101, 249, 999, 1001, 38_210, 10**9):
            with self.subTest(peak=peak):
                ticks = stats_card.steps(peak)
                self.assertGreaterEqual(ticks[-1], peak)
                self.assertLessEqual(len(ticks), 6)
                self.assertEqual(ticks, sorted(set(ticks)))

    def test_names_the_fonts_cannot_draw_use_the_username(self):
        self.assertEqual(stats_card.writable("𝓐𝓷𝓷 ✨", "ann"), "Ann")
        self.assertEqual(stats_card.writable("日本語", "nihon"), "nihon")
        self.assertEqual(stats_card.writable("Łukasz", "x"), "Łukasz")

    def test_a_broken_or_missing_picture_never_stops_the_card(self):
        for face in (None, b"not a picture"):
            self.assertTrue(stats_card.Card("W" * 200, "Last 7 days", face).png().getvalue().startswith(b"\x89PNG"))
