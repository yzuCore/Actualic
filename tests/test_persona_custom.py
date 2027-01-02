import codecs
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from community import persona_custom as pc
from community import personas as ps
from community.slurs import has_slur
from core.command_ui import UsageError
from tests.test_personas import Community


STYLE = {"font": 3, "effect": 2, "colours": "#ffb3d4 #c9a7ff"}


def picture(size=(900, 700), colour=(200, 60, 90), form="PNG", mode="RGB"):
    output = BytesIO()
    Image.new(mode, size, colour).save(output, form)
    return output.getvalue()


def moving(size=(300, 200), frames=6, form="GIF"):
    shades = [Image.new("RGB", size, (40 * (index % 6), 60, 90)) for index in range(frames)]
    output = BytesIO()
    shades[0].save(output, form, save_all=True, append_images=shades[1:], duration=50)
    return output.getvalue()


class CustomLookCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.bot = NS(community=Community(), get_cog=lambda name: None, is_ready=lambda: True, guilds=[],
                      application_id=1, feature_state=NS(data={}),
                      http=NS(edit_my_member=AsyncMock()))
        self.cog = ps.Personas(self.bot, self.root)
        self.me = NS(nick="Old name", guild_permissions=discord.Permissions(change_nickname=True), edit=AsyncMock())
        self.guild = NS(id=10, owner_id=1, me=self.me, unavailable=False, get_member=lambda uid: NS(id=uid))
        self.bot.guilds.append(self.guild)

    def state(self):
        return self.bot.community.config(10).get("persona", {})

    def sent(self):
        return self.me.edit.await_args.kwargs


