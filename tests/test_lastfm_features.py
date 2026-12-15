import hashlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands
from database.storage import load_json
from lastfm.lastfm_client import (
    LastFmClient,
    LastFmError,
    SessionStore,
    WindowsProtector,
    api_signature,
    valid_auth_value,
)
from lastfm.lastfm_features import (
    LastFmFeatures,
    TrackView,
    SettingsView,
    LoginView,
    DEFAULT_SETTINGS,
    track_query,
    install_lastfm_commands,
)

ROOT = Path(__file__).resolve().parent


class FakeProtector:
    def protect(self, value):
        return "protected:" + value[::-1]

    def unprotect(self, value):
        return value.removeprefix("protected:")[::-1]


class SessionStoreLookupTests(unittest.TestCase):
    def test_get_reads_only_the_requesting_users_record(self):
        # Regression: get() loaded every stored session to read one.
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            store = SessionStore(Path(tmp) / ".lastfm_sessions.json", FakeProtector())
            store.save(1, "Tester", "key-one")
            store.save(2, "Other", "key-two")
            import lastfm.lastfm_client as client_module

            with patch.object(
                client_module, "get_record", wraps=client_module.get_record
            ) as lookup:
                self.assertEqual(store.get(1, "tester"), "key-one")
            lookup.assert_called_once()
            self.assertEqual(lookup.call_args.args[1], 1)
            with self.assertRaises(LastFmError):
                store.get(2, "tester")
            with self.assertRaises(LastFmError):
                store.get(3, "tester")


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT.parent)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.users = {"1": {"lastfm_username": "tester", "verified": True}}
        self.client = NS(can_auth=True, api_key="public-fixture-key", invalidate=Mock())
        self.request = AsyncMock()
        self.save_users = Mock()
        self.service = LastFmFeatures(
            None,
            self.root,
            self.client,
            self.request,
            lambda: self.users,
            self.save_users,
        )
        self.service.sessions = SessionStore(
            self.root / ".lastfm_sessions.json", FakeProtector()
        )
        self.ctx = NS(
            author=NS(id=1, send=AsyncMock()), guild=NS(id=100), send=AsyncMock()
        )

    def interaction(self, user_id=1):
        return NS(
            user=NS(id=user_id),
            response=NS(
                send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: True
            ),
            followup=NS(send=AsyncMock()),
            edit_original_response=AsyncMock(),
        )

    async def test_login_buttons_follow_authorization_order(self):
        view = LoginView(self.service, 1, "synthetic-token", "nonce")
        self.assertEqual(view.children[0].label, "1. Authorise on Last.fm")
        self.assertTrue(
            view.children[0].url.startswith("https://www.last.fm/api/auth/")
        )
        self.assertEqual(view.children[1].label, "2. Finish linking")
        view.stop()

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
        self.assertIn("All time", embed.footer.text)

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
        self.assertIn("weekly chart", embed.footer.text)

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
        self.assertEqual(
            self.service.render_track(1, "tester", track, 1).colour.value, 0x9B59B6
        )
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

    async def test_relink_blocks_old_session(self):
        self.service.sessions.save(1, "olduser", "fixture")
        with self.assertRaises(LastFmError):
            await self.service.love(1, "A", "T", True)
        self.request.assert_not_awaited()

    async def test_unverified_record_cannot_use_saved_session(self):
        self.service.sessions.save(1, "tester", "fixture")
        self.users["1"]["verified"] = False
        with self.assertRaises(LastFmError):
            await self.service.love(1, "A", "T", True)
        self.request.assert_not_awaited()

    async def test_invalid_session_is_removed(self):
        self.service.sessions.save(1, "tester", "fixture")
        self.request.side_effect = LastFmError("Reauthenticate", 9)
        with self.assertRaises(LastFmError):
            await self.service.love(1, "A", "T", True)
        self.assertNotIn("1", load_json(self.service.sessions.path))

    async def test_missing_secret_explained_without_api_calls(self):
        self.client.can_auth = False
        with self.assertRaises(LastFmError):
            await self.service.login(self.ctx)
        with self.assertRaises(LastFmError):
            await self.service.love(1, "A", "T", True)
        self.request.assert_not_awaited()

    async def test_login_link_delivered_only_in_dm(self):
        message = NS(edit=AsyncMock())
        self.ctx.author.send.return_value = message
        self.request.return_value = {"token": "a" * 32}
        await self.service.login(self.ctx)
        self.assertNotIn("a" * 32, str(self.ctx.send.call_args))
        view = message.edit.call_args.kwargs["view"]
        self.assertTrue(
            any(
                item.url and item.url.startswith("https://www.last.fm/api/auth/")
                for item in view.children
                if isinstance(item, discord.ui.Button)
            )
        )
        view.stop()

    async def test_newer_login_prevents_old_token_delivery(self):
        message = NS(edit=AsyncMock())
        self.ctx.author.send.return_value = message

        async def token_response(*args, **kwargs):
            self.service.pending[1] = "newer-login"
            return {"token": "a" * 32}

        self.request.side_effect = token_response
        with self.assertRaises(LastFmError):
            await self.service.login(self.ctx)
        message.edit.assert_not_awaited()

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

    async def test_punctuation_token_is_encoded_in_private_login_link(self):
        from urllib.parse import parse_qs, urlsplit

        token = "synthetic+/token=with.punctuation"
        message = NS(edit=AsyncMock())
        self.ctx.author.send.return_value = message
        self.request.return_value = {"token": token}
        await self.service.login(self.ctx)
        view = message.edit.call_args.kwargs["view"]
        url = next(
            item.url
            for item in view.children
            if isinstance(item, discord.ui.Button) and item.url
        )
        self.assertEqual(parse_qs(urlsplit(url).query)["token"], [token])
        self.assertNotIn(token, str(self.ctx.send.call_args))
        view.stop()

    async def test_opaque_session_key_is_accepted_and_encrypted(self):
        self.service.pending[1] = "nonce"
        key = "synthetic+/session=key.with-punct"
        self.request.return_value = {"session": {"name": "actualowner", "key": key}}
        view = LoginView(self.service, 1, "synthetic-token", "nonce")
        await view.finish.callback(self.interaction())
        self.assertEqual(self.service.sessions.get(1, "actualowner"), key)
        self.assertNotIn(key, json.dumps(load_json(self.service.sessions.path)))

    async def test_stale_auth_view_cannot_link(self):
        self.service.pending[1] = "new"
        view = LoginView(self.service, 1, "a" * 32, "old")
        await view.finish.callback(self.interaction())
        self.request.assert_not_awaited()
        view.stop()

    async def test_auth_session_binds_api_returned_username(self):
        self.service.pending[1] = "nonce"
        self.request.return_value = {
            "session": {"name": "actualowner", "key": "b" * 32}
        }
        view = LoginView(self.service, 1, "a" * 32, "nonce")
        await view.finish.callback(self.interaction())
        self.assertEqual(self.users["1"]["lastfm_username"], "actualowner")
        self.assertTrue(self.users["1"]["verified"])
        self.assertEqual(self.service.sessions.get(1, "actualowner"), "b" * 32)
        self.assertIsNone(view.token)
        self.assertTrue(view.is_finished())

    async def test_cancel_during_auth_response_prevents_save(self):
        self.service.pending[1] = "nonce"

        async def complete(*args, **kwargs):
            self.service.pending.pop(1)
            return {"session": {"name": "actualowner", "key": "b" * 32}}

        self.request.side_effect = complete
        view = LoginView(self.service, 1, "a" * 32, "nonce")
        with self.assertRaises(LastFmError):
            await view.finish.callback(self.interaction())
        self.assertFalse(load_json(self.service.sessions.path))
        self.assertEqual(self.users["1"]["lastfm_username"], "tester")
        view.stop()

    async def test_auth_timeout_clears_pending_token(self):
        self.service.pending[1] = "nonce"
        view = LoginView(self.service, 1, "a" * 32, "nonce")
        await view.on_timeout()
        self.assertIsNone(view.token)
        self.assertNotIn(1, self.service.pending)
        view.stop()

    async def test_loved_and_recent_empty_lists(self):
        self.request.return_value = {}
        for kind in ("loved", "recent"):
            await self.service.listing(self.ctx, kind)
            self.assertIn(
                "No tracks", self.ctx.send.call_args.kwargs["embed"].description
            )

    async def test_top_period_validation(self):
        with self.assertRaises(LastFmError):
            await self.service.listing(self.ctx, "topartists", None, "bad")
        self.request.assert_not_awaited()

    async def test_unicode_track_arguments_and_no_interpretation(self):
        self.assertEqual(track_query("Björk | Jóga"), ["Björk", "Jóga"])
        with self.assertRaises(LastFmError):
            track_query("missing separator")

    async def test_album_card_groups_listening_and_keeps_server_rankings_behind_the_button(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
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
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none())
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
            },
        )
        self.assertIs(bot.get_command("artist"), bot.get_command("fmartist"))
        self.assertIs(bot.tree.get_command("fmartist"), bot.get_command("artist").app_command)
        self.assertIs(bot.get_command("heart"), bot.get_command("love"))
        self.assertIs(bot.get_command("dd"), bot.get_command("discoverydate"))
        self.assertIsNotNone(bot.get_command("wk")._max_concurrency)
        await bot.close()

    async def test_discovery_date_search_uses_only_current_account_index(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.executemany(
                "INSERT INTO fm_participants(member,username,generation) VALUES(?,?,?)",
                [("1", "tester", "one"), ("2", "another", "two")],
            )
            db.executemany(
                "INSERT INTO fm_listens VALUES(?,?,?,?,?,?)",
                [("1", 400, "artist", "song", "", 2), ("2", 100, "artist", "song", "", 99)],
            )
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("dd").callback(self.ctx, artist="ARTIST")
            self.assertIn("<t:400:D> · <t:400:R>", self.ctx.send.call_args.kwargs["embed"].description)
            self.users["1"]["lastfm_username"] = "newaccount"
            self.ctx.clean_prefix = "?"
            with self.assertRaisesRegex(LastFmError, "opt into"):
                await bot.get_command("dd").callback(self.ctx, artist="artist")

    async def test_empty_partial_listening_index_explains_import(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.execute("INSERT INTO fm_participants(member,username,generation) VALUES('1','tester','one')")
        self.ctx.clean_prefix = "?"
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("discoveries").callback(self.ctx)
            self.assertIn("still importing", self.ctx.send.call_args.args[0])
            # Numbered milestones no longer wait for the import: they page through
            # Last.fm directly, where #N of T is page T-N+1 at one scrobble per page.
            calls = []

            async def history(method, **params):
                calls.append(params)
                return {"recenttracks": {"@attr": {"total": "1500"}, "track": [
                    {"@attr": {"nowplaying": "true"}, "name": "Now", "artist": {"#text": "Live"}},
                    {"name": "Thousandth", "artist": {"#text": "Some ARTIST"}, "date": {"uts": "900"}},
                ]}}

            self.request.side_effect = history
            self.service.artwork_colours.get = AsyncMock(return_value=None)
            await bot.get_command("milestone").callback(self.ctx, number="1000")
            embed = self.ctx.send.call_args.kwargs["embed"]
            self.assertEqual(embed.title, "1,000th scrobble")
            self.assertIn("### Thousandth\nby **Some ARTIST**", embed.description)
            self.assertIn("<t:900:D> · <t:900:R>", embed.description)
            self.assertIn("`#1,000` of `1,500`", embed.description)
            history_calls = [c for c in calls if "page" in c]  # Not the artwork lookup.
            self.assertEqual(history_calls[-1]["page"], 501)
            self.assertEqual(history_calls[-1]["limit"], 1)
            self.assertEqual({c["to"] for c in history_calls}, {history_calls[0]["to"]})
            self.ctx.send.call_args.kwargs["view"].stop()
            with self.assertRaisesRegex(LastFmError, "from 1 to 1,500"):
                await bot.get_command("milestone").callback(self.ctx, number="1501")

    async def test_numbered_milestones_count_duplicate_scrobbles_and_navigate(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.execute("INSERT INTO fm_participants(member,username,generation) VALUES('1','tester','one')")
            db.executemany("INSERT INTO fm_listens VALUES(?,?,?,?,?,?)", [
                ("1", 10, "artist", "earliest", "", 2), ("1", 40, "artist", "next", "", 1),
                ("1", 20, "other", "other artist", "", 1),
            ])
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("artistmilestone").callback(self.ctx, artist="Artist | 2")
            reply = self.ctx.send.call_args.kwargs
            self.assertIn("earliest", reply["embed"].description)
            view = reply["view"]
            interaction = self.interaction()
            await view.next.callback(interaction)
            self.assertIn("next", interaction.edit_original_response.call_args.kwargs["embed"].description)
            self.assertTrue(view.next.disabled)
            view.stop()


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def test_auth_values_are_opaque_but_bounded(self):
        self.assertTrue(valid_auth_value("synthetic+/token=with.punctuation"))
        for value in (None, {}, "", "with space", "with\nnewline", "x" * 513):
            self.assertFalse(valid_auth_value(value))

    def test_signature_sorted_utf8_and_excludes_format(self):
        params = {
            "method": "track.love",
            "track": "Jóga",
            "api_key": "key",
            "artist": "Björk",
            "format": "json",
            "sk": "session",
        }
        expected = hashlib.md5(
            "api_keykeyartistBjörkmethodtrack.lovesksessiontrackJógasecret".encode(),
            usedforsecurity=False,
        ).hexdigest()
        self.assertEqual(api_signature(params, "secret"), expected)
        self.assertEqual(
            api_signature(params, "secret"),
            api_signature(dict(params, format="xml"), "secret"),
        )

    async def test_missing_credentials_never_start_network(self):
        with self.assertRaises(LastFmError):
            await LastFmClient(None).request("artist.getInfo", artist="A")
        with self.assertRaises(LastFmError):
            await LastFmClient("key").request("auth.getToken", _signed=True)

    async def test_cached_reads_return_copies(self):
        client = LastFmClient("key")
        import time

        cache_key = ("artist.getInfo", (("artist", "A"),))
        client.cache[cache_key] = (time.monotonic() + 60, {"artist": {"name": "A"}})
        result = await client.request("artist.getInfo", artist="A")
        result["artist"]["name"] = "changed"
        self.assertEqual(
            (await client.request("artist.getInfo", artist="A"))["artist"]["name"], "A"
        )

    async def test_transport_errors_do_not_disclose_request_secrets(self):
        import aiohttp

        client = LastFmClient("fake-secret-api-key", "fake-shared-secret")
        with patch(
            "lastfm.lastfm_client.aiohttp.ClientSession",
            side_effect=aiohttp.ClientError("URL contains fake-secret-api-key"),
        ):
            with self.assertRaises(LastFmError) as caught:
                await client.request("artist.getInfo", artist="A")
        self.assertNotIn("fake-secret-api-key", str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)

    async def test_concurrent_public_reads_share_one_fetch_and_independent_copies(self):
        import asyncio

        client = LastFmClient("key")
        ready = asyncio.Event()

        async def fetch(*args):
            await ready.wait()
            return {"artist": {"name": "A"}}

        with patch.object(client, "_fetch", side_effect=fetch) as pull:
            pending = asyncio.gather(*(client.request("artist.getInfo", artist="A") for _ in range(12)))
            await asyncio.sleep(0)
            ready.set()
            records = await pending
            pull.assert_awaited_once()
        records[0]["artist"]["name"] = "Changed"
        self.assertTrue(all(r["artist"]["name"] == "A" for r in records[1:]))
        self.assertFalse(client.cache_locks)

    async def test_invalidation_during_read_does_not_cache_stale_result(self):
        client = LastFmClient("key")

        async def fetch(*args):
            client.invalidate()
            return {"stale": True}

        with patch.object(client, "_fetch", side_effect=fetch):
            await client.request("artist.getInfo", artist="A")
        self.assertFalse(client.cache)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_windows_session_encryption_roundtrip(self):
        protector = WindowsProtector()
        ciphertext = protector.protect("synthetic-session-for-test")
        self.assertNotIn("synthetic-session-for-test", ciphertext)
        self.assertEqual(protector.unprotect(ciphertext), "synthetic-session-for-test")


if __name__ == "__main__":
    unittest.main()
