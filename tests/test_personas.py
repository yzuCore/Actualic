import asyncio
import unittest
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from PIL import Image

from community import personas as ps
from community.persona_art import AVATAR, BANNER, render
from core.command_ui import UsageError


class Community:
    def __init__(self):
        self.data = {}

    def config(self, guild_id):
        return self.data.setdefault(guild_id, {})

    def change(self, guild_id, **updates):
        self.data.setdefault(guild_id, {}).update(updates)


def http_error(status, text="error"):
    return discord.HTTPException(NS(status=status, reason=text), {"message": text, "code": 0})


class PersonaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(community=Community(), http=NS(edit_my_member=AsyncMock()))
        self.cog = ps.Personas(self.bot)
        self.me = NS(nick="Custom name", guild_permissions=discord.Permissions(change_nickname=True), edit=AsyncMock())
        self.owner = NS(id=1)
        self.guild = NS(id=10, owner_id=1, me=self.me, get_member=lambda uid: NS(id=uid),
                        fetch_member=AsyncMock(side_effect=lambda uid: NS(id=uid)))

    async def test_owner_sets_and_resets_a_persona_restoring_the_old_nickname(self):
        name, notes = await self.cog.apply(self.guild, 1, "Cute")
        self.assertEqual((name, notes), ("cute", []))
        sent = self.me.edit.await_args.kwargs
        self.assertEqual(sent["nick"], "actualic ♡")
        self.assertIsNone(sent["bio"])
        self.assertTrue(sent["avatar"].startswith(b"\x89PNG") and sent["banner"].startswith(b"\x89PNG"))
        self.assertEqual(self.bot.community.config(10)["persona"]["previous_nick"], "Custom name")
        self.cog.recent.clear()
        self.me.nick = "actualic ♡"
        await self.cog.apply(self.guild, 1, "dark")
        self.assertEqual(self.bot.community.config(10)["persona"]["previous_nick"], "Custom name")
        self.cog.recent.clear()
        await self.cog.apply(self.guild, 1, "reset")
        sent = self.me.edit.await_args.kwargs
        self.assertEqual((sent["avatar"], sent["banner"], sent["bio"], sent["nick"]), (None, None, None, "Custom name"))
        self.assertEqual(self.bot.community.config(10)["persona"], {})

    async def test_an_invite_back_puts_the_same_look_on_again(self):
        self.assertTrue(await self.cog.restore(self.guild))
        self.me.edit.assert_not_awaited()
        saved = self.bot.community.config(10)["persona"] = {
            "name": "cute", "by": 1, "previous_nick": "Mine", "styled": True, "seasonal": True, "base": "cute"}
        self.me.nick = None
        self.assertTrue(await self.cog.restore(self.guild))
        self.assertEqual(self.me.edit.await_args.kwargs["nick"], "actualic ♡")
        after = self.bot.community.config(10)["persona"]
        self.assertEqual({key: after[key] for key in saved}, saved)
        self.me.edit.side_effect = http_error(429)
        self.assertFalse(await self.cog.restore(self.guild))
        self.assertEqual(self.bot.community.config(10)["persona"], after)

    async def test_only_the_owner_can_change_it_and_wrong_names_are_refused(self):
        with self.assertRaisesRegex(Exception, "server owner"):
            await self.cog.apply(self.guild, 2, "cute")
        await self.cog.apply(self.guild, 1, "cute")
        with self.assertRaisesRegex(UsageError, "already using"):
            await self.cog.apply(self.guild, 1, "cute")
        with self.assertRaisesRegex(UsageError, "Choose"):
            await self.cog.apply(self.guild, 1, "evil")
        self.me.edit.assert_awaited_once()

    async def test_looks_can_be_tried_in_a_row_up_to_the_limit(self):
        with patch.object(ps.time, "monotonic", return_value=1000.0) as clock:
            for number, name in enumerate(("cute", "dark", "cute", "dark", "cute")):
                clock.return_value = 1000.0 + 20 * number
                await self.cog.apply(self.guild, 1, name)
            with self.assertRaisesRegex(UsageError, r"5 times every 5 minutes\. Try again in 4 minutes\."):
                await self.cog.apply(self.guild, 1, "dark")
            self.assertEqual(self.me.edit.await_count, 5)
            self.assertEqual(self.cog.wait_left(99), 0)
            clock.return_value = 1301.0
            await self.cog.apply(self.guild, 1, "dark")
            self.assertGreater(self.cog.wait_left(10), 0)
        self.assertEqual(self.me.edit.await_count, 6)

    async def test_failed_changes_count_towards_the_limit_too(self):
        self.me.edit.side_effect = http_error(429)
        for _ in range(5):
            with self.assertRaisesRegex(UsageError, "limiting"):
                await self.cog.apply(self.guild, 1, "cute")
        with self.assertRaisesRegex(UsageError, "Try again in"):
            await self.cog.apply(self.guild, 1, "cute")
        self.assertEqual(self.me.edit.await_count, 5)

    async def test_ownership_is_rechecked_after_waiting_for_the_upload(self):
        await self.cog.upload.acquire()

        async def transfer():
            self.guild.owner_id = 99
            self.cog.upload.release()

        task = asyncio.create_task(self.cog.apply(self.guild, 1, "y2k"))
        await asyncio.sleep(0.3)
        await transfer()
        with self.assertRaisesRegex(UsageError, "server owner"):
            await task
        self.me.edit.assert_not_awaited()
        self.assertEqual(self.bot.community.config(10), {})

    async def test_banner_rejection_still_sets_the_rest(self):
        self.me.edit.side_effect = [http_error(400, "Invalid banner"), None]
        name, notes = await self.cog.apply(self.guild, 1, "dark")
        self.assertIn("banner", notes[0])
        self.assertNotIn("banner", self.me.edit.await_args.kwargs)
        self.assertEqual(self.bot.community.config(10)["persona"]["name"], "dark")

    async def test_failures_are_explained_and_nothing_is_saved(self):
        for error, text in ((http_error(429), "limiting"), (discord.Forbidden(NS(status=403, reason="x"), "no"), "didn’t let")):
            self.cog.recent.clear()
            self.me.edit.side_effect = error
            with self.assertRaisesRegex(UsageError, text):
                await self.cog.apply(self.guild, 1, "cute")
        self.assertEqual(self.bot.community.config(10), {})

    async def test_without_change_nickname_the_name_is_left_alone(self):
        self.me.guild_permissions = discord.Permissions.none()
        _, notes = await self.cog.apply(self.guild, 1, "y2k")
        self.assertNotIn("nick", self.me.edit.await_args.kwargs)
        self.assertIn("Change Nickname", notes[0])

    def test_wait_time_is_written_in_seconds_or_rounded_up_minutes(self):
        self.assertEqual([ps.wait_text(n) for n in (1, 30, 60, 61, 300)],
                         ["1 second", "30 seconds", "1 minute", "2 minutes", "5 minutes"])

    def test_artwork_is_discord_sized_and_small(self):
        for name in ("cute", "dark", "y2k"):
            avatar, banner = render(name)
            self.assertEqual(Image.open(BytesIO(avatar)).size, (AVATAR, AVATAR))
            self.assertEqual(Image.open(BytesIO(banner)).size, BANNER)
            self.assertLess(len(avatar) + len(banner), 1_000_000)
        for persona in ps.PERSONAS.values():
            self.assertNotIn("bio", persona)
            self.assertLessEqual(len(persona.get("nick") or ""), 32)

    async def test_owner_gate_is_registered_and_preview_does_not_apply(self):
        from core.command_input import OWNER_SETTINGS

        self.assertIn("persona", OWNER_SETTINGS)
        ctx = NS(guild=self.guild, author=self.owner, send=AsyncMock())
        with patch.object(ps.Personas, "apply", AsyncMock()) as apply:
            await ps.Personas.preview.callback(self.cog, ctx, name="dark")
        apply.assert_not_awaited()
        self.assertEqual(ctx.send.await_args.kwargs["file"].filename, "persona.png")


