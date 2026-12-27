import os
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestServer
from discord.ext import commands

from core import application_emojis as icons
from core.command_ui import ActualicContext
from utilities import web_screenshot as ws

ACCOUNT, TOKEN = "0123456789abcdef" * 2, "synthetic-token-for-tests-only"
JPEG = b"\xff\xd8\xff" + b"0" * 50


class LinkTests(unittest.TestCase):
    def test_public_links_gain_https_and_lose_fragments(self):
        for given, expected in {
            "example.com": "https://example.com/",
            "<http://Example.com/a?b=c#top>": "http://example.com/a?b=c",
            "https://bücher.de": "https://xn--bcher-kva.de/",
        }.items():
            self.assertEqual(ws.website_link(given)[0], expected)

    def test_private_and_odd_links_are_refused(self):
        for link in ("", "localhost", "http://127.0.0.1/", "http://2130706433/", "http://[::1]/", "http://169.254.169.254/",
                     "https://nas.local/", "https://api.internal/", "https://user:pw@example.com/", "file:///etc/passwd",
                     "javascript://example.com/", "https://example.com:9000/", "https://example.com:x/", "two links.com",
                     "https://example.com/" + "a" * 600):
            with self.assertRaises(ws.ScreenshotError, msg=link):
                ws.website_link(link)

    def test_it_stays_off_without_a_valid_account_and_token(self):
        for account, token in (("", ""), (ACCOUNT, ""), ("../other", TOKEN), (ACCOUNT, "bad token\r\nX: y")):
            with patch.dict(os.environ, {"ACTUALIC_CLOUDFLARE_ACCOUNT": account, "ACTUALIC_CLOUDFLARE_BROWSER_TOKEN": token}), \
                    patch.object(ws.log, "warning"):
                self.assertIsNone(ws.configured())


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls, self.lookup, self.reply = [], {"Status": 0, "Answer": [{"data": "93.184.215.14"}]}, (200, JPEG)
        self.enabled, self.nsfw = True, False
        app = web.Application()
        app.router.add_get("/{filter}", self.dns)
        app.router.add_post("/shot/{account}", self.shot)
        self.server = TestServer(app)
        await self.server.start_server()
        self.addAsyncCleanup(self.server.close)
        base = str(self.server.make_url("/")).rstrip("/")
        for item in (patch.dict(os.environ, {"ACTUALIC_CLOUDFLARE_ACCOUNT": ACCOUNT, "ACTUALIC_CLOUDFLARE_BROWSER_TOKEN": TOKEN}),
                     patch.multiple(ws, API=base + "/shot/{account}", NO_ADULT=base + "/family", NO_MALWARE=base + "/security")):
            item.start()
            self.addCleanup(item.stop)
        self.cog = ws.WebScreenshots(NS(community=NS(enabled=lambda guild, module: self.enabled and module == "screenshots")))
        self.addAsyncCleanup(self.cog.cog_unload)

        @asynccontextmanager
        async def typing():
            yield

        perms = NS(send_messages=True, embed_links=True, attach_files=True)
        self.ctx = NS(guild=NS(id=1, me=object()), send=AsyncMock(), typing=typing,
                      channel=NS(permissions_for=lambda _: perms, is_nsfw=lambda: self.nsfw))

    async def dns(self, request):
        self.calls.append((request.match_info["filter"], request.query["name"]))
        return web.json_response(self.lookup)

    async def shot(self, request):
        self.calls.append(("shot", request.headers["Authorization"], await request.json()))
        return web.Response(status=self.reply[0], body=self.reply[1])

    async def take(self, link="example.com"):
        await self.cog.screenshot.callback(self.cog, self.ctx, link=link)

    async def refused(self, words):
        with self.assertRaisesRegex(ws.ScreenshotError, words):
            await self.take()
        self.ctx.send.assert_not_awaited()

    async def test_a_page_is_checked_then_posted(self):
        await self.take()
        self.assertEqual(self.calls[0], ("family", "example.com"))
        self.assertEqual((self.calls[1][1], self.calls[1][2]["url"]), (f"Bearer {TOKEN}", "https://example.com/"))
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual((sent["embed"].url, sent["file"].fp.read()), ("https://example.com/", JPEG))
        self.assertRegex(sent["embed"].footer.text, r"^Took \d+\.\ds · 1280×720 · 0 KB$")

    async def test_the_picture_has_no_added_icon_or_colour(self):
        await self.take()
        sent, everything = self.ctx.send.await_args.kwargs, discord.Permissions.all()
        ctx = ActualicContext.__new__(ActualicContext)
        ctx.interaction, ctx.command = None, NS(name="screenshot", extras={}, root_parent=None)
        ctx.bot = NS(community=NS(enabled=lambda *_: False))
        ctx.message = NS(guild=NS(id=1, me=object()), channel=NS(permissions_for=lambda _: everything), author=NS(id=7))
        with patch.object(commands.Context, "send", AsyncMock()) as post, patch.object(icons, "icon", lambda name, fallback=None: f"<:{name}:1>"):
            await ctx.send(**sent)
            await ctx.send(embed=discord.Embed(title="An ordinary reply"))
        shown, ordinary = (call.kwargs["embed"] for call in post.await_args_list)
        self.assertEqual((shown.title, shown.colour), ("example.com", None))
        self.assertTrue(ordinary.title.startswith("<:") and ordinary.colour)

    async def test_blocked_and_missing_sites_are_never_opened(self):
        for lookup, words in (({"Status": 0, "Answer": [{"data": "0.0.0.0"}]}, "adult or unsafe"),
                              ({"Status": 3}, "doesn't seem to exist"), ({}, "couldn't check")):
            self.lookup = lookup
            await self.refused(words)
        self.assertNotIn("shot", [call[0] for call in self.calls])

    async def test_age_restricted_channels_only_block_unsafe_sites(self):
        self.nsfw = True
        await self.take()
        self.assertEqual(self.calls[0][0], "security")

    async def test_each_kind_of_failure_says_what_went_wrong(self):
        for reply, words in (((429, b""), "used up"), ((403, b""), "set up correctly"), ((422, b""), "wouldn't load"),
                             ((200, b"<html>"), "wouldn't load"), ((200, JPEG + b"0" * ws.MAX_IMAGE), "too large")):
            self.reply = reply
            with patch.object(ws.log, "warning"):
                await self.refused(words)

    async def test_nothing_is_contacted_while_the_module_is_off(self):
        self.enabled = False
        await self.refused("off in this server")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
