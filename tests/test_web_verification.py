"""Website verification. Mocked Discord, Turnstile and OAuth; no live services are contacted."""

import os
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord

from core.command_ui import UsageError
from security import web_verification as wv
from security.ops_policy import normalize

ENV = dict(ACTUALIC_VERIFY_ORIGIN="https://verify.example.test", ACTUALIC_VERIFY_EDGE_KEY="k" * 43,
           ACTUALIC_TURNSTILE_SITE_KEY="1x00000000000000000000AA", ACTUALIC_TURNSTILE_SECRET="synthetic",
           ACTUALIC_DASHBOARD_SECRET="fixture")


class TicketTests(unittest.TestCase):
    def test_single_use_and_state_order(self):
        tickets = wv.Tickets()
        token = tickets.create(1, 2)
        self.assertNotIn(token, str(tickets.items))  # only the hash is kept
        self.assertIsNone(tickets.advance(token, "passed", "used"))
        self.assertIsNotNone(tickets.advance(token, "new", "passed"))
        self.assertIsNone(tickets.advance(token, "new", "passed"))
        self.assertIsNotNone(tickets.advance(token, "passed", "used"))
        self.assertIsNone(tickets.get(token))

    def test_expiry_replacement_and_limits(self):
        tickets = wv.Tickets()
        old = tickets.create(1, 2)
        new = tickets.create(1, 2)
        self.assertIsNone(tickets.get(old))
        self.assertIsNotNone(tickets.get(new))
        tickets.create(1, 2)
        with self.assertRaises(UsageError):
            tickets.create(1, 2)
        other = tickets.create(1, 3)
        tickets.items[wv.digest(other)]["expires"] = 0
        self.assertIsNone(tickets.get(other))
        for bad in (None, "", "x" * 10, "x" * 100):
            self.assertIsNone(tickets.get(bad))


class StoreTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_reviews_are_taken_once_and_forgotten(self):
        wv.save_review(self.root, 1, 2, ["young", "raid"])
        wv.save_review(self.root, 1, 3, ["spammer"])
        wv.save_review(self.root, 9, 2, ["rejoin"])
        self.assertEqual([r[:2] for r in wv.reviews(self.root, 1)], [(2, ["young", "raid"]), (3, ["spammer"])])
        self.assertEqual(wv.take_review(self.root, 1, 2), ["young", "raid"])
        self.assertIsNone(wv.take_review(self.root, 1, 2))
        from database.storage import _connection

        with _connection(self.root) as db:
            wv.forget_member(db, 2)
        self.assertEqual(wv.reviews(self.root, 9), [])
        wv.forget_guild(self.root, 1)
        self.assertEqual(wv.reviews(self.root, 1), [])

    def test_old_verification_reviews_are_removed(self):
        wv.save_review(self.root, 1, 2, ["young"])
        from database.storage import _connection

        with _connection(self.root) as db:
            db.execute("UPDATE verification_reviews SET created=0")
        self.assertEqual(wv.reviews(self.root, 1), [])

    def test_an_expired_review_cant_be_claimed(self):
        wv.save_review(self.root, 1, 2, ["young"])
        from database.storage import _connection

        with _connection(self.root) as db:
            db.execute("UPDATE verification_reviews SET created=0")
        self.assertIsNone(wv.claim_review(self.root, 1, 2))

    def test_a_card_for_an_older_review_doesnt_decide_the_newer_one(self):
        old = wv.save_review(self.root, 1, 2, ["young"])
        from database.storage import _connection

        with _connection(self.root) as db:
            db.execute("UPDATE verification_reviews SET created=created+5")
        self.assertIsNone(wv.claim_review(self.root, 1, 2, old))
        self.assertEqual(wv.claim_review(self.root, 1, 2, old + 5), (["young"], old + 5))


def member(days=30, avatar=True, spammer=False, rejoin=False, uid=2):
    return NS(id=uid, bot=False, created_at=discord.utils.utcnow() - timedelta(days=days),
              avatar=object() if avatar else None, public_flags=NS(spammer=spammer),
              flags=NS(did_rejoin=rejoin), roles=[], mention=f"<@{uid}>", add_roles=AsyncMock())


