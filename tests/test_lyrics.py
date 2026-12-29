import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from aiohttp import web

from community import lyrics as words
from community.lyrics import Lyrics, LyricsFinder, clean_title
from community.lyrics_command import LyricsView, install_lyrics
from community.music_ui import music_card
from core.command_ui import UsageError

TIMED = "[00:01.00] first made up line\n[00:04.5]second *made up* line\n[00:09.000]\n[00:12.00][00:20.00] chorus of nothing"


def record(title="Song", artist="Artist", seconds=100, timed=TIMED, **more):
    return {"trackName": title, "artistName": artist, "duration": seconds, "syncedLyrics": timed,
            "plainLyrics": "one\n\ntwo", "instrumental": False, **more}


def finder(answers, clock=lambda: 0):
    found = LyricsFinder(clock)
    found.ask = AsyncMock(side_effect=answers)
    return found


class ReadingTests(unittest.TestCase):
    def test_timings_are_read_sorted_and_followed(self):
        lyrics = words.read(record())
        self.assertEqual(lyrics.times, (1000, 4500, 9000, 12000, 20000))
        self.assertEqual([lyrics.at(ms) for ms in (0, 1000, 4499, 99999)], [-1, 0, 0, 4])
        self.assertEqual((lyrics.wait(1000), lyrics.wait(4000), lyrics.wait(99999)), (3.5, words.PACE, 30))

    def test_an_excerpt_is_three_lines_with_markdown_escaped(self):
        lyrics = words.read(record())
        self.assertEqual(lyrics.excerpt(1).splitlines(), ["-# first made up line", "### second \\*made up\\* line", "-# \u200b"])
        self.assertIn("### ♪", lyrics.excerpt(-1))
        self.assertLess(len(Lyrics(("x" * 900,) * 3, (1, 2, 3)).excerpt(1)), 600)

    def test_a_line_is_found_by_phrase_then_by_its_words(self):
        lyrics = words.read(record())
        self.assertEqual([lyrics.search(text) for text in ("MADE up line", "line second", "nothing chorus", "absent", "!")],
                         [0, 1, 3, None, None])

    def test_titles_lose_labels_credits_and_the_artist_in_front(self):
        for given, wanted in (("SEMATARY - RED MIST PROD. SOMEONE", "RED MIST"), ("Close (feat. X)", "Close"),
                              ("Song (Official Lyric Video)", "Song"), ("Love - Hate", "Love - Hate")):
            self.assertEqual(clean_title(given, "Sematary"), wanted)

    def test_search_results_must_be_the_same_song_and_length(self):
        rows = [record("Song (Live)"), record(artist="Somebody"), record(seconds=140), "bad", record(timed=None), record(seconds=102)]
        self.assertTrue(words.best(rows, "Song", "Artist", 100).timed)
        self.assertIsNone(words.best(rows[:4], "Song", "Artist", 100))


class FinderTests(unittest.IsolatedAsyncioTestCase):
    async def test_found_missing_and_failed_answers_are_kept_for_different_times(self):
        now = [0]
        for answers, stays in (([record()], 6 * 3600), ([None, [], []], 1800), ([aiohttp.ClientError()], 60)):
            now[0] = 0
            found = finder([*answers, record(), []], lambda: now[0])
            first = await found.find("Song", "Artist", 100)
            asked = found.ask.await_count
            now[0] = stays - 1
            self.assertIs(await found.find("Song", "Artist", 100), first)
            self.assertEqual(found.ask.await_count, asked)
            now[0] = stays + 1
            self.assertIsNotNone(await found.find("Song", "Artist", 100))

    async def test_untimed_words_are_only_used_when_no_copy_is_timed(self):
        self.assertTrue((await finder([record(timed=None), [record()]]).find("Song", "Artist", 100)).timed)
        self.assertEqual((await finder([record(timed=None), [], []]).find("Song", "Artist", 100)).lines, ("one", "two"))

    async def test_joint_songs_credited_differently_need_the_right_length(self):
        rows = [record(artist="Dave & Friend", seconds=100), record(artist="Nobody", seconds=100)]
        self.assertTrue((await finder([None, [], rows]).find("Song", "Santan Dave", 100)).timed)
        self.assertIsNone(await finder([None, [], rows]).find("Song", "Santan Dave", 150))
        self.assertIsNone(await finder([None, []]).find("Song", "Santan Dave"))

    async def test_two_people_asking_at_once_share_one_request(self):
        found = finder([record()])
        await asyncio.gather(*(found.find("Song", "Artist", 100) for _ in range(5)))
        self.assertEqual(found.ask.await_count, 1)

    async def test_live_streams_and_nameless_songs_are_not_looked_up(self):
        found = finder([])
        self.assertIsNone(await found.for_track(NS(title="Song", author="Artist", is_stream=True, duration=1)))
        self.assertIsNone(await found.for_track(NS(title="Song", author=None, is_stream=False, duration=1000)))
        self.assertIsNone(await found.for_track(None))


class CardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.track = NS(source_name="soundcloud", title="Song", author="Artist", duration=100_000, is_stream=False)
        self.kept = {"lyrics": True}
        self.player = NS(current=self.track, _next=None, queue=[], paused=False, position=4200, fetch=self.kept.get)

    def test_the_card_shows_the_line_and_keeps_the_progress_bar(self):
        card = music_card(self.player, "nowplaying", lyrics=words.read(record()))
        self.assertIn("### second", card.description)
        self.assertEqual([field.name for field in card.fields][:1], ["Progress"])
        self.assertNotIn("Ends", [field.name for field in card.fields])
        self.assertIn("no timed lyrics", music_card(self.player, "nowplaying").description)
        self.kept.clear()
        self.assertNotIn("lyrics", music_card(self.player, "nowplaying").description)

    async def test_the_live_card_asks_for_words_only_while_they_are_on(self):
        from community.music_ui import refresh_playback_card

        async def run(on):
            self.kept["lyrics"] = on
            find, wake = AsyncMock(return_value=words.read(record())), asyncio.Event()
            wake.set()
            active = iter([True, False])
            message = NS(embeds=[music_card(self.player, "nowplaying")], edit=AsyncMock(side_effect=lambda **_: wake.set()))
            self.player.position += 5000
            await asyncio.wait_for(refresh_playback_card(message, self.player, self.track, lambda: next(active),
                                                         follow_queue=True, wake=wake, lyrics=find), 5)
            return find.await_count, message.edit.await_args_list[0].kwargs["embed"].description
        count, text = await run(True)
        self.assertEqual((count, "###" in text), (1, True))
        count, text = await run(False)
        self.assertEqual((count, "###" in text), (0, False))


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(command=lambda **_: lambda made: setattr(self, "run_command", made.callback if hasattr(made, "callback") else made),
                      lyrics=NS(find=AsyncMock(return_value=words.read(record()))),
                      lastfm_service=NS(request=AsyncMock(return_value={"track": {"duration": "100000"}})),
                      now_playing=NS(users=lambda: {"7": {"verified": True, "lastfm_username": "someone"}},
                                     current=AsyncMock(return_value={"song": "Song", "artist": "Artist", "cover": None}),
                                     features=NS(track_colour=AsyncMock(return_value=None))))
        install_lyrics(self.bot)
        self.message = NS(edit=AsyncMock())
        self.ctx = NS(author=NS(id=7), clean_prefix="?", send=AsyncMock(return_value=self.message))

    async def open_card(self, text=""):
        await self.run_command(self.ctx, text=text)
        return self.ctx.send.await_args.kwargs["view"]

    async def test_uses_your_lastfm_song_and_its_real_length(self):
        view = await self.open_card()
        self.bot.lyrics.find.assert_awaited_once_with("Song", "Artist", 100)
        self.assertIn("Press **Now**", self.ctx.send.await_args.kwargs["embed"].description)
        self.assertIsNone(view.task)

    async def test_a_phrase_opens_at_its_line_and_a_wrong_one_explains(self):
        self.assertEqual((await self.open_card("second line")).line, 1)
        with self.assertRaisesRegex(UsageError, "doesn't have that line"):
            await self.open_card("not in it")

    async def test_naming_a_song_never_reads_your_lastfm(self):
        await self.open_card("Song by Artist")
        self.bot.now_playing.current.assert_not_awaited()

    async def test_unlinked_missing_and_instrumental_songs_are_explained(self):
        self.bot.lyrics.find.return_value = None
        with self.assertRaisesRegex(UsageError, "No lyrics found"):
            await self.open_card()
        self.bot.lyrics.find.return_value = Lyrics(instrumental=True)
        with self.assertRaisesRegex(UsageError, "instrumental"):
            await self.open_card()
        self.bot.now_playing.users = dict
        with self.assertRaisesRegex(UsageError, "fmlogin"):
            await self.open_card()

    async def test_a_second_card_finishes_the_first(self):
        first = await self.open_card()
        await self.open_card()
        self.assertTrue(first.is_finished())
        self.assertIsNone(self.message.edit.await_args.kwargs["view"])


