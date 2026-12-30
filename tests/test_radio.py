import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from community import radio as rd
from community.lyrics import Lyrics
from community.music_library import MAX_TRACKS
from community.music_ui import music_card
from community.radio_picks import Finder, Pick, Picker, Song, Taste, clean_title, last_played, load_taste, songs_in
from core.command_input import ServiceError
from core.command_ui import UsageError
from database.storage import get_record
from lastfm.lastfm_client import LastFmError


def rows(*names, plays=10):
    return [(Song(title, artist), plays, 0.5) for title, artist in names]


def taste(*names):
    return Taste(rows(*names), [], [])


def upload(title, artist, duration=200_000):
    return NS(source_name="soundcloud", title=title, author=artist, duration=duration, uri=f"https://s/{title}/{artist}",
              extra={}, track=f"{title}-{artist}", requester=0, is_stream=False, artwork_url=None)


SIMILAR = {"similartracks": {"track": [
    {"name": f"Fresh {n}", "match": 0.9, "artist": {"name": f"Newcomer {n}"}} for n in range(12)]}}


class PickingTests(unittest.IsolatedAsyncioTestCase):
    def picker(self, mode, *names, service=None):
        self.now = 0
        picker = Picker(service or NS(request=AsyncMock(return_value=SIMILAR)), mode,
                        clock=lambda: self.now, rng=random.Random(4))
        picker.add(1, taste(*names))
        return picker

    def test_titles_lose_only_labels_that_uploads_leave_out(self):
        for given, wanted in (("Heroes - 2017 Remaster", "Heroes"), ("Heroes (Remastered 2017)", "Heroes"),
                              ("Stay (feat. Mikky Ekko)", "Stay"), ("Heroes", "Heroes"),
                              ("Heroes (Live)", "Heroes (Live)"), ("Remastered", "Remastered")):
            self.assertEqual(clean_title(given), wanted)

    def test_replies_with_one_song_or_odd_rows_are_read_safely(self):
        one = {"toptracks": {"track": {"name": "A", "playcount": "7", "artist": {"name": "B"}}}}
        self.assertEqual(songs_in(one, "toptracks"), [(Song("A", "B"), 7.0, 0.0)])
        odd = {"toptracks": {"track": [None, {"name": 3}, {"name": "!!!", "artist": {"name": "B"}}]}}
        self.assertEqual(songs_in(odd, "toptracks"), [])
        self.assertEqual(songs_in({}, "toptracks"), [])

    async def test_no_repeats_and_never_the_same_artist_twice_running(self):
        picker = self.picker("favourites", *((f"Song {n}", f"Artist {n % 4}") for n in range(24)))
        picks = [(await picker.next([1])).song for _ in range(20)]
        self.assertEqual(len({song.key for song in picks}), 20)
        for before, after in zip(picks, picks[1:]):
            self.assertNotEqual(before.artist, after.artist)

    async def test_a_tiny_library_still_keeps_the_radio_going(self):
        picker = self.picker("favourites", ("Only one", "Artist"), ("Another", "Artist"))
        for _ in range(6):
            self.assertIsNotNone(await picker.next([1]))

    async def test_new_songs_are_ones_the_listener_has_not_played(self):
        picker = self.picker("new", ("Known", "Someone"), ("Fresh 1", "Newcomer 1"))
        picks = [await picker.next([1]) for _ in range(8)]
        self.assertTrue(all(pick.new and pick.because for pick in picks))
        self.assertNotIn("Fresh 1", {pick.song.title for pick in picks})

    async def test_a_mix_falls_back_to_favourites_when_nothing_is_new(self):
        picker = self.picker("mix", *((f"S{n}", f"A{n}") for n in range(30)), service=NS(request=AsyncMock(return_value={})))
        self.assertTrue(all([not (await picker.next([1])).new for _ in range(15)]))

    async def test_never_and_missing_songs_stay_out_and_skips_count(self):
        picker = self.picker("favourites", ("A", "X"), ("B", "Y"), ("C", "Z"), ("D", "W"))
        picker.never[1] = {Song("A", "X").key}
        picker.missing.add(Song("B", "Y").key)
        self.assertEqual({(await picker.next([1])).song.title for _ in range(6)}, {"C", "D"})
        picker.heard(Song("C", "Z"), False)
        self.assertLess(picker.mood["z"], 1)

    async def test_everyone_in_a_group_gets_a_turn(self):
        picker = self.picker("favourites", *((f"Mine {n}", f"M{n}") for n in range(9)))
        picker.add(2, taste(*((f"Theirs {n}", f"T{n}") for n in range(9))))
        self.assertEqual([(await picker.next([1, 2])).user for _ in range(6)], [1, 2, 1, 2, 1, 2])
        self.assertEqual({(await picker.next([2])).user for _ in range(3)}, {2})

    async def test_listening_is_read_in_three_requests(self):
        service = NS(account=lambda user: "someone", request=AsyncMock(side_effect=[
            {"toptracks": {"track": [{"name": "A", "playcount": "9", "artist": {"name": "B"}}]}}, LastFmError(),
            {"lovedtracks": {"track": [{"name": "C", "artist": {"name": "D"}}]}}]))
        found = await load_taste(service, 1)
        self.assertEqual({song.title for song, _ in found.songs.values()}, {"A", "C"})
        self.assertEqual(service.request.await_count, 3)