class PolicyTests(unittest.TestCase):
    def test_signals_use_only_discord_data(self):
        self.assertEqual(wv.signals(member(days=2, avatar=False, spammer=True, rejoin=True), 7, True),
                         dict(young=True, spammer=True, rejoin=True, default_avatar=True, raid=True))
        self.assertEqual(set(wv.signals(member(), 7, False).values()), {False})

    def test_verification_settings_refuse_unknown_methods_and_rules(self):
        self.assertEqual(normalize("verification", {"method": "web", "review": ["raid", "young"]})["review"],
                         ["young", "raid"])
        for bad in ({"method": "email"}, {"review": ["ip"]}, {"review": "young"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize("verification", bad)

    def test_configured_needs_every_value(self):
        with patch.dict(os.environ, ENV):
            self.assertTrue(wv.configured())
        with patch.dict(os.environ, {**ENV, "ACTUALIC_TURNSTILE_SECRET": ""}):
            self.assertFalse(wv.configured())


class FlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.role = NS(id=50)
        self.cfg = {"enabled": True, "method": "web", "role": 50, "min_days": 7, "channel": None,
                    "review": ["young", "raid"]}
        self.member = member()
        self.guild = NS(id=1, name="Mine", unavailable=False, owner=NS(id=9), owner_id=9,
                        me=NS(guild_permissions=NS(manage_roles=True)),
                        fetch_member=AsyncMock(return_value=self.member))
        self.ops = NS(config=lambda g: {"verification": self.cfg}, role=MagicMock(return_value=self.role),
                      allowed=MagicMock(return_value=True), optional_record=AsyncMock(),
                      verification_roles=lambda guild, role, cfg: [role])
        self.ops_cog = NS(ops=self.ops, verification_log=AsyncMock())
        self.quarantined = False
        self.panic = False
        self.bot = NS(get_cog=lambda name: self.ops_cog, get_guild=lambda gid: self.guild,
                      protection=NS(quarantine=NS(active=lambda g, m: self.quarantined)),
                      panic_service=NS(record=lambda g: {"active": self.panic}),
                      join_monitor=NS(burst_recent=lambda g: False))
        self.cog = wv.WebVerification(self.bot, self.root)
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)

    async def test_clean_account_gets_the_role(self):
        outcome, _ = await self.cog.finish(1, 2)
        self.assertEqual(outcome, "verified")
        self.member.add_roles.assert_awaited_once()

    async def test_flagged_account_waits_for_review_and_staff_decide_once(self):
        self.bot.join_monitor = NS(burst_recent=lambda g: True)
        outcome, _ = await self.cog.finish(1, 2)
        self.assertEqual(outcome, "review")
        self.member.add_roles.assert_not_awaited()
        self.assertEqual(wv.reviews(self.root, 1)[0][1], ["raid"])
        self.assertIn("Approved", await self.cog.decide(self.guild, 7, 2, True))
        self.member.add_roles.assert_awaited_once()
        self.assertIn("already decided", await self.cog.decide(self.guild, 7, 2, True))

    async def test_a_failed_grant_keeps_the_review_open(self):
        created = wv.save_review(self.root, 1, 2, ["young"])
        self.member.add_roles.side_effect = discord.Forbidden(NS(status=403, reason="no"), "no")
        with self.assertRaisesRegex(UsageError, "still open"):
            await self.cog.decide(self.guild, 7, 2, True, created)
        self.assertEqual(wv.reviews(self.root, 1)[0][2], created)
        self.member.add_roles.side_effect = None
        self.assertIn("Approved", await self.cog.decide(self.guild, 7, 2, True, created))

    async def test_staff_authority_is_rechecked(self):
        wv.save_review(self.root, 1, 2, ["young"])
        self.ops.allowed.return_value = False
        with self.assertRaises(UsageError):
            await self.cog.decide(self.guild, 7, 2, True)
        self.assertEqual(len(wv.reviews(self.root, 1)), 1)

    async def test_deny_closes_the_review_without_the_role(self):
        wv.save_review(self.root, 1, 2, ["young"])
        self.assertIn("Denied", await self.cog.decide(self.guild, 7, 2, False))
        self.member.add_roles.assert_not_awaited()
        self.assertEqual(wv.reviews(self.root, 1), [])

    async def test_young_account_is_declined_when_age_is_not_a_review_rule(self):
        self.cfg["review"] = []
        self.member.created_at = discord.utils.utcnow() - timedelta(days=1)
        outcome, _ = await self.cog.finish(1, 2)
        self.assertEqual(outcome, "declined")
        self.member.add_roles.assert_not_awaited()

    async def test_fresh_checks_block_the_grant(self):
        for setup in (lambda: setattr(self, "quarantined", True), lambda: setattr(self, "panic", True),
                      lambda: self.cfg.update(method="command"), lambda: self.cfg.update(enabled=False),
                      lambda: setattr(self.guild.me.guild_permissions, "manage_roles", False)):
            self.setUp()
            setup()
            with self.subTest(), self.assertRaises(UsageError):
                await self.cog.finish(1, 2)
            self.member.add_roles.assert_not_awaited()

    async def test_a_refused_button_click_uses_up_no_link(self):
        self.member.roles = [self.role]
        interaction = NS(guild=self.guild, user=self.member, response=NS(send_message=AsyncMock()))
        for _ in range(wv.LINKS_PER_MEMBER + 1):
            await self.cog.button(interaction)
        self.assertEqual(interaction.response.send_message.await_args.kwargs["embed"].description,
                         "You're already verified here, so there's nothing to do.")
        self.assertEqual((len(self.cog.tickets.items), len(self.cog.tickets.issued)), (0, 0))
        self.member.roles = []
        await self.cog.button(interaction)
        self.assertEqual(len(self.cog.tickets.items), 1)  # the member's link allowance is intact

    async def test_links_need_web_mode(self):
        self.assertTrue(self.cog.start(self.guild, self.member).startswith("https://verify.example.test/v/"))
        self.cfg["method"] = "command"
        with self.assertRaises(UsageError):
            self.cog.start(self.guild, self.member)


class SiteTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import aiohttp
        from aiohttp import web
        from dashboard.server import start_dashboard

        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cog = NS(tickets=wv.Tickets(), finish=AsyncMock(return_value=("verified", "You're verified in Mine.")))
        self.bot = NS(application_id=123, guilds=[], is_ready=lambda: True, get_guild=lambda gid: NS(name="Mine"),
                      get_cog=lambda name: self.cog if name == "WebVerification" else None)
        bind = web.TCPSite
        with patch("dashboard.server.web.TCPSite", side_effect=lambda runner, host, _: bind(runner, host, 0)):
            self.runner = await start_dashboard(self.bot)
        self.addAsyncCleanup(self.runner.cleanup)
        self.base = "http://127.0.0.1:" + str(self.runner.addresses[0][1])
        self.edge = {"Host": "verify.example.test", "X-Actualic-Edge-Key": "k" * 43}
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        self.addAsyncCleanup(self.http.close)

    def turnstile(self, result):
        provider = MagicMock()
        provider.post.return_value.__aenter__.return_value = NS(json=AsyncMock(return_value=result))
        patcher = patch("dashboard.verify_web.aiohttp.ClientSession")
        session = patcher.start()
        self.addCleanup(patcher.stop)
        session.return_value.__aenter__.return_value = provider
        return provider

    def good(self, cdata):
        return {"success": True, "hostname": "verify.example.test", "action": "verify", "cdata": cdata}

    async def test_host_separation_and_headers(self):
        token = self.cog.tickets.create(1, 2)
        async with self.http.get(self.base + "/v/" + token, headers={"Host": "verify.example.test"}) as r:
            self.assertEqual(r.status, 403)  # no edge key
        async with self.http.get(self.base + "/v/" + token, headers=self.edge) as r:
            self.assertEqual(r.status, 200)
            csp = r.headers["Content-Security-Policy"]
            self.assertIn("frame-src https://challenges.cloudflare.com", csp)
            self.assertNotIn("unsafe-inline", csp)
            self.assertIn('data-action="verify"', await r.text())
        for path in ("/", "/login", "/api/servers", "/app.js"):
            async with self.http.get(self.base + path, headers=self.edge, allow_redirects=False) as r:
                self.assertEqual(r.status, 404, path)
        async with self.http.get(self.base + "/v/" + token, headers={"Host": "127.0.0.1:8765"}) as r:
            self.assertEqual(r.status, 404)
        async with self.http.get(self.base + "/", headers={"Host": "127.0.0.1:8765"}) as r:
            self.assertNotIn("challenges.cloudflare.com", r.headers["Content-Security-Policy"])

    async def test_browsers_name_the_site_when_the_form_is_sent(self):
        # "no-referrer" in either place makes browsers send "Origin: null", which is refused.
        token = self.cog.tickets.create(1, 2)
        async with self.http.get(self.base + "/v/" + token, headers=self.edge) as r:
            self.assertEqual(r.headers["Referrer-Policy"], "same-origin")
            self.assertIn('<meta name="referrer" content="same-origin">', await r.text())
        async with self.http.get(self.base + "/", headers={"Host": "127.0.0.1:8765"}) as r:
            self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")

    async def test_full_flow_sends_no_ip_and_is_single_use(self):
        token = self.cog.tickets.create(1, 2)
        cdata = self.cog.tickets.get(token)["cdata"]
        provider = self.turnstile(self.good(cdata))
        post = dict(headers={**self.edge, "Origin": "https://verify.example.test"}, allow_redirects=False)
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                  headers={**self.edge, "Origin": "https://evil.example"}) as r:
            self.assertEqual(r.status, 403)
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                  headers={**self.edge, "X-Actualic-Client-IP": "192.0.2.1",
                                           "Origin": "https://verify.example.test"}, allow_redirects=False) as r:
            self.assertEqual(r.status, 303)
            from urllib.parse import parse_qs, urlsplit

            query = parse_qs(urlsplit(r.headers["Location"]).query)
            self.assertEqual(query["scope"], ["identify"])
            self.assertEqual(query["redirect_uri"], ["https://verify.example.test/oauth"])
            state = r.cookies["actualic_verify"].value
        sent = provider.post.call_args.kwargs["data"]
        self.assertNotIn("remoteip", sent)
        self.assertNotIn("192.0.2.1", str(sent))
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"}, **post) as r:
            self.assertEqual(r.status, 410)  # already past the check
        with patch("dashboard.verify_web.discord_user_id", AsyncMock(return_value=2)) as exchange:
            async with self.http.get(self.base + f"/oauth?code=c&state={state}",
                                     headers={**self.edge, "Cookie": "actualic_verify=" + state}) as r:
                self.assertEqual(r.status, 200)
                self.assertIn("verified", await r.text())
            self.assertTrue(exchange.call_args.kwargs["revoke"])
            async with self.http.get(self.base + f"/oauth?code=c&state={state}",
                                     headers={**self.edge, "Cookie": "actualic_verify=" + state}) as r:
                self.assertEqual(r.status, 403)
        self.cog.finish.assert_awaited_once_with(1, 2)

    async def test_turnstile_result_must_match_this_link(self):
        for change in ({"hostname": "evil.example"}, {"action": "login"}, {"cdata": "other"}, {"success": False}):
            token = self.cog.tickets.create(1, len(self.cog.tickets.items) + 10)
            self.turnstile({**self.good(self.cog.tickets.get(token)["cdata"]), **change})
            async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                      headers={**self.edge, "Origin": "https://verify.example.test"},
                                      allow_redirects=False) as r:
                self.assertEqual(r.status, 403, change)

    async def test_wrong_discord_account_burns_the_link(self):
        token = self.cog.tickets.create(1, 2)
        self.turnstile(self.good(self.cog.tickets.get(token)["cdata"]))
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                  headers={**self.edge, "Origin": "https://verify.example.test"},
                                  allow_redirects=False) as r:
            state = r.cookies["actualic_verify"].value
        with patch("dashboard.verify_web.discord_user_id", AsyncMock(return_value=99)):
            async with self.http.get(self.base + f"/oauth?code=c&state={state}",
                                     headers={**self.edge, "Cookie": "actualic_verify=" + state}) as r:
                self.assertEqual(r.status, 403)
        self.cog.finish.assert_not_awaited()
        self.assertIsNone(self.cog.tickets.get(token))

    async def passed_check(self):
        token = self.cog.tickets.create(1, 2)
        self.turnstile(self.good(self.cog.tickets.get(token)["cdata"]))
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                  headers={**self.edge, "Origin": "https://verify.example.test"},
                                  allow_redirects=False) as r:
            return token, r.cookies["actualic_verify"].value

    async def test_failures_after_the_check_explain_what_to_do(self):
        from aiohttp import web

        token, state = await self.passed_check()
        with patch("dashboard.verify_web.discord_user_id", AsyncMock(side_effect=web.HTTPUnauthorized())):
            async with self.http.get(self.base + f"/oauth?code=c&state={state}",
                                     headers={**self.edge, "Cookie": "actualic_verify=" + state}) as r:
                self.assertEqual(r.status, 401)
                self.assertIn("select Verify again", await r.text())
                self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertIsNone(self.cog.tickets.get(token))
        self.cog.finish.side_effect = discord.Forbidden(NS(status=403, reason="no"), "Missing Permissions")
        token, state = await self.passed_check()
        with patch("dashboard.verify_web.discord_user_id", AsyncMock(return_value=2)):
            async with self.http.get(self.base + f"/oauth?code=c&state={state}",
                                     headers={**self.edge, "Cookie": "actualic_verify=" + state}) as r:
                self.assertEqual(r.status, 200)
                text = await r.text()
        self.assertIn("Verification didn", text)
        self.assertIn("couldn't give you the role", text.replace("&#x27;", "'"))

    async def test_state_needs_the_cookie(self):
        token = self.cog.tickets.create(1, 2)
        self.turnstile(self.good(self.cog.tickets.get(token)["cdata"]))
        async with self.http.post(self.base + "/v/" + token, data={"cf-turnstile-response": "t"},
                                  headers={**self.edge, "Origin": "https://verify.example.test"},
                                  allow_redirects=False) as r:
            state = r.cookies["actualic_verify"].value
        async with self.http.get(self.base + f"/oauth?code=c&state={state}", headers=self.edge) as r:
            self.assertEqual(r.status, 403)
        self.cog.finish.assert_not_awaited()


