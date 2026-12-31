import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands
from database.storage import load_json
from lastfm.lastfm_client import (
    LastFmError,
)
from lastfm.lastfm_features import install_lastfm_commands
from lastfm.account_views import TrackView, track_query
from tests.fixtures import LastFmCase

ROOT = Path(__file__).resolve().parent


class LastFmCommandTests(LastFmCase):
    async def test_global_counts_are_worldwide_not_linked_user_counts(self):
        self.request.return_value = {
            "artist": {
                "name": "Artist",
                "stats": {"playcount": "123456", "listeners": "987"},
            }
        }
        await self.service.global_artist(self.ctx, "Artist")
        self.request.assert_awaited_once_with(
            "artist.getInfo", artist="Artist", autocorrect=1
        )
        embed = self.ctx.send.call_args.kwargs["embed"]
        self.assertIn("## 123,456", embed.description)
        self.assertIn("987", embed.description)
        self.assertIn("worldwide", embed.description)
        self.assertIsNone(embed.footer.text)

    async def test_global_without_argument_uses_latest_artist(self):
        self.request.side_effect = [
            {"recenttracks": {"track": [{"artist": {"#text": "A"}, "name": "T"}]}},
            {"artist": {"name": "A", "stats": {"playcount": "2", "listeners": "1"}}},
        ]
        await self.service.global_artist(self.ctx, None)
        self.assertEqual(self.request.call_args.kwargs["artist"], "A")

    async def test_weekly_external_username_and_date_range(self):
        self.request.side_effect = [
            {
                "weeklyartistchart": {
                    "@attr": {"from": "1700000000", "to": "1700604800"},
                    "artist": [{"name": "Artist", "playcount": "23"}],
                }
            },
            {"artist": {"name": "Artist"}},
        ]
        await self.service.weekly(self.ctx, "artist | publicuser")
        self.assertEqual(self.request.call_args_list[0].kwargs["user"], "publicuser")
        embed = self.ctx.send.call_args.kwargs["embed"]
        self.assertIn("1700000000", embed.description)
        self.assertIn("## 23", embed.description)
        self.assertIn("publicuser's week", embed.title)
        self.assertIsNone(embed.footer.text)

    async def test_weekly_empty_chart_valid_zero(self):
        self.request.side_effect = [
            {
                "weeklyartistchart": {
                    "@attr": {"from": "1700000000", "to": "1700604800"},
                    "artist": [],
                }
            },
            {"artist": {"name": "Artist"}},
        ]
        await self.service.weekly(self.ctx, "Artist")
        self.assertIn("## 0\n", self.ctx.send.call_args.kwargs["embed"].description)

    async def test_weekly_missing_dates_never_claims_zero(self):
        self.request.return_value = {"weeklyartistchart": {"artist": []}}
        with self.assertRaises(LastFmError):
            await self.service.weekly(self.ctx, None)
        self.ctx.send.assert_not_awaited()

    async def test_weekly_singleton_and_top_limit(self):
        self.request.return_value = {
            "weeklyartistchart": {
                "@attr": {"from": "1700000000", "to": "1700604800"},
                "artist": {"name": "Solo", "playcount": "9"},
            }
        }
        await self.service.weekly(self.ctx, None)
        self.assertIn("Solo", self.ctx.send.call_args.kwargs["embed"].description)

    async def test_weekly_username_requires_no_bot_registration(self):
        self.users.clear()
        self.request.return_value = {
            "weeklyartistchart": {
                "@attr": {"from": "1700000000", "to": "1700604800"},
                "artist": [],
            }
        }
        await self.service.weekly(self.ctx, "| publicuser")
        self.request.assert_awaited_once_with(
            "user.getWeeklyArtistChart", user="publicuser"
        )


    async def test_love_without_session_never_calls_write_api(self):
        with self.assertRaises(LastFmError):
            await self.service.love(1, "A", "T", True)
        self.request.assert_not_awaited()

    async def test_love_uses_only_callers_signed_session_and_post(self):
        self.service.sessions.save(1, "tester", "session-key-fixture")
        await self.service.love(1, "A", "T", True)
        self.request.assert_awaited_once_with(
            "track.love",
            _signed=True,
            _post=True,
            artist="A",
            track="T",
            sk="session-key-fixture",
        )
        self.client.invalidate.assert_called_once()
        self.assertNotIn(
            "session-key-fixture", json.dumps(load_json(self.service.sessions.path))
        )

    async def test_unlove_uses_correct_method(self):
        self.service.sessions.save(1, "tester", "fixture")
        await self.service.love(1, "A", "T", False)
        self.assertEqual(self.request.call_args.args[0], "track.unlove")


    async def test_track_buttons_throttle_repeat_clicks(self):
        self.service.toggle_love = AsyncMock(return_value=(True, True))
        view = TrackView(self.service, 1, "Artist", "Track", False)
        first = self.interaction()
        first.edit_original_response = AsyncMock()
        await view.toggle_love.callback(first)
        self.assertEqual(view.toggle_love.label, "Loved")
        first.edit_original_response.assert_awaited_once_with(view=view)
        await view.toggle_love.callback(self.interaction())
        self.service.toggle_love.assert_awaited_once()
        self.service.invalidate_generation(1)
        with self.assertRaises(LastFmError):
            await view.toggle_love.callback(self.interaction())
        self.service.toggle_love.assert_awaited_once()
        view.stop()

    async def test_stale_love_status_refreshes_without_mutation(self):
        self.users["1"]["authenticated"] = True
        self.request.return_value = {"track": {"userplaycount": "12", "userloved": "1"}}
        change = AsyncMock()
        with patch.object(self.service, "_set_love", change):
            epoch = self.service.generation(1)
            self.assertEqual(
                await self.service.toggle_love(
                    1, "Artist", "Track", False, epoch=epoch
                ),
                (True, False),
            )
            change.assert_not_awaited()
            self.assertEqual(
                await self.service.toggle_love(1, "Artist", "Track", True, epoch=epoch),
                (False, True),
            )
            change.assert_awaited_once_with(1, "tester", "Artist", "Track", False)


    async def test_loved_and_recent_empty_lists(self):
        self.request.return_value = {}
        for kind in ("loved", "recent"):
            await self.service.listing(self.ctx, kind)
            self.assertIn(
                "No tracks", self.ctx.send.call_args.kwargs["embed"].description
            )

    async def test_top_artists_marks_who_leads_and_counts_crowns(self):
        self.users["1"].update(authenticated=True, lastfm_username="tester")
        self.request.return_value = {"topartists": {"artist": [
            {"name": "Muse", "playcount": "1200"}, {"name": "A*b", "playcount": "3"}]}}
        with patch.object(self.service.index, "top_spots", AsyncMock(return_value=({"muse"}, {"muse"}, 2))):
            await self.service.listing(self.ctx, "topartists")
        embed = self.ctx.send.call_args.kwargs["embed"]
        self.assertIn("**2** crowns in this server", embed.description)
        self.assertIn("**Muse** · 1,200 plays 👑 🌍", embed.description)
        self.assertIn("**A\\*b** · 3 plays", embed.description)
        self.assertIn("#1 on Actualic", embed.description)

    async def test_artist_lists_show_a_picture_of_the_first_artist(self):
        face = "https://i.scdn.co/image/face"
        store = SimpleNamespace(artist=AsyncMock(return_value=(face, [])))
        self.request.return_value = {"topartists": {"artist": [{"name": "Muse", "playcount": "2"}, {"name": "Other", "playcount": "1"}]}}
        with patch.object(self.service, "bot", SimpleNamespace(stats_fm=store)), \
             patch.object(self.service.artwork_colours, "get", AsyncMock(return_value=0x123456)):
            await self.service.listing(self.ctx, "topartists")
            embed = self.ctx.send.call_args.kwargs["embed"]
            self.assertEqual((embed.thumbnail.url, embed.colour.value), (face, 0x123456))
            store.artist.side_effect = TimeoutError()
            await self.service.listing(self.ctx, "topartists")
            self.assertIsNone(self.ctx.send.call_args.kwargs["embed"].thumbnail.url)
        store.artist.assert_awaited_with("Muse")

    async def test_top_artists_refuses_an_unknown_period(self):
        with self.assertRaises(LastFmError):
            await self.service.listing(self.ctx, "topartists", None, "bad")
        self.request.assert_not_awaited()

    async def test_unicode_track_arguments_and_no_interpretation(self):
        self.assertEqual(track_query("Björk | Jóga"), ["Björk", "Jóga"])
        with self.assertRaises(LastFmError):
            track_query("missing separator")

    async def test_album_card_groups_listening_and_keeps_server_rankings_behind_the_button(self):
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        install_lastfm_commands(bot, self.service)
        self.request.return_value = {"album": {
            "name": "Example", "artist": "Artist", "userplaycount": "499",
            "playcount": "7190822", "listeners": "286302",
        }}
        cover = "https://lastfm.freetls.fastly.net/i/u/600x600/example.png"
        with (
            patch("lastfm.music_profiles.choose_art", new_callable=AsyncMock, return_value=(cover, 0x683F32)),
            patch("lastfm.music_profiles.optional_data", new_callable=AsyncMock,
                  return_value={"user": {"playcount": "23427"}}),
            patch("lastfm.music_profiles.optional_period", new_callable=AsyncMock,
                  return_value=([(1, "Artist", "Example", "Song")], 10)),
            patch.object(self.service.index, "visible_rows", new_callable=AsyncMock) as visible_rows,
        ):
            await bot.get_command("fmalbum").callback(self.ctx, query="Artist | Example")
        payload = self.ctx.send.await_args.kwargs
        self.addCleanup(payload["view"].stop)
        embed = payload["embed"]
        fields = {field.name: field.value for field in embed.fields}
        self.assertIn("`499` lifetime plays · At least `1` in the last 30 days", fields["Your listening"])
        self.assertIn("**7,190,822** plays · **286,302** listeners", fields["Across Last.fm"])
        self.assertNotIn("This server", fields)
        visible_rows.assert_not_awaited()
        self.assertTrue(any(item.label == "Listeners" for item in payload["view"].children))
        self.assertEqual(embed.thumbnail.url, cover)
        self.assertEqual(embed.colour.value, 0x683F32)
        self.assertIsNone(embed.footer.text)
        self.assertIsNone(embed.timestamp)

    async def test_artist_zero_plays_and_missing_global_stats(self):
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        install_lastfm_commands(bot, self.service)
        self.request.return_value = {"artist": {"name": "A/B", "stats": {"userplaycount": "0"}}}
        await bot.get_command("artist").callback(self.ctx, artist="A/B")
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual(sent["embed"].url, "https://www.last.fm/music/A%2FB")
        self.assertIn("`0` scrobbles", sent["embed"].fields[0].value)
        self.assertFalse(any(f.name == "Across Last.fm" for f in sent["embed"].fields))
        self.assertTrue(sent["view"].cover_button.disabled)
        sent["view"].stop()

    async def test_extra_commands_and_aliases(self):
        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        install_lastfm_commands(bot, self.service)
        expected = {
            "gwk",
            "wk",
            "fmsettings",
            "fmlogin",
            "fmlogout",
            "love",
            "unlove",
            "recent",
            "loved",
            "topartists",
            "toptracks",
            "track",
        }
        self.assertEqual(
            {c.name for c in bot.commands} - {"help"},
            expected
            | {
                "wkt",
                "gwkt",
                "wka",
                "gwka",
                "globalartist",
                "weeklyartists",
                "fmindex",
                "fmcolour",
                "artist",
                "fmalbum",
                "fmprofile",
                "onthisday",
                "receipt",
                "fmreport",
                "wrapped",
                "fmcompare",
                "fmcollage",
                "topalbums",
                "milestone",
                "discoverydate",
                "lastlistened",
                "discoveries",
                "artistmilestone",
                "discover",
                "tastebattle",
                "fmroast",
                "whosong",
            },
        )
        self.assertIs(bot.get_command("artist"), bot.get_command("fmartist"))
        self.assertIs(bot.tree.get_command("fmartist"), bot.get_command("artist").app_command)
        self.assertIs(bot.get_command("heart"), bot.get_command("love"))
        self.assertIs(bot.get_command("dd"), bot.get_command("discoverydate"))
        self.assertIsNotNone(bot.get_command("wk")._max_concurrency)
        await bot.close()


if __name__ == "__main__":
    unittest.main()
