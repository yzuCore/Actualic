import asyncio
import os
import re
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community.events import log_places
from core import slash_commands
from dashboard import setup_web
from tests.support import Member
from tests.test_onboarding import EverythingCase

SERVER, OWNER, ROBOT, STAFF = 10 ** 17, 99, 2 * 10 ** 17, 3 * 10 ** 17
HOST = "setup.example.test"
ENV = dict(ACTUALIC_SETUP_ORIGIN=f"https://{HOST}", ACTUALIC_SETUP_EDGE_KEY="k" * 43, ACTUALIC_DASHBOARD_SECRET="fixture")


class PageCase(EverythingCase):
    async def asyncSetUp(self):
        import aiohttp
        from aiohttp import web
        from dashboard.server import start_dashboard

        guild = self.guild
        robot = Member(guild, ROBOT, [guild.default_role, guild.mod])
        robot.bot = True
        everyone = {**guild.members, ROBOT: robot}
        guild.id, guild.unavailable, guild.member_count, guild.mod.id = SERVER, False, 6, STAFF
        guild.members, guild.get_member = list(everyone.values()), everyone.get
        guild.fetch_member = AsyncMock(side_effect=lambda uid: everyone[uid])
        self.bot.application_id, self.bot.is_ready = 123, lambda: True
        self.bot.get_guild = {SERVER: guild}.get
        self.bot.feature_state = NS(data={})
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        bind = web.TCPSite
        with patch("dashboard.server.web.TCPSite", side_effect=lambda runner, host, _: bind(runner, host, 0)):
            self.runner = await start_dashboard(self.bot)
        self.addAsyncCleanup(self.runner.cleanup)
        self.base = "http://127.0.0.1:" + str(self.runner.addresses[0][1])
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        self.addAsyncCleanup(self.http.close)
        self.headers = {"Host": HOST, "X-Actualic-Edge-Key": "k" * 43}

    async def call(self, name, data=None, *, token=None, status=200):
        headers = {**self.headers, **({"Authorization": f"Bearer {token}"} if token else {})}
        async with self.http.request("POST" if data is not None else "GET", f"{self.base}/setup/{name}", json=data,
                                     headers=headers) as reply:
            self.assertEqual(reply.status, status, await reply.text())
            return await reply.json() if status == 200 else await reply.text()

    async def enter(self, uid=OWNER, guild=SERVER, status=200):
        with patch.object(setup_web, "discord_user_id", AsyncMock(return_value=uid)):
            reply = await self.call("open", {"code": "once", "guild": str(guild)}, status=status)
        return reply["token"] if status == 200 else reply

    async def finish(self, token):
        for _ in range(200):
            job = await self.call("status", token=token)
            if job["state"] != "working":
                return job
            await asyncio.sleep(0.01)
        self.fail("Setup never finished")

    def settings(self):
        return len(self.guild.channels), self.service.config(SERVER), self.bot.community.config(SERVER)


class DoorTests(PageCase):
    async def test_the_page_and_the_dashboard_stay_apart(self):
        async with self.http.get(self.base + "/", headers={"Host": HOST}) as reply:
            self.assertEqual(reply.status, 403)
        async with self.http.get(self.base + "/", headers=self.headers) as reply:
            self.assertEqual(reply.status, 200)
            self.assertIn("frame-ancestors https://discord.com", reply.headers["Content-Security-Policy"])
            self.assertNotIn("unsafe", reply.headers["Content-Security-Policy"])
            self.assertNotIn("X-Frame-Options", reply.headers)
        for path in ("/login", "/callback", "/api/servers", "/app.js", "/v/token"):
            async with self.http.get(self.base + path, headers=self.headers, allow_redirects=False) as reply:
                self.assertEqual(reply.status, 404, path)
        dashboard = {"Host": "127.0.0.1:8765"}
        for path in ("/setup/app", "/setup.js", "/setup/status"):
            async with self.http.get(self.base + path, headers=dashboard) as reply:
                self.assertEqual(reply.status, 404, path)
        async with self.http.get(self.base + "/", headers=dashboard) as reply:
            self.assertEqual(reply.headers["X-Frame-Options"], "DENY")
            self.assertIn("frame-ancestors 'none'", reply.headers["Content-Security-Policy"])

    async def test_only_the_server_owner_gets_in(self):
        self.assertIn("Only the server owner", await self.enter(uid=1, status=403))
        self.assertIn("not in this server", await self.enter(guild=SERVER + 1, status=403))
        await self.enter(guild="../1", status=400)
        self.assertTrue(await self.enter())

    async def test_every_request_needs_a_visit_that_is_still_open(self):
        for token in (None, "made-up"):
            await self.call("preview", {}, token=token, status=401)
            await self.call("apply", {}, token=token, status=401)
            await self.call("status", token=token, status=401)
        token = await self.enter()
        with patch.object(setup_web, "monotonic", lambda: 10 ** 9):
            await self.call("preview", {}, token=token, status=401)

    async def test_losing_the_server_midway_stops_everything(self):
        token = await self.enter()
        shown = await self.call("preview", {"features": ["starboard"]}, token=token)
        before = self.settings()
        self.guild.owner_id = 1
        await self.call("apply", {"id": shown["id"]}, token=token, status=403)
        await self.call("preview", {}, token=token, status=403)
        self.assertEqual(self.settings(), before)

    async def test_losing_the_server_just_after_pressing_the_button_changes_nothing(self):
        token = await self.enter()
        shown = await self.call("preview", {"features": ["starboard"], "trust": [str(ROBOT)]}, token=token)
        before, find = self.settings(), self.guild.fetch_member.side_effect

        async def sold(uid):
            self.guild.owner_id = 1
            return find(uid)

        self.guild.fetch_member.side_effect = sold
        await self.call("apply", {"id": shown["id"]}, token=token)
        await asyncio.sleep(0.05)
        self.assertEqual(self.settings(), before)

    async def test_too_many_requests_are_turned_away(self):
        token = await self.enter()
        with patch.object(setup_web, "REQUESTS_PER_MINUTE", 1):
            await self.call("preview", {}, token=token)
            await self.call("preview", {}, token=token, status=429)

    def test_a_half_finished_configuration_is_refused(self):
        for changes in ({"ACTUALIC_SETUP_EDGE_KEY": "short"}, {"ACTUALIC_SETUP_ORIGIN": "http://setup.example.test"},
                        {"ACTUALIC_SETUP_ORIGIN": "https://setup.example.test/page"}):
            with patch.dict(os.environ, {**ENV, **changes}), self.assertRaises(ValueError):
                setup_web.configured()
        with patch.dict(os.environ, {**ENV, "ACTUALIC_SETUP_ORIGIN": ""}):
            self.assertIsNone(setup_web.configured())


