import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from community.track_matching import has_title
from community.track_search import identifier
from core.command_ui import UsageError
from tests.fixtures import CommunityCase


class MusicSearchTests(CommunityCase):
    def test_artist_matching_and_choices(self):
        from community.track_search import rank_tracks

        a = NS(source_name="soundcloud", title="Stay", author="Rihanna")
        b = NS(source_name="soundcloud", title="Stay", author="Other")
        self.assertIs(rank_tracks("Stay by Rihanna", [b, a]), a)
        self.assertEqual(rank_tracks("Stay", [b, a]), [b, a])
        with self.assertRaises(UsageError):
            rank_tracks("Stay by Rihanna", [b])

    def test_music_search_distinguishes_title_by_from_artist_separator(self):
        from community import track_search

        title = NS(
            source_name="soundcloud",
            title="Stand by Me",
            author="Ben E. King",
            uri="original",
        )
        cover = NS(
            source_name="soundcloud",
            title="Stand by Me",
            author="Other Artist",
            uri="cover",
        )
        self.assertIs(track_search.rank_tracks("Stand by Me", [title]), title)
        self.assertIs(
            track_search.rank_tracks("Stand by Me by Ben E King", [cover, title]), title
        )

    async def test_music_search_handles_filtered_empty_and_failed_results(self):
        from community.track_search import select_track
        from core.command_input import ServiceError

        def client(*results):
            return NS(get_tracks=AsyncMock(side_effect=list(results)))

        def result(*tracks, error=None):
            return NS(tracks=list(tracks), error=error)

        def track(title, author):
            return NS(source_name="soundcloud", title=title, author=author, uri=title, extra={})

        survivor = track("Ocean Eyes", "Billie Eilish")
        mixed = client(result(survivor))
        self.assertIs(await select_track(mixed, "Ocean Eyes by Billie Eilish"), survivor)
        mixed.get_tracks.assert_awaited_once_with("scsearch[0,50]:Ocean Eyes by Billie Eilish")

        for query in ("Anti-Hero by Taylor Swift", "Anti-Hero"):
            with self.subTest(query=query), self.assertRaisesRegex(UsageError, "No close match"):
                await select_track(client(result(), result(), result()), query)

        fallback = client(result(), result(track("Anti-Hero", "Taylor Swift")))
        self.assertEqual((await select_track(fallback, "Anti-Hero by Taylor Swift")).title, "Anti-Hero")
        self.assertEqual(fallback.get_tracks.await_args.args, ("scsearch[0,50]:Anti-Hero",))

        failed = NS(message="Something went wrong", cause="Did not detect any supported formats")
        with self.assertRaisesRegex(ServiceError, "no audio format this player supports"):
            await select_track(client(result(error=failed)), "Ocean Eyes")

    def test_music_equivalent_source_fallback(self):
        from community.track_search import rank_tracks

        yt = NS(
            title="Stay (Official Video)",
            author="RihannaVEVO",
            source_name="youtube",
            uri="yt",
            extra={},
        )
        sc = NS(
            title="Stay", author="Rihanna", source_name="soundcloud", uri="sc", extra={}
        )
        best = rank_tracks("Stay", [yt, sc])
        self.assertIs(best, sc)
        self.assertFalse(best.extra.get("alternatives"))
        with self.assertRaises(UsageError):
            rank_tracks("Stay", [yt])

    def test_only_supported_music_links_are_accepted(self):
        self.assertEqual(identifier("song by artist"), "scsearch[0,50]:song by artist")
        with self.assertRaises(UsageError):
            identifier("https://youtu.be/xyz")
        for url in (
            "file:///C:/secret",
            "http://localhost/test",
            "https://youtu.be@example.org/t",
        ):
            with self.assertRaises(UsageError):
                identifier(url)


