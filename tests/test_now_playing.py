import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot as botmod
from database.storage import load_json
from lastfm.lastfm_client import LastFmError
from lastfm.lastfm_features import DEFAULT_SETTINGS, LastFmFeatures
from lastfm.account_views import SettingsView, TrackView
from tests.fixtures import LastFmCase, context
from lastfm import now_playing, track_lookup
from lastfm.now_playing import NowPlaying


class NowPlayingCardTests(LastFmCase):
    def test_settings_persist_and_are_isolated(self):
        self.service.update_setting(1, "color", "#F59042")
        self.service.update_setting(1, "layout", "detailed")
        other = LastFmFeatures(
            None,
            self.root,
            self.client,
            self.request,
            lambda: self.users,
            self.save_users,
        )
        self.assertEqual(other.settings(1)["color"], "#f59042")
        self.assertEqual(other.settings(1)["layout"], "detailed")
        self.assertEqual(other.settings(2), DEFAULT_SETTINGS)
        self.assertEqual(other.settings(2)["layout"], "compact")

    def test_invalid_settings_never_persist(self):
        for option, value in [
            ("color", "red"),
            ("layout", "<script>"),
            ("buttons", "maybe"),
            ("unknown", "foo"),
        ]:
            with self.assertRaises(LastFmError):
                self.service.update_setting(1, option, value)
        self.assertFalse(load_json(self.service.settings_path))

    async def test_auto_artwork_colour_and_manual_override(self):
        self.request.return_value = {"album": {"image": []}}
        track = {
            "song": "Song",
            "artist": "Artist",
            "album": "Album",
            "cover": "https://lastfm.freetls.fastly.net/i/u/300x300/example.png",
        }
        self.assertEqual(self.service.settings(1)["color"], "auto")
        self.service.artwork_colours.get = AsyncMock(return_value=0x2184C4)
        self.service.artwork_colours.resolution = AsyncMock(return_value=300)
        colour = await self.service.track_colour(1, track)
        self.assertEqual(colour, 0x2184C4)
        self.assertEqual(
            self.service.render_track(
                1, "tester", track, 1, artwork_colour=colour
            ).colour.value,
            colour,
        )
        self.assertIsNone(self.service.render_track(1, "tester", track, 1).colour)
        self.service.update_setting(1, "color", "#123456")
        self.service.artwork_colours.get.reset_mock()
        self.assertIsNone(await self.service.track_colour(1, track))
        self.service.artwork_colours.get.assert_not_awaited()
        self.assertEqual(
            self.service.render_track(
                1, "tester", track, 1, artwork_colour=colour
            ).colour.value,
            0x123456,
        )
        self.service.update_setting(1, "color", "auto")
        self.assertEqual(self.service.settings(1)["color"], "auto")

    def test_track_name_is_bold_and_its_markdown_is_escaped(self):
        track = {"song": "MBM", "artist": "2WO2IMES", "album": "2wo Glokks", "url": None, "cover": None}
        embed = self.service.render_track(1, "tester", track, 69)
        self.assertEqual(embed.title, "**MBM**")
        self.assertTrue(embed.description.startswith("**2WO2IMES**"))
        tricky = self.service.render_track(1, "tester", {**track, "song": "*NSYNC_" + "x" * 300}, 1).title
        self.assertTrue(tricky.startswith(r"**\*NSYNC\_") and tricky.endswith("**"))
        self.assertLessEqual(len(tricky), 256)

    async def test_higher_resolution_cover_preserves_manual_colour_and_thumbnail(self):
        cover = "https://lastfm.freetls.fastly.net/i/u/174s/cover.png"
        larger = "https://lastfm.freetls.fastly.net/i/u/300x300/cover.png"
        track = {"song": "Track", "artist": "Artist", "album": "Album",
                 "cover": cover, "cover_rank": 3}
        self.service.update_setting(1, "color", "#123456")
        self.request.return_value = {"album": {"artist": "Artist", "name": "Album", "image": [
            {"size": "extralarge", "#text": larger},
            {"size": "mega", "#text": "https://example.com/untrusted"},
            {"size": "large", "#text": cover},
        ]}}
        self.service.artwork_colours.get = AsyncMock(return_value=0xAABBCC)
        self.service.artwork_colours.resolution = AsyncMock(side_effect=lambda url: {cover: 174, larger: 300}.get(url, 0))
        self.assertIsNone(await self.service.track_colour(1, track))
        self.service.artwork_colours.get.assert_not_awaited()
        embed = self.service.render_track(1, "tester", track, 1)
        self.assertEqual(embed.thumbnail.url, larger)
        self.assertEqual(embed.colour.value, 0x123456)
        self.assertIn("**Artist**", embed.description)

    async def test_a_small_cover_is_replaced_by_a_sharper_one_but_a_moving_one_is_kept(self):
        small, sharp = "https://lastfm.freetls.fastly.net/i/u/300x300/cover.png", "https://i.scdn.co/image/abc"
        colours, store = self.service.artwork_colours, AsyncMock(return_value=sharp)
        colours.get = AsyncMock(return_value=0x194E80)
        for size, moves, expected in ((300, False, sharp), (300, True, small), (900, False, small)):
            colours.resolution = AsyncMock(side_effect=lambda url: 640 if url == sharp else size)
            track = {"artist": "Artist", "album": "Album", "cover": small}
            with patch.object(self.service, "bot", SimpleNamespace(stats_fm=SimpleNamespace(cover=store))), \
                 patch.object(colours, "animated", return_value=moves):
                await self.service.track_colour(1, track)
            self.assertEqual(track["cover"], expected)
        store.assert_awaited_once_with("Album", "Artist")

    async def test_placeholder_track_art_uses_real_album_cover(self):
        prefix = "https://lastfm.freetls.fastly.net/i/u/300x300/"
        track = {
            "artist": "Artist",
            "album": "Album",
            "cover": prefix + "2a96cbd8b46e442fc41c2b86b821562f.png",
        }
        cover = prefix + "fixture.png"
        self.request.return_value = {"album": {"artist": "Artist", "name": "Album", "image": [{"#text": cover}]}}
        self.service.artwork_colours.get = AsyncMock(return_value=0x194E80)
        self.service.artwork_colours.resolution = AsyncMock(return_value=300)
        self.assertEqual(await self.service.track_colour(1, track), 0x194E80)
        self.assertEqual(track["cover"], cover)
        self.service.artwork_colours.get.assert_awaited_once_with(cover)

    async def test_a_slow_search_for_a_sharp_cover_does_not_cost_the_colour(self):
        track = {"song": "Song", "artist": "Artist", "album": "Unknown Album",
                 "cover": "https://lastfm.freetls.fastly.net/i/u/300x300/example.png"}
        colours = self.service.artwork_colours
        colours.get, colours.best = AsyncMock(return_value=0x194E80), AsyncMock(return_value=(None, 0))
        self.assertEqual(await self.service.track_colour(1, track), 0x194E80)
        self.assertEqual(track["cover"], "https://lastfm.freetls.fastly.net/i/u/300x300/example.png")

    async def test_a_song_without_a_cover_uses_the_one_on_its_track_page(self):
        cover = "https://lastfm.freetls.fastly.net/i/u/300x300/fixture.png"
        self.users["1"] = {"lastfm_username": "tester", "verified": True}
        self.request.return_value = {"track": {"album": {"image": [{"#text": cover, "size": "mega"}]}}}
        self.service.artwork_colours.get = AsyncMock(return_value=0x194E80)
        self.service.artwork_colours.resolution = AsyncMock(return_value=700)
        track = {"song": "Song", "artist": "Artist", "album": "Unknown Album", "cover": None}
        self.assertEqual(await self.service.track_colour(1, track), 0x194E80)
        self.assertEqual(track["cover"], cover)

    async def test_a_plain_card_gets_its_colour_when_the_picture_arrives_late(self):
        colours, message = self.service.artwork_colours, SimpleNamespace(id=5, embeds=[discord.Embed(title="Song")], edit=AsyncMock())
        colours.get = AsyncMock(side_effect=[None, 0x194E80])
        playing = NowPlaying(self.service, self.request, lambda: self.users)
        with patch.object(now_playing, "RECOLOUR", (0, 0)), patch.object(self.service, "bot", SimpleNamespace(), create=True):
            await playing.recolour(1, message, None, {"cover": "https://x/y"})
        self.assertEqual(message.edit.await_args.kwargs["embed"].colour.value, 0x194E80)

    async def test_the_song_bar_is_off_until_someone_turns_it_on(self):
        ctx = context()
        bars = SimpleNamespace(follow=Mock())
        playing = {"song": "Song", "artist": "Artist", "album": "Album", "cover": None, "url": None, "now_playing": True}
        card = NowPlaying(self.service, AsyncMock(return_value={}), lambda: {str(ctx.author.id): {"verified": True, "lastfm_username": "someone"}})
        with patch.object(card, "current", AsyncMock(return_value=playing)), \
             patch.object(self.service, "track_metadata", AsyncMock(return_value=(1, False))), \
             patch.object(self.service, "track_colour", AsyncMock(return_value=None)), \
             patch.object(self.service, "bot", SimpleNamespace(song_bars=bars)):
            await card.send(ctx)
            bars.follow.assert_not_called()
            self.assertNotIn("●", self.service.preview(ctx.author.id).description)
            self.service.update_setting(ctx.author.id, "bar", "on")
            self.assertIn("●", self.service.preview(ctx.author.id).description)
            await card.send(ctx)
        bars.follow.assert_called_once()

    def test_scrobbles_off_hides_footer_in_all_layouts(self):
        for layout in ("detailed", "compact", "minimal"):
            self.service.update_setting(1, "layout", layout)
            self.service.update_setting(1, "scrobbles", "off")
            embed = self.service.preview(1)
            self.assertIsNone(embed.footer.text)

    def test_artwork_choices_and_embed_bounds(self):
        track = {
            "song": "s" * 1000,
            "artist": "a" * 3000,
            "album": "b" * 3000,
            "cover": "https://example.com/cover.png",
            "url": "javascript:bad",
        }
        for mode in ("thumbnail", "large", "off"):
            self.service.update_setting(1, "artwork", mode)
            embed = self.service.render_track(1, "tester", track, 42)
            self.assertLessEqual(len(embed.title), 256)
            self.assertLess(len(embed), 6000)
            self.assertIsNone(embed.url)
            self.assertEqual(bool(embed.thumbnail.url), mode == "thumbnail")
            self.assertEqual(bool(embed.image.url), mode == "large")

    async def test_view_ownership_blocks_other_users(self):
        for view in (
            SettingsView(self.service, 1),
            TrackView(self.service, 1, "Artist", "Track"),
        ):
            other = self.interaction(2)
            self.assertFalse(await view.interaction_check(other))
            other.response.send_message.assert_awaited_once()
            self.assertTrue(await view.interaction_check(self.interaction(1)))
            view.stop()


class NowPlayingDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_and_single_lastfm_tracks(self):
        with patch.object(
            botmod,
            "lastfm_request",
            AsyncMock(return_value={"recenttracks": {"track": []}}),
        ):
            self.assertIsNone(await botmod.bot.now_playing.current("tester"))
        payload = {
            "recenttracks": {
                "track": {
                    "name": "song",
                    "artist": {"#text": "artist"},
                    "@attr": {"nowplaying": "true"},
                    "image": [{"#text": "https://lastfm.freetls.fastly.net/i/u/300x300/test.png", "size": "large"}],
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            self.assertEqual((await botmod.bot.now_playing.current("tester"))["cover"], "https://lastfm.freetls.fastly.net/i/u/300x300/test.png")

    async def test_play_count_is_looked_up_for_the_requested_username(self):
        request = AsyncMock(return_value={"track": {"userplaycount": "9"}})
        with patch.object(botmod, "lastfm_request", request):
            self.assertEqual(
                await botmod.bot.now_playing.track_total("tester", "artist", "song"), "9"
            )
        self.assertEqual(request.call_args.kwargs["username"], "tester")

    async def test_fm_footer_shows_artist_scrobbles(self):
        ctx = context()
        with (
            patch.dict(
                botmod.user_data,
                {"1": {"lastfm_username": "tester", "verified": True}},
                clear=True,
            ),
            patch.object(
                botmod.bot.now_playing,
                "current",
                AsyncMock(
                    return_value={
                        "song": "song",
                        "artist": "artist",
                        "album": "album",
                        "url": None,
                        "cover": None,
                    }
                ),
            ),
            patch.object(
                botmod.bot.now_playing, "artist_total", AsyncMock(return_value=2)
            ) as scrobbles,
            patch.object(
                botmod.lastfm_features,
                "track_metadata",
                AsyncMock(return_value=(4, True)),
            ),
        ):
            await botmod.bot.get_command("fm").callback(ctx)
            scrobbles.assert_awaited_once_with("tester", "artist")
            self.assertEqual(
                ctx.send.call_args.kwargs["embed"].footer.text,
                "2 artist scrobbles  ·  4 track scrobbles",
            )

    async def test_now_playing_tolerates_nullable_metadata(self):
        payload = {
            "recenttracks": {
                "track": {
                    "name": "Song",
                    "artist": None,
                    "album": None,
                    "image": None,
                    "@attr": {"nowplaying": "true"},
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            track = await botmod.bot.now_playing.current("tester")
        self.assertEqual(track["artist"], "Unknown Artist")
        self.assertEqual(track["album"], "Unknown Album")

    async def test_now_playing_accepts_string_artist(self):
        payload = {
            "recenttracks": {
                "track": {
                    "name": "Song",
                    "artist": "Artist",
                    "album": "Album",
                    "@attr": {"nowplaying": "true"},
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            track = await botmod.bot.now_playing.current("tester")
        self.assertEqual(track["artist"], "Artist")

    async def test_null_recent_tracks_are_empty(self):
        self.assertEqual(track_lookup.recent_tracks({"recenttracks": None}), [])

    async def test_null_now_playing_attribute_is_not_playing(self):
        payload = {"recenttracks": {"track": {"name": "Song", "@attr": None}}}
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            self.assertIsNone(await botmod.bot.now_playing.current("tester"))

    async def test_null_track_info_returns_unavailable(self):
        with patch.object(
            botmod, "lastfm_request", AsyncMock(return_value={"track": None})
        ):
            self.assertEqual(
                await botmod.bot.now_playing.track_total("tester", "artist", "song"), "Unavailable"
            )

    async def test_outofsync_requests_fresh_data_and_can_show_last_played(self):
        payload = {"recenttracks": {"track": [{"name": "Song", "artist": "Artist"}]}}
        with patch.object(
            botmod, "lastfm_request", AsyncMock(return_value=payload)
        ) as request:
            track = await botmod.bot.now_playing.current("tester", include_recent=True, fresh=True)
        self.assertEqual(track["song"], "Song")
        self.assertFalse(track["now_playing"])
        self.assertTrue(request.call_args.kwargs["_fresh"])
        with patch.object(botmod.bot.now_playing, "send", AsyncMock()) as send:
            ctx = context()
            await botmod.bot.get_command("outofsync").callback(ctx)
        send.assert_awaited_once_with(ctx, fresh=True)
        self.assertEqual(botmod.bot.get_command("fm").cooldown.rate, 3)
