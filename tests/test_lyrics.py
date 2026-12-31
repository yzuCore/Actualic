import asyncio
import json
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import discord
from aiohttp import web

from community import lyrics as words
from community.lyrics import Lyrics, LyricsFinder, clean_title
from community.lyrics_command import CardLyrics, LyricsView, install_lyrics, show_whole_song, song_pages
from community import lyrics_sync as sync
from community import song_clock
from community.music_ui import music_card
from core.command_ui import UsageError

TIMED = "[00:01.00] first made up line\n[00:04.5]second *made up* line\n[00:09.000]\n[00:12.00][00:20.00] chorus of nothing"


def record(title="Song", artist="Artist", seconds=100, timed=TIMED, **more):
    return {"trackName": title, "artistName": artist, "duration": seconds, "syncedLyrics": timed,
            "plainLyrics": "one\n\ntwo", "instrumental": False, **more}


def spotify(title, artist, seconds_in, length=100):
    began = (time.time() - seconds_in) * 1000
    return discord.Spotify(details=title, state=artist, timestamps={"start": began, "end": began + length * 1000},
                           assets={"large_image": "spotify:abc", "large_text": "Album"}, party={}, sync_id="1", session_id="1")


def finder(answers, clock=lambda: 0):
    found = LyricsFinder(clock)
    found.ask = AsyncMock(side_effect=answers)
    found.second = AsyncMock(return_value=None)
    return found