class LookTests(CustomLookCase):
    async def test_a_look_is_saved_then_put_on_and_taken_off(self):
        await self.cog.update_look(self.guild, 1, nick="  My   Bot ", bio="line one\nline two",
                                   pictures={"avatar": picture(), "banner": picture((2000, 900))})
        self.me.edit.assert_not_awaited()
        name, notes = await self.cog.apply(self.guild, 1, "custom")
        self.assertEqual((name, notes), ("custom", []))
        sent = self.sent()
        self.assertEqual((sent["nick"], sent["bio"]), ("My Bot", "line one\nline two"))
        self.assertEqual(Image.open(BytesIO(sent["avatar"])).size, (512, 512))
        self.assertEqual(Image.open(BytesIO(sent["banner"])).size, (1360, 480))
        self.cog.recent.clear()
        await self.cog.apply(self.guild, 1, "default")
        self.assertEqual((self.sent()["nick"], self.sent()["avatar"]), ("Old name", None))

    async def test_moving_pictures_reach_discord_or_fall_back_to_still(self):
        await self.cog.update_look(self.guild, 1, pictures={"avatar": moving(), "banner": moving()})
        self.assertEqual(await self.cog.apply(self.guild, 1, "custom"), ("custom", []))
        self.assertTrue(self.sent()["avatar"].startswith(b"GIF8") and self.sent()["banner"].startswith(b"GIF8"))
        embed, files = self.cog.look_card(self.guild, await self.cog.look(10))
        self.assertEqual([file.filename for file in files], ["avatar.gif", "banner.gif"])
        self.cog.recent.clear()
        await self.cog.update_look(self.guild, 1, nick="Two", bio="")
        still = NS(guild_avatar=NS(is_animated=lambda: False), guild_banner=NS(is_animated=lambda: True))
        self.me.edit.return_value = still
        self.assertIn("kept the picture still", (await self.cog.apply(self.guild, 1, "custom"))[1][0])
        self.cog.recent.clear()
        await self.cog.update_look(self.guild, 1, nick="Three", bio="")
        self.me.edit.side_effect = [discord.HTTPException(NS(status=400, reason=""), ""), still]
        self.assertIn("used still ones", (await self.cog.apply(self.guild, 1, "custom"))[1][0])
        self.assertTrue(self.sent()["avatar"].startswith(b"\xff\xd8"))

    async def test_empty_parts_stay_as_actualics_own(self):
        await self.cog.update_look(self.guild, 1, nick="", bio="hello")
        await self.cog.apply(self.guild, 1, "custom")
        self.assertEqual([self.sent()[key] for key in ("nick", "bio", "avatar", "banner")], ["Old name", "hello", None, None])

    async def test_it_cant_be_put_on_empty_or_twice_but_an_edit_can(self):
        with self.assertRaisesRegex(UsageError, "Make your own look first"):
            await self.cog.apply(self.guild, 1, "custom")
        await self.cog.update_look(self.guild, 1, nick="One", bio="")
        await self.cog.apply(self.guild, 1, "custom")
        self.cog.recent.clear()
        with self.assertRaisesRegex(UsageError, "already using"):
            await self.cog.apply(self.guild, 1, "custom")
        await self.cog.update_look(self.guild, 1, nick="Two", bio="")
        await self.cog.apply(self.guild, 1, "custom")
        self.assertEqual(self.sent()["nick"], "Two")
        self.cog.recent.clear()
        await self.cog.update_look(self.guild, 1, nick="", bio="only a bio")
        await self.cog.apply(self.guild, 1, "custom")
        self.assertEqual(self.sent()["nick"], "Old name")

    async def test_only_the_owner_can_change_or_delete_it(self):
        with self.assertRaisesRegex(Exception, "server owner"):
            await self.cog.update_look(self.guild, 2, nick="x", bio="")
        with self.assertRaisesRegex(Exception, "server owner"):
            await self.cog.delete_look(self.guild, 2)
        self.assertIsNone(await self.cog.look(10))

    async def test_editing_text_keeps_the_pictures(self):
        await self.cog.update_look(self.guild, 1, pictures={"avatar": picture()})
        look = await self.cog.update_look(self.guild, 1, nick="Name", bio="")
        self.assertTrue(look["avatar"])
        self.assertIsNone(look["banner"])

    async def test_deleting_waits_until_its_off_and_seasons_forget_it(self):
        await self.cog.update_look(self.guild, 1, nick="Mine", bio="")
        await self.cog.apply(self.guild, 1, "custom")
        with self.assertRaisesRegex(UsageError, "in use"):
            await self.cog.delete_look(self.guild, 1)
        self.bot.community.data[10]["persona"] = {"name": "christmas", "seasonal": True, "base": "custom"}
        await self.cog.delete_look(self.guild, 1)
        self.assertEqual(self.state()["base"], "default")
        self.assertIsNone(await self.cog.look(10))

    async def test_a_season_switches_back_to_the_owners_look(self):
        await self.cog.update_look(self.guild, 1, nick="Mine", bio="")
        self.bot.community.data[10] = {"persona": {"name": "christmas", "seasonal": True, "base": "custom"}}
        with patch.object(ps, "season_on", lambda day: (None, None)):
            await self.cog.rotate.coro(self.cog)
        self.assertEqual((self.state()["name"], self.sent()["nick"]), ("custom", "Mine"))
        self.assertIn("custom", self.state())

    async def test_leaving_a_server_deletes_its_look_only(self):
        await self.cog.update_look(self.guild, 1, nick="Mine", bio="")
        pc.change(self.root, 11, {"nick": "Other"})
        ps.forget_guild(self.root, 10)
        self.assertIsNone(pc.load(self.root, 10))
        self.assertEqual(pc.load(self.root, 11)["nick"], "Other")

    async def test_unsuitable_and_uncheckable_pictures_are_refused(self):
        answer = lambda decision, sure: NS(decision=decision, category="nsfw", confidence=sure)  # noqa: E731
        classifier = NS(available=lambda: True, scan=Mock(return_value=answer("flagged", 0.99)))
        self.bot.get_cog = lambda name: NS(classifier=classifier) if name == "Image moderation" else None
        with self.assertRaisesRegex(UsageError, "unsuitable"):
            await self.cog.update_look(self.guild, 1, pictures={"avatar": picture()})
        classifier.scan.side_effect = RuntimeError
        with self.assertRaisesRegex(UsageError, "couldn't check"):
            await self.cog.update_look(self.guild, 1, pictures={"avatar": picture()})
        self.assertIsNone(await self.cog.look(10))
        classifier.scan = Mock(return_value=answer("clear", None))
        self.assertTrue((await self.cog.update_look(self.guild, 1, pictures={"avatar": picture()}))["avatar"])


