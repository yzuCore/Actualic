import asyncio
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

from community import song_clock
from community.song_bars import CardBar
from community.song_clock import BrowserSongs, Playing, look, newest, on_profile
from community.stats_fm import BrowserPanel, WebScrobbler, browser_link, forget_member, run
from tests.test_web_verification import ENV

NOW = 1_800_000_000.0


def message(event="nowplaying", position=30, title="Paper Lanterns", sent=None, **parsed):
    song = {"parsed": {"track": title, "artist": "The Example Band", "duration": 200, "currentTime": position, **parsed},
            "processed": {}, "metadata": {}}
    return {"eventName": event, "time": sent, "data": {"song": song}}


class MessageTests(unittest.TestCase):
    def setUp(self):
        self.songs = BrowserSongs()
        clock = patch.object(song_clock.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.now = NOW

    def hear(self, *args, **kwargs):
        self.songs.hear(1, message(*args, **kwargs))
        return self.songs.get(1)

    def test_a_playing_song_is_placed_by_its_position(self):
        heard = self.hear(position=30)
        self.assertAlmostEqual(heard.began, NOW - 30, delta=1)
        self.assertTrue(heard.playing)

    def test_a_pause_holds_the_place_until_it_resumes(self):
        self.hear(position=30)
        self.now += 12
        self.assertEqual(self.hear("paused", 42).held, 42)
        self.now += 60
        self.assertAlmostEqual(self.hear("resumedplaying", 42).began, self.now - 42, delta=1)

    def test_players_without_a_position_still_pause_and_resume(self):
        self.hear(position=30)
        self.now += 10
        self.assertAlmostEqual(self.hear("paused", None).held, 40, delta=1)
        self.now += 100
        self.assertAlmostEqual(self.hear("resumedplaying", None).began, self.now - 40, delta=1)

    def test_an_unknown_place_is_never_guessed(self):
        self.assertIsNone(self.hear(position=None).began)

    def test_messages_that_arrive_out_of_order_are_ignored(self):
        self.hear("paused", 42, sent=2000)
        self.assertFalse(self.hear("resumedplaying", 40, sent=1000).playing)

    def test_songs_and_pauses_are_forgotten_when_over(self):
        self.hear(position=30)
        self.now += 300
        self.assertIsNone(self.songs.get(1))
        self.hear("paused", 30)
        self.now += song_clock.PAUSE_KEPT + 1
        self.assertIsNone(self.songs.get(1))
        self.assertFalse(self.songs.latest)

    def test_other_events_change_nothing_at_all(self):
        self.songs.hear(1, message("scrobble"))
        self.songs.hear(1, message("loved"))
        self.assertIsNone(self.songs.get(1))

    def test_strange_numbers_are_treated_as_missing(self):
        for value in (-5, float("nan"), float("inf"), True, "30", 1e12, [1]):
            with self.subTest(value=value):
                self.songs.forget(1)
                self.assertIsNone(self.hear(position=value).began)

    def test_a_browser_pause_beats_a_slow_discord_profile(self):
        self.hear(position=30)
        shown = Playing("Paper Lanterns", "The Example Band", NOW - 30, 200)
        self.assertIs(newest(shown, self.songs.get(1)), shown)
        self.assertIsNone(newest(shown, self.hear("paused", 30)))

    def test_carrying_on_elsewhere_beats_an_old_pause(self):
        heard = self.hear("paused", 30)
        self.now += 60
        carried_on = Playing("Paper Lanterns", "The Example Band", self.now - 31, 200)
        self.assertIs(newest(carried_on, heard), carried_on)
        another = Playing("Glass Rivers", "Someone Else", self.now - 5, 180)
        self.assertIs(newest(another, heard), another)

    def test_a_resume_is_believed_before_discord_catches_up(self):
        stale = Playing("Paper Lanterns", "The Example Band", NOW - 90, 200)
        heard = self.hear("resumedplaying", 30)
        self.assertAlmostEqual(newest(stale, heard).began, NOW - 30, delta=1)
        self.now += song_clock.CATCH_UP + 1
        self.assertIs(newest(stale, heard), stale)

    def test_without_a_browser_the_profile_decides_alone(self):
        bot = NS(get_user=lambda _: None)
        self.assertIsNone(on_profile(bot, 1))
        bot.browser_songs = self.songs
        self.hear(position=30)
        self.assertEqual(on_profile(bot, 1).title, "Paper Lanterns")
        self.assertIsNone(on_profile(bot, 2))


class CardTests(unittest.IsolatedAsyncioTestCase):
    async def test_looking_while_paused_says_paused(self):
        songs = BrowserSongs()
        songs.hear(1, message("paused", 42))
        bot = NS(browser_songs=songs, now_playing=NS(users=lambda: {}), get_user=lambda _: None)
        sight = await look(bot, 1)
        self.assertFalse(sight.reading.playing)
        self.assertAlmostEqual(sight.reading.taken - sight.reading.between[1], 42, delta=0.1)

    async def test_the_song_bar_holds_then_moves_again(self):
        songs = BrowserSongs()
        bot = NS(browser_songs=songs, get_user=lambda _: None)
        embed = NS(copy=lambda: None)
        bar = CardBar(bot, NS(author=NS(id=1), guild=None), NS(embeds=[embed]), None, "Paper Lanterns", "The Example Band")
        songs.hear(1, message("paused", 42))
        self.assertTrue(await bar.find())
        self.assertEqual(bar.held, 42)
        songs.hear(1, message("resumedplaying", 42))
        self.assertTrue(await bar.find())
        self.assertIsNone(bar.held)


class LinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.browser = WebScrobbler(self.root, BrowserSongs())
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)

    async def token(self, member=1):
        return (await self.browser.link(member)).rpartition("/")[2]

    async def test_a_new_link_replaces_the_older_one(self):
        body = json.dumps(message()).encode()
        old, new = await self.token(), await self.token()
        self.assertEqual(await self.browser.receive(old, body), 404)
        self.assertIsNone(self.browser.songs.get(1))
        self.assertEqual(await self.browser.receive(new, body), 200)
        self.assertEqual(self.browser.songs.get(1).title, "Paper Lanterns")

    async def test_the_link_itself_is_never_saved(self):
        token = await self.token()
        saved = b"".join(path.read_bytes() for path in self.root.rglob("*") if path.is_file())
        self.assertNotIn(token.encode(), saved)

    async def test_disconnecting_stops_messages_and_forgets_the_song(self):
        token, body = await self.token(), json.dumps(message()).encode()
        await self.browser.receive(token, body)
        await self.browser.unlink(1)
        self.assertIsNone(self.browser.songs.get(1))
        self.assertEqual(await self.browser.receive(token, body), 404)

    async def test_deleting_a_profile_removes_only_their_link(self):
        await self.token(1)
        await self.token(2)

        def check(db):
            forget_member(db, 1)
            return browser_link(db, member=1), browser_link(db, member=2)

        gone, kept = await asyncio.to_thread(run, self.root, check)
        self.assertIsNone(gone)
        self.assertEqual(kept[0], 2)

    async def test_nonsense_messages_are_refused_without_a_crash(self):
        token = await self.token()
        for body in (b"", b"[]", b"5", b"{}", b"\xff", b"[" * 60000, b'{"eventName": "paused", "data": {"song": {"parsed": {}}}}',
                     b'{"eventName": ["paused"]}'):
            with self.subTest(body=body[:20]):
                self.assertEqual(await self.browser.receive(token, body), 400)
        self.assertIsNone(self.browser.songs.get(1))

    async def test_the_link_is_only_shown_to_its_owner(self):
        panel = BrowserPanel(NS(author=NS(id=1), clean_prefix="."), self.browser, False)
        press = NS(user=NS(id=1), response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()),
                   edit_original_response=AsyncMock())
        await panel.connect.callback(press)
        sent = press.followup.send.await_args.kwargs
        self.assertTrue(sent["ephemeral"])
        self.assertIn("/song/", sent["embed"].description)
        self.assertNotIn("/song/", press.edit_original_response.await_args.kwargs["embed"].description)
        self.assertEqual([item.label for item in panel.children], ["New link", "Disconnect", "Get Web Scrobbler"])


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import aiohttp
        from aiohttp import web
        from dashboard.server import start_dashboard

        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.browser = WebScrobbler(Path(folder.name), BrowserSongs())
        bot = NS(application_id=1, guilds=[], is_ready=lambda: True, get_cog=lambda _: None, web_scrobbler=self.browser)
        bind = web.TCPSite
        with patch("dashboard.server.web.TCPSite", side_effect=lambda runner, host, _: bind(runner, host, 0)):
            runner = await start_dashboard(bot)
        self.addAsyncCleanup(runner.cleanup)
        self.path = (await self.browser.link(1)).removeprefix("https://verify.example.test")
        self.base = "http://127.0.0.1:" + str(runner.addresses[0][1])
        self.http = aiohttp.ClientSession()
        self.addAsyncCleanup(self.http.close)

    async def post(self, path, body, **headers):
        headers = {"Host": "verify.example.test", "X-Actualic-Edge-Key": "k" * 43, **headers}
        async with self.http.post(self.base + path, data=body, headers=headers) as answer:
            return answer.status

    async def test_a_message_arrives_through_the_private_link(self):
        body = message()
        body["data"]["song"]["noRegex"] = "x" * 20000
        self.assertEqual(await self.post(self.path, json.dumps(body)), 200)
        self.assertAlmostEqual(self.browser.songs.get(1).began, time.time() - 30, delta=3)

    async def test_wrong_links_hosts_and_sizes_are_refused(self):
        body = json.dumps(message())
        self.assertEqual(await self.post("/song/" + "A" * 43, body), 404)
        self.assertEqual(await self.post("/song/short", body), 404)
        self.assertEqual(await self.post(self.path, "x" * 70000), 413)
        self.assertEqual(await self.post(self.path, body, **{"X-Actualic-Edge-Key": "wrong"}), 403)
        self.assertEqual(await self.post(self.path, body, Host="127.0.0.1:8765"), 404)
        self.assertIsNone(self.browser.songs.get(1))


if __name__ == "__main__":
    unittest.main()