class ChoiceTests(PageCase):
    async def test_looking_and_choosing_change_nothing(self):
        before = self.settings()
        token = await self.enter()
        shown = await self.call("preview", {"features": ["starboard", "logging"], "logs": ["each"]}, token=token)
        self.assertIn("#message-log", next(step["change"] for step in shown["steps"] if step["key"] == "logging"))
        self.assertEqual(self.settings(), before)

    async def test_it_does_exactly_what_was_shown(self):
        token = await self.enter()
        shown = await self.call("preview", {"features": ["logging", "levels"], "logs": ["two"], "level": "medium",
                                            "skip": ["raid", "music"], "trust": [str(ROBOT)]}, token=token)
        await self.call("apply", {"id": shown["id"], "features": ["starboard"]}, token=token)
        job = await self.finish(token)
        self.assertEqual((job["state"], job["failed"]), ("finished", {}))
        self.assertEqual(set(job["done"]), {step["key"] for step in shown["steps"] if step["change"]} - {"badwords"})
        cfg, community = self.service.config(SERVER), self.bot.community
        self.assertEqual((cfg["antinuke"], cfg["preset"]), ("alerts", "medium"))
        self.assertEqual(self.service.exemption_ids(SERVER, "users"), {ROBOT})
        self.assertEqual(len(log_places(community.config(SERVER)["eventlog"])), 2)
        self.assertFalse(community.enabled(SERVER, "starboard"))
        self.assertFalse(community.enabled(SERVER, "music"))
        self.assertNotIn("raid", job["done"])

    async def test_it_suggests_channels_that_are_here_and_uses_the_picked_one(self):
        hidden = {self.guild.default_role: discord.PermissionOverwrite(view_channel=False)}
        logs, records = self.guild.channel("server-logs", overwrites=hidden), self.guild.channel("records", overwrites=hidden)
        public = self.guild.channel("chatter", overwrites={
            self.guild.default_role: discord.PermissionOverwrite(view_channel=True)})
        for channel in (logs, records, public):
            channel.is_news.return_value = False
            self.guild.text_channels.append(channel)
        with patch.object(setup_web, "discord_user_id", AsyncMock(return_value=OWNER)):
            reply = await self.call("open", {"code": "once", "guild": str(SERVER)})
        token, server = reply["token"], reply["server"]
        self.assertEqual(next(row for row in server["places"] if row["key"] == "server-log")["found"], str(logs.id))
        self.assertEqual({room["name"]: room["open"] for room in server["rooms"]}["records"], False)
        ask = {"features": ["logging"], "logs": ["one"]}
        with patch.object(setup_web, "SERVER_ID", re.compile(r"\d+")):
            refused = await self.call("preview", {**ask, "places": {"server-log": str(public.id)}}, token=token, status=400)
        self.assertIn("Everyone can see", refused)
        await self.call("preview", {**ask, "places": {"made-up": "new"}}, token=token, status=400)
        with patch.object(setup_web, "SERVER_ID", re.compile(r"\d+")):
            shown = await self.call("preview", {**ask, "places": {"server-log": str(records.id)}}, token=token)
        await self.call("apply", {"id": shown["id"]}, token=token)
        self.assertEqual((await self.finish(token))["state"], "finished")
        self.assertEqual(self.bot.community.config(SERVER)["eventlog"]["channel"], records.id)

    async def test_an_old_or_repeated_answer_is_refused(self):
        token = await self.enter()
        first = await self.call("preview", {}, token=token)
        second = await self.call("preview", {"features": ["levels"]}, token=token)
        await self.call("apply", {"id": first["id"]}, token=token, status=409)
        await self.call("apply", {"id": second["id"]}, token=token)
        await self.finish(token)
        await self.call("apply", {"id": second["id"]}, token=token, status=409)

    async def test_literally_everything_needs_a_clear_yes(self):
        token = await self.enter()
        ask = {"everything": True, "staff": str(STAFF), "logs": ["each"], "level": "harsh"}
        shown = await self.call("preview", ask, token=token)
        before = self.settings()
        await self.call("apply", {"id": shown["id"]}, token=token, status=400)
        self.assertEqual(self.settings(), before)
        await self.call("apply", {"id": shown["id"], "agreed": True}, token=token)
        self.assertEqual((await self.finish(token))["state"], "finished")
        cfg = self.service.config(SERVER)
        self.assertEqual((cfg["antinuke"], cfg["preset"]), ("quarantine", "harsh"))

    async def test_without_staff_alerts_the_protections_that_need_them_stay_off(self):
        token = await self.enter()
        shown = await self.call("preview", {"skip": ["alerts"]}, token=token)
        self.assertEqual([step["key"] for step in shown["steps"] if step["change"]], ["music"])

    async def test_made_up_choices_are_refused(self):
        token = await self.enter()
        for bad in ({"logs": ["everything"]}, {"level": "extreme"}, {"features": "levels"}, {"staff": "12"}, {"trust": [1]}):
            await self.call("preview", bad, token=token, status=400)

    async def test_maintenance_mode_pauses_every_change(self):
        token = await self.enter()
        shown = await self.call("preview", {}, token=token)
        self.bot.feature_state.data["maintenance"] = True
        await self.call("apply", {"id": shown["id"]}, token=token, status=503)