class TrackRankingTests(unittest.IsolatedAsyncioTestCase):
    async def test_artist_typo_suggests_the_exact_title_without_playing_it(self):
        from community.track_search import SearchSuggestions, select_track

        original = NS(source_name="soundcloud", title="No Papz", author="Fimiguerrero")
        uploaded_by_someone_else = NS(source_name="soundcloud", title="No Papz (ft. Len)", author="j")
        client = NS(get_tracks=AsyncMock(side_effect=[
            NS(tracks=[], error=None), NS(tracks=[uploaded_by_someone_else, original], error=None),
        ]))

        result = await select_track(client, "No Papz by Fimigurrero")

        self.assertIsInstance(result, SearchSuggestions)
        self.assertEqual(result, [original])
        self.assertEqual(client.get_tracks.await_count, 2)

    async def test_title_typo_can_find_the_original_from_the_artist_search(self):
        from community.track_search import SearchSuggestions, select_track

        original = NS(source_name="soundcloud", title="Runner", author="SINN6R")
        edit = NS(source_name="soundcloud", title="Runner (pitched)", author="SINN6R")
        client = NS(get_tracks=AsyncMock(side_effect=[
            NS(tracks=[], error=None), NS(tracks=[], error=None), NS(tracks=[edit, original], error=None),
        ]))

        result = await select_track(client, "Runer by SINN6R")

        self.assertIsInstance(result, SearchSuggestions)
        self.assertEqual(result, [original])
        client.get_tracks.assert_awaited_with("scsearch[0,50]:SINN6R")

    async def test_title_alone_can_suggest_a_spelling_correction(self):
        from community.track_search import SearchSuggestions, select_track

        original = NS(source_name="soundcloud", title="Runner", author="SINN6R")
        client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[original], error=None)))

        result = await select_track(client, "Runer")

        self.assertIsInstance(result, SearchSuggestions)
        self.assertEqual(result, [original])

    async def test_unrelated_upload_does_not_become_a_suggestion(self):
        from community.track_search import select_track

        upload = NS(source_name="soundcloud", title="No Papz (ft. Len)", author="j")
        client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[upload], error=None)))

        with self.assertRaisesRegex(UsageError, "No close match on SoundCloud"):
            await select_track(client, "No Papz by Fimiguerrero")

    async def test_catalogue_corrects_a_typo_after_soundcloud_misses_it(self):
        from community.track_search import SearchSuggestions, select_track

        original = NS(source_name="soundcloud", title="Runner", author="SINN6R")
        empty = NS(tracks=[], error=None)
        client = NS(get_tracks=AsyncMock(side_effect=[empty, empty, empty, NS(tracks=[original], error=None)]))
        catalogue = NS(request=AsyncMock(return_value={
            "toptracks": {"track": [{"name": "Runner", "artist": {"name": "SINN6R"}}]},
        }))

        result = await select_track(client, "Runer by SINN6R", catalogue=catalogue)

        self.assertIsInstance(result, SearchSuggestions)
        self.assertEqual(result, [original])
        catalogue.request.assert_awaited_once_with("artist.getTopTracks", artist="SINN6R", limit=30, autocorrect=1)
        client.get_tracks.assert_awaited_with("scsearch[0,50]:Runner by SINN6R")

    async def test_catalogue_recognises_a_recording_without_substituting_another_upload(self):
        from community.track_search import select_track

        upload = NS(source_name="soundcloud", title="No Papz (ft. Len)", author="j")
        client = NS(get_tracks=AsyncMock(return_value=NS(tracks=[upload], error=None)))
        catalogue = NS(request=AsyncMock(return_value={
            "toptracks": {"track": [{"name": "No Papz", "artist": {"name": "Fimiguerrero"}}]},
        }))

        with self.assertRaisesRegex(UsageError, "I found .*No Papz.* couldn't find .* on SoundCloud"):
            await select_track(client, "No Papz by Fimiguerrero", catalogue=catalogue)
        self.assertEqual(client.get_tracks.await_count, 3)

    async def test_music_rank_does_not_take_artist_credit_from_upload_title(self):
        from community.track_search import rank_tracks

        other = NS(source_name="soundcloud", title="Stay by Rihanna", author="Other", uri="other")
        artist = NS(source_name="soundcloud", title="Stay", author="Rihanna", uri="artist")
        for query in ("Stay by Rihanna", "Stay Rihanna"):
            result = rank_tracks(query, [other, artist])
            self.assertIs(result[0] if isinstance(result, list) else result, artist)

    async def test_music_can_offer_credited_remixes_when_provider_has_no_artist_upload(self):
        from community.track_search import rank_tracks

        credited = NS(source_name="soundcloud", title="Nettspend — Goin Dumb (flip by uploader)", author="Uploader")
        unrelated = NS(source_name="soundcloud", title="Goin Dumb (prod by another artist)", author="Another")
        self.assertEqual(rank_tracks("goin dumb by nettspend", [unrelated, credited]), [credited])

    async def test_music_search_offers_upload_variants_for_exact_match(self):
        from community.track_search import rank_tracks

        original = NS(source_name="soundcloud", title="Track", author="Artist", uri="original")
        edited = NS(source_name="soundcloud", title="Track (remix)", author="Artist", uri="remix")
        self.assertEqual(rank_tracks("Track by Artist", [edited, original]), [original, edited])


def upload(title, author, seconds=200):
    return NS(source_name="soundcloud", title=title, author=author, uri=f"{title}/{author}", duration=seconds * 1000, extra={})


def server(*tracks):
    return NS(get_tracks=AsyncMock(return_value=NS(tracks=list(tracks), error=None)))


def lastfm(seconds=0, listeners=50_000):
    return NS(request=AsyncMock(return_value={"track": {"duration": str(seconds * 1000), "listeners": str(listeners)}}))


