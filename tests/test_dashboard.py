import json
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from zipfile import ZipFile

from aiohttp import web
from community.privacy import erase_profile
from community.retention import expire_activity
from dashboard.server import ASSETS, Dashboard
from database import cases
from database.configuration import Configuration
from database.storage import _connection, load_json, update_record
from management.export import source_export


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_migration_preserves_numbers_and_isolation(self):
        path = self.root / "data.json"
        record = {"case_id": 7, "reason": "fixture"}
        update_record(
            path, "guild_cases", lambda _: {"1": {"3": [record]}, "2": {"3": [record]}}
        )
        self.assertEqual(cases.read(self.root, 1, 3), [record])
        self.assertEqual(cases.append(self.root, 2, 3, {})["case_id"], 8)
        self.assertEqual(len(cases.read(self.root, 1)), 1)
        self.assertNotIn("guild_cases", load_json(path))

    def test_failed_migration_keeps_original(self):
        path = self.root / "data.json"
        update_record(path, "guild_cases", lambda _: {"1": {"3": [{}]}})
        with self.assertRaises(KeyError):
            cases.read(self.root, 1)
        self.assertIn("guild_cases", load_json(path))

    def test_invalidated_settings_are_read_again_from_storage(self):
        path = self.root / "community_settings.json"
        a = Configuration(path)
        self.assertIs(a, Configuration(path))
        a.patch(1, {"prefix": "!"})
        update_record(path, 1, lambda _: {"prefix": "."})
        a.invalidate()
        self.assertEqual(a.data["1"]["prefix"], ".")

    def test_profile_and_retention_isolation(self):
        with _connection(self.root) as db:
            db.execute(
                "CREATE TABLE activity(guild INTEGER,member INTEGER,last INTEGER)"
            )
            db.executemany(
                "INSERT INTO activity VALUES(?,?,?)",
                [(1, 8, 0), (2, 8, 0), (1, 9, 90000)],
            )
        expire_activity(self.root, [(1, 1), (2, 0)], 100000)
        path = self.root / ".lastfm_sessions.json"
        for uid in (8, 9):
            update_record(path, uid, lambda _: {"protected_key": "fixture"})
        erase_profile(self.root, 8)
        self.assertEqual(set(load_json(path)), {"9"})
        with _connection(self.root) as db:
            self.assertEqual(
                db.execute("SELECT guild,member FROM activity").fetchall(), [(1, 9)]
            )

    def test_export_ignores_unlisted_files(self):
        root = self.root / "project"
        manifest = (
            Path(__file__).resolve().parents[1] / "management/source-manifest.txt"
        )
        names = manifest.read_text().splitlines() + ["management/source-manifest.txt"]
        for name in names + [
            "config/.env",
            "runtime/database.sqlite3",
            "core/accidental.py",
        ]:
            file = root / name
            file.parent.mkdir(exist_ok=True, parents=True)
            file.write_text("fixture")
        (root / "management/source-manifest.txt").write_text("\n".join(names), encoding="utf-8")
        (root / "config/release_notes.json").write_text(
            '{"version":"2026.12.06.1-dev","source_commit":"' + "a" * 40 + '"}', encoding="utf-8"
        )
        with ZipFile(source_export(root)) as archive:
            import json
            self.assertEqual(set(archive.namelist()), set(names) | {"source-export.json"})
            metadata = json.loads(archive.read("source-export.json"))
            self.assertEqual((metadata["version"], metadata["commit"]), ("2026.12.06.1-dev", "a" * 40))
            self.assertTrue(metadata["exported_at"].endswith("+00:00"))
            self.assertFalse(any("\\" in info.filename for info in archive.infolist()))
            self.assertIsNone(archive.testzip())
            self.assertTrue(
                all("runtime/" not in name and ".env" not in name for name in names)
            )
        (root / "management/source-manifest.txt").write_text("config/.env\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            source_export(root)

    def test_the_server_accepts_every_shipped_file_type(self):
        manifest = Path(__file__).resolve().parents[1] / "management/source-manifest.txt"
        folders = {"tests", "management", "dashboard", "moderation", "core", "security", "community", "utilities", "database",
                   "lastfm", "scripts", "release notes"}
        types = {".py", ".json", ".js", ".html", ".css", ".txt", ".md", ".bat", ".ps1"}
        refused = [name for name in manifest.read_text(encoding="utf-8-sig").splitlines()
                   if name.split("/")[0] in folders and Path(name).suffix not in types]
        self.assertEqual(refused, [])

    def test_the_server_accepts_the_size_of_every_shipped_file(self):
        root = Path(__file__).resolve().parents[1]
        names = (root / "management/source-manifest.txt").read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual([name for name in names if (root / name).is_file() and (root / name).stat().st_size > 2_000_000], [])

    def test_manual_backup_refreshes_same_day(self):
        import sqlite3
        from contextlib import closing
        from datetime import date
        from database.database_backups import backup

        path = self.root / "community_settings.json"
        update_record(path, 1, lambda _: {"prefix": "."})
        first = backup(self.root, date.today(), manual=True)
        update_record(path, 1, lambda _: {"prefix": "!"})
        second = backup(self.root, date.today(), manual=True)
        self.assertNotEqual(first, second)
        with closing(sqlite3.connect(second)) as db:
            record = db.execute(
                "SELECT value FROM state WHERE record_key='1'"
            ).fetchone()
        self.assertEqual(json.loads(record[0]), {"prefix": "!"})


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = Mock()
        self.guild = NS(id=11, owner_id=42, name="Mine", unavailable=False)
        self.bot.guilds = [self.guild, NS(id=12, owner_id=43)]
        self.site = Dashboard(self.bot, "http://127.0.0.1:8765")
        self.site.sessions["session"] = (monotonic() + 60, 42, "csrf")
        self.req = NS(query={}, 
            cookies={"actualic": "session"},
            method="GET",
            path="/api/servers",
            headers={},
        )

    async def test_dashboard_lists_only_servers_the_person_owns(self):
        response = await self.site.api(self.req)
        self.assertEqual(
            json.loads(response.text)["servers"], [{"id": "11", "name": "Mine"}]
        )

    async def test_cross_guild_and_expiry(self):
        self.req.path = "/api/guild/12"
        self.req.match_info = {"gid": "12"}
        self.bot.get_guild.return_value = NS(unavailable=False, owner_id=43)
        with self.assertRaises(web.HTTPForbidden):
            await self.site.api(self.req)
        self.site.sessions.clear()
        with self.assertRaises(web.HTTPUnauthorized):
            await self.site.api(self.req)

    async def test_logout_needs_the_matching_csrf_token(self):
        self.req.method, self.req.path = "POST", "/api/logout"
        with self.assertRaises(web.HTTPForbidden):
            await self.site.api(self.req)
        self.assertIn("session", self.site.sessions)
        self.req.headers = {"Origin": self.site.origin, "X-CSRF": "csrf"}
        await self.site.api(self.req)
        self.assertFalse(self.site.sessions)

    async def test_sign_in_callback_rejects_an_unknown_state(self):
        self.req.query = {"state": "invalid"}
        with self.assertRaises(web.HTTPForbidden):
            await self.site.callback(self.req)

    async def test_command_executes_discord_converter_and_commits_settings(self):
        import discord
        from discord.ext import commands
        from unittest.mock import AsyncMock
        from community.settings import install
        from core.command_ui import ActualicContext

        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            install(bot, Path(tmp))
            site = Dashboard(bot, self.site.origin)
            site.sessions = self.site.sessions
            guild = Mock()
            guild.id, guild.owner_id, guild.unavailable = 11, 42, False
            channel = Mock(spec=discord.TextChannel)
            channel.id, channel.guild = 100, guild
            guild.get_channel.return_value = channel
            member = Mock()
            member.id, member.name, member.guild = 42, "Owner", guild
            guild.fetch_member = AsyncMock(return_value=member)
            bot.feature_state = NS(data={})
            bot._connection.user = NS(id=17)
            self.req.path, self.req.method = "/api/guild/11", "POST"
            self.req.match_info = {"gid": "11"}
            self.req.headers = {"Origin": site.origin, "X-CSRF": "csrf"}
            self.req.json = AsyncMock(
                return_value={"command": "prefix", "arguments": "!", "channel": "100"}
            )
            with patch.object(bot, "is_ready", return_value=True), patch.object(
                bot, "get_guild", return_value=guild
            ), patch.object(ActualicContext, "send", new_callable=AsyncMock):
                await site.api(self.req)
            self.assertEqual(bot.community.config(11)["prefix"], "!")
            self.assertEqual(bot.community.config(12), {})

    async def test_command_from_departed_owner_is_forbidden(self):
        import discord
        from discord.ext import commands
        from unittest.mock import AsyncMock
        from community.settings import install

        bot = commands.Bot(command_prefix=".", intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            install(bot, Path(tmp))
            site = Dashboard(bot, self.site.origin)
            site.sessions = self.site.sessions
            guild = Mock()
            guild.id, guild.owner_id, guild.unavailable = 11, 42, False
            channel = Mock(spec=discord.TextChannel)
            channel.id, channel.guild = 100, guild
            guild.get_channel.return_value = channel
            guild.fetch_member = AsyncMock(
                side_effect=discord.NotFound(NS(status=404, reason="Not Found"), "")
            )
            bot.feature_state = NS(data={})
            self.req.path, self.req.method = "/api/guild/11", "POST"
            self.req.match_info = {"gid": "11"}
            self.req.headers = {"Origin": site.origin, "X-CSRF": "csrf"}
            self.req.json = AsyncMock(
                return_value={"command": "prefix", "arguments": "!", "channel": "100"}
            )
            with patch.object(bot, "is_ready", return_value=True), patch.object(
                bot, "get_guild", return_value=guild
            ), self.assertRaises(web.HTTPForbidden):
                await site.api(self.req)
            self.assertEqual(bot.community.config(11), {})

    async def test_login_callback_exchanges_code_once(self):
        import os
        from unittest.mock import MagicMock, AsyncMock

        self.req.remote = "127.0.0.1"
        self.bot.application_id = 123
        login = await self.site.login(self.req)
        state = login.cookies["actualic_login"].value
        self.req.query = {"state": state, "code": "fixture"}
        self.req.cookies["actualic_login"] = state
        http = MagicMock()
        for method, payload in [
            (http.post, {"access_token": "fixture"}),
            (http.get, {"id": "42"}),
        ]:
            method.return_value.__aenter__.return_value = NS(
                status=200, json=AsyncMock(return_value=payload)
            )
        with patch.dict(os.environ, ACTUALIC_DASHBOARD_SECRET="fixture"), patch(
            "dashboard.server.aiohttp.ClientSession"
        ) as client:
            client.return_value.__aenter__.return_value = http
            response = await self.site.callback(self.req)
            self.assertTrue(response.cookies["actualic"]["httponly"])
            self.assertEqual(
                self.site.sessions[response.cookies["actualic"].value][1], 42
            )
            with self.assertRaises(web.HTTPForbidden):
                await self.site.callback(self.req)

    async def test_login_callback_explains_invalid_provider_response_without_reusing_state(self):
        import os
        from unittest.mock import AsyncMock, MagicMock

        self.req.remote = "127.0.0.1"
        self.bot.application_id = 123
        login = await self.site.login(self.req)
        state = login.cookies["actualic_login"].value
        self.req.query = {"state": state, "code": "private-fixture"}
        self.req.cookies["actualic_login"] = state
        sessions_before = dict(self.site.sessions)
        http = MagicMock()
        http.post.return_value.__aenter__.return_value = NS(status=200, json=AsyncMock(return_value={}))
        with patch.dict(os.environ, ACTUALIC_DASHBOARD_SECRET="fixture"), patch("dashboard.auth.aiohttp.ClientSession") as client:
            client.return_value.__aenter__.return_value = http
            with self.assertRaises(web.HTTPServiceUnavailable) as error:
                await self.site.callback(self.req)
            self.assertIn("try again", error.exception.text)
            self.assertNotIn("private-fixture", error.exception.text)
            self.assertEqual(self.site.sessions, sessions_before)
            with self.assertRaises(web.HTTPForbidden):
                await self.site.callback(self.req)


class DashboardScriptTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("node"), "Node.js not installed")
    def test_member_summary_handles_missing_discord_member_count(self):
        import re
        import subprocess

        source = (Path(__file__).resolve().parents[1] / "dashboard/app.js").read_text(encoding="utf-8")
        helper = re.search(r"^const memberSummary = .*;$", source, re.M)
        self.assertIsNotNone(helper, "memberSummary helper missing from app.js")
        script = helper.group(0) + "\nprocess.stdout.write(JSON.stringify([null, undefined, 1234].map(memberSummary)));"
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        unavailable, missing, count = json.loads(result.stdout)
        self.assertEqual((unavailable, missing), ("Member count unavailable",) * 2)
        self.assertTrue(count.startswith("1") and count.endswith(" members"))


    @unittest.skipUnless(__import__("shutil").which("node"), "Node.js not installed")
    def test_a_failed_request_for_an_old_server_cannot_replace_the_new_status(self):
        import subprocess

        source = (Path(__file__).resolve().parents[1] / "dashboard/app.js").read_text(encoding="utf-8")
        load = source[source.index("async function load()"):source.index("function showStats(")]
        script = """
const assert = require("node:assert/strict");
const nodes = new Map();
const el = id => {
  if (!nodes.has(id)) nodes.set(id, {dataset: {}, replaceChildren() {}});
  return nodes.get(id);
};
let generation = 0, overviewFailed = false, page = "Overview", data, message;
const note = text => { message = text; };
const options = () => {};
const showStats = () => {};
const renderNavigation = () => {};
const renderCases = () => {};
const renderActivity = () => {};
const renderGlance = () => {};
const remember = () => null;
const pageInAddress = () => undefined;
const selectPage = () => {};
const document = {dispatchEvent() {}};
let rejectOld;
const api = route => route.endsWith("/old")
    ? new Promise((_, reject) => { rejectOld = reject; })
    : Promise.resolve({name: "New server", channels: []});
""" + load + """
(async () => {
  el("server").value = "old";
  const pending = load().catch(error => note(error.message));
  el("server").value = "new";
  await load();
  rejectOld(Error("old server offline"));
  await pending;
  assert.equal(el("workspace").dataset.guild, "new");
  assert.equal(el("name").textContent, "New server");
  assert.equal(message, "");
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)


class ListenerTests(unittest.IsolatedAsyncioTestCase):
    async def test_loopback_assets_login_and_denied_api(self):
        import os
        import aiohttp
        from dashboard.server import start_dashboard

        tcp = web.TCPSite
        with patch.dict(
            os.environ,
            ACTUALIC_DASHBOARD_SECRET="fixture",
            ACTUALIC_DASHBOARD_ORIGIN="http://127.0.0.1:8765",
        ), patch(
            "dashboard.server.web.TCPSite",
            side_effect=lambda runner, host, port: tcp(runner, host, 0),
        ):
            runner = await start_dashboard(NS(application_id=123))
        self.addAsyncCleanup(runner.cleanup)
        base = f"http://127.0.0.1:{runner.addresses[0][1]}"
        async with aiohttp.ClientSession(headers={"Host": "127.0.0.1:8765"}) as http:
            for path in (
                "/", "/fields.js", "/app.js", "/style.css", "/theme.js", "/favicon.ico",
                "/brand/tokens.css", "/brand/logo.js", "/brand/assets/actualic-logo-layers-dark.png",
            ):
                async with http.get(base + path) as response:
                    self.assertEqual(response.status, 200, path)
                    self.assertEqual(
                        response.headers["Content-Security-Policy"],
                        "default-src 'self'; img-src 'self' https://cdn.discordapp.com "
                        "https://media.discordapp.net; object-src 'none'; frame-ancestors 'none'; "
                        "base-uri 'none'; form-action 'self'",
                    )
                    self.assertEqual(response.headers["X-Frame-Options"], "DENY")
                    self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                    self.assertEqual(response.headers["Cross-Origin-Opener-Policy"], "same-origin")
                    self.assertIn("camera=()", response.headers["Permissions-Policy"])
                    self.assertNotIn("Strict-Transport-Security", response.headers)
            async with http.get(base + "/") as response:
                page = await response.text()
            import re
            from dashboard.server import ASSETS
            refs = re.findall(r'<(?:link|script|img)\b[^>]*?\b(?:src|href)="(/[^"]*)"', page)
            self.assertIn("/brand/tokens.css", refs)
            for ref in refs:
                self.assertIn(ref, ASSETS)
            for path in ("/brand/", "/brand/README.md", "/brand/../server.py", "/web/brand/tokens.css"):
                async with http.get(base + path) as response:
                    self.assertEqual(response.status, 404, path)
            async with http.get(base + "/api/servers") as response:
                self.assertEqual(response.status, 401)
            async with http.get(base + "/login", allow_redirects=False) as response:
                self.assertEqual(response.status, 302)
                self.assertTrue(
                    response.headers["Location"].startswith(
                        "https://discord.com/oauth2/authorize?"
                    )
                )


class CloudDashboardTests(unittest.IsolatedAsyncioTestCase):
    ORIGIN = "https://actualic-dashboard-dev.example.test"
    EDGE = {"Host": "actualic-dashboard-dev.example.test", "X-Actualic-Edge-Key": "a" * 43,
            "X-Actualic-Client-IP": "192.0.2.3"}

    async def edge_dashboard(self):
        import os

        import aiohttp
        from dashboard.server import start_dashboard

        import discord

        async def not_there(_):
            raise discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Member")

        bot = NS(application_id=123, guilds=[NS(id=11, owner_id=42, name="Mine", unavailable=False)],
                 is_ready=lambda: True, get_guild=lambda _: NS(id=12, owner_id=9, unavailable=False,
                                                                       get_member=lambda _: None, fetch_member=not_there))
        http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        self.addAsyncCleanup(http.close)
        bind = web.TCPSite
        settings = patch.dict(os.environ, ACTUALIC_DASHBOARD_SECRET="fixture", ACTUALIC_DASHBOARD_CLOUD_ORIGIN=self.ORIGIN,
                              ACTUALIC_DASHBOARD_CLOUD_KEY=self.EDGE["X-Actualic-Edge-Key"])
        settings.start()
        self.addCleanup(settings.stop)
        with patch("dashboard.server.web.TCPSite", side_effect=lambda runner, host, _: bind(runner, host, 0)):
            runner = await start_dashboard(bot)
        self.addAsyncCleanup(runner.cleanup)
        return http, "http://127.0.0.1:" + str(runner.addresses[0][1])

    async def begin_login(self, http, base, query=""):
        from urllib.parse import parse_qs, urlsplit

        async with http.get(base + "/login" + query, headers=self.EDGE, allow_redirects=False) as login:
            self.assertEqual(login.status, 302)
            query = parse_qs(urlsplit(login.headers["Location"]).query)
            self.assertEqual(query["redirect_uri"], [self.ORIGIN + "/callback"])
            return base + "/callback?code=synthetic&state=" + query["state"][0], login.cookies["actualic_login"]

    def discord_accepts_sign_in(self):
        from unittest.mock import AsyncMock, MagicMock

        discord_http = MagicMock()
        discord_http.post.return_value.__aenter__.return_value = NS(
            status=200, json=AsyncMock(return_value={"access_token": "synthetic"}))
        discord_http.get.return_value.__aenter__.return_value = NS(
            status=200, json=AsyncMock(return_value={"id": "42"}))
        client = patch("dashboard.auth.aiohttp.ClientSession")
        client.start().return_value.__aenter__.return_value = discord_http
        self.addCleanup(client.stop)

    async def test_cloud_sign_in_needs_the_edge_key_and_its_own_cookie_and_works_once(self):
        http, base = await self.edge_dashboard()
        async with http.get(base + "/", headers={"Host": self.EDGE["Host"]}) as refused:
            self.assertEqual(refused.status, 403)
        callback, state_cookie = await self.begin_login(http, base)
        self.assertTrue(state_cookie["secure"] and state_cookie["httponly"])
        self.assertEqual(state_cookie["samesite"], "Lax")
        self.discord_accepts_sign_in()
        async with http.get(callback, headers=self.EDGE, allow_redirects=False) as refused:
            self.assertEqual(refused.status, 403)
        signed = {**self.EDGE, "Cookie": "actualic_login=" + state_cookie.value}
        async with http.get(callback, headers=signed, allow_redirects=False) as success:
            self.assertEqual(success.status, 302)
            cookie = success.cookies["actualic"]
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual(cookie["samesite"], "Lax")
        async with http.get(callback, headers=signed, allow_redirects=False) as replay:
            self.assertEqual(replay.status, 403)

    async def test_signing_in_from_a_song_link_returns_to_that_song_only(self):
        http, base = await self.edge_dashboard()
        self.discord_accepts_sign_in()
        song = "/#song=123456789012345678"
        for query, ends in (("?song=123456789012345678", song), ("", "/"), ("?song=//evil.example", "/"),
                            ("?song=123456789012345678%0d%0aX:1", "/"), ("?song=12", "/")):
            callback, state_cookie = await self.begin_login(http, base, query)
            signed = {**self.EDGE, "Cookie": "actualic_login=" + state_cookie.value}
            async with http.get(callback, headers=signed, allow_redirects=False) as success:
                self.assertEqual((success.status, success.headers["Location"]), (302, ends))

    async def test_cloud_session_only_works_on_its_own_address_and_ends_at_logout(self):
        http, base = await self.edge_dashboard()
        origin, loopback = self.ORIGIN, "127.0.0.1:8765"
        callback, state_cookie = await self.begin_login(http, base)
        self.discord_accepts_sign_in()
        signed = {**self.EDGE, "Cookie": "actualic_login=" + state_cookie.value}
        async with http.get(callback, headers=signed, allow_redirects=False) as success:
            session = {"Cookie": "actualic=" + success.cookies["actualic"].value}
        async with http.get(base + "/api/servers", headers={**session, "Host":loopback}) as unrelated:
            self.assertEqual(unrelated.status, 401)
        headers = {**self.EDGE, **session}
        async with http.get(base + "/api/servers", headers=headers) as owned:
            payload = await owned.json()
            self.assertEqual([row["id"] for row in payload["servers"]], ["11"])
        async with http.get(base + "/api/tools/12?page=player", headers=headers) as outside:
            self.assertEqual(outside.status, 403)
        csrf = {"X-CSRF":payload["csrf"]}
        async with http.post(base + "/api/logout", headers={**headers, **csrf, "Origin":base}) as wrong:
            self.assertEqual(wrong.status, 403)
        async with http.post(base + "/api/logout", headers={**headers, "Origin":origin}) as missing:
            self.assertEqual(missing.status, 403)
        async with http.post(base + "/api/logout", headers={**headers, **csrf, "Origin":origin}) as correct:
            self.assertEqual(correct.status, 200)
        async with http.get(base + "/api/servers", headers=headers) as revoked:
            self.assertEqual(revoked.status, 401)


class SnipePolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_opt_in_exclusions_disable_and_guild_departure(self):
        import bot as actualic

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp, patch.object(
            actualic.bot.snipes, "file", Path(tmp) / "snipe_settings.json"
        ), patch.dict(
            actualic.bot.snipes.disabled, {}, clear=True
        ), patch.dict(
            actualic.bot.snipes.messages, {}, clear=True
        ), patch.object(
            actualic.bot.community, "config", return_value={"snipe_exclusions": [12]}
        ):
            self.assertTrue(actualic.bot.snipes.blocked(1, 11))
            await actualic.bot.write_snipe_policy(1, False)
            self.assertFalse(actualic.bot.snipes.blocked(1, 11))
            self.assertTrue(actualic.bot.snipes.blocked(1, 12))
            self.assertTrue(actualic.bot.snipes.blocked(2, 11))
            actualic.bot.snipes.messages.update({11: {"guild_id": 1}, 21: {"guild_id": 2}})
            await actualic.bot.write_snipe_policy(1, True)
            self.assertEqual(set(actualic.bot.snipes.messages), {21})
            await actualic.bot.forget_snipe_policy(1)
            self.assertNotIn("1", load_json(actualic.bot.snipes.file))


class StickyPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_sticky_reloads_and_keeps_other_guild_settings(self):
        from types import SimpleNamespace as NS
        from unittest.mock import AsyncMock
        from community.settings import Community
        from moderation.sticky import StickyMessages

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            root = Path(tmp)
            community = Community(root)
            community.change(100, prefix="!")
            community.change(101, prefix=".")
            service = StickyMessages(community)
            await service.save(100, 500, {"message": "Sticky", "message_id": 10})
            reloaded = StickyMessages(Community(root))
            channel = NS(id=500, send=AsyncMock(return_value=NS(id=11)))
            await reloaded.repost(channel, 10)
            self.assertEqual(
                StickyMessages(Community(root)).records[500]["message_id"], 11
            )
            self.assertEqual(community.config(100)["prefix"], "!")
            self.assertEqual(community.config(101)["prefix"], ".")


class FollowUpTests(unittest.IsolatedAsyncioTestCase):
    async def test_nested_updates_preserve_other_entries(self):
        from community.settings import Community
        import asyncio

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            svc = Community(Path(tmp))
            await asyncio.gather(
                svc.change_entries(100, "panels", set_values={"1": {"kind": "ticket"}}),
                svc.change_entries(
                    100, "panels", set_values={"2": {"kind": "reaction"}}
                ),
            )
            await svc.change_entries(100, "panels", remove=("1",))
            self.assertEqual(svc.config(100)["panels"], {"2": {"kind": "reaction"}})

    async def test_replace_and_clear_delete_previous_messages(self):
        import discord
        from unittest.mock import AsyncMock
        from community.settings import Community
        from moderation.sticky import StickyMessages

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            svc = StickyMessages(Community(Path(tmp)))
            channel = Mock(spec=discord.TextChannel)
            channel.id, channel.guild = 5, NS(id=100)
            channel.send = AsyncMock(side_effect=[NS(id=20), NS(id=21)])
            delete = channel.get_partial_message.return_value.delete = AsyncMock()
            await svc.replace(channel, "First")
            await svc.replace(channel, "Second")
            channel.get_partial_message.assert_called_once_with(20)
            await svc.clear(channel)
            channel.get_partial_message.assert_called_with(21)
            self.assertEqual(delete.await_count, 2)
            self.assertNotIn(5, svc.records)

    def test_console_startup_error_is_visible_without_private_details(self):
        import logging
        from management.monitor import SafeEvents

        record = logging.LogRecord(
            "actualic.lifecycle",
            logging.WARNING,
            "",
            0,
            "Dashboard bind failed",
            ("private value",),
            None,
        )
        line = SafeEvents().format(record)
        self.assertIn("Dashboard bind failed", line)
        self.assertNotIn("private value", line)

    def test_trusted_usage_uses_active_prefix(self):
        from core.command_ui import usage_text

        self.assertEqual(
            usage_text(NS(clean_prefix="!"), "Run `.q status` or .help."),
            "Run `!q status` or !help.",
        )


class SavingScriptTests(unittest.TestCase):
    @unittest.skipUnless(__import__("shutil").which("node"), "Node.js not installed")
    def test_the_page_asks_before_saving_only_when_a_card_says_to(self):
        import subprocess
        from dashboard import settings

        source = (Path(__file__).resolve().parents[1] / "dashboard/fields.js").read_text(encoding="utf-8")
        ask = source[source.index("function questionFor("):source.index("function drawCard(")]
        warn = {key: card.warn for key, card in settings.BY_KEY.items()}
        tries = [["spam", {"mode": "off"}], ["voice-remove", {}], ["snipe", {"on": False}], ["snipe", {"on": True}],
                 ["saved-length", {"length": " OFF "}], ["saved-length", {"length": "7d"}]]
        script = ask + f"process.stdout.write(JSON.stringify({json.dumps(tries)}.map(([key, values]) => questionFor({json.dumps(warn)}[key], values))));"
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([bool(answer) for answer in json.loads(result.stdout)], [False, True, True, False, True, False])


class StaffPageTests(unittest.TestCase):
    def test_every_staff_setting_and_permission_has_a_plain_name(self):
        import re
        from security.operations import RECORDS
        from security.ops_policy import FIELDS, SCOPES

        source = (Path(__file__).resolve().parents[1] / "dashboard/staff.js").read_text(encoding="utf-8")

        def block(start):
            return source[source.index(start):].split("\n};" if start.startswith("const staff") else "\n  };", 1)[0]

        for name in FIELDS:
            self.assertRegex(block("const staffPages"), rf"\b{name}: \[")
        for name in SCOPES:
            self.assertRegex(block("const staffScopes"), rf'\b{name}: "')
        for name in RECORDS:
            self.assertRegex(block("const staffHistory"), rf'\b{name}: "')
        controls = block("  const controls = {")
        for section, fields in FIELDS.items():
            drawn = re.search(rf"^    {section}: \{{(.*?)(?=^    \w+: \{{|\Z)", controls, re.S | re.M)[1]
            for field in fields - {"posted", "server"}:
                with self.subTest(section=section, field=field):
                    self.assertRegex(drawn, rf"\b{field}: ")


class FrontEndRulesTests(unittest.TestCase):
    def test_pages_only_load_files_the_cloudflare_worker_forwards(self):
        forwarded = {"/app.js", "/fields.js", "/staff.js", "/tools.js", "/theme.js", "/style.css", "/favicon.ico"}
        self.assertEqual({path for path in ASSETS if path != "/" and not path.startswith("/brand/")}, forwarded)

    """The dashboard runs under a strict CSP; keep its pages and scripts inside it."""

    ROOT = Path(__file__).resolve().parents[1] / "dashboard"

    def test_page_has_no_inline_code_or_external_assets(self):
        import re

        page = (self.ROOT / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(page, r"<script(?![^>]*\bsrc=)[^>]*>")
        self.assertNotRegex(page, r"<style\b|\sstyle=|\son[a-z]+=")
        for ref in re.findall(r'<(?:link|script|img)\b[^>]*?\b(?:src|href)="([^"]*)"', page):
            self.assertTrue(ref.startswith("/") and not ref.startswith("//"), ref)
        self.assertIn('href="https://actualic.net/terms"', page)
        self.assertIn('href="https://actualic.net/privacy"', page)

    def test_scripts_build_the_page_without_parsing_markup(self):
        for script in sorted(self.ROOT.glob("*.js")):
            with self.subTest(script.name):
                self.assertNotRegex(
                    script.read_text(encoding="utf-8"),
                    r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\(|new Function",
                )

    def test_every_navigation_page_has_an_icon(self):
        import re
        from dashboard.server import ACTIONS

        script = (self.ROOT / "app.js").read_text(encoding="utf-8")
        icons = set(re.findall(r'^  "([^"]+)": \[\[', script, re.M))
        tools = re.search(r"^const tools = (\[[^\]]*\]);", script, re.M).group(1)
        pages = {"Overview", *json.loads(tools), *ACTIONS}
        self.assertEqual(pages - icons, set())

    def test_every_page_sits_in_one_menu_group(self):
        import re
        from dashboard.server import ACTIONS

        script = (self.ROOT / "app.js").read_text(encoding="utf-8")
        tools = json.loads(re.search(r"^const tools = (\[[^\]]*\]);", script, re.M).group(1))
        menu = re.search(r"^const navigation = \[(.*?)^\];", script, re.M | re.S).group(1)
        placed = [name for names in re.findall(r', (\[[^\]]*\])\]', menu) for name in json.loads(names)]
        self.assertEqual(sorted(placed), sorted({"Overview", *tools, *ACTIONS}))

    def test_the_logo_is_sized_without_stretching_its_artwork(self):
        import re

        style = (self.ROOT / "style.css").read_text(encoding="utf-8")
        rules = re.findall(r"\.(?:topbar|signin)__logo \{([^}]*)\}", style)
        self.assertEqual(len(rules), 4)
        for rule in rules:
            self.assertIn("--ac-logo-width", rule)
            self.assertNotRegex(rule, r"(?<![\w-])(?:height|width):")


class SettingCardTests(unittest.TestCase):
    def test_every_setting_saves_through_the_real_bots_commands(self):
        import subprocess
        import sys

        done = subprocess.run([sys.executable, "-B", "-m", "unittest", "tests.dashboard_checks"], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", cwd=Path(__file__).resolve().parents[1], timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-6000:])

    def test_a_card_only_accepts_values_its_fields_allow(self):
        from core.command_ui import UsageError
        from dashboard import settings

        spam, raid = settings.BY_KEY["spam"], settings.BY_KEY["raid"]
        self.assertEqual(settings.checked(spam, {"mode": "off", "length": "\x00", "extra": 1}), {"mode": "off"})
        for card, sent in ((spam, {}), (spam, []), (spam, {"mode": ["off"]}), (spam, {"mode": "timeout", "length": ""}),
                           (raid, {"mode": "alerts", "count": True, "seconds": 30}), (raid, {"mode": "alerts", "count": 101, "seconds": 30}),
                           (raid, {"mode": "alerts", "count": "8", "seconds": 30}), (settings.BY_KEY["alerts"], {"channel": "general"}),
                           (settings.BY_KEY["event-log"], {"on": True, "channel": "1" * 18, "events": ["ban", "everything"]}),
                           (settings.BY_KEY["prefix"], {"prefix": "x" * 9})):
            with self.subTest(card=card.key, sent=sent), self.assertRaises(UsageError):
                settings.checked(card, sent)

    def test_every_card_is_described_in_a_way_the_page_can_draw(self):
        from dashboard import settings
        from dashboard.server import ACTIONS

        self.assertEqual(len(settings.BY_KEY), len(settings.CARDS))
        for card in settings.CARDS:
            with self.subTest(card=card.key):
                self.assertIn(card.page, {*ACTIONS, "Insights"})
                keys = [field.key for field in card.fields]
                self.assertEqual(len(set(keys)), len(keys))
                for index, field in enumerate(card.fields):
                    self.assertIn(field.kind, settings.KINDS)
                    self.assertEqual(bool(field.options), field.kind in {"choice", "checks"})
                    if field.when:
                        self.assertIn(field.when[0], keys[:index])
                    if field.kind == "number":
                        self.assertGreater(field.high, field.low)
                for named in (card.discord if isinstance(card.discord, tuple) else (), card.warn if len(card.warn) == 3 else ()):
                    self.assertTrue(not named or named[0] in keys)