class FollowTests(unittest.IsolatedAsyncioTestCase):
    async def test_now_follows_the_song_pause_stops_it_and_the_end_tidies_up(self):
        lyrics = Lyrics(("a", "b", "c"), (5000, 5050, 5100))
        view = LyricsView(NS(author=NS(id=7)), ("Song", "Artist"), lyrics)
        view.message = NS(edit=AsyncMock())
        press = NS(response=NS(edit_message=AsyncMock()))
        with patch.object(words, "PACE", 0.01), patch("community.lyrics_command.LEAD", 0), \
                patch("community.lyrics_command.AFTER", 0.01):
            await view.now.callback(press)
            self.assertEqual(view.now.label, "Pause")
            await view.now.callback(press)
            self.assertEqual((view.now.label, view.task, view.started), ("Now", None, None))
            await view.now.callback(press)
            await asyncio.wait_for(view.task, 3)
        self.assertEqual((view.line, view.is_finished()), (2, True))
        self.assertIsNone(view.message.edit.await_args.kwargs["view"])

    async def test_untimed_words_can_be_read_but_not_followed(self):
        view = LyricsView(NS(author=NS(id=7)), ("Song", "Artist"), Lyrics(tuple("abcdefgh")))
        self.assertNotIn(view.now, view.children)
        press = NS(response=NS(edit_message=AsyncMock()))
        for expected in (3, 6, 7):
            await view.forward.callback(press)
            self.assertEqual(view.line, expected)


class WebPlayerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = NS(id=10, owner_id=1, unavailable=False)
        self.track = NS(source_name="soundcloud", title="Song", author="Artist", is_stream=False, duration=100_000,
                        artwork_url="https://i1.sndcdn.com/artworks-a-large.jpg", is_seekable=True)
        player = NS(current=self.track, is_connected=True, position=0, paused=False, queue=[], volume=80, filters={})
        self.bot = NS(is_ready=lambda: True, community=NS(enabled=lambda *_: True), get_guild=lambda _: self.guild,
                      audio=NS(player_manager=NS(get=lambda _: player)),
                      lyrics=NS(for_track=AsyncMock(return_value=words.read(record()))))

    async def ask(self, page, key=None, uid=1):
        from dashboard.tools import dashboard_tools, track_key

        query = {"page": page, "key": key or track_key(self.track)}
        return await dashboard_tools(self.bot, NS(query=query, method="GET"), self.guild, uid, None)

    async def test_the_page_gets_words_colour_and_cover_for_the_current_song(self):
        with patch("dashboard.tools.covers", NS(get=AsyncMock(return_value=0x123456),
                                                download=AsyncMock(return_value=b"\xff\xd8\xffpicture"))) as covers:
            self.assertIn('[1000, "first made up line"]', (await self.ask("song")).text)
            cover = await self.ask("cover")
            self.assertEqual(cover.content_type, "image/jpeg")
            self.assertIn("-t500x500.jpg", covers.download.await_args.args[0])
            covers.download.return_value = b"<svg>"
            with self.assertRaises(web.HTTPNotFound):
                await self.ask("cover")

    async def test_other_people_and_finished_songs_get_nothing(self):
        with self.assertRaises(web.HTTPForbidden):
            await self.ask("song", uid=2)
        with self.assertRaises(web.HTTPNotFound):
            await self.ask("song", key="old")

    async def test_ownership_is_checked_again_after_looking_up_the_words(self):
        async def lookup(_):
            self.guild.owner_id = 2

        self.bot.lyrics.for_track = lookup
        with patch("dashboard.tools.covers", NS(get=AsyncMock(return_value=None))), self.assertRaises(web.HTTPForbidden):
            await self.ask("song")

    async def test_seeking_volume_and_presets_follow_the_playback_rules(self):
        from community.music_controls import add_dashboard_controls
        from community.player_controls import player_revision

        player = self.bot.audio.player_manager.get(10)
        player._next, player.seek, player.set_volume, player.fetch = None, AsyncMock(), AsyncMock(), lambda _: None
        self.bot.feature_state = NS(data={})
        actor, deny = NS(id=1, voice=NS(channel=object())), Mock()
        add_dashboard_controls(self.bot, {}, lambda *_: True, deny)

        async def send(action, value):
            await self.bot.dashboard_playback(self.guild, actor, action, player_revision(player, []), None, value)

        await send("seek", 5000)
        await send("volume", 40)
        player.seek.assert_awaited_once_with(5000)
        player.set_volume.assert_awaited_once_with(40)
        for action, value in (("seek", 100_000), ("seek", -1), ("seek", "5"), ("volume", 500), ("preset", "loud")):
            with self.assertRaises(UsageError):
                await send(action, value)
        deny.side_effect = UsageError("DJ only")
        with self.assertRaises(UsageError):
            await send("volume", 10)
