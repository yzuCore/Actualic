import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from community import youtube_music as youtube
from community.music_library import playable_track
from community.music_ui import music_card
from community.radio_picks import Finder, Song
from community.track_search import identifier, select_track
from core.command_input import ServiceError
from core.command_ui import UsageError
from lastfm.lastfm_client import LastFmError

ID = "5IK9-TaZFXg"


def upload(title, artist, seconds=200, source="youtube"):
    return NS(source_name=source, title=title, author=artist, uri=f"{source}/{title}/{artist}", duration=seconds * 1000,
              extra={}, track=title, requester=1, is_stream=False, artwork_url=None)


def server(youtube_tracks=(), soundcloud_tracks=()):
    async def get_tracks(query):
        return NS(tracks=list(youtube_tracks if query.startswith("ytm") else soundcloud_tracks), error=None)
    return NS(get_tracks=AsyncMock(side_effect=get_tracks))


def catalogue(seconds):
    return NS(request=AsyncMock(return_value={"track": {"duration": seconds * 1000, "listeners": 50_000}}))


class YouTubeCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for change in (patch.dict(os.environ, {"ACTUALIC_YOUTUBE_MUSIC": "on"}),
                       patch.object(youtube, "health", youtube.Health(lambda: self.now))):
            change.start()
            self.addCleanup(change.stop)
        self.now = 0


class SwitchTests(YouTubeCase):
    async def test_switched_off_means_youtube_is_never_asked(self):
        client = server([upload("Song", "Artist")], [upload("Song", "Artist", source="soundcloud")])
        with patch.dict(os.environ, {"ACTUALIC_YOUTUBE_MUSIC": ""}):
            self.assertEqual((await select_track(client, "Song by Artist")).source_name, "soundcloud")
            self.assertFalse(playable_track(upload("Song", "Artist")))
            self.assertIsNone(youtube.youtube_link(f"https://youtu.be/{ID}"))
        self.assertTrue(all(call.args[0].startswith("scsearch") for call in client.get_tracks.await_args_list))

    async def test_three_refusals_running_rest_youtube_for_ten_minutes(self):
        client = server([upload("Song", "Artist")], [upload("Song", "Artist", source="soundcloud")])
        youtube.health.failed(), youtube.health.failed(), youtube.health.worked(), youtube.health.failed()
        self.assertEqual((await select_track(client, "Song by Artist")).source_name, "youtube")
        youtube.health.failed(), youtube.health.failed()
        self.assertEqual((await select_track(client, "Song by Artist")).source_name, "soundcloud")
        self.now = 601
        self.assertEqual((await select_track(client, "Song by Artist")).source_name, "youtube")


