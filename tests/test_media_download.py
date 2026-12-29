import asyncio
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestServer

from core import application_emojis as icons
from utilities import media_download as md

KEY = "0f8e9f3a-6b1c-4d2e-9a7b-3c5d6e7f8a9b"


class LinkTests(unittest.TestCase):
    def test_accepts_single_public_posts_and_strips_tracking(self):
        cases = {
            "https://www.tiktok.com/@creator/video/7300000000000000000?is_from_webapp=1":
                "https://www.tiktok.com/@creator/video/7300000000000000000",
            "https://vm.tiktok.com/ZMabc123/": "https://vm.tiktok.com/ZMabc123/",
            "<https://www.instagram.com/reel/Cabc_12-3/?igsh=x>": "https://www.instagram.com/reel/Cabc_12-3/",
            "https://instagram.com/p/Cxyz987/": "https://instagram.com/p/Cxyz987/",
            "https://www.instagram.com/share/F4Bti_-QLE?igsh=x": "https://www.instagram.com/share/F4Bti_-QLE",
            "https://www.instagram.com/share/reel/F4BtiBQLE/": "https://www.instagram.com/share/reel/F4BtiBQLE/",
            "https://www.instagram.com/share/p/F4BtiBQLE": "https://www.instagram.com/share/p/F4BtiBQLE",
            "https://m.instagram.com/reel/Cabc123/": "https://m.instagram.com/reel/Cabc123/",
            "https://x.com/some_one/status/2137536885451071490?Ow=abc&s=19": "https://x.com/some_one/status/2137536885451071490",
            "https://mobile.twitter.com/some_one/status/20/photo/2": "https://x.com/some_one/status/20/photo/2",
            "https://x.com/i/web/status/20": "https://x.com/i/status/20",
        }
        for given, expected in cases.items():
            self.assertEqual(md.canonical_link(given), expected)

    def test_rejects_other_hosts_schemes_and_pages(self):
        for link in (
            "http://www.tiktok.com/@creator/video/7300000000000000000",
            "https://www.tiktok.com.evil.test/@creator/video/7300000000000000000",
            "https://user:pass@www.tiktok.com/@creator/video/7300000000000000000",
            "https://www.tiktok.com:8443/@creator/video/7300000000000000000",
            "https://www.tiktok.com/@creator",
            "https://www.instagram.com/creator/",
            "https://www.instagram.com/share/",
            "https://x.com/some_one",
            "https://x.com/some_one/status/abc",
            "https://x.com.evil.test/some_one/status/20",
            "https://notx.com/some_one/status/20",
            "https://www.instagram.com/share/stories/F4BtiBQLE/",
            "https://www.instagram.com/stories/creator/123/",
            "https://soundcloud.com/artist/track",
            "javascript:alert(1)",
            "https://www.tiktok.com/@creator/video/" + "1" * 400,
        ):
            with self.assertRaises(md.DownloadError, msg=link):
                md.canonical_link(link)

    def test_finds_the_first_supported_link_in_a_message(self):
        text = "look https://example.test/x and https://www.instagram.com/p/Cxyz987/?utm=1."
        self.assertEqual(md.link_in_message(text), "https://www.instagram.com/p/Cxyz987/")
        with self.assertRaises(md.DownloadError):
            md.link_in_message("no links here")

    def test_configuration_is_server_side_and_strict(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(md.configured())
        with patch.dict(os.environ, {"ACTUALIC_COBALT_URL": "http://cobalt.example.test", "ACTUALIC_COBALT_KEY": KEY}), \
                self.assertLogs(md.log, "WARNING"):
            self.assertIsNone(md.configured())
        with patch.dict(os.environ, {"ACTUALIC_COBALT_URL": "https://cobalt.example.test", "ACTUALIC_COBALT_KEY": "short"}), \
                self.assertLogs(md.log, "WARNING"):
            self.assertIsNone(md.configured())
        with patch.dict(os.environ, {"ACTUALIC_COBALT_URL": "http://127.0.0.1:9000", "ACTUALIC_COBALT_KEY": KEY}):
            self.assertEqual(md.configured(), ("http://127.0.0.1:9000/", KEY))

    def test_download_errors_are_explained_in_plain_words(self):
        self.assertIn("private", md.explain("error.api.content.post.private"))
        self.assertIn("age-restricted", md.explain("error.api.content.post.age"))
        self.assertIn("isn't a supported", md.explain("error.api.link.unsupported"))
        self.assertEqual(md.explain("error.api.something.new"), "That post couldn't be downloaded.")

    def test_commands_are_server_installs_only(self):
        cog = md.MediaDownloads(NS())
        self.assertEqual(cog.menu.allowed_installs.user, False)
        self.assertEqual(cog.menu.allowed_contexts.dm_channel, False)
        slash = md.MediaDownloads.download.app_command
        self.assertEqual(slash.allowed_installs.user, False)
        self.assertEqual(slash.allowed_contexts.dm_channel, False)


class CobaltFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.calls = []
        self.reply = {}
        self.media = b"x" * 1000
        self.delay = 0
        app = web.Application()
        app.router.add_post("/", self.api)
        app.router.add_get("/tunnel/{name}", self.tunnel)
        self.server = TestServer(app, host="127.0.0.1")
        await self.server.start_server()
        self.base = f"http://127.0.0.1:{self.server.port}"
        env = patch.dict(os.environ, {"ACTUALIC_COBALT_URL": self.base, "ACTUALIC_COBALT_KEY": KEY})
        env.start()
        self.addCleanup(env.stop)
        self.guild = NS(id=1, me=NS(), filesize_limit=10 * 1024 * 1024)
        self.channel = NS(is_nsfw=lambda: self.adult, permissions_for=lambda member: discord.Permissions(send_messages=True, attach_files=True))
        self.enabled, self.adult = True, False
        self.bot = NS(community=NS(enabled=lambda gid, module: self.enabled and module == "downloads"))
        self.cog = md.MediaDownloads(self.bot)

    async def asyncTearDown(self):
        if self.cog.http:
            await self.cog.http.close()
        await self.server.close()

    async def api(self, request):
        self.calls.append(("api", request.headers.get("Authorization"), await request.json()))
        return web.json_response(self.reply)

    async def tunnel(self, request):
        self.calls.append(("tunnel", request.match_info["name"]))
        if self.delay:
            await asyncio.sleep(self.delay)
        if request.query.get("chunked"):
            response = web.StreamResponse()
            await response.prepare(request)
            for _ in range(len(self.media) // 1000):
                await response.write(b"y" * 1000)
            return response
        return web.Response(body=self.media)

    def user(self, uid=7):
        return NS(id=uid, mention=f"<@{uid}>")

    async def fetch_post(self, link="https://www.tiktok.com/@creator/video/7300000000000000000?x=1", uid=7):
        send = AsyncMock()
        await self.cog.run(self.guild, self.user(uid), self.channel, link, send)
        sent = send.await_args.kwargs
        self.assertEqual(sent["allowed_mentions"].to_dict(), discord.AllowedMentions.none().to_dict())
        self.card, = sent["view"].to_components()
        text = "\n".join(part["content"] for part in self.card["components"] if "content" in part)
        return text, sent["files"]

    async def test_tunnel_download_attributes_the_original_post(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "clip one.mp4"}
        content, files = await self.fetch_post()
        self.assertEqual(content, "### TikTok\n-# Downloaded with Cobalt\n-# [Original post]"
                         "(<https://www.tiktok.com/@creator/video/7300000000000000000>) · Shared by <@7>")
        self.assertEqual((files[0].filename, files[0].fp.read()), ("clip_one.mp4", self.media))
        kind, auth, body = self.calls[0]
        self.assertEqual(auth, "Api-Key " + KEY)
        self.assertEqual(body["url"], "https://www.tiktok.com/@creator/video/7300000000000000000")
        self.assertTrue(body["alwaysProxy"])

    async def test_card_shows_the_app_creator_caption_and_details(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "instagram_Cabc.mp4", "post": {
            "creator": "some_one", "caption": "**Big** day\n\n\n[free](https://evil.test) @everyone", "created": 1737827403, "duration": 74.6}}
        with patch.dict(icons._active, {"app_instagram": "<:app_instagram:5>"}, clear=True):
            text, _ = await self.fetch_post("https://www.instagram.com/reel/Cabc_12-3/")
        app, about, media, details = self.card["components"]
        self.assertIsNone(self.card.get("accent_color"))
        self.assertEqual(app["content"], "### <:app_instagram:5> Instagram")
        self.assertTrue(about["content"].startswith("**@some\\_one**\n\\*\\*Big\\*\\* day\n\n"))
        self.assertNotIn("\n[free](", text)
        self.assertEqual(media["items"][0]["media"]["url"], "attachment://instagram_Cabc.mp4")
        self.assertTrue(details["content"].startswith("-# 1:15 · Posted <t:1737827403:D> · Downloaded with Cobalt\n"))

    async def test_sensitive_x_posts_only_go_to_age_restricted_channels(self):
        link = "https://twitter.com/some_one/status/20"
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "twitter_20.mp4", "post": {"sensitive": True}}
        with self.assertRaisesRegex(md.DownloadError, "age-restricted channel"):
            await self.fetch_post(link)
        self.assertEqual([c[0] for c in self.calls], ["api"])
        self.adult = True
        with patch.dict(icons._active, {"app_x": "<:app_x:6>"}, clear=True):
            text, files = await self.fetch_post(link, 8)
        self.assertEqual(files[0].filename, "twitter_20.mp4")
        self.assertIn("### <:app_x:6> X\n", text)
        self.assertIn("(<https://x.com/some_one/status/20>)", text)
        self.adult, self.reply["post"] = False, {"sensitive": False, "creator": "some_one"}
        text, _ = await self.fetch_post(link, 9)
        self.assertIn("@some\\_one", text)

    async def test_odd_post_details_are_left_out_safely(self):
        reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.jpg"}
        for uid, post in enumerate((None, "text", {"creator": None, "caption": "  ", "created": "soon", "duration": True},
                                    {"created": -5, "duration": 12})):
            self.reply = {**reply, "post": post}
            text, _ = await self.fetch_post(uid=uid)
            self.assertIn("### TikTok\n-# Downloaded with Cobalt\n", text)
        self.reply = {**reply, "post": {"caption": "x" * 5000}}
        text, _ = await self.fetch_post(uid=9)
        self.assertLess(len(text), 1000)
        self.assertEqual([md.clock(s) for s in (0.2, 59.6, 3725)], ["0:01", "1:00", "1:02:05"])

    async def test_picker_downloads_a_bounded_number_of_items(self):
        self.reply = {"status": "picker", "picker": [
            {"type": "photo", "url": self.base + f"/tunnel/{i}"} for i in range(6)]}
        _, files = await self.fetch_post("https://www.instagram.com/p/Cxyz987/")
        self.assertEqual([f.filename for f in files], [f"media_{i}.jpg" for i in range(1, 5)])
        gallery = next(part for part in self.card["components"] if "items" in part)
        self.assertEqual([item["media"]["url"] for item in gallery["items"]], [f"attachment://media_{i}.jpg" for i in range(1, 5)])

    async def test_reel_covers_are_never_posted_as_the_video(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "instagram_Cabc_12-3.jpg"}
        for uid, link in enumerate(("https://www.instagram.com/reel/Cabc_12-3/", "https://www.instagram.com/creator/reel/Cabc_12-3/")):
            with self.assertRaisesRegex(md.DownloadError, "cover picture"):
                await self.fetch_post(link, uid)
        self.assertEqual([c[0] for c in self.calls], ["api", "api"])
        with self.assertRaisesRegex(md.DownloadError, "cover picture"):
            self.reply["post"] = {"duration": 35}
            await self.fetch_post("https://www.instagram.com/share/Cabc_12-3", 4)
        del self.reply["post"]
        _, files = await self.fetch_post("https://www.instagram.com/p/Cabc_12-3/", 5)
        self.assertEqual(files[0].filename, "instagram_Cabc_12-3.jpg")
        self.reply["filename"] = "instagram_Cabc_12-3.mp4"
        _, files = await self.fetch_post("https://www.instagram.com/reel/Cabc_12-3/", 6)
        self.assertEqual(files[0].filename, "instagram_Cabc_12-3.mp4")

    async def test_private_and_unsupported_posts_are_explained(self):
        self.reply = {"status": "error", "error": {"code": "error.api.content.post.private"}}
        with self.assertRaisesRegex(md.DownloadError, "private"):
            await self.fetch_post()
        self.reply = {"status": "error", "error": {"code": "error.api.fetch.empty"}}
        with self.assertRaisesRegex(md.DownloadError, "Couldn't find a video or picture"):
            await self.fetch_post(uid=6)
        self.reply = {"status": "local-processing", "tunnel": []}
        with self.assertRaisesRegex(md.DownloadError, "couldn't be downloaded"):
            await self.fetch_post(uid=8)

    async def test_returned_urls_on_other_hosts_are_never_fetched(self):
        self.reply = {"status": "redirect", "url": "https://cdn.example.test/file.mp4", "filename": "a.mp4"}
        with self.assertRaisesRegex(md.DownloadError, "unexpected reply"):
            await self.fetch_post()
        self.assertEqual([c[0] for c in self.calls], ["api"])

    async def test_oversized_media_is_refused_with_and_without_a_length(self):
        self.guild.filesize_limit = 2000
        self.media = b"x" * 5000
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        with self.assertRaisesRegex(md.DownloadError, "upload limit"):
            await self.fetch_post()
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/b?chunked=1", "filename": "b.mp4"}
        with self.assertRaisesRegex(md.DownloadError, "upload limit"):
            await self.fetch_post(uid=8)
        self.assertEqual(self.cog.slots._value, md.CONCURRENT_JOBS)

    async def test_a_big_video_is_sent_in_the_largest_size_that_fits(self):
        self.guild.filesize_limit = 2000
        sizes = {"720": 5000, "480": 3000, "360": 1500, "240": 500}

        async def ask(link, quality):
            self.media = b"x" * sizes[quality]
            self.asked.append(quality)
            name = "instagram_Cabc123.mp4" if quality == "720" else f"instagram_Cabc123_{quality}p.mp4"
            return {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": name, "post": {"duration": 85}}

        self.asked = []
        with patch.object(self.cog, "ask", ask):
            text, files = await self.fetch_post("https://www.instagram.com/reel/Cabc123/")
        self.assertEqual(self.asked, ["720", "480", "360"])
        self.assertEqual((files[0].filename, len(files[0].fp.read())), ("instagram_Cabc123_360p.mp4", 1500))
        self.assertIn("1:25 · 360p to fit this server", text)

    async def test_no_smaller_size_says_how_big_the_video_is(self):
        self.media = b"x" * (11 * 1024 * 1024 + 1)
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        with self.assertRaisesRegex(md.DownloadError, "is 12 MB, over this server's 10 MB upload limit"):
            await self.fetch_post()
        self.assertEqual([c[0] for c in self.calls], ["api", "tunnel", "api"])

    async def test_timeouts_stop_the_job_and_free_its_slot(self):
        self.delay = 2
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        with patch.object(md, "JOB_TIMEOUT", 0.3), self.assertRaisesRegex(md.DownloadError, "took too long"):
            await self.fetch_post()
        self.assertEqual(self.cog.slots._value, md.CONCURRENT_JOBS)

    async def test_concurrent_jobs_are_capped(self):
        for _ in range(md.CONCURRENT_JOBS):
            await self.cog.slots.acquire()
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        with patch.object(md, "QUEUE_WAIT", 0.05), self.assertRaisesRegex(md.DownloadError, "busy"):
            await self.fetch_post()
        self.assertEqual(self.calls, [])

    async def test_job_occupies_slot_while_discord_upload_is_pending(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        entered, finish = asyncio.Event(), asyncio.Event()
        uploads = 0

        async def upload(*args, **kwargs):
            nonlocal uploads
            uploads += 1
            if uploads == md.CONCURRENT_JOBS:
                entered.set()
            await finish.wait()

        async with asyncio.TaskGroup() as group:
            for uid in range(md.CONCURRENT_JOBS):
                group.create_task(self.cog.run(
                    self.guild, self.user(uid), self.channel,
                    "https://www.instagram.com/p/Cxyz987/", upload,
                ))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                with patch.object(md, "QUEUE_WAIT", 0.05), self.assertRaisesRegex(md.DownloadError, "busy"):
                    await self.fetch_post(uid=20)
            finally:
                finish.set()
        self.assertEqual(self.cog.slots._value, md.CONCURRENT_JOBS)

    async def test_opt_in_permissions_and_pacing(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "a.mp4"}
        self.enabled = False
        with self.assertRaisesRegex(md.DownloadError, "off in this server"):
            await self.fetch_post()
        self.enabled = True
        self.channel = NS(is_nsfw=lambda: self.adult, permissions_for=lambda member: discord.Permissions(send_messages=True))
        with self.assertRaisesRegex(md.DownloadError, "Attach Files"):
            await self.fetch_post(uid=8)
        self.channel = NS(is_nsfw=lambda: self.adult, permissions_for=lambda member: discord.Permissions(send_messages=True, attach_files=True))
        await self.fetch_post(uid=9)
        with self.assertRaisesRegex(md.DownloadError, "Wait"):
            await self.fetch_post(uid=9)
        with patch.dict(os.environ, {"ACTUALIC_COBALT_KEY": ""}), \
                self.assertRaisesRegex(md.DownloadError, "aren't available"):
            await self.fetch_post(uid=10)


if __name__ == "__main__":
    unittest.main()