SLUR = codecs.decode("avttn", "rot13")


class WordTests(CustomLookCase):
    def test_slurs_are_found_through_common_disguises(self):
        flags = "".join(chr(0x1F1E6 + ord(c) - 97) for c in SLUR)
        for text in (SLUR, SLUR.upper(), f"Actual {SLUR}", f"x{SLUR}x", ".".join(SLUR), " ".join(SLUR), SLUR.replace("i", "iiii"),
                     SLUR.replace("i", "1").replace("a", "4"), SLUR.replace("a", "\u0430"), f"{SLUR}123", flags,
                     "".join(chr(ord(c) + 0xFEE0) for c in SLUR), codecs.decode("snttbg", "rot13"), codecs.decode("xvxr!", "rot13")):
            with self.subTest(text=ascii(text)):
                self.assertTrue(has_slur(text))

    def test_ordinary_names_and_words_are_allowed(self):
        for text in (None, "", "Actualic", "actualic \u2661", "\u2744 Actualic \u2744", "Nigeria", "Niger", "snigger", "niggardly", "niggle",
                     "Maine Coon", "raccoon", "Pakistan", "s p i c e", "despicable", "retardant", "Mini GG Arena", "Bot 2000",
                     *(p["nick"] for p in ps.PERSONAS.values())):
            with self.subTest(text=text):
                self.assertFalse(has_slur(text))

    async def test_a_slur_in_the_name_or_bio_saves_nothing(self):
        for part in ("nick", "bio"):
            with self.assertRaisesRegex(UsageError, "Choose a different"):
                await self.cog.update_look(self.guild, 1, **{"nick": "Fine", "bio": "Fine", part: f"Actual {SLUR}"})
        self.assertIsNone(await self.cog.look(10))

    async def test_a_look_saved_before_the_check_cant_be_put_on(self):
        pc.change(self.root, 10, {"nick": SLUR})
        with self.assertRaisesRegex(UsageError, "Choose a different name"):
            await self.cog.apply(self.guild, 1, "custom")
        self.me.edit.assert_not_awaited()
        self.assertEqual(self.cog.changes(10), [])