class MatchingTests(YouTubeCase):
    def test_only_the_artists_own_release_is_accepted(self):
        own = upload("popstar", "OsamaSon", 101)
        wrong = [upload("popstar prod opi17", "stxdyforthesoxnd", 98), upload("popstar", "Cover Band", 101),
                 upload("popstar (Live)", "OsamaSon", 101), upload("popstar 2", "OsamaSon", 101), upload("popstar", "OsamaSon", 900)]
        self.assertIs(youtube.official([*wrong, own], "popstar", "OsamaSon", 100_000), own)
        self.assertIsNone(youtube.official(wrong, "popstar", "OsamaSon", 100_000))

    def test_official_remasters_count_but_the_original_length_wins(self):
        remaster = upload("Heroes (2017 Remaster)", "David Bowie", 371)
        self.assertIs(youtube.official([remaster], "Heroes", "David Bowie", 371_000), remaster)
        single = upload("Heroes", "David Bowie", 360)
        self.assertIs(youtube.official([single, remaster], "Heroes", "David Bowie", 371_000), remaster)

    def test_a_wrong_length_from_the_catalogue_does_not_hide_the_real_song(self):
        song, preview, loop = (upload("One More Time", "Daft Punk", seconds) for seconds in (321, 30, 3600))
        mix = upload("One More Time (12 Mix)", "Daft Punk", 481)
        self.assertIs(youtube.official([mix, loop, preview, song], "One More Time", "Daft Punk", 100_000), song)
        self.assertIsNone(youtube.official([mix, loop, preview], "One More Time", "Daft Punk", 100_000))
        self.assertIsNone(youtube.official([upload("One More Time", "C-YU", 172)], "One More Time", "Daft Punk", 100_000))
        right = upload("One More Time", "Daft Punk", 101)
        self.assertIs(youtube.official([song, right], "One More Time", "Daft Punk", 100_000), right)

    def test_joint_songs_need_the_first_result_and_exact_length(self):
        joint = upload("Sprinter", "Santan Dave", 230)
        self.assertIs(youtube.official([joint], "Sprinter", "Central Cee", 229_000), joint)
        self.assertIsNone(youtube.official([joint], "Sprinter", "Central Cee"))
        self.assertIsNone(youtube.official([joint], "Sprinter", "Central Cee", 200_000))
        self.assertIsNone(youtube.official([upload("Gata", "Central Cee"), joint], "Sprinter", "Central Cee", 230_000))

    async def test_a_search_it_cannot_match_goes_to_soundcloud(self):
        only_there = upload("Demo Song", "Tiny Artist", source="soundcloud")
        for found in ([], [upload("Other", "Someone")]):
            self.assertIs(await select_track(server(found, [only_there]), "Demo Song by Tiny Artist"), only_there)
        broken = server([], [only_there])
        broken.get_tracks.side_effect = [NS(tracks=[], error=NS(message="login")), NS(tracks=[only_there], error=None)]
        self.assertIs(await select_track(broken, "Demo Song by Tiny Artist"), only_there)

    async def test_a_misspelling_offers_the_close_youtube_match(self):
        right = upload("Runner", "SINN6R")
        choices = await select_track(server([right]), "Runer by SINN6R")
        self.assertEqual(list(choices), [right])
        with self.assertRaisesRegex(UsageError, "YouTube or SoundCloud"):
            await select_track(server([upload("Other", "Someone")]), "Runer by SINN6R")


class LinkTests(YouTubeCase):
    def test_links_become_one_clean_address(self):
        clean = f"https://www.youtube.com/watch?v={ID}"
        for link in (clean, f"youtu.be/{ID}?si=x", f"<https://music.youtube.com/watch?v={ID}&list=RD1>",
                     f"https://m.youtube.com/shorts/{ID}"):
            self.assertEqual(youtube.youtube_link(link), clean)
        self.assertIsNone(youtube.youtube_link("Song by Artist"))

    def test_other_addresses_are_refused(self):
        for link in ("https://youtube.com/playlist?list=x", "https://youtube.com/@artist", "https://youtu.be/short",
                     f"https://evil.youtube.com/watch?v={ID}", f"https://youtube.com:8080/watch?v={ID}",
                     f"https://a@youtube.com/watch?v={ID}", f"https://youtu.be/{ID} extra"):
            with self.assertRaises(UsageError, msg=link):
                youtube.youtube_link(link) or identifier(link)
        self.assertIsNone(youtube.youtube_link(f"https://youtube.com.evil.test/watch?v={ID}"))

    async def test_a_link_that_will_not_load_says_why(self):
        song = upload("Song", "Artist")
        client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[song], error=None)))
        self.assertIs(await select_track(client, f"https://youtu.be/{ID}"), song)
        with self.assertRaisesRegex(UsageError, "private, age-restricted or removed"):
            await select_track(server(), f"https://youtu.be/{ID}")


class FallbackTests(YouTubeCase):
    def player(self):
        import lavalink
        from community.music_voice import search_player_type

        node = NS(update_player=AsyncMock(return_value={}), manager=NS(client=NS(player_manager=NS(get=lambda _: player), _dispatch_event=Mock())))
        player = search_player_type(lavalink)(1, node)
        player.play = AsyncMock()
        return player, lavalink.events

    async def fail(self, player, events, track):
        event = events.TrackEndEvent(player, track, events.EndReason.LOAD_FAILED)
        with patch("lavalink.DefaultPlayer.handle_event", AsyncMock()) as carry_on:
            await player.handle_event(event)
        return carry_on

    async def test_a_refused_song_plays_from_soundcloud_instead(self):
        player, events = self.player()
        song = upload("Song", "Artist")
        other = upload("Song", "Artist", source="soundcloud")
        track = await select_track(server([song], [other]), "Song by Artist", catalogue=catalogue(200))
        track.extra["radio"] = "why it was picked"
        await self.fail(player, events, track)
        player.play.assert_awaited_once_with(other)
        self.assertEqual((other.requester, other.extra["radio"]), (1, "why it was picked"))
        self.assertEqual(youtube.health.failures, 1)

    async def test_no_backup_moves_on_to_the_next_song(self):
        player, events = self.player()
        for answer in (AsyncMock(return_value=[]), AsyncMock(side_effect=ServiceError("down"))):
            track = upload("Song", "Artist")
            track.extra["backup"] = answer
            (await self.fail(player, events, track)).assert_awaited_once()
        player.play.assert_not_awaited()

    async def test_a_backup_never_cuts_off_a_song_started_meanwhile(self):
        player, events = self.player()
        track = upload("Song", "Artist")

        async def slow():
            player.current = upload("Newer", "Artist")
            return [upload("Song", "Artist", source="soundcloud")]

        track.extra["backup"] = slow
        (await self.fail(player, events, track)).assert_not_awaited()
        player.play.assert_not_awaited()