class SongCheckTests(unittest.IsolatedAsyncioTestCase):
    async def find(self, query, *tracks, catalogue=None):
        from community.track_search import select_track

        return await select_track(server(*tracks), query, catalogue=catalogue)

    async def test_the_artists_own_upload_plays_without_a_choice(self):
        own = upload("Song (Official Audio)", "ArtistVEVO")
        found = await self.find("Song by Artist", upload("Song by Artist", "Fan"), own, catalogue=lastfm(200))
        self.assertIs(found, own)

    async def test_an_impostor_with_the_wrong_length_is_not_played(self):
        fake = upload("Song", "Artist", 880)
        found = await self.find("Song by Artist", fake, catalogue=lastfm(200))
        self.assertEqual((found, found.heading), ([fake], "Couldn't find the original"))

    async def test_agreeing_uploads_outweigh_a_wrong_catalogue_length(self):
        own = upload("Song", "Artist", 206)
        others = [upload("Artist - Song", name, 206) for name in ("One", "Two")]
        self.assertIs(await self.find("Song by Artist", *others, own, catalogue=lastfm(52)), own)

    async def test_two_covers_agreeing_is_not_enough(self):
        covers = [upload("Artist - Song", name, 250) for name in ("One", "Two")]
        found = await self.find("Song by Artist", *covers, catalogue=lastfm(200))
        self.assertEqual(found.heading, "Couldn't find the original")

    async def test_faithful_copies_come_before_changed_versions(self):
        copy = upload("Artist - Song", "Fan", 201)
        changed = [upload(f"Artist - Song ({word})", word, 200) for word in ("sped up", "cover", "parody", "live")]
        found = await self.find("Song by Artist", *changed, copy, catalogue=lastfm(200))
        self.assertEqual((found, found.heading), ([copy], "Choose an upload"))

    async def test_a_requested_version_is_kept(self):
        remix = upload("Song remix", "Artist", 300)
        self.assertIs(await self.find("Song remix by Artist", upload("Song", "Artist"), remix), remix)

    async def test_a_fan_upload_named_like_the_search_is_never_played_unasked(self):
        from community.track_search import SearchSuggestions

        fan = upload("Song by Artist", "Fan", 60)
        for catalogue in (None, lastfm(200), lastfm(0, listeners=3)):
            with self.subTest(catalogue=catalogue):
                self.assertIsInstance(await self.find("Song by Artist", fan, catalogue=catalogue), SearchSuggestions)


class SequelTests(unittest.TestCase):
    def test_a_later_part_is_not_offered_as_the_song(self):
        for title, asked, fits in (("Lucid Dreams 2", "Lucid Dreams", False), ("Lucid Dreams, Pt. 2", "Lucid Dreams", False),
                                   ("Lucid Dreams 2", "Lucid Dreams 2", True), ("1.5- Lucid Dreams", "Lucid Dreams", True),
                                   ("Lucid Dreams 2018", "Lucid Dreams", True)):
            with self.subTest(title=title, asked=asked):
                self.assertEqual(has_title(upload(title, "Juice WRLD"), asked), fits)


class SoundCloudLinkTests(unittest.IsolatedAsyncioTestCase):
    def test_song_links_are_rebuilt_without_tracking(self):
        from community.track_search import soundcloud_link

        clean = "https://soundcloud.com/artist/song"
        for link in (clean, "soundcloud.com/artist/song", "<http://m.soundcloud.com/artist/song/?si=x&utm_source=y#t=1>"):
            self.assertEqual(soundcloud_link(link), clean)
        self.assertEqual(soundcloud_link(clean + "/s-AbC1"), clean + "/s-AbC1")
        self.assertEqual(soundcloud_link("https://on.soundcloud.com/AbC1"), "https://on.soundcloud.com/AbC1")
        self.assertIsNone(soundcloud_link("Song by Artist"))

    def test_other_addresses_never_reach_the_audio_server(self):
        from community.track_search import soundcloud_link

        for link in (
            "https://soundcloud.com/artist", "https://soundcloud.com/artist/sets/album",
            "https://soundcloud.com:8080/artist/song", "https://soundcloud.com/artist/../song",
            "https://soundcloud.com@localhost/artist/song", "https://evil.soundcloud.com/artist/song",
            "https://soundcloud.com/artist/song extra", "https://soundcloud.com/artist/%2e%2e",
            "https://soundcloud.com.evil.test/artist/song", "https://evil.test/soundcloud.com/artist/song",
            "http://127.0.0.1:2334/version", "https://youtu.be/xyz",
        ):
            with self.subTest(link=link), self.assertRaises(UsageError):
                soundcloud_link(link) or identifier(link)

    async def test_a_link_plays_that_upload_or_explains_why_not(self):
        from community.track_search import select_track

        track = upload("Song", "Artist")
        client = server(track)
        self.assertIs(await select_track(client, "https://soundcloud.com/artist/song?si=x"), track)
        client.get_tracks.assert_awaited_once_with("https://soundcloud.com/artist/song")
        with self.assertRaisesRegex(UsageError, "can't be played"):
            await select_track(server(), "https://soundcloud.com/artist/song")
        with self.assertRaisesRegex(UsageError, "several songs"):
            await select_track(server(track, track), "https://on.soundcloud.com/AbC1")