class NameStyleTests(CustomLookCase):
    def styled(self):
        call = self.bot.http.edit_my_member.await_args
        self.assertEqual(call.args, (10,))
        return [call.kwargs[f"display_name_{key}"] for key in ("font_id", "effect_id", "colors")]

    async def test_a_style_is_put_on_with_the_look_and_cleared_with_it(self):
        await self.cog.update_look(self.guild, 1, nick="paw", bio="", style=(3, 2, "#ff9ccb, C9A7FF"))
        await self.cog.apply(self.guild, 1, "custom")
        self.assertEqual(self.styled(), [3, 2, [0xFF9CCB, 0xC9A7FF]])
        self.cog.recent.clear()
        await self.cog.apply(self.guild, 1, "default")
        self.assertEqual(self.styled(), [None, None, None])
        self.assertEqual(self.state(), {})

    async def test_every_built_in_look_has_a_valid_style(self):
        for name, persona in ps.PERSONAS.items():
            if name in ("default", "custom"):
                continue
            style = persona["style"]
            with self.subTest(name=name):
                self.assertIn(style["font"], pc.FONTS)
                self.assertEqual(len(style["colours"]), 2 if style["effect"] == pc.GRADIENT else 1)
                self.assertIn("·", pc.style_text(style))
        await self.cog.apply(self.guild, 1, "cute")
        self.assertEqual(self.styled(), [3, 2, [0xFF9CCB, 0xC9A7FF]])

    async def test_a_refused_style_keeps_the_rest_and_can_be_tried_again(self):
        self.bot.http.edit_my_member.side_effect = discord.HTTPException(NS(status=400, reason="no"), "no")
        _, notes = await self.cog.apply(self.guild, 1, "cute")
        self.assertIn("name style", notes[0])
        self.assertEqual(self.state()["name"], "cute")
        self.bot.http.edit_my_member.side_effect = None
        self.cog.recent.clear()
        self.assertEqual((await self.cog.apply(self.guild, 1, "cute"))[1], [])
        self.cog.recent.clear()
        with self.assertRaisesRegex(UsageError, "already using"):
            await self.cog.apply(self.guild, 1, "cute")

    async def test_style_requests_are_only_sent_when_something_changes(self):
        send = self.bot.http.edit_my_member
        await self.cog.update_look(self.guild, 1, nick="Plain", bio="")
        await self.cog.apply(self.guild, 1, "custom")
        send.assert_not_awaited()
        await self.cog.change(self.guild, "cute", {"name": "cute", "styled": True}, lambda: None)
        send.assert_not_awaited()
        await self.cog.change(self.guild, "dark", {"name": "cute", "styled": True}, lambda: None)
        self.assertEqual(self.styled()[0], ps.PERSONAS["dark"]["style"]["font"])

    def test_bad_fonts_effects_and_colours_are_refused(self):
        self.assertIsNone(pc.clean_style(3, 0, "#ffffff"))
        self.assertEqual(pc.clean_style("14", "3", "#00ff00 #ffffff"), {"font": 14, "effect": 3, "colours": [0x00FF00]})
        for font, effect, colours, reason in ((3, 2, "#ffffff", "two colours"), (3, 1, "pink", "Add a colour"),
                                              (99, 1, "#ffffff", "lists"), (3, 99, "#ffffff", "lists"), ("x", 1, "", "lists")):
            with self.subTest(font=font, effect=effect), self.assertRaisesRegex(UsageError, reason):
                pc.clean_style(font, effect, colours)

    async def test_a_look_saved_before_styles_existed_still_loads(self):
        import sqlite3
        from contextlib import closing

        from database.storage import DATABASE, _connection

        with _connection(self.root) as db:
            db.execute("CREATE TABLE persona_custom (guild INTEGER PRIMARY KEY, nick TEXT, bio TEXT, avatar BLOB, "
                       "banner BLOB, updated INTEGER NOT NULL)")
            db.execute("INSERT INTO persona_custom VALUES (10,'Mine',NULL,NULL,NULL,5)")
        look = await self.cog.look(10)
        self.assertEqual((look["nick"], look["style"], look["updated"]), ("Mine", None, 5))
        with closing(sqlite3.connect(self.root / DATABASE)) as db:
            self.assertEqual(db.execute("SELECT nick,updated FROM persona_custom").fetchone(), ("Mine", 5))

    async def test_form_saves_a_style_and_explains_a_missing_colour(self):
        ctx = NS(guild=self.guild, author=NS(id=1), clean_prefix=".", send=AsyncMock())
        panel = ps.CustomLook(ctx, self.cog, None)
        act = NS(guild_id=10, user=NS(id=1), response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()),
                 edit_original_response=AsyncMock())
        form = ps.NameStyleForm(panel)
        self.assertEqual(len(form.to_components()), 3)
        form.effect._values, form.font._values, form.colours._value = ["2"], ["3"], "#ffb3d4"
        await form.on_submit(act)
        self.assertIn("two colours", act.followup.send.await_args.args[0])
        form.colours._value = "#ffb3d4 #c9a7ff"
        await form.on_submit(act)
        self.assertEqual((await self.cog.look(10))["style"], {"font": 3, "effect": 2, "colours": [0xFFB3D4, 0xC9A7FF]})
        self.assertIn("Sakura · Gradient", str(act.edit_original_response.await_args.kwargs["embed"].to_dict()))


