import asyncio
import time
import unittest
from unittest.mock import patch

from lastfm import lastfm_client
from lastfm.lastfm_client import LastFmClient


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