if __name__ == "__main__":
    unittest.main()


class PersonaCooldownTests(unittest.TestCase):
    def test_five_minutes_in_production_and_thirty_seconds_on_the_beta_bot(self):
        from types import SimpleNamespace
        from community import personas

        production = personas.Personas.__new__(personas.Personas)
        production.bot = SimpleNamespace(application_id=1547018483940982844)
        beta = personas.Personas.__new__(personas.Personas)
        beta.bot = SimpleNamespace(application_id=personas.DEVELOPMENT_APP)
        self.assertEqual(production.cooldown(), 300)
        self.assertEqual(beta.cooldown(), 30)


class SeasonalPersonaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from datetime import date

        self.date = date
        self.bot = NS(community=Community(), application_id=1547018483940982844, guilds=[],
                      http=NS(edit_my_member=AsyncMock()))
        self.cog = ps.Personas(self.bot)
        self.me = NS(nick=None, guild_permissions=discord.Permissions(change_nickname=True), edit=AsyncMock())
        self.guild = NS(id=10, owner_id=1, me=self.me, get_member=lambda uid: NS(id=uid),
                        fetch_member=AsyncMock(side_effect=lambda uid: NS(id=uid)))
        self.bot.guilds.append(self.guild)

    def on(self, day):
        real = ps.datetime

        class Fixed(real):
            @classmethod
            def now(cls, tz=None):
                return real(day.year, day.month, day.day, 12, tzinfo=tz)

        return patch.object(ps, "datetime", Fixed)

    def test_each_seasonal_persona_starts_and_ends_on_the_right_day(self):
        d = self.date
        self.assertEqual(ps.season_on(d(2026, 12, 25)), ("christmas", "christmas-2026"))
        self.assertEqual(ps.season_on(d(2026, 12, 31)), ("newyear", "newyear-2026"))
        self.assertEqual(ps.season_on(d(2027, 1, 1)), ("newyear", "newyear-2026"))
        self.assertEqual(ps.season_on(d(2027, 4, 1)), ("aprilfools", "aprilfools-2027"))
        self.assertEqual(ps.season_on(d(2026, 10, 31)), ("halloween", "halloween-2026"))
        for day in (d(2026, 11, 15), d(2027, 1, 2), d(2027, 4, 2), d(2026, 12, 27)):
            self.assertEqual(ps.season_on(day), (None, None))

    def test_seasonal_art_is_discord_sized(self):
        for name in ps.SEASONS:
            avatar, banner = render(name)
            self.assertEqual(Image.open(BytesIO(avatar)).size, (AVATAR, AVATAR))
            self.assertEqual(Image.open(BytesIO(banner)).size, BANNER)
            self.assertLess(len(avatar) + len(banner), 1_000_000)

    def test_now_playing_is_beta_only(self):
        with self.assertRaisesRegex(UsageError, "Choose"):
            ps.lookup("nowplaying")
        self.assertNotIn("nowplaying", ps.available(False))
        self.assertEqual(ps.lookup("np", beta=True), "nowplaying")

    async def seasonal(self, setting):
        ctx = NS(guild=self.guild, author=NS(id=1), send=AsyncMock(), clean_prefix=".")
        await ps.Personas.seasonal.callback(self.cog, ctx, setting)
        return ctx.send.await_args.kwargs["embed"].description

    async def test_seasonal_mode_is_off_by_default_and_switches_in_and_back(self):
        with self.on(self.date(2026, 12, 10)):
            await self.cog.rotate.coro(self.cog)
        self.me.edit.assert_not_awaited()
        await self.cog.apply(self.guild, 1, "cute")
        await self.seasonal("on")
        with self.on(self.date(2026, 12, 10)):
            await self.cog.rotate.coro(self.cog)
        self.assertEqual(self.bot.community.config(10)["persona"]["name"], "cute")
        self.cog.recent.clear()
        with self.on(self.date(2026, 12, 10)):
            await self.cog.rotate.coro(self.cog)
        self.assertEqual(self.bot.community.config(10)["persona"]["name"], "christmas")
        self.assertEqual(self.me.edit.await_args.kwargs["nick"], "❄ Actualic ❄")
        self.cog.recent.clear()
        with self.on(self.date(2026, 12, 28)):
            await self.cog.rotate.coro(self.cog)
        state = self.bot.community.config(10)["persona"]
        self.assertEqual((state["name"], state["seasonal"], state["base"]), ("cute", True, "cute"))

    async def test_a_busy_database_does_not_stop_seasonal_changes(self):
        await self.seasonal("on")
        with (self.on(self.date(2026, 12, 10)), patch.object(self.cog, "save", AsyncMock(side_effect=OSError("busy"))),
              self.assertLogs(ps.log, "WARNING")):
            await self.cog.rotate.coro(self.cog)

    async def test_a_manual_pick_holds_for_the_rest_of_the_season(self):
        await self.seasonal("on")
        with self.on(self.date(2026, 12, 10)):
            await self.cog.rotate.coro(self.cog)
            self.cog.recent.clear()
            await self.cog.apply(self.guild, 1, "dark")
            self.cog.recent.clear()
            await self.cog.rotate.coro(self.cog)
        state = self.bot.community.config(10)["persona"]
        self.assertEqual((state["name"], state["hold"]), ("dark", "christmas-2026"))
        self.cog.recent.clear()
        with self.on(self.date(2026, 12, 31)):
            await self.cog.rotate.coro(self.cog)
        self.assertEqual(self.bot.community.config(10)["persona"]["name"], "newyear")

    async def test_turning_seasonal_off_during_a_season_switches_back(self):
        await self.seasonal("on")
        with self.on(self.date(2026, 10, 30)):
            await self.cog.rotate.coro(self.cog)
            self.assertEqual(self.bot.community.config(10)["persona"]["name"], "halloween")
            self.assertIn("switches back", await self.seasonal("off"))
            self.cog.recent.clear()
            await self.cog.rotate.coro(self.cog)
            self.cog.recent.clear()
            await self.cog.rotate.coro(self.cog)
        self.assertEqual(self.bot.community.config(10).get("persona"), {})
        self.assertEqual(self.me.edit.await_count, 2)

    async def test_automatic_change_stops_if_the_owner_changed_settings_meanwhile(self):
        await self.seasonal("on")
        await self.cog.upload.acquire()
        with self.on(self.date(2026, 12, 10)):
            task = asyncio.create_task(self.cog.rotate.coro(self.cog))
            await asyncio.sleep(0.3)
            await self.seasonal("off")
            self.cog.upload.release()
            await task
        self.me.edit.assert_not_awaited()
        self.assertNotIn("name", self.bot.community.config(10)["persona"])