class PictureTests(unittest.TestCase):
    def test_pictures_are_cropped_and_saved_again(self):
        for form in ("PNG", "JPEG", "WEBP", "GIF"):
            with self.subTest(form=form):
                data = pc.fit(picture(form=form), "avatar")
                self.assertEqual(Image.open(BytesIO(data)).size, (512, 512))
        self.assertEqual(pc.picture_type(pc.fit(picture(), "banner")), "image/jpeg")
        self.assertEqual(pc.picture_type(pc.fit(picture(colour=(1, 2, 3, 90), mode="RGBA"), "avatar")), "image/png")

    def test_moving_pictures_keep_moving_and_last_as_long(self):
        for form, count, kept in (("GIF", 6, 6), ("WEBP", 6, 6), ("GIF", 250, 84)):
            for kind, size in (("avatar", (320, 320)), ("banner", (680, 240))):
                with self.subTest(form=form, count=count, kind=kind):
                    data = pc.fit(moving(frames=count, form=form), kind, moving=True)
                    image = Image.open(BytesIO(data))
                    self.assertEqual((pc.picture_type(data), image.size, image.n_frames), ("image/gif", size, kept))
                    lasted = 0
                    for index in range(image.n_frames):
                        image.seek(index)
                        lasted += image.info["duration"]
                    self.assertEqual(lasted, count * 50)
        self.assertEqual(pc.picture_type(pc.fit(moving(), "avatar")), "image/jpeg")

    def test_moving_pictures_stay_within_their_limits(self):
        with patch.object(pc, "MAX_FRAMES", 3), self.assertRaisesRegex(UsageError, "too long"):
            pc.fit(moving(), "avatar", moving=True)
        full = len(pc.fit(moving(), "avatar", moving=True))
        with patch.object(pc, "MAX_GIF_BYTES", full - 1):
            self.assertLess(Image.open(BytesIO(pc.fit(moving(), "avatar", moving=True))).width, 320)
        with patch.object(pc, "MAX_GIF_BYTES", 10), self.assertRaisesRegex(UsageError, "too detailed"):
            pc.fit(moving(), "avatar", moving=True)

    def test_bad_files_are_refused_with_a_reason(self):
        for data, reason in ((b"not a picture", "couldn't open"), (picture()[:60], "couldn't open"),
                             (b"\0" * (pc.MAX_BYTES + 1), "over 25 MB")):
            with self.assertRaisesRegex(UsageError, reason):
                pc.fit(data, "avatar")
        with patch.object(pc, "MAX_PIXELS", 100), self.assertRaisesRegex(UsageError, "too many pixels"):
            pc.fit(picture(), "banner")

    def test_text_is_tidied_and_limited(self):
        self.assertEqual(pc.clean_text(" a\x00  b\n c ", 32, "name"), "a b c")
        self.assertIsNone(pc.clean_text("  ", 32, "name"))
        with self.assertRaisesRegex(UsageError, "32 characters"):
            pc.clean_text("x" * 33, 32, "name")


class PanelTests(CustomLookCase):
    def panel(self, look=None):
        ctx = NS(guild=self.guild, author=NS(id=1), clean_prefix=".", send=AsyncMock())
        return ps.CustomLook(ctx, self.cog, look), ctx

    def interaction(self):
        return NS(guild_id=10, user=NS(id=1), response=NS(defer=AsyncMock(), send_modal=AsyncMock()),
                  followup=NS(send=AsyncMock()), edit_original_response=AsyncMock())

    async def test_command_opens_a_card_that_changes_nothing(self):
        _, ctx = self.panel()
        await ps.Personas.custom.callback(self.cog, ctx)
        sent = ctx.send.await_args.kwargs
        self.assertIn("Make your own look", sent["embed"].description)
        self.assertTrue(sent["view"].use.disabled and sent["view"].delete.disabled)
        self.me.edit.assert_not_awaited()

    async def test_form_saves_and_shows_the_pictures(self):
        panel, _ = self.panel()
        form, act = ps.CustomLookForm(panel), self.interaction()
        self.assertEqual(len(form.to_components()), 4)
        form.nick._value, form.bio._value = "Mine", "Hi @everyone"
        form.avatar._values = [NS(size=10, filename="a.png", read=AsyncMock(return_value=picture()))]
        await form.on_submit(act)
        shown = act.edit_original_response.await_args.kwargs
        self.assertEqual([file.filename for file in shown["attachments"]], ["avatar.jpg"])
        self.assertEqual(shown["embed"].thumbnail.url, "attachment://avatar.jpg")
        self.assertFalse(panel.use.disabled)
        self.assertEqual((await self.cog.look(10))["bio"], "Hi @everyone")

    async def test_form_explains_a_refused_picture_and_saves_nothing(self):
        panel, _ = self.panel()
        form, act = ps.CustomLookForm(panel), self.interaction()
        form.nick._value = "Mine"
        form.banner._values = [NS(size=pc.MAX_BYTES + 1, filename="big.png", read=AsyncMock())]
        await form.on_submit(act)
        self.assertIn("over 25 MB", act.followup.send.await_args.args[0])
        self.assertIsNone(await self.cog.look(10))

    async def test_buttons_put_it_on_and_then_delete_it(self):
        look = await self.cog.update_look(self.guild, 1, nick="Mine", bio="")
        panel, _ = self.panel(look)
        await panel.use.callback(self.interaction())
        self.assertEqual(self.state()["name"], "custom")
        self.assertTrue(panel.use.disabled and panel.delete.disabled)
        self.cog.recent.clear()
        await self.cog.apply(self.guild, 1, "cute")
        await panel.delete.callback(self.interaction())
        self.assertIsNone(await self.cog.look(10))


