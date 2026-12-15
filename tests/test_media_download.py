"""Media downloads through Cobalt. A synthetic local server stands in for Cobalt,
so no test contacts TikTok, Instagram or any real Cobalt instance."""

import asyncio
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestServer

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
            self.assertIsNone(md.configured())  # Plain http only on loopback.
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
        self.channel = NS(permissions_for=lambda member: discord.Permissions(send_messages=True, attach_files=True))
        self.enabled = True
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
        return send.await_args.args[0], send.await_args.kwargs["files"]

    async def test_tunnel_download_attributes_the_original_post(self):
        self.reply = {"status": "tunnel", "url": self.base + "/tunnel/a", "filename": "clip one.mp4"}
        content, files = await self.fetch_post()
        self.assertEqual(content, "Original post: <https://www.tiktok.com/@creator/video/7300000000000000000> · shared by <@7>")
        self.assertEqual((files[0].filename, files[0].fp.read()), ("clip_one.mp4", self.media))
        kind, auth, body = self.calls[0]
        self.assertEqual(auth, "Api-Key " + KEY)
        self.assertEqual(body["url"], "https://www.tiktok.com/@creator/video/7300000000000000000")
        self.assertTrue(body["alwaysProxy"])

    async def test_picker_downloads_a_bounded_number_of_items(self):
        self.reply = {"status": "picker", "picker": [
            {"type": "photo", "url": self.base + f"/tunnel/{i}"} for i in range(6)]}
        _, files = await self.fetch_post("https://www.instagram.com/p/Cxyz987/")
        self.assertEqual([f.filename for f in files], [f"media_{i}.jpg" for i in range(1, 5)])

    async def test_private_and_unsupported_posts_are_explained(self):
        self.reply = {"status": "error", "error": {"code": "error.api.content.post.private"}}
        with self.assertRaisesRegex(md.DownloadError, "private"):
            await self.fetch_post()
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
        self.channel = NS(permissions_for=lambda member: discord.Permissions(send_messages=True))
        with self.assertRaisesRegex(md.DownloadError, "Attach Files"):
            await self.fetch_post(uid=8)
        self.channel = NS(permissions_for=lambda member: discord.Permissions(send_messages=True, attach_files=True))
        await self.fetch_post(uid=9)
        with self.assertRaisesRegex(md.DownloadError, "Wait"):
            await self.fetch_post(uid=9)
        with patch.dict(os.environ, {"ACTUALIC_COBALT_KEY": ""}), \
                self.assertRaisesRegex(md.DownloadError, "aren't available"):
            await self.fetch_post(uid=10)


if __name__ == "__main__":
    unittest.main()