class ReadingTests(unittest.TestCase):
    def test_timings_are_read_sorted_and_followed(self):
        lyrics = words.read(record())
        self.assertEqual(lyrics.times, (1000, 4500, 9000, 12000, 20000))
        self.assertEqual([lyrics.at(ms) for ms in (0, 1000, 4499, 99999)], [-1, 0, 0, 4])
        with patch.object(words, "PACE", 2):
            self.assertEqual((lyrics.wait(1000), lyrics.wait(4000), lyrics.wait(99999)), (3.5, 2, 30))
            self.assertEqual(lyrics.wait(4000, 0.1), 0.5)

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

    async def test_a_usual_length_ignores_other_songs_and_failures(self):
        rows = [record(seconds=95), record(seconds=95.4), record(seconds=300), record("Other", seconds=10), record(artist="Nobody", seconds=5)]
        self.assertEqual(await finder([rows]).length("Song", "Artist"), 95.4)
        self.assertIsNone(await finder([[]]).length("Song", "Artist"))
        self.assertIsNone(await finder([aiohttp.ClientError()]).length("Song", "Artist"))

    async def test_joint_songs_credited_differently_need_the_right_length(self):
        rows = [record(artist="Dave & Friend", seconds=100), record(artist="Nobody", seconds=100)]
        self.assertTrue((await finder([None, [], rows]).find("Song", "Santan Dave", 100)).timed)
        self.assertIsNone(await finder([None, [], rows]).find("Song", "Santan Dave", 150))
        self.assertIsNone(await finder([None, []]).find("Song", "Santan Dave"))

    async def test_two_people_asking_at_once_share_one_request(self):
        found = finder([record()])
        await asyncio.gather(*(found.find("Song", "Artist", 100) for _ in range(5)))
        self.assertEqual(found.ask.await_count, 1)

    async def test_a_second_place_is_asked_only_when_the_first_has_nothing(self):
        for answers, row, wanted in (([record()], record(), "LRCLIB"), ([None, [], []], record(), "LRCMux"),
                                     ([aiohttp.ClientError()], record(), "LRCMux"), ([None, [], []], record(seconds=140), None),
                                     ([None, [], []], record(artist="Somebody"), None), ([None, [], []], None, None)):
            found = LyricsFinder(lambda: 0)
            found.ask = AsyncMock(side_effect=[*answers, row])
            lyrics = await found.find("Song", "Artist", 100)
            self.assertEqual(lyrics.source if lyrics else None, wanted)
            self.assertEqual(found.ask.await_count, len(answers) + (wanted != "LRCLIB"))

    async def test_one_busy_service_does_not_stop_the_other(self):
        found = LyricsFinder(lambda: 0)
        found.resting[words.ADDRESS] = 60
        with patch.object(aiohttp, "ClientSession", side_effect=aiohttp.ClientError) as session:
            self.assertIsNone(await found.find("Song", "Artist", 100))
        self.assertEqual(session.call_count, 1)
        self.assertEqual(next(iter(found.cache.values()))[0], 60)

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
                      lyrics=NS(find=AsyncMock(return_value=words.read(record())), length=AsyncMock(return_value=None)),
                      lastfm_service=NS(request=AsyncMock(return_value={"track": {"duration": "100000"}})),
                      now_playing=NS(users=lambda: {"7": {"verified": True, "lastfm_username": "someone"}},
                                     current=AsyncMock(return_value={"song": "Song", "artist": "Artist", "cover": None}),
                                     features=NS(track_colour=AsyncMock(return_value=None))),
                      get_user=lambda _: None,
                      stats_fm=NS(linked=AsyncMock(return_value="abc"), reading=AsyncMock(return_value=None)))
        install_lyrics(self.bot)
        self.message = NS(edit=AsyncMock())
        self.listener = NS(activities=())
        self.ctx = NS(bot=self.bot, author=NS(id=7), clean_prefix=".", guild=NS(get_member=lambda _: self.listener), send=AsyncMock(return_value=self.message))

    async def open_card(self, text=""):
        await self.run_command(self.ctx, text=text)
        return self.ctx.send.await_args.kwargs["view"]

    async def test_uses_your_lastfm_song_and_its_real_length(self):
        view = await self.open_card()
        self.bot.lyrics.find.assert_awaited_once_with("Song", "Artist", 100)
        self.assertIn("Press **Now**", self.ctx.send.await_args.kwargs["embed"].description)
        self.assertIsNone(view.words.task)

    async def test_a_spotify_status_is_followed_without_pressing_anything(self):
        self.listener.activities = (spotify("Other Song", "Somebody", 6),)
        with patch("community.lyrics_command.covers", NS(get=AsyncMock(return_value=0x123456))):
            view = await self.open_card()
        self.bot.now_playing.current.assert_awaited_once()
        self.bot.lyrics.find.assert_awaited_once_with("Other Song", "Somebody", 100)
        self.assertEqual((view.words.line, view.cover), (1, "https://i.scdn.co/image/abc"))
        self.assertEqual([item.label for item in view.children], ["All lyrics", "Sync"])
        self.assertNotIn("Press", view.embed().description)

    async def test_the_song_before_never_places_this_one(self):
        for ago in (105, 125, 900):
            self.lastfm_says(("Song", 0), ("Before", ago))
            view = await self.open_card()
            self.assertIsNone(view.words.started)
            self.assertIn("Finding your place", view.embed().description)
            self.assertEqual([item.label for item in view.children], ["All lyrics", "Sync"])
            view.words.since = 0
            view.set_buttons()
            self.assertIn("Press **Now**", view.embed().description)
            self.assertIn("Now", [item.label for item in view.children])
            await view.closed()

    def lastfm_says(self, *rows, seconds="100000"):
        listed = [{"name": title, "artist": "Artist", "date": {"uts": str(int(time.time()) - ago)}} for title, ago in rows]
        listed[0] = {"name": rows[0][0], "artist": "Artist", "@attr": {"nowplaying": "true"}}
        self.bot.lastfm_service.request.side_effect = lambda method, **_: (
            {"track": {"duration": seconds}} if method == "track.getInfo" else {"recenttracks": {"track": listed}})
        self.bot.now_playing.current.return_value["now_playing"] = True

    async def test_a_song_already_scrobbled_starts_at_its_real_time(self):
        self.lastfm_says(("Song", 0), ("Song", 13))
        view = await self.open_card()
        self.assertEqual(view.words.line, 3)
        self.assertAlmostEqual(time.time() - view.words.started, 13, delta=2)
        await view.closed()

    async def test_a_length_lastfm_lacks_comes_from_the_lyrics_service(self):
        self.lastfm_says(("Song", 0), ("Song", 6), seconds="0")
        self.bot.lyrics.length.return_value = 100
        view = await self.open_card()
        self.bot.lyrics.find.assert_awaited_once_with("Song", "Artist", 100)
        self.assertEqual((view.words.line, view.words.estimated), (1, True))
        self.assertNotIn("Timed from Last.fm", view.embed().description)
        view.words.since = 0
        self.assertIn("Timed from Last.fm", view.embed().description)
        await view.closed()

    async def test_the_next_lastfm_song_follows_by_itself(self):
        self.lastfm_says(("Song", 0), ("Before", 900))
        with patch.object(sync, "WATCH", 0.01), patch("community.lyrics_command.covers", NS(get=AsyncMock(return_value=5))):
            self.bot.stats_fm.linked.return_value = None
            press = NS(message=self.message, response=NS(edit_message=AsyncMock()))
            await (await self.open_card()).skip.callback(press)
            view = press.response.edit_message.await_args.kwargs["view"]
            self.assertIn("next song will follow", view.embed().description)
            first = view.words
            self.lastfm_says(("Next", 0), ("Song", 100))
            async with asyncio.timeout(3):
                while view.song[0] != "Next" or view.words is first:
                    await asyncio.sleep(0.01)
            self.assertIsNotNone(view.words.started)
            self.assertEqual([item.label for item in view.children], ["Back", "Pause", "Forward", "All lyrics", "Sync"])
            self.assertIn(view.words.now, view.children)
            watching = view.words.watching
            await view.closed()
            await asyncio.sleep(0)
            self.assertTrue(watching.cancelled() or watching.cancelling())

    def test_a_song_played_to_the_end_gives_the_next_ones_exact_start(self):
        now, song = time.time(), ("Song", "Artist")
        with patch.object(song_clock.time, "time", return_value=now):
            for title, ago, expected in (("Song", 104, 4), ("Song", 60, 3), ("Song", 125, 3), ("Other", 104, 3)):
                began = song_clock.carried_on(song, song_clock.Playing(title, "Artist", now - ago), 100, now - 6)
                self.assertAlmostEqual(now - began, expected)
            self.assertAlmostEqual(now - song_clock.carried_on(song, None, 100, now - 6), 3)
            self.assertAlmostEqual(now - song_clock.carried_on(song, None, 100, now - 6, now - 102), 2)
            self.assertIsNone(song_clock.carried_on(song, None, 100, now - 60))

    async def test_pausing_part_way_stops_the_words_instead_of_running_on(self):
        with patch.object(sync, "WATCH", 0.01):
            self.lastfm_says(("Song", 0), ("Song", 13))
            view = await self.open_card()
            self.assertIsNotNone(view.words.started)
            self.bot.lastfm_service.request.side_effect = aiohttp.ClientError()
            await asyncio.sleep(0.1)
            self.assertIsNotNone(view.words.started)
            self.bot.lastfm_service.request.side_effect = lambda *_, **__: {"recenttracks": {"track": []}}
            await asyncio.sleep(0.1)
            self.assertIsNone(view.words.started)
            shown = self.message.edit.await_args.kwargs
            self.assertIn("Paused", shown["embed"].description)
            self.assertEqual([item.label for item in shown["view"].children], ["All lyrics", "Sync"])
            await view.closed()

    async def test_a_scrobble_corrects_the_card_unless_they_found_their_own_place(self):
        press = NS(response=NS(edit_message=AsyncMock()))
        with patch.object(sync, "WATCH", 0.01):
            for own_place in (False, True):
                self.lastfm_says(("Song", 0), ("Before", 900))
                view = await self.open_card()
                if own_place:
                    await view.words.now.callback(press)
                began = view.words.started
                self.lastfm_says(("Song", 0), ("Song", 13))
                await asyncio.sleep(0.1)
                self.assertEqual(view.words.line, 0 if own_place else 3)
                self.assertEqual(view.words.started == began, own_place)
                await view.closed()

    async def test_the_next_lastfm_song_keeps_its_colour_and_a_sharp_cover(self):
        small = "https://lastfm.freetls.fastly.net/i/u/300x300/" + "a" * 32 + ".png"
        self.lastfm_says(("Song", 0), ("Before", 900))
        view = await self.open_card()
        with patch("lastfm.artwork.ArtworkColours.lookup", AsyncMock(return_value=(b"", 174, 0x123456))) as lookup, \
             patch("lastfm.artwork.ArtworkColours.resolution", AsyncMock(side_effect=lambda url: 300 if "300x300" in url else 1500)):
            await view.changed(song_clock.Playing("Next", "Artist", None, None, small))
        shown = self.message.edit.await_args.kwargs["embed"]
        self.assertEqual(shown.colour.value, 0x123456)
        self.assertEqual(shown.thumbnail.url, small.replace("300x300/", "").replace(".png", ".jpg"))
        self.assertIn("/174s/", lookup.await_args.args[0])
        await view.closed()

    async def hear(self, view, *titles, seconds=60):
        for title in titles:
            view.since -= seconds
            await view.changed(song_clock.Playing(title, "Artist", None, 100))

    async def test_five_songs_end_on_the_fm_card_with_the_reason(self):
        self.lastfm_says(("Song", 0), ("Before", 900))
        view = await self.open_card()
        await self.hear(view, "Two", "Three", "Four", "Five")
        self.assertFalse(view.is_finished())
        fm, buttons = discord.Embed(title="Six"), object()
        self.bot.now_playing.card = AsyncMock(return_value=(fm, buttons))
        self.message.edit.reset_mock()
        watching = view.words.watching
        await self.hear(view, "Six")
        shown = self.message.edit.await_args.kwargs
        self.message.edit.assert_awaited_once()
        self.assertEqual((shown["embed"], shown["view"]), (fm, buttons))
        self.assertIn("That's 5 songs", shown["content"])
        self.assertIn("`.lyrics`", shown["content"])
        await asyncio.sleep(0)
        self.assertTrue(view.is_finished() and watching.cancelled())
        self.assertEqual(self.bot.lyric_cards, {})

    async def test_songs_skipped_straight_away_are_not_counted(self):
        self.lastfm_says(("Song", 0), ("Before", 900))
        view = await self.open_card()
        await self.hear(view, *"abcdefgh", seconds=5)
        self.assertEqual((view.songs, view.is_finished()), (1, False))
        await view.closed()

    async def test_without_an_fm_card_the_words_stay_and_say_why(self):
        self.lastfm_says(("Song", 0), ("Before", 900))
        for trouble in ({"side_effect": aiohttp.ClientError()}, {"return_value": None}):
            view = await self.open_card()
            self.bot.now_playing.current = AsyncMock(**trouble)
            await view.on_timeout()
            shown = self.message.edit.await_args.kwargs
            self.assertIn("**Song**", shown["embed"].description)
            self.assertIn("That's 30 minutes", shown["embed"].description)
            self.assertIsNone(shown["view"])
            self.bot.now_playing.current = AsyncMock(return_value={"song": "Song", "artist": "Artist", "cover": None, "now_playing": True})

    async def test_a_next_song_without_a_picture_gets_the_full_search(self):
        self.lastfm_says(("Song", 0), ("Before", 900))
        view = await self.open_card()
        self.bot.now_playing.current.return_value = {"song": "Next", "artist": "Artist", "cover": None}

        async def search(_, track):
            track["cover"] = "https://i.scdn.co/image/abc"
            return 0
        self.bot.now_playing.features.track_colour.side_effect = search
        await view.changed(song_clock.Playing("Next", "Artist", None, 100))
        shown = self.message.edit.await_args.kwargs["embed"]
        self.assertEqual((shown.colour.value, shown.thumbnail.url), (0, "https://i.scdn.co/image/abc"))
        self.assertIsNone(view.recolouring)
        await view.closed()

    async def test_lyrics_show_the_same_sharp_cover_as_the_fm_card(self):
        self.listener.activities = (spotify("Song", "Artist", 6),)
        moving = "https://lastfm.freetls.fastly.net/i/u/" + "a" * 32 + ".gif"

        async def search(_, track):
            track["cover"] = moving
            return 0x101112
        self.bot.now_playing.features.track_colour.side_effect = search
        view = await self.open_card()
        self.assertEqual((view.cover, view.embed().colour.value), (moving, 0x101112))
        await view.closed()

    async def test_words_without_a_cover_have_no_colour_at_all(self):
        view = await self.open_card()
        self.assertIsNone(view.embed().colour)
        await view.closed()

    async def test_a_colour_that_failed_is_tried_again_and_then_shown(self):
        picture, colours = "https://i.scdn.co/image/abc", [None, None, 0x123456]
        self.bot.now_playing.current.return_value = {"song": "Song", "artist": "Artist", "cover": picture, "now_playing": True}
        self.lastfm_says(("Song", 0), ("Before", 900))
        with patch("community.lyrics_command.covers", NS(get=AsyncMock(side_effect=lambda _: colours.pop(0)))), \
             patch("community.lyrics_command.RECOLOUR", 0.01):
            view = await self.open_card()
            self.assertIsNotNone(view.recolouring)
            async with asyncio.timeout(3):
                while view.colour != 0x123456:
                    await asyncio.sleep(0.01)
        self.assertEqual(self.message.edit.await_args.kwargs["embed"].colour.value, 0x123456)
        await view.closed()

    async def test_many_open_cards_each_look_less_often(self):
        waits = []

        async def sleep(seconds):
            waits.append(seconds)
            raise asyncio.CancelledError
        for others, expected in ((0, sync.SOON), (sync.CROWD * 3 - 1, sync.SOON * 3)):
            crowd = {object() for _ in range(others)}
            with patch.object(sync, "watching", crowd), patch.object(sync, "asyncio", NS(sleep=sleep, create_task=asyncio.create_task)):
                follow = sync.Follower(NS(), Lyrics(("a",), (0,)), watch=AsyncMock(), song=("Song", "Artist"))
                await asyncio.wait([follow.watching])
            self.assertEqual(waits.pop(), expected)

    async def test_a_phrase_opens_at_its_line_and_a_wrong_one_explains(self):
        self.assertEqual((await self.open_card("second line")).words.line, 1)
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
        with self.assertRaisesRegex(UsageError, "stats.fm doesn't show anything playing"):
            await self.open_card()
        self.bot.stats_fm.linked.return_value = None
        await self.open_card()
        self.assertIn("Connect stats.fm", self.ctx.send.await_args.kwargs["embed"].description)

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
        follow = view.words
        with patch.object(words, "PACE", 0.01), patch.object(sync, "LEAD", 0), patch.object(sync, "AFTER", 0.01):
            await follow.now.callback(press)
            self.assertEqual(follow.now.label, "Pause")
            await follow.now.callback(press)
            self.assertEqual((follow.now.label, follow.task, follow.started), ("Now", None, None))
            await follow.now.callback(press)
            await asyncio.wait_for(follow.task, 3)
        self.assertEqual((follow.line, view.is_finished()), (2, True))
        self.assertIsNone(view.message.edit.await_args.kwargs["view"])

    async def test_untimed_words_can_be_read_but_not_followed(self):
        view = LyricsView(NS(author=NS(id=7)), ("Song", "Artist"), Lyrics(tuple("abcdefgh")))
        self.assertNotIn(view.words.now, view.children)
        press = NS(response=NS(edit_message=AsyncMock()))
        for expected in (3, 6, 7):
            await view.words.forward.callback(press)
            self.assertEqual(view.words.line, expected)

    async def test_a_profile_pause_a_jump_and_the_next_song_are_noticed(self):
        now = time.time()
        shown = [song_clock.Playing("Song", "Artist", now - 1.2), None, None, song_clock.Playing("Song", "Artist", now - 12.5),
                 song_clock.Playing("Next", "Artist", now)]
        drawn = []
        holder = NS(changed=AsyncMock(), closed=AsyncMock())
        follow = sync.Follower(holder, words.read(record()), profile=lambda: shown.pop(0), song=("Song", "Artist"), line=0)
        holder.draw = AsyncMock(side_effect=lambda: drawn.append((follow.line, follow.paused)))
        with patch.object(sync, "CHECK", 0.001):
            follow.begin(now - 1.2)
            await asyncio.wait_for(follow.task, 3)
        self.assertEqual(drawn, [(0, True), (0, False), (3, False)])
        self.assertEqual(holder.changed.await_args.args[0].title, "Next")
        holder.closed.assert_not_awaited()

    async def test_the_next_song_carries_on_with_its_own_words(self):
        following = AsyncMock(return_value=(None, 5, None))
        view = LyricsView(NS(author=NS(id=7)), ("Song", "Artist"), words.read(record()), following=following,
                          profile=lambda: song_clock.Playing("Next", "Artist", time.time()))
        view.message = NS(edit=AsyncMock())
        await view.changed(song_clock.Playing("Next", "Artist", time.time()))
        self.assertIn("**Next**", view.embed().description)
        self.assertIn("Nobody has timed", view.embed().description)