class DashboardTests(CustomLookCase):
    async def asyncSetUp(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from dashboard.tools import dashboard_tools

        self.bot.get_cog = lambda name: self.cog if name == "Personas" else None
        self.uid = 1

        async def handle(req):
            return await dashboard_tools(self.bot, req, self.guild, self.uid, None)

        app = web.Application(client_max_size=8192)
        app.router.add_route("*", "/tools", handle)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def post(self, body, page="personas", **query):
        kind = {"data": body} if isinstance(body, bytes) else {"json": body}
        return await self.client.post("/tools", params={"page": page, **query}, **kind)

    async def test_owner_makes_previews_and_applies_a_look(self):
        raw = BytesIO()
        Image.effect_noise((900, 900), 90).convert("RGB").save(raw, "PNG")
        self.assertGreater(raw.tell(), 100_000)
        self.assertEqual((await self.post({"op": "custom", "nick": "Mine", "bio": "Hi", "style": STYLE})).status, 200)
        self.assertEqual((await self.post(raw.getvalue(), "personaimage", kind="avatar")).status, 200)
        shown = await (await self.client.get("/tools", params={"page": "personas"})).json()
        self.assertEqual({k: shown["custom"][k] for k in ("nick", "bio", "avatar", "banner", "changed")},
                         {"nick": "Mine", "bio": "Hi", "avatar": True, "banner": False, "changed": True})
        art = await self.client.get("/tools", params={"page": "personaart", "name": "custom", "kind": "avatar"})
        self.assertEqual((art.status, art.content_type), (200, "image/jpeg"))
        missing = await self.client.get("/tools", params={"page": "personaart", "name": "custom", "kind": "banner"})
        self.assertEqual(missing.status, 404)
        self.assertEqual((await self.post({"op": "apply", "name": "custom"})).status, 200)
        self.assertEqual(self.sent()["nick"], "Mine")
        refused = await self.post({"op": "delete"})
        self.assertEqual((refused.status, "in use" in await refused.text()), (400, True))

    async def test_bad_uploads_and_other_people_are_refused(self):
        for body, query, status in ((b"nope", {"kind": "avatar"}, 400), (b"", {"kind": "avatar"}, 400),
                                    (b"x", {"kind": "other"}, 400), (b"x" * (pc.MAX_BYTES + 1), {"kind": "banner"}, 400)):
            with self.subTest(size=len(body), query=query):
                self.assertEqual((await self.post(body, "personaimage", **query)).status, status)
        self.assertEqual((await self.post({"op": "custom", "nick": 5, "bio": "", "style": STYLE})).status, 400)
        self.assertEqual((await self.post({"op": "custom", "nick": "x" * 40, "bio": "", "style": STYLE})).status, 400)
        for style in (None, {"colours": 5}, {"font": 3, "effect": 2, "colours": "#ffffff"}, {"font": [], "effect": 1, "colours": "#ffffff"}):
            self.assertEqual((await self.post({"op": "custom", "nick": "", "bio": "", "style": style})).status, 400)
        self.uid = 2
        self.assertEqual((await self.post(picture(), "personaimage", kind="avatar")).status, 403)
        self.bot.feature_state.data["maintenance"] = True
        self.uid = 1
        self.assertEqual((await self.post(picture(), "personaimage", kind="avatar")).status, 503)
        self.assertIsNone(await self.cog.look(10))


if __name__ == "__main__":
    unittest.main()
