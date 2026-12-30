import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import aiohttp

from community import listening_card as listening, stats_fm
from community.stats_fm import StatsFm
from core.command_ui import UsageError
from database.storage import _connection

HOUR = 3600000


def totals(plays=30, ms=2 * HOUR):
    return {"durationMs": ms, "count": plays, "cardinality": {"tracks": 12, "artists": 1, "albums": 3}}


class Answers:
    def __init__(self):
        self.asked, self.refuse, self.now, self.before = [], {}, totals(), totals(ms=HOUR)

    async def __call__(self, url, **params):
        path = url.partition("/users/")[2].partition("/")[2]
        self.asked.append((path, params))
        if status := self.refuse.get(path):
            raise aiohttp.ClientResponseError(Mock(), (), status=status)
        if path == "streams/stats":
            earlier = params.get("before", time.time() * 1000) < (time.time() - 3600) * 1000
            return {"items": self.before if earlier else self.now}, True
        return {"items": {
            "streams/stats/dates": {"hours": {"22": {"durationMs": 9, "count": 1}}, "weekDays": {"7": {"durationMs": 9, "count": 1}}},
            "top/artists": [{"streams": 8, "playedMs": HOUR, "artist": {"name": "Some *Artist*", "image": "https://elsewhere.example/a.jpg"}}],
            "top/genres": [{"genre": {"tag": "dream pop"}}]}[path]}, True


class ListeningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.stats, self.answers = StatsFm(self.root), Answers()
        self.stats.ask = self.answers
        self.member = NS(id=7, display_name="Someone")
        self.message = NS(edit=AsyncMock())
        self.ctx = NS(author=self.member, clean_prefix="!", typing=lambda: AsyncMock(), send=AsyncMock(return_value=self.message))
        self.cog = listening.ListeningCard(NS(stats_fm=self.stats))

    async def page(self, period="week", zone="Europe/London"):
        return await listening.make_page(self.stats, self.member, "abc", period, zone)

    async def open(self):
        await self.stats.link(7, "abc")
        await listening.ListeningCard.listening.callback(self.cog, self.ctx)
        return self.ctx.send.await_args.kwargs

    def test_each_period_asks_for_its_own_dates(self):
        now = datetime(2026, 7, 10, 15, 30, tzinfo=timezone.utc).timestamp()
        self.assertEqual(listening.window("life", None, now), {"range": "lifetime"})
        week = listening.window("week", None, now)
        self.assertEqual(week["before"] - week["after"], 7 * 24 * HOUR)
        self.assertEqual(now * 1000 - listening.window("today", None, now)["after"], 15.5 * HOUR)
        with patch.object(listening, "local", return_value=timezone(timedelta(hours=9))):
            self.assertEqual(now * 1000 - listening.window("today", "Asia/Tokyo", now)["after"], 0.5 * HOUR)

    async def test_the_card_shows_time_plays_and_favourites(self):
        embed, picture = await self.page()
        self.assertIn("## 2h 0m\n30 plays · 12 songs · 1 artist\n-# 1h 0m more than the 7 days before", embed.description)
        self.assertEqual([field.value for field in embed.fields], [r"**Some \*Artist\***" + "\n1h 0m", "**Dream pop**"])
        self.assertIsNone(embed.thumbnail.url)
        self.assertTrue(picture.startswith(b"\x89PNG"))

    async def test_an_artist_without_a_picture_gets_their_album_cover(self):
        cover = "https://i.scdn.co/image/cover"
        self.stats.ask = AsyncMock(return_value=({"items": [{"image": None}, {"image": cover}]}, True))
        self.assertEqual(await listening.picture_of(self.stats, {"id": 5, "image": None}), cover)
        self.assertTrue(self.stats.ask.await_args.args[0].endswith("/v1/artists/5/albums"))
        self.stats.ask.return_value = ({"items": []}, True)
        self.assertIsNone(await listening.picture_of(self.stats, {"id": 5, "image": None}))

    async def test_no_clock_is_shown_without_a_time_zone(self):
        embed, picture = await self.page(zone=None)
        self.assertIsNone(picture)
        self.assertIn("time zone", embed.footer.text)
        self.assertNotIn("streams/stats/dates", [path for path, _ in self.answers.asked])

    async def test_private_favourites_are_left_out_of_the_card(self):
        self.answers.refuse = {"top/artists": 403, "top/genres": 403, "streams/stats/dates": 500}
        embed, picture = await self.page()
        self.assertEqual((len(embed.fields), picture), (0, None))
        self.assertIn("2h 0m", embed.description)

    async def test_private_or_missing_stats_explain_what_to_do(self):
        for status, words in ((403, "private"), (500, "isn't responding")):
            self.answers.refuse = {"streams/stats": status}
            with self.assertRaisesRegex(UsageError, words):
                await self.page("life")
        self.answers.refuse, self.answers.now = {}, None
        self.stats.ask = AsyncMock(return_value=(None, True))
        with self.assertRaisesRegex(UsageError, "find your profile"):
            await self.page()

    async def test_a_quiet_period_says_nothing_was_played(self):
        self.answers.now = totals(0, 0)
        embed, picture = await self.page("today")
        self.assertEqual((embed.description, picture), ("Nothing played yet.", None))

    async def test_someone_without_a_profile_is_offered_the_connect_card(self):
        await listening.ListeningCard.listening.callback(self.cog, self.ctx)
        sent = self.ctx.send.await_args.kwargs
        self.assertIsInstance(sent["view"], stats_fm.LinkPanel)
        self.assertIn("!listening", sent["embed"].description)
        self.assertEqual(self.answers.asked, [])

    async def test_a_slower_answer_never_replaces_a_newer_choice(self):
        view = (await self.open())["view"]
        gate, real = asyncio.Event(), view.page

        async def page(period):
            if period == "life":
                await gate.wait()
            return await real(period)

        view.page = page
        def press():
            return NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        slow, quick = press(), press()
        waiting = asyncio.create_task(view.turn(slow, "life"))
        await asyncio.sleep(0)
        await view.turn(quick, "month")
        gate.set()
        await waiting
        quick.edit_original_response.assert_awaited_once()
        slow.edit_original_response.assert_not_awaited()
        self.assertTrue(view.month.disabled)

    async def test_a_failed_button_keeps_the_card_and_tells_only_them(self):
        view = (await self.open())["view"]
        self.answers.refuse = {"streams/stats": 500}
        press = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        await view.turn(press, "life")
        press.edit_original_response.assert_not_awaited()
        self.assertTrue(press.followup.send.await_args.kwargs["ephemeral"])
        self.assertEqual(view.period, "week")

    async def test_the_time_zone_is_saved_and_forgotten_with_the_profile(self):
        self.assertFalse(await self.stats.set_zone(7, "Asia/Tokyo"))
        view = (await self.open())["view"]
        picker = listening.ZonePicker(view)
        self.assertEqual(len(picker.pick.options), 25)
        press = NS(user=self.member, response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
        with patch.object(type(picker.pick), "values", ["Asia/Tokyo"]):
            await picker.pick.callback(press)
        self.assertEqual(await self.stats.zone(7), "Asia/Tokyo")
        self.assertEqual(self.message.edit.await_args.kwargs["attachments"][0].filename, "listening.png")
        with _connection(self.root) as db:
            stats_fm.forget_member(db, 7)
        self.assertIsNone(await self.stats.zone(7))

    def test_the_clock_draws_with_a_dark_or_a_light_colour(self):
        for colour in (0x000000, 0xFFFFFF):
            for days in (None, [0] * 6 + [5]):
                self.assertTrue(listening.draw_clock([0] * 23 + [1], days, colour).startswith(b"\x89PNG"))


if __name__ == "__main__":
    unittest.main()