class Channel:
    def __init__(self, cid, guild, everyone=True, manage=True):
        self.id, self.guild, self.mention = cid, guild, f"<#{cid}>"
        self.everyone, self.manage = everyone, manage
        self.overwrites = {}
        self.set_permissions = AsyncMock(side_effect=self._set)

    def overwrites_for(self, target):
        return discord.PermissionOverwrite(**dict(iter(self.overwrites.get(target.id, discord.PermissionOverwrite()))))

    async def _set(self, target, overwrite=None, reason=None):
        if overwrite is None:
            self.overwrites.pop(target.id, None)
        else:
            self.overwrites[target.id] = overwrite

    def permissions_for(self, target):
        if target is self.guild.default_role:
            return discord.Permissions(view_channel=self.everyone)
        return discord.Permissions(manage_roles=self.manage)


class ExtraRoleAndLobbyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from security.operations import Operations

        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bot = MagicMock()
        self.bot.protection.config.return_value = {"staff_roles": [70]}
        self.bot.protection.exemption_ids.return_value = set()
        self.ops = Operations(self.bot, Path(folder.name))
        await self.ops.store.start()
        everyone = NS(id=1, position=0, name="everyone", managed=False, permissions=discord.Permissions.none())
        self.roles = {
            50: NS(id=50, position=2, name="Verified", managed=False, permissions=discord.Permissions.none()),
            60: NS(id=60, position=3, name="Member", managed=False, permissions=discord.Permissions(send_messages=True)),
            61: NS(id=61, position=4, name="Admins", managed=False, permissions=discord.Permissions(administrator=True)),
            70: NS(id=70, position=5, name="Mods", managed=False, permissions=discord.Permissions.none()),
        }
        self.guild = NS(id=1, owner_id=42, default_role=everyone, me=NS(id=5, top_role=NS(position=10)),
                        get_role=self.roles.get)
        self.lobby = Channel(80, self.guild)
        self.gate = Channel(81, self.guild)
        self.guild.get_channel = {80: self.lobby, 81: self.gate}.get

    def test_extra_roles_are_deduplicated_and_limited(self):
        self.assertEqual(normalize("verification", {"extra": [60, "60", 61], "lobby": 80}),
                         {"extra": ["60", "61"], "lobby": "80"})
        with self.assertRaises(ValueError):
            normalize("verification", {"extra": list(range(1, 8))})

    def test_extra_roles_must_be_safe(self):
        self.assertIsNone(self.ops.extra_problem(self.guild, None, self.roles[60], "50"))
        for rid in (50, 61, 70):
            self.assertIsNotNone(self.ops.extra_problem(self.guild, None, self.roles[rid], "50"), rid)
        self.assertIsNotNone(self.ops.extra_problem(self.guild, None, None, "50"))

    def test_grant_skips_roles_that_became_unsafe_or_were_deleted(self):
        cfg = {"role": "50", "extra": ["60", "61", "99"]}
        self.assertEqual(self.ops.verification_roles(self.guild, self.roles[50], cfg), [self.roles[50], self.roles[60]])

    @patch("discord.TextChannel", Channel)
    def test_lobby_problems_are_explained(self):
        self.assertIsNone(self.ops.lobby_problem(self.guild, self.lobby, {"81"}))
        self.assertIn("gate", self.ops.lobby_problem(self.guild, self.gate, {"81"}))
        self.lobby.everyone = False
        self.assertIn("can't see", self.ops.lobby_problem(self.guild, self.lobby, set()))
        self.lobby.everyone, self.lobby.manage = True, False
        self.assertIn("Manage Permissions", self.ops.lobby_problem(self.guild, self.lobby, set()))

    async def test_lobby_is_hidden_and_restored_when_moved(self):
        self.lobby.overwrites[50] = discord.PermissionOverwrite(send_messages=True)
        await self.ops.sync_lobby(self.guild, {"role": "50"}, {"role": "50", "lobby": "80"})
        self.assertIs(self.lobby.overwrites_for(self.roles[50]).view_channel, False)
        self.assertIs(self.lobby.overwrites_for(self.roles[50]).send_messages, True)
        await self.ops.sync_lobby(self.guild, {"role": "50", "lobby": "80"}, {"role": "50", "lobby": None})
        self.assertIsNone(self.lobby.overwrites_for(self.roles[50]).view_channel)
        self.assertIs(self.lobby.overwrites_for(self.roles[50]).send_messages, True)

    async def test_lobby_puts_back_each_earlier_setting(self):
        for prior in (True, False, None):
            with self.subTest(prior=prior):
                self.lobby.overwrites = {50: discord.PermissionOverwrite(view_channel=prior)} if prior is not None else {}
                await self.ops.sync_lobby(self.guild, {"role": "50"}, {"role": "50", "lobby": "80"})
                self.assertIs(self.lobby.overwrites_for(self.roles[50]).view_channel, False)
                await self.ops.sync_lobby(self.guild, {"role": "50", "lobby": "80"}, {"role": "50"})
                self.assertIs(self.lobby.overwrites_for(self.roles[50]).view_channel, prior)

    async def test_lobby_without_a_record_is_left_alone(self):
        self.lobby.overwrites = {50: discord.PermissionOverwrite(view_channel=False)}
        await self.ops.sync_lobby(self.guild, {"role": "50", "lobby": "80"}, {"role": "50"})
        self.assertIs(self.lobby.overwrites_for(self.roles[50]).view_channel, False)
        self.lobby.set_permissions.assert_not_awaited()

    async def test_only_the_owner_changes_extra_roles_or_the_lobby(self):
        staff = NS(id=43, guild=self.guild, roles=[], guild_permissions=discord.Permissions(administrator=True))
        for patch_value in ({"extra": ["60"]}, {"lobby": "80"}):
            with self.subTest(patch_value), self.assertRaisesRegex(UsageError, "server owner"):
                await self.ops.configure(self.guild, staff, "verification", patch_value)
        owner = NS(id=42, guild=self.guild, guild_permissions=discord.Permissions.all())
        await self.ops.configure(self.guild, owner, "verification", {"extra": ["60"]})
        self.assertEqual(self.ops.config(self.guild)["verification"]["extra"], ["60"])
        with self.assertRaisesRegex(UsageError, "powerful"):
            await self.ops.configure(self.guild, owner, "verification", {"extra": ["61"]})


class SourceRules(unittest.TestCase):
    def test_no_ip_handling_in_verification_code(self):
        for path in ("security/web_verification.py", "security/web_verification_store.py", "security/verification_access.py",
                     "dashboard/verify_web.py", "web/verify-worker/worker.mjs"):
            text = Path(path).read_text(encoding="utf-8")
            for banned in ("dashboard_peer", "X-Actualic-Client-IP", "CF-Connecting-IP", "remoteip\"", "console.log"):
                self.assertNotIn(banned, text, (path, banned))


if __name__ == "__main__":
    unittest.main()