class AlbumPersonaTests(unittest.IsolatedAsyncioTestCase):
    def test_top_album_needs_two_listeners(self):
        import tempfile
        from pathlib import Path

        from database.storage import _connection
        from lastfm.listening import ListeningIndex, prepare

        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        with _connection(root) as db:
            prepare(db)
            for uid in ("1", "2", "3"):
                db.execute("INSERT INTO fm_participants VALUES(?,?,0,0,0,'g')", (uid, f"user{uid}"))
                db.execute("INSERT INTO fm_reconciled VALUES(?,'g')", (uid,))
            db.executemany("INSERT INTO fm_listens VALUES(?,?,?,?,?,?)", [
                ("1", 1000, "solo artist", "a", "only mine", 50),
                ("1", 1001, "aurora", "b", "the gods we can touch", 3),
                ("2", 1002, "aurora", "c", "the gods we can touch", 2),
                ("3", 1003, "aurora", "d", "the gods we can touch", 1),
                ("2", 10, "aurora", "e", "old album", 99),
                ("3", 11, "aurora", "e", "old album", 99),
            ])
            db.execute("INSERT INTO fm_names VALUES('1','album','the gods we can touch','The Gods We Can Touch')")
            db.execute("INSERT INTO fm_names VALUES('1','artist','aurora','AURORA')")
        index = ListeningIndex(NS(root=root))
        self.assertEqual(index.top_album(["1", "2", "3"], 500), ("AURORA", "The Gods We Can Touch"))
        self.assertIsNone(index.top_album(["1"], 500))
        self.assertIsNone(index.top_album([], 500))

    def test_album_art_is_discord_sized(self):
        from community.persona_art import render_album

        art = BytesIO()
        Image.new("RGB", (300, 300), (200, 60, 90)).save(art, "PNG")
        avatar, banner = render_album(art.getvalue(), "A very long album title " * 5, "Artist")
        self.assertEqual(Image.open(BytesIO(avatar)).size, (AVATAR, AVATAR))
        self.assertEqual(Image.open(BytesIO(banner)).size, BANNER)

    async def test_now_playing_sets_the_cover_and_credits_the_album(self):
        art = BytesIO()
        Image.new("RGB", (300, 300), (40, 90, 200)).save(art, "PNG")
        service = NS(artwork_colours=NS(download=AsyncMock(return_value=art.getvalue())))
        bot = NS(community=Community(), application_id=ps.DEVELOPMENT_APP, lastfm_service=service,
                 http=NS(edit_my_member=AsyncMock()))
        cog = ps.Personas(bot)
        me = NS(nick=None, guild_permissions=discord.Permissions(change_nickname=True), edit=AsyncMock())
        guild = NS(id=10, owner_id=1, me=me, get_member=lambda uid: NS(id=uid), fetch_member=AsyncMock())
        info = {"album": {"image": [{"#text": "https://lastfm.freetls.fastly.net/i/u/300x300/abc.png"}]}}
        with patch.object(cog, "top_album", AsyncMock(return_value=("AURORA", "The Gods We Can Touch"))), \
                patch("lastfm.profile_cards.optional_data", AsyncMock(return_value=info)):
            await cog.apply(guild, 1, "now playing")
        sent = me.edit.await_args.kwargs
        self.assertIn("The Gods We Can Touch by AURORA", sent["bio"])
        self.assertIn("Last.fm", sent["bio"])
        self.assertTrue(sent["avatar"].startswith(b"\x89PNG"))
        self.assertEqual(bot.community.config(10)["persona"]["album"], "AURORA\nThe Gods We Can Touch")
        with patch.object(cog, "top_album", AsyncMock(return_value=None)):
            cog.recent.clear()
            await cog.apply(guild, 1, "default")
            cog.recent.clear()
            with self.assertRaisesRegex(UsageError, "at least two members"):
                await cog.apply(guild, 1, "nowplaying")


class DashboardPersonaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = NS(community=Community(), http=NS(edit_my_member=AsyncMock()), application_id=1547018483940982844, guilds=[],
                      is_ready=lambda: True, feature_state=NS(data={}))
        self.cog = ps.Personas(self.bot)
        self.bot.get_cog = lambda name: self.cog if name == "Personas" else None
        self.me = NS(nick=None, guild_permissions=discord.Permissions(change_nickname=True), edit=AsyncMock())
        self.guild = NS(id=10, owner_id=1, me=self.me, unavailable=False, get_member=lambda uid: NS(id=uid),
                        fetch_member=AsyncMock(side_effect=lambda uid: NS(id=uid)))

    async def call(self, method, page, body=None, uid=1, **query):
        from dashboard.tools import dashboard_tools

        async def read():
            return body
        return await dashboard_tools(self.bot, NS(method=method, query={"page": page, **query}, json=read),
                                     self.guild, uid, None)

    async def test_overview_lists_looks_and_seasons_without_beta_ones_in_production(self):
        import json

        data = json.loads((await self.call("GET", "personas")).text)
        keys = [p["key"] for p in data["personas"]]
        self.assertIn("christmas", keys)
        self.assertNotIn("nowplaying", keys)
        self.assertEqual((data["current"], data["seasonal"]), ("default", False))
        self.assertEqual(len(data["upcoming"]), 4)

    async def test_artwork_previews_apply_nothing(self):
        from aiohttp import web

        response = await self.call("GET", "personaart", name="christmas", kind="avatar")
        self.assertEqual(response.content_type, "image/png")
        self.assertTrue(response.body.startswith(b"\x89PNG"))
        for name, kind in (("default", "avatar"), ("nowplaying", "banner"), ("christmas", "other"), ("evil", "avatar")):
            with self.subTest(name=name, kind=kind), self.assertRaises((web.HTTPNotFound, web.HTTPBadRequest)):
                await self.call("GET", "personaart", name=name, kind=kind)
        self.me.edit.assert_not_awaited()

    async def test_owner_applies_a_look_and_toggles_seasonal(self):
        import json

        message = json.loads((await self.call("POST", "personas", {"op": "apply", "name": "halloween"})).text)["message"]
        self.assertIn("Halloween", message)
        self.assertEqual(self.bot.community.config(10)["persona"]["name"], "halloween")
        await self.call("POST", "personas", {"op": "seasonal", "on": True})
        self.assertTrue(self.bot.community.config(10)["persona"]["seasonal"])
        self.assertEqual(self.bot.community.config(10)["persona"]["base"], "default")

    async def test_bad_requests_and_cooldown_are_explained(self):
        from aiohttp import web

        for body in ({"op": "explode"}, {"op": "seasonal", "on": "yes"}, {"op": "apply", "name": 5}):
            with self.subTest(body=body), self.assertRaises(web.HTTPBadRequest):
                await self.call("POST", "personas", body)
        for name in ("cute", "dark", "cute", "dark", "cute"):
            await self.call("POST", "personas", {"op": "apply", "name": name})
        with self.assertRaises(web.HTTPBadRequest) as refused:
            await self.call("POST", "personas", {"op": "apply", "name": "dark"})
        self.assertIn("Try again in", refused.exception.text)

    async def test_non_owners_and_owners_who_lose_ownership_are_refused(self):
        from aiohttp import web

        with self.assertRaises(web.HTTPForbidden):
            await self.call("POST", "personas", {"op": "apply", "name": "cute"}, uid=2)

        async def transfer(uid):
            self.guild.owner_id = 99
            return NS(id=uid)

        self.guild.get_member = lambda uid: None
        self.guild.fetch_member = AsyncMock(side_effect=transfer)
        with self.assertRaises(web.HTTPForbidden):
            await self.call("POST", "personas", {"op": "seasonal", "on": True})
        self.me.edit.assert_not_awaited()
        self.assertEqual(self.bot.community.config(10), {})