class LastPlayedTests(unittest.IsolatedAsyncioTestCase):
    async def ask(self, **reply):
        service = NS(account=lambda user: "someone", request=AsyncMock(**reply))
        return await last_played(service, 1, Song("Song", "Artist")), service

    async def test_the_newest_play_is_read_from_one_small_request(self):
        row = {"name": "Song", "date": {"uts": "1550000000"}}
        for track in ([row], row):
            when, service = await self.ask(return_value={"trackscrobbles": {"track": track}})
            self.assertEqual(when, 1550000000)
            service.request.assert_awaited_once_with(
                "user.getTrackScrobbles", user="someone", artist="Artist", track="Song", limit=1)

    async def test_hidden_missing_and_impossible_dates_are_left_out(self):
        for body in ({}, {"trackscrobbles": {"track": []}}, {"trackscrobbles": {"track": [{"date": {"uts": "7"}}]}},
                     {"trackscrobbles": {"track": [{"date": {"uts": "soon"}}]}}, {"trackscrobbles": []}):
            self.assertIsNone((await self.ask(return_value=body))[0])
        self.assertIsNone((await self.ask(side_effect=LastFmError()))[0])


class FindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_the_real_recording_is_used_and_remembered(self):
        client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[
            upload("Strobe (cover)", "fan"), upload("Strobe", "deadmau5"), upload("Strobe sped up", "deadmau5")])))
        finder, song = Finder(), Song("Strobe", "deadmau5")
        first = (await finder.find(client, song, None))[0]
        self.assertEqual((first.title, first.author), ("Strobe", "deadmau5"))
        first.extra["radio"] = "changed"
        again = (await finder.find(client, song, None))[0]
        client.get_tracks.assert_awaited_once()
        self.assertEqual(again.extra, {})

    async def test_covers_previews_and_long_loops_are_not_played(self):
        for tracks in ([upload("Strobe (cover)", "fan")], [upload("Strobe", "deadmau5", 30_000)],
                       [upload("Strobe", "deadmau5", 3_600_000)], []):
            client = NS(get_tracks=AsyncMock(return_value=NS(tracks=tracks)))
            self.assertEqual(await Finder().find(client, Song("Strobe", "deadmau5"), None), [])

    async def test_a_fan_upload_needs_others_to_agree_with_it(self):
        length = NS(request=AsyncMock(return_value={"track": {"duration": "100000", "listeners": "90000"}}))
        remake = upload("Osamason *popstar* prod opi17", "stxdy", 98_000)
        copies = [upload("OsamaSon - Popstar", f"fan {n}", 100_000 + n) for n in range(3)]
        for tracks, played in (([remake], []), (copies[:1], []), (copies[:2], []), ([remake, *copies], copies)):
            client = NS(get_tracks=AsyncMock(return_value=NS(tracks=tracks)))
            found = await Finder().find(client, Song("Popstar", "OsamaSon"), length)
            with self.subTest(uploads=len(tracks)):
                self.assertEqual({track.author for track in found}, {track.author for track in played})

    async def test_a_later_part_is_not_mistaken_for_the_song(self):
        for title, asked, fits in (("Lucid Dreams 2", "Lucid Dreams", False), ("Lucid Dreams, Pt. 2", "Lucid Dreams", False),
                                   ("Lucid Dreams 2", "Lucid Dreams 2", True), ("1.5- Lucid Dreams", "Lucid Dreams", True),
                                   ("Lucid Dreams 2018", "Lucid Dreams", True)):
            client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[upload(title, "Juice WRLD")])))
            with self.subTest(title=title, asked=asked):
                self.assertEqual(bool(await Finder().find(client, Song(asked, "Juice WRLD"), None)), fits)

    async def test_a_soundcloud_outage_is_not_mistaken_for_a_missing_song(self):
        client = NS(get_tracks=AsyncMock(side_effect=TimeoutError))
        with self.assertRaises(ServiceError):
            await Finder().find(client, Song("Strobe", "deadmau5"), None)


