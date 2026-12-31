import asyncio
import hashlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import aiohttp

from lastfm import lastfm_client, track_lookup
from lastfm.lastfm_client import (
    LastFmClient,
    LastFmError,
    SessionStore,
    WindowsProtector,
    api_signature,
    valid_auth_value,
)
from tests.fixtures import FakeProtector

ROOT = Path(__file__).resolve().parent


class SessionStoreLookupTests(unittest.TestCase):
    def test_get_reads_only_the_requesting_users_record(self):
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


class LastFmClientTests(unittest.IsolatedAsyncioTestCase):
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


class LastFmHttpErrorTests(unittest.IsolatedAsyncioTestCase):
    def response(self, payload, status=400):
        response = AsyncMock()
        response.json.return_value = payload
        response.raise_for_status = Mock(
            side_effect=(
                aiohttp.ClientError("synthetic-secret-in-url")
                if status >= 400
                else None
            )
        )
        request = AsyncMock()
        request.__aenter__.return_value = response
        session = AsyncMock()
        session.closed = False
        session.get = Mock(return_value=request)
        session.post = Mock(return_value=request)
        return session

    async def test_structured_http_errors_preserve_lastfm_error_codes(self):
        for code in (4, 8, 9, 10, 11, 13, 14, 15, 16, 26, 29):
            with (
                self.subTest(code=code),
                patch(
                    "lastfm.lastfm_client.aiohttp.ClientSession",
                    return_value=self.response(
                        {"error": code, "message": "synthetic-secret-in-body"}
                    ),
                ),
            ):
                with self.assertRaises(LastFmError) as caught:
                    await LastFmClient("fixture-key", "fixture-secret").request(
                        "auth.getSession", _signed=True, token="fixture-token"
                    )
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("synthetic-secret", str(caught.exception))
                if code == 13:
                    self.assertIn("same Last.fm application", str(caught.exception))

    async def test_requests_reuse_one_session_until_closed(self):
        first, second = self.response({"ok": 1}, 200), self.response({"ok": 2}, 200)
        with patch(
            "lastfm.lastfm_client.aiohttp.ClientSession", side_effect=[first, second]
        ) as factory:
            client = LastFmClient("fixture-key")
            await client.request("artist.getInfo", artist="A")
            await client.request("artist.getInfo", artist="B")
            self.assertEqual(factory.call_count, 1)
            self.assertEqual(first.get.call_count, 2)
            await client.close()
            first.close.assert_awaited_once()
            await client.request("artist.getInfo", artist="C")
            self.assertEqual(factory.call_count, 2)
            await client.close()
            second.close.assert_awaited_once()

    async def test_http_failure_without_api_error_is_sanitized(self):
        with patch(
            "lastfm.lastfm_client.aiohttp.ClientSession",
            return_value=self.response({"error_page": "unavailable"}),
        ):
            with self.assertRaises(LastFmError) as caught:
                await LastFmClient("fixture-key").request("artist.getInfo", artist="A")
        self.assertNotIn("synthetic-secret", str(caught.exception))


class PaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_card_asks_at_once_but_the_average_stays_the_same(self):
        sent = []

        class Answer:
            status = 200

            async def __aenter__(self):
                sent.append(time.monotonic())
                return self

            async def __aexit__(self, *_):
                return False

            async def json(self):
                return {}

            def raise_for_status(self):
                pass

        client = LastFmClient("key")
        with patch.object(lastfm_client, "GAP", 0.05), \
                patch.object(client, "session", return_value=type("Session", (), {"get": lambda *_, **__: Answer()})()):
            began = time.monotonic()
            await asyncio.gather(*(client.request("track.getInfo", _fresh=True) for _ in range(lastfm_client.BURST + 6)))
        self.assertLess(sent[lastfm_client.BURST - 1] - began, 0.05)
        self.assertGreater(sent[-1] - began, 0.25)


class TrackLookupTests(unittest.IsolatedAsyncioTestCase):
    async def test_malformed_artist_stats_do_not_hide_now_playing(self):
        for payload in (None, {"artist": None}, {"artist": {"stats": []}}):
            with self.subTest(payload=payload):
                self.assertEqual(
                    await track_lookup.artist_total(AsyncMock(return_value=payload), "listener", "artist"),
                    "Unavailable",
                )

    async def test_missing_track_count_and_missing_track_are_distinct(self):
        self.assertEqual(await track_lookup.track_total(AsyncMock(return_value={"track": {}}),
                                                       "listener", "artist", "track"), 0)
        self.assertEqual(await track_lookup.track_total(AsyncMock(return_value=[]),
                                                       "listener", "artist", "track"), "Unavailable")
