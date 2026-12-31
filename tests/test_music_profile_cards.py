import unittest
from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from core.command_ui import BriefUsageError
from database.storage import get_record
from lastfm import music_profiles
from lastfm.lastfm_client import LastFmError
from lastfm.music_profiles import register_profiles
from lastfm.profile_cards import chart_image, choose_art, genres_of
from lastfm.wrapped_card import receipt
from tests.fixtures import LastFmCase


class MusicProfileCardTests(unittest.IsolatedAsyncioTestCase):
    async def test_artwork_falls_back_and_accepts_black_image_colour(self):
        base = "https://lastfm-img.freetls.fastly.net/i/u/300x300/"
        urls = [base + "small.jpg", base + "bad.jpg", "https://invalid.example/no.jpg"]
        colour = AsyncMock(side_effect=[None, 0])
        result = await choose_art(
            NS(artwork_colours=NS(get=colour, best=AsyncMock(return_value=(None, 0)))), [{"#text": u} for u in urls]
        )
        self.assertEqual(result, (urls[0], 0))
        self.assertEqual(
            [call.args[0] for call in colour.call_args_list], [urls[1], urls[0]]
        )

    async def test_a_small_album_cover_is_swapped_for_a_sharper_one_and_its_colour(self):
        small, sharp = "https://lastfm.freetls.fastly.net/i/u/300x300/small.jpg", "https://i.scdn.co/image/abc"
        for size, moves, expected in ((300, False, (sharp, 2)), (300, True, (small, 1)), (900, False, (small, 1))):
            covers = NS(get=AsyncMock(side_effect=lambda url: 2 if url == sharp else 1), animated=lambda _: moves,
                        best=AsyncMock(return_value=(small, size)), resolution=AsyncMock(return_value=640))
            service = NS(artwork_colours=covers, bot=NS(stats_fm=NS(cover=AsyncMock(return_value=sharp))))
            self.assertEqual(await choose_art(service, [{"#text": small}], "Album", "Artist"), expected)

    def test_collage_counts_failed_render_and_leaves_unused_cells_blank(self):
        source = BytesIO()
        Image.new("RGB", (40, 40), "white").save(source, format="PNG")
        output, missing = chart_image(
            [source.getvalue(), b"invalid"],
            3,
            "#AF4120",
            labelled=False,
            with_status=True,
        )
        self.assertEqual(missing, 1)
        with Image.open(output) as img:
            self.assertEqual(img.size, (450, 228))
            self.assertEqual(img.getpixel((20, 20)), (255, 255, 255))
            self.assertEqual(img.getpixel((240, 20)), (175, 65, 32))

    async def test_genres_fall_back_to_tags_without_names_or_slurs(self):
        store = NS(artist=AsyncMock(return_value=(None, ["rage rap", "trap", "third"])))
        info = {"tags": {"tag": [{"name": name} for name in ("seen live", "Artist", "blocked", "UK Drill", "rap", "drill")]}}
        with patch("community.slurs.has_slur", lambda text: text == "blocked"):
            self.assertEqual(await genres_of(NS(bot=NS(stats_fm=store)), "Artist", "", info), ["rage rap", "trap"])
            store.artist.side_effect = TimeoutError()
            self.assertEqual(await genres_of(NS(bot=NS(stats_fm=store)), "Artist", "", info), ["UK Drill", "rap"])
        for nothing in ({}, {"tags": ""}, {"toptags": {"tag": []}}):
            self.assertEqual(await genres_of(NS(), "Artist", "Song", nothing), [])

    async def test_an_artist_collage_uses_their_pictures(self):
        callbacks, source = {}, BytesIO()
        Image.new("RGB", (60, 60), "white").save(source, "PNG")

        def register(name, *args, **kwargs):
            return lambda callback: callbacks.setdefault(name, callback)

        face = "https://i.scdn.co/image/face"
        colours = NS(download=AsyncMock(return_value=source.getvalue()), get=AsyncMock(return_value=1))
        service = NS(account=lambda _: "someone", generation=lambda _: None, settings=lambda _: {}, embed_colour=lambda _: 1,
                     require_generation=Mock(), artwork_colours=colours, bot=NS(stats_fm=NS(artist=AsyncMock(return_value=(face, [])))),
                     request=AsyncMock(return_value={"topartists": {"artist": [{"name": "One"}, {"name": "Two"}]}}))
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), send=AsyncMock())
        await callbacks["fmcollage"](ctx, "artist", "month", 2)
        self.assertEqual([call.args for call in colours.download.await_args_list], [(face,), (face,)])
        self.assertIsNone(ctx.send.await_args.kwargs["embed"].footer.text)

    async def test_comparison_discloses_empty_charts_and_distinguishes_zero_overlap(
        self,
    ):
        callbacks = {}

        def register(name, *args, **kwargs):
            def store(callback):
                callbacks[name] = callback
                return callback

            return store

        service = NS(
            account=lambda _: "first",
            generation=lambda _: object(),
            request=AsyncMock(),
            settings=lambda _: {},
            embed_colour=lambda _: 0xAF4120,
            require_generation=Mock(),
        )
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), send=AsyncMock())
        chart = lambda name: {
            "topartists": {"artist": [{"name": name}] if name else []}
        }
        service.request.side_effect = [chart("Artist A"), chart(None)]
        await callbacks["fmcompare"](ctx, "second")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertEqual(embed.title, "first × second")
        self.assertIn("No chart entries for second", embed.description)
        self.assertNotIn("0%", embed.description)
        service.request.side_effect = [chart("Artist A"), chart("Artist B")]
        await callbacks["fmcompare"](ctx, "second")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertIn("**0% compatibility**", embed.description)
        self.assertIn("No shared artists", embed.description)
        self.assertEqual(len(embed.fields), 2)

    async def show_album(self):
        import asyncio

        callbacks = {}
        aliases = {}

        def register(name, *args, **kwargs):
            def store(callback):
                callbacks[name] = callback
                aliases[name] = kwargs.get("aliases", ())
                return callback

            return store

        async def request(method, **kwargs):
            if method == "album.getInfo":
                return {
                    "album": {
                        "artist": "Example",
                        "name": "Record",
                        "userplaycount": "12",
                        "releasedate": "1 Jan 2022",
                        "label": "Label",
                        "wiki": {"summary": "A description."},
                        "tracks": {"track": [{"name": "Song", "duration": "180"}]},
                    }
                }
            if method == "user.getInfo":
                return {"user": {"playcount": "120"}}
            return {
                "recenttracks": {
                    "@attr": {"total": "400"},
                    "track": [
                        {
                            "artist": {"#text": "Example"},
                            "album": {"#text": "Record"},
                            "name": "Song",
                            "date": {
                                "uts": str(
                                    int(datetime.now(timezone.utc).timestamp()) - 30
                                )
                            },
                        }
                    ],
                }
            }

        service = NS(
            account=lambda _: "tester",
            generation=lambda _: object(),
            request=request,
            settings=lambda _: {},
            embed_colour=lambda *args: 0xAF4120,
            require_generation=Mock(),
            write_lock=asyncio.Lock(),
        )
        register_profiles(register, service)
        ctx = NS(author=NS(id=1), guild=None, send=AsyncMock())
        await callbacks["fmalbum"](ctx, query="Example | Record")
        payload = ctx.send.await_args.kwargs
        self.addCleanup(payload["view"].stop)
        return ctx, payload, aliases

    async def test_album_card_only_displays_provided_metadata_and_labels_estimates(self):
        _, payload, aliases = await self.show_album()
        self.assertIn("album", aliases["fmalbum"])
        fields = {field.name: field.value for field in payload["embed"].fields}
        self.assertIn("1 Jan 2022 · Label", payload["embed"].description)
        self.assertIn("At least `1`", fields["Your listening"])
        self.assertIn("10.0%", fields["Your listening"])
        self.assertRegex(fields["Your listening"], r"~.+ listened")
        self.assertIsNone(payload["embed"].footer.text)
        self.assertIsNone(payload["embed"].timestamp)
        self.assertEqual(
            [item.label for item in payload["view"].children],
            ["Tracks", "Cover", "Listeners"],
        )

    async def test_album_tracks_button_lists_tracks_privately(self):
        ctx, payload, _ = await self.show_album()
        interaction = NS(user=ctx.author, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await payload["view"].send_entries(interaction, "tracks")
        tracks = interaction.followup.send.await_args.kwargs
        self.assertTrue(tracks["ephemeral"])
        self.assertEqual(tracks["embed"].author.name, "Album tracks")
        self.assertIn("`01`  Song · `3:00`", tracks["embed"].description)
        self.assertEqual(tracks["embed"].url, "https://www.last.fm/music/Example/Record")

    def test_rank_label_is_drawn_over_bright_artwork(self):
        source = BytesIO()
        Image.new("RGB", (144, 144), "white").save(source, format="PNG")
        with Image.open(chart_image([source.getvalue()], 2, "#AF4120")) as collage:
            self.assertEqual(collage.getpixel((60, 45)), (255, 255, 255))
            pixels = set(collage.crop((12, 13, 50, 34)).get_flattened_data())
            self.assertIn((20, 16, 16), pixels)
            self.assertTrue(any(r > 225 and g > 225 and b > 225 for r, g, b in pixels))

    def test_collage_handles_missing_and_invalid_covers(self):
        from PIL import Image

        with Image.open(chart_image([None, b"invalid"], 2, "#AF4120")) as image:
            self.assertEqual(image.size, (450, 228))
            self.assertEqual(image.getpixel((7, 7)), (175, 65, 32))


class LookingBackTests(LastFmCase):
    def setUp(self):
        super().setUp()
        self.commands = {}

        def register(name, help_text, aliases=(), **options):
            def keep(callback):
                self.commands[name] = callback
                return callback
            return keep
        register_profiles(register, self.service)
        self.ctx.clean_prefix, self.ctx.interaction = ".", None
        self.ctx.author.display_name, self.ctx.author.display_avatar = "Mocha", NS(url="https://cdn.example/a.png")

    def answers(self, found):
        async def answer(method, **params):
            result = found.get(method, {})
            return result(params) if callable(result) else result
        self.request.side_effect = answer

    async def test_the_profile_shows_totals_tops_and_loved_songs(self):
        songs = [{"name": f"Song {n}", "playcount": str(90 - n), "artist": {"name": "Ferry"}} for n in range(6)]
        self.answers({
            "user.getInfo": {"user": {"playcount": "1000", "artist_count": "1", "album_count": "30",
                                      "registered": {"unixtime": "1700000000"}}},
            "user.getTopArtists": {"topartists": {"artist": [{"name": "Ferry", "playcount": "400"}]}},
            "user.getTopTracks": {"toptracks": {"track": songs}},
            "user.getLovedTracks": {"lovedtracks": {"track": songs[0], "@attr": {"total": "77"}}}})
        await self.commands["fmprofile"](self.ctx, bio="bio Mostly *sad* songs")
        await self.commands["fmprofile"](self.ctx)
        embed = self.ctx.send.await_args.kwargs["embed"]
        for expected in ("Mostly", "**1,000** scrobbles since <t:1700000000:D>", "**1** artist ·", "**30** albums"):
            self.assertIn(expected, embed.description)
        artists, tracks, loved = embed.fields
        self.assertIn("**Ferry** · 400", artists.value)
        self.assertEqual(tracks.value.count("Song"), 5)
        self.assertIn("77", loved.name)
        await self.commands["fmprofile"](self.ctx, bio="bio off")
        self.assertIsNone(get_record(self.root / "passport.json", 1))

    async def test_bios_stay_short_clean_and_your_own(self):
        for text in ("bio " + "x" * 191, "bio join discord.gg/abc", "bio see example.com", "@Sam", "bio"):
            with self.assertRaises(BriefUsageError):
                await self.commands["fmprofile"](self.ctx, bio=text)
        with patch.object(music_profiles, "has_slur", return_value=True), self.assertRaises(BriefUsageError):
            await self.commands["fmprofile"](self.ctx, bio="bio hello")
        self.request.assert_not_awaited()

    def test_leap_days_only_look_at_leap_years(self):
        days = list(music_profiles.days_like(datetime(2028, 2, 29, 15, tzinfo=timezone.utc), 2015))
        self.assertEqual([start.year for start, _ in days], [2024, 2020])
        self.assertEqual(int((days[0][1] - days[0][0]).total_seconds()), 86399)

    async def test_on_this_day_lists_each_year_that_has_plays(self):
        now = datetime.now(timezone.utc)

        def day(params):
            year = datetime.fromtimestamp(params["from"], timezone.utc).year
            plays = {now.year - 1: ["Hall", "Hall", "Door"], now.year - 3: ["Lamp"]}.get(year, [])
            return {"recenttracks": {"@attr": {"total": str(len(plays)), "totalPages": "1"}, "track": [
                {"name": name, "artist": {"#text": "Ferry"}, "album": {"#text": ""}, "date": {"uts": str(params["from"] + 60)}}
                for name in plays]}}
        self.answers({"user.getRecentTracks": day, "user.getInfo": {"user": {"registered": {"unixtime": "1500000000"}}}})
        await self.commands["onthisday"](self.ctx)
        first, second = self.ctx.send.await_args.kwargs["embed"].fields
        self.assertEqual(first.name, f"{now.year - 1} · 1 year ago")
        self.assertIn("Most played: **Hall** by Ferry, 2 times", first.value)
        self.assertIn("3 years ago", second.name)
        self.assertIn("**1** play ·", second.value)
        self.answers({})
        with self.assertRaises(LastFmError):
            await self.commands["onthisday"](self.ctx)

    async def test_the_receipt_names_the_songs_it_cannot_print(self):
        tracks = [{"name": name, "artist": {"name": "Ferry"}, "playcount": "5"} for name in ("Hall (ホール)", "夜の歌", "Čaj 💜")]
        self.answers({"user.getTopTracks": {"toptracks": {"track": tracks}},
                      "user.getRecentTracks": {"recenttracks": {"@attr": {"total": "4"}}}})
        await self.commands["receipt"](self.ctx, "week")
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual(sent["file"].filename, "receipt.png")
        self.assertIn("Song 02: **夜の歌** by Ferry", sent["embed"].description)
        self.assertEqual(len(sent["embed"].description.splitlines()), 1)
        with self.assertRaises(LastFmError):
            await self.commands["receipt"](self.ctx, "fortnight")

    def test_receipts_fit_long_names_and_grow_with_the_list(self):
        heights = []
        for count in (1, 10):
            picture, unprinted = receipt([("Long " * 60, "Name " * 60, 10 ** 9)] * count, "All time", "u" * 40, None,
                                         datetime(2026, 12, 31))
            with Image.open(picture) as image:
                heights.append(image.height)
            self.assertEqual(unprinted, [])
        self.assertEqual(heights[1] - heights[0], 64 * 9)