class ProfileTests(unittest.TestCase):
    def test_only_music_with_times_counts_and_shared_servers_are_searched(self):
        member = NS(activities=(discord.Game("Song"), spotify("Song", "Artist", 6)))
        user = NS(mutual_guilds=[NS(get_member=lambda _: member)])
        found = song_clock.on_profile(NS(get_user=lambda _: user), 7)
        self.assertEqual((found.title, found.artist, found.seconds), ("Song", "Artist", 100))
        self.assertTrue(sync.same_song(found, "SONG (feat. Someone)", "Artist"))
        self.assertFalse(sync.same_song(found, "Song", "Somebody"))
        other = discord.Activity(type=discord.ActivityType.listening, name="Player", details="Song", state="Artist")
        member.activities = (other,)
        self.assertIsNone(song_clock.on_profile(NS(get_user=lambda _: user), 7))
        self.assertIsNone(song_clock.on_profile(NS(get_user=lambda _: None), 7))


class WholeSongTests(unittest.IsolatedAsyncioTestCase):
    def press(self, **allowed):
        return NS(user=NS(id=7), guild_id=1, channel_id=2, channel=None, permissions=NS(**{"send_messages": True, **allowed}),
                  response=NS(edit_message=AsyncMock(), send_message=AsyncMock(), is_done=lambda: False),
                  original_response=AsyncMock(), edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))

    async def test_the_words_reply_to_the_card(self):
        source = NS(flags=NS(ephemeral=False), to_reference=lambda **_: "the card")
        press, late = self.press(), self.press()
        press.message = late.message = source
        press.channel = NS(send=AsyncMock())
        await show_whole_song(press, ("Song", "Artist"), words.read(record()), 1)
        view = press.response.send_message.await_args.kwargs["view"]
        await view.share.callback(press)
        self.assertEqual(press.channel.send.await_args.kwargs["reference"], "the card")
        late.response.is_done, late.response.type = lambda: True, discord.InteractionResponseType.deferred_channel_message
        await show_whole_song(late, ("Song", "Artist"), words.read(record()), 1)
        late.edit_original_response.assert_awaited_once()
        for one in (press, late):
            one.followup.send.assert_not_awaited()

    def test_long_songs_turn_the_page_and_nothing_is_lost(self):
        lines = tuple("" if n % 5 == 4 else f"made up line {n}" for n in range(400))
        pages = song_pages(("Song", "Artist"), Lyrics(lines), 1)
        self.assertTrue(all(len(page.description.splitlines()) <= 16 for page in pages))
        self.assertEqual([len(song_pages(("S", "A"), Lyrics(("la",) * n), None)) for n in (12, 14, 15)], [1, 1, 2])
        text = "\n".join(page.description for page in pages).splitlines()
        self.assertEqual([line for line in text if line.startswith("> made")], [f"> {line}" for line in lines if line])
        self.assertEqual(pages[0].footer.text, "Lyrics from LRCLIB")
        longest = song_pages(("S" * 200, "A" * 200), Lyrics(("*" * 300,) * 40), 1)
        self.assertTrue(all(len(page.description) <= 4096 for page in longest))

    async def test_the_words_are_private_until_someone_shows_them(self):
        press = self.press()
        await show_whole_song(press, ("Song", "Artist"), words.read(record()), 1)
        sent = press.response.send_message.await_args.kwargs
        self.assertTrue(sent["ephemeral"])
        view = sent["view"]
        self.assertEqual([item.label for item in view.children], ["Show everyone"])
        refused = self.press(send_messages=False)
        await view.share.callback(refused)
        refused.followup.send.assert_not_awaited()
        await view.share.callback(press)
        self.assertFalse(press.followup.send.await_args.kwargs["ephemeral"])
        self.assertEqual(view.children, [])

    async def test_a_song_without_words_says_so(self):
        press = self.press()
        await show_whole_song(press, ("Song", "Artist"), None, 1)
        self.assertIn("no lyrics", press.response.send_message.await_args.kwargs["content"])


class LastFmCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_words_sit_inside_the_card_and_leave_it_as_it_was(self):
        from lastfm.account_views import TrackView

        person = NS(activities=(spotify("Song", "Artist", 6),))
        bot = NS(lyrics=NS(find=AsyncMock(return_value=words.read(record())), length=AsyncMock(return_value=None)), get_user=lambda _: None,
                 lastfm_service=NS(request=AsyncMock(return_value={})), now_playing=NS(users=dict),
                 stats_fm=NS(linked=AsyncMock(return_value=None), reading=AsyncMock(return_value=None)))
        view = TrackView(NS(bot=bot, generation=lambda _: 1, require_generation=Mock()), 7, "Artist", "Song", True)
        self.assertEqual([item.label for item in view.children], ["Loved", "Lyrics"])
        original = discord.Embed(title="Song", description="**Artist** · *Album*").set_footer(text="12 artist scrobbles")
        press = NS(user=NS(id=7), guild=NS(get_member=lambda _: person), message=NS(embeds=[original], flags=NS(ephemeral=False)),
                   edit_original_response=AsyncMock(),
                   response=NS(defer=AsyncMock(), edit_message=AsyncMock(), is_done=lambda: True, type=None), followup=NS(send=AsyncMock()))
        await view.words.callback(press)
        shown = press.edit_original_response.await_args.kwargs["embed"]
        self.assertTrue(shown.description.startswith("**Artist** · *Album*\n\n-# first"))
        self.assertEqual(shown.footer.text, "12 artist scrobbles")
        self.assertEqual([item.label for item in view.children], ["Loved", "Lyrics", "Sync"])
        await view.words.callback(press)
        self.assertEqual([item.label for item in view.children], ["Loved", "Lyrics"])
        self.assertEqual(press.response.edit_message.await_args.kwargs["embed"].description, "**Artist** · *Album*")
        person.activities = ()
        press.edit_original_response.reset_mock()
        await view.words.callback(press)
        press.edit_original_response.assert_not_awaited()
        said = press.followup.send.await_args.kwargs
        self.assertTrue(said["ephemeral"])
        self.assertIn("Connect stats.fm", said["embed"].description)
        self.assertEqual([item.label for item in said["view"].children], ["Connect", "Get stats.fm", "All lyrics"])
        await said["view"].skip.callback(press)
        said = press.followup.send.await_args.kwargs
        self.assertTrue(said["ephemeral"])
        self.assertIn("chorus of nothing", said["embed"].description)
        bot.lyric_cards = {7: NS(song=("Song", "Artist"), words=NS(started=time.time() - 13))}
        await view.words.callback(press)
        shown = press.edit_original_response.await_args.kwargs["embed"].description
        self.assertIn("### chorus of nothing", shown)
        self.assertNotIn("Back or Forward", shown)
        self.assertEqual([item.label for item in view.children], ["Loved", "Lyrics", "Sync"])
        await view.on_timeout()
        self.assertEqual(press.edit_original_response.await_args.kwargs["embed"].description, "**Artist** · *Album*")
        self.assertIsInstance(view.lyrics, CardLyrics)


class WebPlayerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sees = {1, 3}
        self.people = {uid: NS(id=uid, voice=None) for uid in (1, 3, 4)}
        gone = discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Member")

        async def fetch(uid):
            if uid not in self.people:
                raise gone
            return self.people[uid]

        room = NS(permissions_for=lambda member: NS(view_channel=member.id in self.sees))
        self.guild = NS(id=10, name="Fixture", owner_id=1, unavailable=False, get_member=self.people.get,
                        fetch_member=fetch,
                        get_channel=lambda _: room)
        self.track = NS(source_name="soundcloud", title="Song", author="Artist", is_stream=False, duration=100_000,
                        artwork_url="https://i1.sndcdn.com/artworks-a-large.jpg", is_seekable=True)
        player = NS(current=self.track, is_connected=True, position=0, paused=False, queue=[], volume=80, filters={},
                    loop=0, shuffle=False, channel_id="20", fetch=lambda _: None, set_loop=Mock(), set_shuffle=Mock())
        self.bot = NS(is_ready=lambda: True, community=NS(enabled=lambda *_: True), get_guild=lambda _: self.guild,
                      audio=NS(player_manager=NS(get=lambda _: player)),
                      lyrics=NS(for_track=AsyncMock(return_value=words.read(record()))))

    async def ask(self, page, key=None, uid=1, send=None):
        from dashboard.tools import dashboard_tools, track_key

        query = {"page": page, "key": key or track_key(self.track)}
        request = NS(query=query, method="POST" if send else "GET", json=AsyncMock(return_value=send))
        return await dashboard_tools(self.bot, request, self.guild, uid, None)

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
        for uid in (2, 4):
            for page in ("player", "song", "cover"):
                with self.assertRaises(web.HTTPForbidden):
                    await self.ask(page, uid=uid)
        with self.assertRaises(web.HTTPNotFound):
            await self.ask("song", key="old")

    async def test_ownership_is_checked_again_after_looking_up_the_words(self):
        async def lookup(_):
            self.guild.owner_id = 2
            self.sees.clear()

        self.bot.lyrics.for_track = lookup
        with patch("dashboard.tools.covers", NS(get=AsyncMock(return_value=None))), self.assertRaises(web.HTTPForbidden):
            await self.ask("song")

    async def test_seeking_volume_and_presets_follow_the_playback_rules(self):
        from community.music_controls import add_dashboard_controls
        from community.player_controls import player_revision

        player = self.bot.audio.player_manager.get(10)
        player._next, player.seek, player.set_volume, player.fetch = None, AsyncMock(), AsyncMock(), lambda _: None
        self.bot.feature_state, self.bot.community = NS(data={}), None
        actor, deny = NS(id=3, voice=NS(channel=object())), Mock()
        add_dashboard_controls(self.bot, {}, lambda *_: True, deny)

        async def send(action, value):
            await self.bot.dashboard_playback(self.guild, actor, action, player_revision(player, []), None, value)

        await send("seek", 5000)
        await send("volume", 40)
        await send("loop", 1)
        await send("shuffle", True)
        player.set_loop.assert_called_once_with(1)
        player.set_shuffle.assert_called_once_with(True)
        player.seek.assert_awaited_once_with(5000)
        player.set_volume.assert_awaited_once_with(40)
        for action, value in (("seek", 100_000), ("seek", -1), ("seek", "5"), ("volume", 500), ("preset", "loud"),
                              ("loop", 3), ("loop", True), ("shuffle", 1)):
            with self.assertRaises(UsageError):
                await send(action, value)
        deny.side_effect = UsageError("DJ only")
        for action, value in (("toggle", None), ("skip", None), ("seek", 1), ("volume", 10), ("preset", "bass"), ("loop", 2)):
            with self.assertRaisesRegex(UsageError, "DJ role"):
                await send(action, value)
        deny.side_effect, actor.voice = None, None
        with self.assertRaisesRegex(UsageError, "Join the voice channel"):
            await send("skip", None)

    async def test_members_can_watch_but_never_get_owner_pages_or_the_queue(self):
        self.bot.feature_state, self.bot.dashboard_playback = NS(data={}), AsyncMock()
        self.bot.dashboard_music_locked = lambda *_: "You need the DJ role to change this."
        self.bot.audio.player_manager.get(10).queue.append(self.track)
        shown = json.loads((await self.ask("player", uid=3)).text)["player"]
        self.assertEqual((shown["queued"], shown["queue"], shown["controls"]), (1, [], False))
        self.assertIn("DJ role", shown["locked"])
        self.assertEqual(len(json.loads((await self.ask("player")).text)["player"]["queue"]), 1)
        for page in ("insights", "timeline", "members", "personas", "studio", "mixtape", ""):
            for body in (None, {"op": "skip", "revision": "now"}):
                with self.assertRaises(web.HTTPForbidden):
                    await self.ask(page, uid=3, send=body)
        for op, uid in (("remove", 3), ("up", 3), ("skip", 4), ("skip", 2)):
            with self.assertRaises(web.HTTPForbidden):
                await self.ask("player", uid=uid, send={"op": op, "revision": "now"})
        self.bot.dashboard_playback.assert_not_awaited()
        await self.ask("player", uid=3, send={"op": "skip", "revision": "now"})
        self.assertIs(self.bot.dashboard_playback.await_args.args[1], self.people[3])

    async def test_the_radio_has_nothing_to_loop_or_shuffle_on_the_website(self):
        self.bot.audio.player_manager.get(10).fetch = lambda name: name == "radio"
        shown = json.loads((await self.ask("player")).text)["player"]
        self.assertEqual((shown["loop"], shown["shuffle"]), (None, None))

    def test_cards_link_to_the_website_only_where_it_has_a_public_address(self):
        from community.music_ui import source_line

        player = NS(guild_id=123456789012345678, fetch=lambda _: None)
        local = {"ACTUALIC_DASHBOARD_SECRET": "x", "ACTUALIC_DASHBOARD_ORIGIN": "http://127.0.0.1:8765",
                 "ACTUALIC_DASHBOARD_CLOUD_ORIGIN": ""}
        with patch.dict("os.environ", local):
            self.assertNotIn("website", source_line(self.track, player))
        public = patch.dict("os.environ", {**local, "ACTUALIC_DASHBOARD_CLOUD_ORIGIN": "https://dash.example"})
        with public, patch("community.music_ui.test_copy", return_value=True):
            self.assertNotIn("website", source_line(self.track, player))
        with public, patch("community.music_ui.test_copy", return_value=False):
            self.assertIn("[View on website](https://dash.example/#song=123456789012345678)", source_line(self.track, player))


class EditBudgetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now = 100.0
        self.enterContext(patch.dict(words.recent, clear=True))
        self.enterContext(patch.object(words.time, "monotonic", lambda: self.now))

    def test_quick_lines_go_straight_out_and_a_long_run_waits(self):
        for _ in range(words.EDITS):
            self.assertEqual(words.room(1), 0)
            words.edited(1)
            self.now += 0.6
        self.assertAlmostEqual(words.room(1), words.WINDOW - 0.6 * words.EDITS)
        self.assertEqual(words.room(2), 0)
        self.now = 100 + words.WINDOW
        self.assertEqual(words.room(1), 0)

    def test_there_are_never_five_edits_within_five_seconds(self):
        made = []
        for _ in range(60):
            self.now += max(words.PACE, words.room(1))
            words.edited(1)
            made.append(self.now)
        self.assertTrue(all(later - first > 5 for first, later in zip(made, made[4:])))

    def test_channels_that_went_quiet_are_forgotten(self):
        for channel in range(300):
            words.edited(channel)
            self.now += 1
        self.assertLessEqual(len(words.recent), 256)
