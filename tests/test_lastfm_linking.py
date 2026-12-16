"""Linking a Last.fm account and keeping the login private."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot as botmod
from database.storage import load_json, save_json
from lastfm.lastfm_client import LastFmError
from lastfm.lastfm_features import LastFmFeatures
from lastfm.account_views import LoginView
from tests.fixtures import LastFmCase, context


class LastFmLinkingTests(LastFmCase):
    async def test_login_buttons_follow_authorization_order(self):
        view = LoginView(self.service, 1, "synthetic-token", "nonce")
        self.assertEqual(view.children[0].label, "1. Authorise on Last.fm")
        self.assertTrue(
            view.children[0].url.startswith("https://www.last.fm/api/auth/")
        )
        self.assertEqual(view.children[1].label, "2. Finish linking")
        view.stop()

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


class OlderLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_authorization_requires_matching_protected_session(self):
        with TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp)
            users = {"1": {"verified": True, "lastfm_username": "tester"}}
            save_json(root / "user_data.json", users)
            service = LastFmFeatures(
                None, root, Mock(), AsyncMock(), lambda: users, Mock()
            )
            service.sessions = NS(
                get=Mock(side_effect=LastFmError("Missing local session"))
            )
            with self.assertRaisesRegex(LastFmError, r"\.fmlogin"):
                await service.index.participation(1, True, prefix=".")
            self.assertNotIn("authenticated", users["1"])
            service.sessions.get.side_effect = None
            service.sessions.get.return_value = "private-fixture-key"
            await service.index.participation(1, True)
            service.sessions.get.assert_called_with(1, "tester")
            self.assertTrue(load_json(root / "user_data.json")["1"]["authenticated"])
            self.assertIsNotNone(service.index.read_participant(1))

    async def test_verifyfm_uses_authenticated_linking(self):
        ctx = context()
        with (
            patch.dict(
                botmod.user_data,
                {"1": {"lastfm_username": "tester", "verified": False}},
                clear=True,
            ),
            patch.object(
                botmod.lastfm_features, "login", new_callable=AsyncMock
            ) as login,
        ):
            await botmod.bot.get_command("verifyfm").callback(ctx)
            login.assert_awaited_once_with(ctx, expected="tester")
            self.assertFalse(botmod.user_data["1"]["verified"])