class LaunchButtonTests(PageCase):
    async def press(self, *, on, refused=False):
        from community.onboarding import AutoSetupView

        gone = discord.NotFound(NS(status=404, reason="no"), {"code": 10062, "message": "Unknown interaction"})
        bot = NS(application_info=AsyncMock(return_value=NS(flags=NS(embedded=on))))
        ctx = NS(bot=bot, author=NS(id=1), send=AsyncMock())
        response = NS(launch_activity=AsyncMock(side_effect=gone if refused else None), send_message=AsyncMock())
        await AutoSetupView.activity(NS(ctx=ctx), NS(response=response), None)
        return ctx, response

    async def test_it_says_when_activities_are_off(self):
        _, response = await self.press(on=False)
        response.launch_activity.assert_not_awaited()
        self.assertIn("Enable Activities", response.send_message.await_args.args[0])

    async def test_it_opens_when_activities_are_on(self):
        ctx, response = await self.press(on=True)
        response.launch_activity.assert_awaited_once()
        ctx.send.assert_not_awaited()

    async def test_a_refused_launch_is_explained_in_the_channel(self):
        ctx, response = await self.press(on=True, refused=True)
        response.send_message.assert_not_awaited()
        self.assertIn("couldn't open", ctx.send.await_args.args[0])


class LaunchCommandTests(PageCase):
    async def test_discords_own_launch_command_survives_a_sync(self):
        launch = {"id": "5", "type": 4, "name": "launch", "handler": 2}
        self.bot.http = NS(get_global_commands=AsyncMock(return_value=[launch]),
                           bulk_upsert_global_commands=AsyncMock(return_value=[launch, {"type": 1, "name": "help"}]))
        command = NS(to_dict=lambda tree: {"type": 1, "name": "help"})
        refused = discord.HTTPException(NS(status=400, reason="no"), {"code": 50240, "message": "Launch is missing"})
        self.bot.tree = NS(_get_all_commands=lambda guild: [command], sync=AsyncMock(side_effect=refused))
        self.assertEqual(await slash_commands.sync(self.bot), {"help"})
        self.assertEqual(self.bot.http.bulk_upsert_global_commands.await_args.kwargs["payload"], [{"type": 1, "name": "help"}, launch])
        self.bot.http.get_global_commands.reset_mock()
        self.bot.tree.sync = AsyncMock(return_value=[NS(name="help")])
        self.assertEqual(await slash_commands.sync(self.bot), {"help"})
        self.bot.http.get_global_commands.assert_not_awaited()
