import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community import music_sets as ms
from community.music_controls import player_controls
from community.music_ui import PlaybackControls, music_card
from community.player_controls import PlaybackStartError
from core.command_ui import UsageError
from tests.test_radio import Player as RadioPlayer, upload

ALBUM = {"album": {"name": "Album", "artist": "Artist", "tracks": {"track": [
    {"name": f"Song {n}", "artist": {"name": "Artist"}} for n in range(5)]}}}


class Player(RadioPlayer):
    shuffle = False

    def set_shuffle(self, on):
        self.shuffle = on


class SetTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player = Player()
        self.player.loop = 0
        self.guild = NS(id=10)
        self.service = NS(request=AsyncMock(return_value=ALBUM))
        self.bot = NS(audio=NS(player_manager=NS(get=lambda _: self.player)), lastfm_service=self.service,
                      community=NS(enabled=lambda *_: True, config=lambda _: self.settings))
        self.settings = {}
        self.gone = set()

        async def find(client, song, catalogue):
            return [] if song.title in self.gone else [upload(song.title, song.artist)]

        async def run_music(ctx, action, query, guild, voice, track):
            self.player.add(track, requester=ctx.author.id)
            if not self.player.is_playing:
                await self.player.play()

        self.run_music = AsyncMock(side_effect=run_music)
        self.sets = ms.MusicSets(self.bot, locks={}, backend=AsyncMock(), run_music=self.run_music,
                                 finder=NS(find=find), check=Mock())
        self.ctx = Mock(guild=self.guild, author=NS(id=1), clean_prefix=".", send=AsyncMock())
        self.ctx.typing.return_value = AsyncMock(__aexit__=AsyncMock(return_value=False))
        patcher = patch.object(ms, "PAUSE", 0)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def play(self, order=None):
        async def find():
            return *await ms.album_songs(self.service, "Album by Artist"), order

        await self.sets.play(self.ctx, find)
        if task := self.sets.tasks.get(10):
            await task

    def queued(self):
        return [track.title for track in (self.player.current, *self.player.queue)]

    async def test_an_album_plays_in_order_and_says_where_it_is(self):
        self.gone = {"Song 2"}
        await self.play()
        self.assertEqual(self.queued(), ["Song 0", "Song 1", "Song 3", "Song 4"])
        note = next(item.value for item in music_card(self.player, "nowplaying").fields if item.name == "Playing from")
        self.assertIn("**Album** · Artist · 1 of 5", note)
        self.assertIn("1 couldn't be found", note)
        self.assertEqual(self.sets.tasks, {})

    async def test_an_album_takes_turns_in_a_fair_queue(self):
        self.settings["music_fair_queue"] = True
        self.player.queue = [upload("Theirs 1", "B"), upload("Theirs 2", "B")]
        self.player.current = upload("Now", "B")
        for track in (self.player.current, *self.player.queue):
            track.requester = 2
        await self.play()
        self.assertEqual([track.requester for track in self.player.queue], [2, 1, 2, 1, 1, 1, 1])

    async def test_shuffle_mixes_the_order_before_the_first_song(self):
        with patch.object(ms.random, "shuffle", side_effect=lambda rows: rows.reverse()):
            await self.play("shuffle")
        self.assertEqual(self.queued(), [f"Song {n}" for n in (4, 3, 2, 1, 0)])

    async def test_clearing_the_queue_stops_the_rest_being_added(self):
        async def find():
            return *await ms.album_songs(self.service, "Album by Artist"), None

        await self.sets.play(self.ctx, find)
        task = self.sets.tasks[10]
        with self.assertRaisesRegex(UsageError, "Still adding"):
            await self.sets.play(self.ctx, find)
        self.sets.stop(10)
        await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())
        self.assertEqual(self.queued(), ["Song 0"])

    async def test_a_song_that_wont_start_moves_on_to_the_next(self):
        working = self.run_music.side_effect
        self.run_music.side_effect = [PlaybackStartError("no"), None]
        await self.sets.first(self.ctx, songs := ms.Songs("x", await self.listed(), 1), None)
        self.assertEqual((self.run_music.await_count, songs.missing), (2, 1))
        self.run_music.side_effect = working
        self.gone = {f"Song {n}" for n in range(5)}
        with self.assertRaisesRegex(UsageError, "couldn't find"):
            await self.play()

    async def listed(self):
        return (await ms.album_songs(self.service, "Album by Artist"))[1]

    async def test_artists_go_from_most_popular_or_least(self):
        body = {"toptracks": {"track": [{"name": name, "artist": {"name": "Artist"}} for name in ("Hit", "Middle", "Deep")]}}
        self.service.request.return_value = body
        for order, first in ((None, "Hit"), ("most", "Hit"), ("least", "Deep")):
            _, songs = await ms.artist_songs(self.service, "Artist", order)
            self.assertEqual(songs[0].title, first)

    async def test_an_album_without_an_artist_is_looked_up(self):
        found = {"results": {"albummatches": {"album": [{"name": "Album", "artist": "Artist"}]}}}
        self.service.request.side_effect = [found, ALBUM]
        name, songs = await ms.album_songs(self.service, "album")
        self.assertEqual((name, len(songs)), ("**Album** · Artist", 5))
        self.service.request.side_effect = [{"results": {"albummatches": {"album": []}}}]
        with self.assertRaisesRegex(UsageError, "Add the artist"):
            await ms.album_songs(self.service, "nothing")

    def test_the_order_is_read_from_the_end_of_the_words(self):
        for text, expected in (("Drake least popular", ("Drake", "least")), ("Drake Shuffle", ("Drake", "shuffle")),
                               ("Drake most popular", ("Drake", "most")), ("Shuffle", ("Shuffle", None)),
                               ("Popular Loner", ("Popular Loner", None))):
            self.assertEqual(ms.split_order(text), expected)

    def test_album_songs_go_before_the_radios(self):
        songs, radio = ms.Songs("x", [], 1), upload("Radio", "Someone")
        radio.extra["radio"] = object()
        mine = upload("Song 0", "Artist")
        mine.extra["set"] = (songs, 1)
        self.assertEqual(ms.place_after([mine, radio], songs), 1)
        self.assertEqual(ms.place_after([radio], songs), 0)
        self.assertIsNone(ms.place_after([], songs))


class ButtonTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player, self.sent = Player(), []
        self.player.loop, self.player.current = 0, upload("Song", "Artist")
        self.member = NS(id=1)
        guild = NS(id=10, get_member=lambda _: self.member)
        self.dj = Mock()
        controls = player_controls(NS(), {}, Mock(return_value=True), self.dj)
        with patch("community.music_controls.no_waiting", AsyncMock(return_value=True)):
            self.view = controls(NS(guild=guild, clean_prefix="."), None, self.player)
        patcher = patch("community.music_controls.no_waiting", AsyncMock(return_value=True))
        patcher.start()
        self.addCleanup(patcher.stop)

    async def press(self, button):
        press = NS(guild_id=10, user=self.member, channel=None, message=None, response=NS(defer=AsyncMock()),
                   followup=NS(send=AsyncMock()), edit_original_response=AsyncMock(side_effect=self.drawn))
        await button.callback(press)
        self.view.follow(self.player)
        return press.followup.send.await_args.args[0]

    async def drawn(self, *, view):
        self.sent.append((view.loop.label, view.loop.style, view.shuffle.style))

    def labels(self):
        return [item.label for item in self.view.children if isinstance(item, discord.ui.Button)]

    async def test_loop_goes_from_off_to_everything_to_this_song(self):
        for mode, reply in ((2, "queue will now loop"), (1, "current song will now loop"), (0, "off")):
            self.assertIn(reply, await self.press(self.view.loop))
            self.assertEqual(self.player.loop, mode)
        self.assertEqual(self.view.loop.style, discord.ButtonStyle.secondary)

    async def test_shuffle_only_shows_when_there_is_something_to_shuffle(self):
        self.assertNotIn("Shuffle", self.labels())
        self.player.queue = [upload("A", "B"), upload("C", "D")]
        self.assertTrue(self.view.follow(self.player))
        self.assertFalse(self.view.follow(self.player))
        self.assertIn("Shuffle", self.labels())
        await self.press(self.view.shuffle)
        self.assertTrue(self.player.shuffle)
        self.assertEqual(self.view.shuffle.style, discord.ButtonStyle.success)

    async def test_someone_who_is_not_a_dj_cannot_loop(self):
        self.dj.side_effect = UsageError("Only members with this server's DJ role can change the music.")
        self.assertIn("DJ role", await self.press(self.view.loop))
        self.assertEqual(self.player.loop, 0)

    async def test_the_card_has_no_all_lyrics_button_with_the_words_on(self):
        self.player.store("lyrics", True)
        self.view.follow(self.player)
        self.assertEqual(self.labels(), ["Pause / resume", "Skip", "Loop", "Lyrics"])

    async def test_pressing_loop_twice_draws_each_step_once(self):
        wake = Mock()
        self.player.store("card_wake", wake)
        wake.set.side_effect = lambda: self.assertFalse(self.view.follow(self.player))
        await self.press(self.view.loop)
        await self.press(self.view.loop)
        on, off = discord.ButtonStyle.success, discord.ButtonStyle.secondary
        self.assertEqual(self.sent, [("Loop", on, off), ("Loop song", on, off)])
        self.assertEqual(self.player.loop, 1)

    async def test_the_refresh_draws_a_button_discord_would_not_take(self):
        answer = discord.HTTPException(NS(status=500, reason=""), "")
        self.drawn = AsyncMock(side_effect=answer)
        self.view.follow = Mock(return_value=True)
        self.view.shown = "drawn"
        await self.press(self.view.loop)
        self.assertIsNone(self.view.shown)

    async def test_radio_cards_have_no_loop_shuffle_or_stop(self):
        from community.radio import RadioControls

        self.player.queue = [upload("A", "B"), upload("C", "D")]
        self.player.store("lyrics", True)
        view = RadioControls(self.view.ctx, None, None, True)
        view.follow(self.player)
        self.assertEqual([item.label for item in view.children[1:]],
                         ["Pause / resume", "Skip", "Lyrics", "Love", "Never play this", "Add my taste"])
        self.assertIsInstance(view, PlaybackControls)
        self.player.store("radio", True)
        self.player.store("radio_off", "!radio off")
        self.assertIn("`!radio off` stops the radio", music_card(self.player, "nowplaying").fields[-1].value)


if __name__ == "__main__":
    unittest.main()
