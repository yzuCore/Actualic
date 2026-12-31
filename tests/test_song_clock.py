import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from community import lyrics_sync as sync, song_clock, stats_fm
from community.lyrics import Lyrics
from community.lyrics_command import CardLyrics, LyricsView, install_lyrics
from community.song_clock import Playing, Reading, Sight, place, start_from
from community.stats_fm import LinkPanel, StatsFm, StatsFmCommands, profile_name
from core.command_ui import UsageError
from database.storage import _connection

SPOTIFY, APPLE = "0" * 22, "123456"


def item(progress, changed, playing=True, title="Song"):
    return {"date": datetime.fromtimestamp(changed, timezone.utc).isoformat().replace("+00:00", "Z"),
            "isPlaying": playing, "progressMs": progress * 1000, "platform": "SPOTIFY",
            "track": {"name": title, "durationMs": 100_000, "artists": [{"name": "Artist"}], "albums": [{"image": "https://x/y"}],
                      "externalIds": {"spotify": [SPOTIFY], "appleMusic": [APPLE]}}}


def reading(began, playing=True, title="Song", taken=None):
    return Reading(title, "Artist", began, 100, None, playing, taken or time.time(), SPOTIFY, APPLE)


class PlaceTests(unittest.TestCase):
    def test_an_untouched_song_uses_its_exact_start_even_when_the_reading_is_old(self):
        self.assertEqual(start_from(40, 1000, 1010, 1042), 1000)

    def test_an_early_pause_is_not_mistaken_for_an_untouched_song(self):
        self.assertAlmostEqual(start_from(32, 1000, 1030, 1030.1, 0.1), 998)

    def test_after_a_pause_or_a_jump_only_the_position_counts(self):
        self.assertAlmostEqual(start_from(80, 1000, 1020.9, 1021), 941 - song_clock.LAG)
        self.assertAlmostEqual(start_from(80, 1000, 1019, 1021, lag=2), 939)

    def test_a_vague_position_after_a_jump_is_never_used(self):
        self.assertIsNone(start_from(80, 1000, 1000, 1032))

    def test_stats_fm_beats_a_scrobble_and_a_pause_beats_both(self):
        now = time.time()
        current, before = Playing("Song", "Artist", None), Playing("Song", "Artist", now - 50)
        self.assertEqual(place(Sight(current, before, reading(now - 10)), 100), (now - 10, True))
        self.assertEqual(place(Sight(current, before, reading(None, playing=False)), 100), (None, False))
        self.assertEqual(place(Sight(current, before, None), 100), (now - 50, False))

    def test_links_and_usernames_are_read_and_other_sites_are_not(self):
        for text in ("https://stats.fm/someone", "stats.fm/user/someone?utm=1", "<https://www.stats.fm/someone/>", "someone", "@someone"):
            self.assertEqual(profile_name(text), "someone")
        for text in ("https://example.com/someone", "two words", "", "https://stats.fm/"):
            self.assertIsNone(profile_name(text))


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bot = NS(now_playing=NS(users=dict), get_user=lambda _: None)
        self.cog = StatsFmCommands(self.bot, self.root)
        self.stats = self.cog.stats
        self.ctx = NS(author=NS(id=7, activities=()), guild=NS(get_member=lambda _: None), clean_prefix=".", bot=self.bot,
                      typing=lambda: AsyncMock(), send=AsyncMock())

    async def test_linking_only_accepts_a_public_profile_and_can_be_undone(self):
        self.stats.profile = AsyncMock(return_value={"id": "abc", "privacySettings": {"profile": True, "currentlyPlaying": False}})
        with self.assertRaisesRegex(UsageError, "private"):
            await self.stats.connect(7, "someone")
        self.assertIsNone(await self.stats.linked(7))
        self.stats.profile.return_value["privacySettings"]["currentlyPlaying"] = True
        await self.stats.connect(7, "https://stats.fm/someone")
        self.assertEqual(await self.stats.linked(7), "abc")
        self.stats.profile.return_value = None
        with self.assertRaisesRegex(UsageError, "no profile"):
            await self.stats.connect(7, "nobody")
        with _connection(self.root) as db:
            stats_fm.forget_member(db, 7)
        self.assertIsNone(await self.stats.linked(7))

    async def test_old_browser_links_are_deleted_and_profiles_kept(self):
        await self.stats.link(7, "abc")
        with _connection(self.root) as db:
            db.execute("CREATE TABLE web_scrobbler_links (member INTEGER PRIMARY KEY, fingerprint TEXT, since INTEGER)")
        for _ in range(2):
            await self.cog.cog_load()
        with _connection(self.root) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='web_scrobbler_links'").fetchone())
        self.assertEqual(await self.stats.linked(7), "abc")

    async def test_the_card_never_shows_which_profile_is_connected(self):
        await self.stats.link(7, "secret-profile")
        panel = LinkPanel(self.ctx, self.stats, True)
        self.assertNotIn("secret-profile", str(panel.embed().to_dict()))
        self.assertEqual([child.label for child in panel.children], ["Change profile", "Disconnect"])
        self.assertEqual([child.label for child in LinkPanel(self.ctx, self.stats, False).children], ["Connect", "Get stats.fm"])

    async def lyrics_with(self, users, sight, text=""):
        made = []
        self.bot.command = lambda **_: lambda call: made.append(call) or call
        self.bot.now_playing = NS(users=lambda: users, current=AsyncMock(return_value={
            "song": "Song", "artist": "Artist", "cover": None, "now_playing": True}), features=NS(track_colour=AsyncMock(return_value=None)))
        self.bot.lyrics = NS(find=AsyncMock(return_value=Lyrics(("one", "two"), (0, 10_000))), length=AsyncMock(return_value=100))
        self.bot.lastfm_service = NS(request=AsyncMock(return_value={}))
        self.ctx.send = AsyncMock(return_value=NS(edit=AsyncMock()))
        install_lyrics(self.bot)
        with patch("community.lyrics_command.look", AsyncMock(return_value=sight)):
            await made[0](self.ctx, text=text)
        return self.ctx.send.await_args.kwargs["view"]

    async def test_lyrics_offers_the_connect_card_and_can_carry_on_without_it(self):
        self.assertIsInstance(await self.lyrics_with({}, None), LinkPanel)
        users, sight = {"7": {"verified": True, "lastfm_username": "someone"}}, Sight(Playing("Song", "Artist", None), None, None)
        panel = await self.lyrics_with(users, sight)
        self.assertEqual([child.label for child in panel.children], ["Connect", "Get stats.fm", "Continue without it"])
        self.assertEqual(self.bot.lyric_cards, {})
        press = NS(message=NS(edit=AsyncMock()), response=NS(edit_message=AsyncMock()))
        await panel.skip.callback(press)
        view = press.response.edit_message.await_args.kwargs["view"]
        self.assertIsInstance(view, LyricsView)
        self.assertIs(self.bot.lyric_cards[7], view)
        await view.closed()
        view = await self.lyrics_with(users, sight, "two")
        self.assertIsInstance(view, LyricsView)
        await view.closed()
        await self.stats.link(7, "abc")
        view = await self.lyrics_with(users, sight)
        self.assertIsInstance(view, LyricsView)
        await view.closed()

    async def test_connecting_from_a_card_says_what_to_press_next(self):
        self.stats.profile = AsyncMock(return_value={"id": "abc", "privacySettings": {"profile": True, "currentlyPlaying": True}})
        panel = LinkPanel(NS(author=NS(id=7)), self.stats, False, without=("All lyrics", AsyncMock()), then="Press **Lyrics** again.")
        form = stats_fm.ProfileForm(panel)
        form.profile._value = "https://stats.fm/someone"
        press = NS(user=NS(id=7), response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()), edit_original_response=AsyncMock())
        await form.on_submit(press)
        self.assertEqual(await self.stats.linked(7), "abc")
        self.assertIn("Press **Lyrics** again.", press.edit_original_response.await_args.kwargs["embed"].description)
        self.assertEqual([child.label for child in panel.children], ["Change profile", "Disconnect"])
        self.assertNotIn("applemusic", LinkPanel(self.ctx, self.stats, True).embed().description)

    async def test_two_cards_share_an_answer_and_an_unlinked_member_is_never_looked_up(self):
        self.stats.ask = AsyncMock(return_value=({"item": item(10, time.time() - 10)}, True))
        self.assertIsNone(await self.stats.reading(7))
        self.stats.ask.assert_not_awaited()
        await self.stats.link(7, "abc")
        first, second = await asyncio.gather(self.stats.reading(7), self.stats.reading(7))
        self.assertEqual((first, self.stats.ask.await_count), (second, 1))
        self.assertAlmostEqual(time.time() - first.began, 10, delta=1)
        self.assertEqual((first.spotify, first.apple), (SPOTIFY, APPLE))

    async def test_a_jump_is_placed_once_the_answer_is_seen_to_change(self):
        await self.stats.link(7, "abc")
        now = time.time()
        with patch.object(stats_fm, "EVERY", 0):
            self.stats.ask = AsyncMock(return_value=({"item": item(80, now - 20)}, False))
            self.assertIsNone((await self.stats.reading(7)).began)
            self.stats.ask.return_value = ({"item": item(83, now - 20)}, False)
            self.assertAlmostEqual(now - (await self.stats.reading(7)).began, 83, delta=2)
            self.stats.ask.return_value = ({"item": item(83, now, playing=False)}, True)
            paused = await self.stats.reading(7)
            self.assertEqual((paused.playing, paused.began), (False, None))

    async def test_a_positions_age_is_learnt_and_taken_off_after_a_pause(self):
        await self.stats.link(7, "abc")
        now = time.time()
        with patch.object(stats_fm, "EVERY", 0):
            self.stats.ask = AsyncMock(return_value=({"item": item(40, now - 42)}, True))
            self.assertAlmostEqual(now - (await self.stats.reading(7)).began, 42, delta=0.01)
            self.assertAlmostEqual(self.stats.lag("abc"), 2, delta=0.3)
            for progress in (47.5, 48.5, 48):
                self.stats.ask.return_value = ({"item": item(progress, now - 5)}, True)
                placed = await self.stats.reading(7)
            self.assertAlmostEqual(now - placed.began, 50, delta=0.4)

    async def test_song_links_use_exact_ids_and_fall_back_to_a_search(self):
        self.stats.reading = AsyncMock(return_value=reading(time.time() - 5))
        self.stats.find = AsyncMock(return_value=None)
        self.assertEqual(await self.cog.song_link(self.ctx, "spotify"), f"https://open.spotify.com/track/{SPOTIFY}")
        self.assertEqual(await self.cog.song_link(self.ctx, "apple"), f"https://music.apple.com/us/song/{APPLE}")
        self.stats.reading.return_value = self.stats.reading.return_value._replace(apple=None)
        self.assertIn("search?term=Song%20Artist", await self.cog.song_link(self.ctx, "apple"))
        self.stats.reading.return_value = None
        with self.assertRaisesRegex(UsageError, "Connect stats.fm"):
            await self.cog.song_link(self.ctx, "spotify")

    async def test_album_covers_need_the_same_name_and_artist(self):
        row = lambda name, artist, image: {"name": name, "artists": [{"name": artist}], "image": image}
        rows = [row("Album (Deluxe)", "Artist", "deluxe"), row("Album", "Someone Else", "other"), row("Album - Single", "Artist", "right")]
        service = StatsFm(".")
        service.ask = AsyncMock(return_value=({"items": {"albums": rows}}, True))
        self.assertEqual(await service.cover("Album", "Artist"), "right")
        self.assertEqual(await service.cover("album - single", "ARTIST"), "right")
        self.assertEqual(service.ask.await_count, 1)
        self.assertIsNone(await service.cover("Missing", "Artist"))
        self.assertIsNone(await service.cover("+", "Artist"))
        self.assertEqual(service.ask.await_count, 2)

    async def test_artist_pictures_need_one_clear_match(self):
        row = lambda name, followers, image: {"name": name, "followers": followers, "image": image, "genres": [image + " pop"]}
        service = StatsFm(".")
        rows = [row("Artist", 40, "small"), row("Artist", 5000, "known"), row("Artist Band", 9_000_000, "other")]
        service.ask = AsyncMock(return_value=({"items": {"artists": rows}}, True))
        self.assertEqual(await service.artist("artist"), ("known", ["known pop"]))
        self.assertEqual(await service.artist("ARTIST"), ("known", ["known pop"]))
        self.assertEqual(service.ask.await_count, 1)
        service.artists.clear()
        rows[0]["followers"] = 4000
        self.assertEqual(await service.artist("artist"), (None, []))
        self.assertEqual(await service.artist("+"), (None, []))
        self.assertEqual(service.ask.await_count, 2)

    async def test_lookups_only_accept_the_same_song_from_the_real_store(self):
        wrong = {"trackName": "Song", "artistName": "Artist", "trackViewUrl": "https://example.com/1"}
        right = {**wrong, "trackViewUrl": "https://music.apple.com/us/album/song/1?i=2&uo=4"}
        self.stats.ask = AsyncMock(return_value=({"results": [{**right, "artistName": "Nobody"}, wrong, right]}, True))
        self.assertEqual(await self.stats.find("apple", "Song", "Artist"), "https://music.apple.com/us/album/song/1?i=2")
        self.stats.ask.return_value = ({"items": {"tracks": [item(0, 0, title="Other")["track"], item(0, 0)["track"]]}}, True)
        self.assertEqual(await self.stats.find("spotify", "Song", "Artist"), SPOTIFY)
        self.assertEqual(await self.stats.find("apple", "Song", "Artist"), APPLE)

    async def test_a_finished_song_or_another_song_is_ignored(self):
        self.stats.reading = AsyncMock(return_value=reading(time.time() - 200))
        self.assertIsNone(await song_clock.look(self.bot, 7))
        self.stats.reading.return_value = reading(time.time() - 5, title="Old")
        self.bot.now_playing = NS(users=lambda: {"7": {"lastfm_username": "someone"}})
        with patch.object(song_clock, "on_lastfm", AsyncMock(return_value=(Playing("New", "Artist", None), None))) as lastfm:
            sight = await song_clock.look(self.bot, 7)
            self.assertEqual((sight.current.title, sight.reading), ("New", None))
            lastfm.side_effect = TimeoutError()
            self.assertEqual((await song_clock.look(self.bot, 7)).current.title, "Old")


class CardTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_card_follows_jumps_pauses_and_resumes_without_buttons(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True,
                          watch=AsyncMock(return_value=Sight(song, None, reading(None))))
        view.message = NS(edit=AsyncMock())
        self.assertIn("Finding your place", view.embed().description)
        labels = lambda: [child.label for child in view.children]
        self.assertEqual(labels(), ["All lyrics", "Sync"])

        async def after(**said):
            view.words.watch.return_value = Sight(song, None, reading(**said))
            await asyncio.sleep(0.1)

        with patch.object(sync, "WATCH", 0.01):
            await after(began=now - 25)
            self.assertEqual((view.words.line, labels()), (2, ["All lyrics", "Sync"]))
            await after(began=now - 65)
            self.assertEqual(view.words.line, 6)
            await after(began=None, playing=False)
            self.assertIn("Paused", view.embed().description)
            self.assertIsNone(view.words.started)
            self.assertEqual(labels(), ["All lyrics", "Sync"])
            await after(began=now - 45)
            self.assertEqual((view.words.line, view.words.paused), (4, False))
            await view.closed()

    async def test_a_pause_seen_late_puts_the_words_back_where_the_song_stopped(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 65)))
        with patch.object(sync, "WATCH", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.1)
            self.assertEqual(view.words.line, 6)
            stopped = reading(None, playing=False, taken=now + 1)._replace(between=(now - 45, now - 44))
            watch.return_value = Sight(song, None, stopped)
            await asyncio.sleep(0.1)
            self.assertEqual((view.words.line, view.words.paused, round(view.words.held)), (4, True, 45_000))
            await view.closed()

    async def test_a_card_changes_over_to_a_discord_profile_that_shows_the_song(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song, shown = time.time(), Playing("Song", "Artist", None), []
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 25)))
        with patch.object(sync, "WATCH", 0.01), patch.object(sync, "CHECK", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True,
                              watch=watch, spotted=lambda: shown[0] if shown else None)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.1)
            shown.append(Playing("Another", "Artist", now - 5, 100))
            await asyncio.sleep(0.05)
            self.assertIsNone(view.words.profile)
            shown[0] = Playing("Song", "Artist", now - 45, 100)
            await asyncio.sleep(0.1)
            self.assertEqual((view.words.line, view.words.watch), (4, None))
            looks = watch.await_count
            shown.clear()
            await asyncio.wait_for(self.until(lambda: view.words.paused), 12)
            self.assertIn("Paused", view.embed().description)
            self.assertEqual(watch.await_count, looks)
            await view.closed()

    async def until(self, ready):
        while not ready():
            await asyncio.sleep(0.02)

    async def test_a_second_of_pause_moves_the_words_back(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 30)))
        with patch.object(sync, "WATCH", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.1)
            self.assertEqual(view.words.line, 3)
            watch.return_value = Sight(song, None, reading(now - 28.9))
            await asyncio.sleep(0.1)
            self.assertEqual(view.words.line, 2)
            edits = view.message.edit.await_count
            watch.return_value = Sight(song, None, reading(now - 29.1))
            await asyncio.sleep(0.1)
            self.assertEqual(view.message.edit.await_count, edits)
            await view.closed()

    async def test_stats_fm_going_blank_is_a_pause_but_one_miss_is_not(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        with patch.object(sync, "WATCH", 0.05):
            watch = AsyncMock(return_value=Sight(song, None, reading(now - 25)))
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.12)
            watch.return_value = Sight(song, None, None)
            await asyncio.sleep(0.2)
            self.assertFalse(view.words.paused)
            watch.return_value = Sight(song, None, None, True)
            await asyncio.sleep(0.2)
            self.assertTrue(view.words.paused)
            self.assertIn("Paused", view.embed().description)
            watch.return_value = Sight(song, None, reading(time.time() - 45))
            await asyncio.sleep(0.2)
            self.assertEqual((view.words.line, view.words.paused), (4, False))
            await view.closed()

    async def test_sync_forgets_the_place_and_looks_again_at_once(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song, stats = time.time(), Playing("Song", "Artist", None), NS(start_over=AsyncMock())
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 25)))
        view = LyricsView(NS(author=NS(id=7), clean_prefix=".", bot=NS(stats_fm=stats)), ("Song", "Artist"), lines,
                          seconds=100, linked=True, watch=watch)
        view.message = NS(edit=AsyncMock())
        view.words.begin(now - 65)
        view.set_buttons()
        self.assertIs(view.children[-1], view.again)
        press = NS(response=NS(edit_message=AsyncMock(), defer=AsyncMock()))
        await view.again.callback(press)
        self.assertIn("Finding your place", press.response.edit_message.await_args.kwargs["embed"].description)
        await asyncio.sleep(0.05)
        self.assertEqual(view.words.line, 2)
        await view.again.callback(press)
        press.response.defer.assert_awaited_once()
        stats.start_over.assert_awaited_once_with(7)
        await view.closed()

    async def test_the_time_an_edit_takes_is_allowed_for(self):
        with patch.object(sync, "delays", [200, 700, 900]):
            self.assertEqual(sync.lead(), 700)
            follow = sync.Follower(NS(draw=AsyncMock()), Lyrics(("a",), (0,)), song=("Song", "Artist"), seconds=100)
            follow.begin(time.time() - 41.5)
            self.assertIn("0:42 / 1:40", follow.bar())
            follow.paused, follow.held = True, 41_500
            self.assertIn("0:41 / 1:40", follow.bar())
            follow.finish()
        with patch.object(sync, "delays", [9000]):
            self.assertEqual(sync.lead(), sync.SLOWEST)

    async def test_skipping_says_it_is_syncing_until_the_new_place_is_known(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        vague = lambda ago: Sight(song, None, reading(None)._replace(between=(now - ago - 5, now - ago)))
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 25)))
        with patch.object(sync, "WATCH", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.1)
            for sight, line, syncing in ((vague(23), 2, False), (vague(60), 2, True), (Sight(song, None, None), 2, True),
                                         (Sight(song, None, reading(now - 65)), 6, False), (vague(20), 6, True), (vague(63), 6, False)):
                watch.return_value = sight
                await asyncio.sleep(0.1)
                shown = view.message.edit.await_args.kwargs["embed"].description
                self.assertEqual((view.words.line, "Syncing lyrics..." in shown), (line, syncing))
                self.assertEqual([child.label for child in view.children], ["All lyrics", "Sync"])
            await view.closed()

    async def test_a_rough_time_never_replaces_an_exact_one(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        scrobble = Playing("Song", "Artist", now - 65)
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 25)))
        with patch.object(sync, "WATCH", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            await asyncio.sleep(0.1)
            watch.return_value = Sight(song, scrobble, None)
            await asyncio.sleep(0.1)
            self.assertEqual((view.words.line, view.words.exact), (2, True))
            self.assertEqual([child.label for child in view.children], ["All lyrics", "Sync"])
            await view.closed()

    async def test_the_buttons_come_back_when_nothing_finds_the_place(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        watch = AsyncMock(return_value=Sight(Playing("Song", "Artist", None), None, None))
        with patch.object(sync, "WATCH", 0.01), patch.object(sync, "FINDING", 0.05):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch)
            view.message = NS(edit=AsyncMock())
            self.assertEqual([child.label for child in view.children], ["All lyrics", "Sync"])
            await asyncio.sleep(0.2)
            shown = view.message.edit.await_args.kwargs
            self.assertIn("Press **Now**", shown["embed"].description)
            self.assertIn("Now", [child.label for child in shown["view"].children])
            await view.closed()

    async def test_older_news_never_moves_someone_who_found_their_own_place(self):
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        now, song = time.time(), Playing("Song", "Artist", None)
        watch = AsyncMock(return_value=Sight(song, None, reading(now - 65, taken=now - 20)))
        with patch.object(sync, "WATCH", 0.01):
            view = LyricsView(NS(author=NS(id=7), clean_prefix="."), ("Song", "Artist"), lines, seconds=100, linked=True, watch=watch, line=2)
            view.message = NS(edit=AsyncMock())
            view.words.follow_from(2)
            await asyncio.sleep(0.1)
            self.assertEqual(view.words.line, 2)
            watch.return_value = Sight(song, None, reading(now - 65, taken=time.time() + 1))
            await asyncio.sleep(0.1)
            self.assertEqual(view.words.line, 6)
            await view.closed()

    async def test_the_fm_card_waits_for_a_place_and_gives_up_if_none_comes(self):
        import discord
        lines = Lyrics(tuple("abcdefghij"), tuple(range(0, 100_000, 10_000)))
        stats = NS(reading=AsyncMock(return_value=reading(None)), linked=AsyncMock(return_value="abc"))
        bot = NS(stats_fm=stats, now_playing=NS(users=dict), get_user=lambda _: None,
                 lyrics=NS(find=AsyncMock(return_value=lines), length=AsyncMock(return_value=None)))
        press = NS(user=NS(id=7), guild=None, message=NS(embeds=[discord.Embed(description="Card")]), edit_original_response=AsyncMock(),
                   response=NS(defer=AsyncMock(), edit_message=AsyncMock()), followup=NS(send=AsyncMock()))
        shown = lambda: press.edit_original_response.await_args.kwargs["embed"].description
        with patch.object(sync, "WATCH", 0.01):
            words = CardLyrics(NS(timeout=1, add_item=Mock(), remove_item=Mock()), bot, 7, "Artist", "Song")
            await words.toggle(press)
            self.assertIn("Finding your place", shown())
            self.assertNotIn("###", shown())
            stats.reading.return_value = reading(time.time() - 25)
            await asyncio.sleep(0.1)
            self.assertIn("### c", shown())
            await words.close()
            stats.reading.return_value = reading(None)
            with patch.object(sync, "FINDING", 0.03):
                await words.toggle(press)
                await asyncio.sleep(0.2)
            self.assertEqual((shown(), words.words), ("Card", None))


if __name__ == "__main__":
    unittest.main()