class Player:
    def __init__(self):
        self.guild_id, self.queue, self.current, self._next, self.loop, self.kept = 10, [], None, None, 2, {}
        self.paused, self.position = False, 0
        self.play = AsyncMock(side_effect=self.start)
        self.skip = AsyncMock(side_effect=self.start)

    async def start(self):
        self.current = self.queue.pop(0) if self.queue else None

    @property
    def is_playing(self):
        return self.current is not None

    def add(self, track, requester=0, index=None):
        track.requester = requester
        self.queue.insert(len(self.queue) if index is None else index, track)

    def set_loop(self, loop):
        self.loop = loop

    def store(self, key, value):
        self.kept[key] = value

    def fetch(self, key):
        return self.kept.get(key)


class RadioTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.library = Path(folder.name) / "music_library.json"
        self.room = Mock(spec=discord.VoiceChannel)
        self.guild = NS(id=10, voice_client=NS(channel=self.room))
        self.people = {uid: NS(id=uid, voice=NS(channel=self.room)) for uid in (1, 2)}
        self.room.members = list(self.people.values())
        self.player = Player()
        self.players = {10: self.player}
        self.service = NS(account=lambda user: "someone", request=AsyncMock(return_value={}), love=AsyncMock())
        self.bot = NS(audio=NS(player_manager=NS(get=self.players.get)), lastfm_service=self.service,
                      community=NS(enabled=lambda *_: True, config=lambda *_: {}))
        self.dj = Mock()
        self.radio = rd.Radio(self.bot, locks={}, backend=AsyncMock(return_value=self), run_music=self.run_music,
                              validate_voice=Mock(), require_dj=self.dj, library=self.library)
        self.songs = [(f"Song {n}", f"Artist {n}") for n in range(30)]
        self.taste = patch.object(rd, "load_taste", AsyncMock(side_effect=lambda *_: taste(*self.songs))).start()
        self.addCleanup(patch.stopall)

    async def get_tracks(self, query):
        return NS(tracks=[upload(title, artist) for title, artist in self.songs])

    async def run_music(self, ctx, action, query, guild, voice, track):
        self.player.add(track, requester=ctx.author.id)
        if not self.player.is_playing:
            await self.player.play()

    def ctx(self, user=1):
        ctx = Mock(guild=self.guild, author=self.people[user], clean_prefix="?", send=AsyncMock())
        ctx.typing.return_value = AsyncMock(__aexit__=AsyncMock(return_value=False))
        ctx.channel.send = AsyncMock()
        return ctx

    async def started(self, mode="favourites"):
        ctx = self.ctx()
        await self.radio.start(ctx, mode)
        session = self.radio.sessions[10]
        await session.task
        return ctx, session

    async def test_starting_plays_a_song_and_keeps_two_more_ready(self):
        _, session = await self.started()
        self.assertTrue(rd.picked(self.player.current))
        self.assertEqual(len(self.player.queue), rd.AHEAD)
        self.assertEqual((self.player.loop, self.player.fetch("radio")), (0, True))
        for _ in range(5):
            await self.player.skip()
            self.radio.track_changed(NS(player=self.player, track=self.player.current))
            await session.task
            self.assertEqual(len(self.player.queue), rd.AHEAD)

    async def test_the_card_says_when_a_known_song_was_last_played(self):
        self.service.request.return_value = {"trackscrobbles": {"track": [{"date": {"uts": "1550000000"}}]}}
        await self.started()
        card = music_card(self.player, "nowplaying").to_dict()
        self.assertIn("<@1> last played this <t:1550000000:R>", str(card["fields"]))

    async def test_songs_members_queue_play_before_the_radios(self):
        await self.started()
        self.assertEqual(rd.before_radio(self.player.queue), 0)
        self.player.add(upload("Requested", "Someone"), index=rd.before_radio(self.player.queue))
        self.assertEqual(rd.before_radio(self.player.queue), 1)
        self.assertIsNone(rd.before_radio([upload("Requested", "Someone")]))

    async def test_stopping_keeps_the_current_song_and_members_songs(self):
        _, session = await self.started()
        current, asked = self.player.current, upload("Requested", "Someone")
        self.player.add(asked)
        await self.radio.stop(self.guild, self.people[1])
        self.assertIs(self.player.current, current)
        self.assertEqual(self.player.queue, [asked])
        self.assertFalse(self.radio.live(session))
        with self.assertRaisesRegex(UsageError, "isn't on"):
            await self.radio.stop(self.guild, self.people[1])

    async def test_a_radio_whose_player_left_is_forgotten(self):
        await self.started()
        self.players.clear()
        self.radio.prune()
        self.assertEqual(self.radio.sessions, {})

    async def test_a_failed_start_leaves_no_radio_behind(self):
        self.taste.side_effect = LastFmError("Use ?fmlogin to link your Last.fm account.")
        with self.assertRaisesRegex(UsageError, "fmlogin"):
            await self.radio.start(self.ctx(), "mix")
        self.assertEqual(self.radio.sessions, {})

    async def test_only_the_starter_can_change_a_running_radio(self):
        ctx, session = await self.started()
        with self.assertRaisesRegex(UsageError, "already on"):
            await self.radio.start(self.ctx(2), "new")
        await self.radio.start(ctx, "group")
        self.assertEqual(session.picker.mode, "group")

    async def test_joining_a_group_takes_a_press_and_can_be_undone(self):
        _, session = await self.started("group")
        self.assertEqual(list(session.picker.tastes), [1])
        self.assertIn("in the mix", await self.radio.join(self.guild, self.people[2], None))
        self.assertEqual(list(session.picker.tastes), [1, 2])
        self.assertIn("out of the mix", await self.radio.join(self.guild, self.people[2], None))
        self.assertEqual(list(session.picker.tastes), [1])
        session.picker.mode = "mix"
        with self.assertRaisesRegex(UsageError, "one person"):
            await self.radio.join(self.guild, self.people[2], None)

    async def test_never_play_this_is_saved_and_skips_the_song(self):
        _, session = await self.started()
        track = self.player.current
        with self.assertRaisesRegex(UsageError, "whose taste"):
            await self.radio.never(self.guild, self.people[2], track)
        await self.radio.never(self.guild, self.people[1], track)
        key = rd.picked(track).song.key
        self.assertIsNot(self.player.current, track)
        self.assertIn(key, session.picker.never[1])
        self.assertEqual(get_record(self.library, 1)["radio_never"][0][0], key)
        ctx = self.ctx()
        await self.radio.list_never(ctx, "clear")
        self.assertEqual(session.picker.never[1], set())
        self.assertNotIn("radio_never", get_record(self.library, 1) or {})

    async def test_someone_who_is_not_a_dj_cannot_skip_with_never(self):
        await self.started()
        track = self.player.current
        self.dj.side_effect = UsageError("Only members with this server's DJ role can change the music.")
        self.assertIn("DJ role", await self.radio.never(self.guild, self.people[1], track))
        self.assertIs(self.player.current, track)

    async def test_love_goes_to_the_account_of_whoever_pressed_it(self):
        await self.started()
        song = rd.picked(self.player.current).song
        await self.radio.love(self.guild, self.people[2], self.player.current)
        self.service.love.assert_awaited_once_with(2, song.artist, song.title, True)
        self.people[2].voice = None
        with self.assertRaisesRegex(UsageError, "Join the voice channel"):
            await self.radio.love(self.guild, self.people[2], self.player.current)

    async def test_failed_songs_are_dropped_and_skips_teach_the_radio(self):
        _, session = await self.started()
        track = self.player.current
        song = rd.picked(track).song
        self.radio.track_changed(NS(player=self.player, track=track, reason=NS(value="replaced")))
        self.assertLess(session.picker.mood[song.artist.replace(" ", "").casefold()], 1)
        self.radio.track_changed(NS(player=self.player, track=track, reason=NS(value="loadFailed")))
        self.assertIn(song.key, session.picker.missing)
        self.assertNotIn(song.key, self.radio.finder.found)

    async def test_running_out_of_songs_says_so_and_ends(self):
        ctx, session = await self.started()
        self.player.queue.clear()
        self.player.current = None
        with patch.object(self.radio.finder, "find", AsyncMock(return_value=[])):
            self.radio.refill(session)
            await session.task
        self.assertEqual(self.radio.sessions, {})
        self.assertIn("stopped", ctx.channel.send.await_args.kwargs["embed"].title)

    async def test_what_the_radio_played_can_be_saved_as_a_playlist(self):
        ctx, session = await self.started()
        self.radio.track_changed(NS(player=self.player, track=self.player.current))
        self.radio.track_changed(NS(player=self.player, track=self.player.current))
        await self.radio.save(ctx, "Friday")
        self.assertEqual(len(get_record(self.library, 1)["queues"]["friday"]), 1)
        self.assertEqual(session.played.maxlen, MAX_TRACKS)

    async def test_every_line_of_the_song_comes_with_a_command(self):
        ctx = self.ctx()
        with self.assertRaisesRegex(UsageError, "isn't on"):
            await self.radio.lyrics(ctx)
        await self.started()
        self.bot.lyrics = NS(for_track=AsyncMock(return_value=Lyrics(tuple(f"made up {n}" for n in range(30)))))
        with patch.object(rd, "cover_colour", AsyncMock(return_value=None)):
            await self.radio.lyrics(ctx)
            sent = ctx.send.await_args.kwargs
            self.assertEqual([item.label for item in sent["view"].children], ["Previous", "Next"])
            self.assertEqual((sent["embed"].colour.value, sent["as_written"]), (0x9D3FFD, True))
            self.assertIn("> made up 0", sent["embed"].description)
            self.bot.lyrics.for_track.return_value = None
            with self.assertRaisesRegex(UsageError, "no lyrics"):
                await self.radio.lyrics(ctx)

    async def test_the_card_says_why_a_song_was_picked(self):
        await self.started()
        note = next(f.value for f in music_card(self.player, "nowplaying").fields if f.name == "Radio")
        self.assertIn("<@1>", note)
        track = self.player.current
        track.extra["radio"] = Pick(Song("A", "B"), 1, True, Song("Stay", "Rihanna"))
        note = next(f.value for f in music_card(self.player, "nowplaying").fields if f.name == "Radio")
        self.assertIn("because of **Stay** by Rihanna", note)
        self.player.current = None
        self.assertEqual(music_card(self.player, "nowplaying").title, "Finding the next song")

    async def test_group_radios_have_a_button_to_join(self):
        ctx, session = await self.started("group")
        labels = [getattr(item, "label", None) for item in self.radio.view(ctx, None, self.player.current).children]
        self.assertIn("Add my taste", labels)
        session.picker.mode = "mix"
        view = self.radio.view(ctx, None, self.player.current)
        self.assertNotIn("Add my taste", [getattr(item, "label", None) for item in view.children])
        self.radio.close(session)
        self.assertNotIsInstance(self.radio.view(ctx, None, self.player.current), rd.RadioControls)


if __name__ == "__main__":
    unittest.main()
