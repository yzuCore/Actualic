"""Finding the right track for a music request."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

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
        # Phase 5: the SoundCloud plugin now drops unsupported (encrypted-only)
        # results, so searches can return fewer tracks or none at all.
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
        mixed.get_tracks.assert_awaited_once_with("scsearch:Ocean Eyes by Billie Eilish")

        for query in ("Anti-Hero by Taylor Swift", "Anti-Hero"):
            with self.subTest(query=query), self.assertRaisesRegex(UsageError, "No close match"):
                await select_track(client(result(), result()), query)

        fallback = client(result(), result(track("Anti-Hero", "Taylor Swift")))
        self.assertEqual((await select_track(fallback, "Anti-Hero by Taylor Swift")).title, "Anti-Hero")
        self.assertEqual(fallback.get_tracks.await_args.args, ("scsearch:Anti-Hero",))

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
        self.assertEqual(identifier("song by artist"), "scsearch:song by artist")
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