class RadioTests(YouTubeCase):
    async def test_the_radio_uses_youtube_and_keeps_a_soundcloud_way_back(self):
        song, finder = Song("popstar", "OsamaSon"), Finder()
        own, other = upload("popstar", "OsamaSon", 101), upload("popstar", "OsamaSon", 101, "soundcloud")
        client = server([own], [other])
        found = await finder.find(client, song, catalogue(100))
        self.assertEqual([track.source_name for track in found], ["youtube"])
        self.assertEqual([track.source_name for track in await found[0].extra["backup"]()], ["soundcloud"])
        self.now = 1
        for _ in range(youtube.FAILURES):
            youtube.health.failed()
        self.assertEqual((await finder.find(client, song, catalogue(100)))[0].source_name, "soundcloud")

    async def test_previews_and_missing_songs_go_to_soundcloud(self):
        other = upload("popstar", "OsamaSon", 101, "soundcloud")
        silent = NS(request=AsyncMock(side_effect=LastFmError("down")))
        found = await Finder().find(server([upload("popstar", "OsamaSon", 30)], [other]), Song("popstar", "OsamaSon"), silent)
        self.assertEqual(found[0].source_name, "soundcloud")


class CardTests(YouTubeCase):
    def test_the_card_names_where_the_song_came_from(self):
        for source, name in (("youtube", "YouTube"), ("soundcloud", "SoundCloud")):
            player = NS(current=upload("Song", "Artist", source=source), _next=None, queue=[], position=0, paused=False,
                        fetch=lambda _: None)
            card = music_card(player, "nowplaying")
            self.assertEqual(card.fields[-1].value, f"-# {name}")
            self.assertIsNone(card.footer.text)
            with patch.dict("core.application_emojis._active", {f"app_{source}": "<:logo:1>"}):
                self.assertEqual(music_card(player, "nowplaying").fields[-1].value, f"-# <:logo:1> {name}")
        player.current = None
        self.assertFalse(any("-#" in item.value for item in music_card(player, "nowplaying").fields))

    async def test_a_stopped_card_keeps_its_song_and_where_it_came_from(self):
        from community.music_ui import refresh_playback_card

        song = upload("popstar", "OsamaSon")
        player = NS(current=song, _next=None, queue=[], position=0, paused=False, fetch=lambda _: None)
        message = NS(embeds=[music_card(player, "nowplaying")], edit=AsyncMock())

        async def stop(_):
            player.current = None

        with patch("community.music_ui.asyncio.sleep", side_effect=stop):
            await refresh_playback_card(message, player, song, lambda: False, follow_queue=True)
        ended = message.edit.await_args.kwargs["embed"]
        self.assertEqual((ended.title, ended.fields[-1].value), ("Playback ended", "-# YouTube"))
        self.assertIn("popstar", ended.description)

    async def test_youtube_covers_are_fetched_small_from_its_own_servers(self):
        from lastfm.artwork import MUSIC_HOSTS, MusicColours

        with patch("lastfm.artwork.download_artwork", AsyncMock(return_value=None)) as download:
            await MusicColours().get("https://yt3.googleusercontent.com/abc=w1000-h1000")
            download.assert_awaited_once_with("https://yt3.googleusercontent.com/abc=w300-h300", hosts=MUSIC_HOSTS)
