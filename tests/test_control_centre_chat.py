"""The Control Centre chat: the protocol, pictures, global and private chats, the profile, and the screens."""

import asyncio
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from management.control_centre.chat import avatars, profile
from management.control_centre.chat.client import ChatClient, parse_address
from management.control_centre.chat.hub import ChatHub
from management.control_centre.chat.protocol import (
    GLOBAL, MAX_LINE, ProtocolError, clean_code, clean_name, clean_text, decode, encode, server_address,
)
from management.control_centre.chat.server import MAX_PER_ADDRESS, Lobby, serve

KEY = "a-private-code-for-tests"
CODE = "Private-Code_123"
HAS_UI = all(importlib.util.find_spec(name) for name in ("textual", "numpy"))


class FakeLock:
    def lock(self, data):
        return b"L" + data[::-1]

    def unlock(self, data):
        if data[:1] != b"L":
            raise OSError("not ours")
        return data[1:][::-1]


class TempHome(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        patcher = mock.patch.dict(os.environ, {"ACTUALIC_EYE_PREFERENCES": str(self.home / "eye-theme")})
        patcher.start()
        self.addCleanup(patcher.stop)


class ProtocolTests(unittest.TestCase):
    def test_hidden_and_control_characters_are_stripped_from_text(self):
        self.assertEqual(clean_text("hi ‮evil​ \x1b[31mred\x07"), "hi evil [31mred")
        self.assertEqual(clean_text("a\n\n\n\nb"), "a\n\nb")
        self.assertEqual(clean_text("x" * 900), "x" * 500)
        self.assertEqual(clean_text(42), "")
        self.assertEqual(clean_name("  Ann \n  Smith " + "z" * 40), ("Ann Smith " + "z" * 40)[:24].strip())

    def test_lines_must_be_small_json_objects_with_a_type(self):
        self.assertEqual(decode(encode({"type": "ping"})), {"type": "ping"})
        for bad in (b"[1]\n", b"{nope\n", b'{"type": 3}\n', b"\xff\n", b"x" * (MAX_LINE + 1)):
            with self.subTest(bad=bad[:12]), self.assertRaises(ProtocolError):
                decode(bad)
        with self.assertRaises(ProtocolError):
            encode({"type": "say", "text": "x" * MAX_LINE})

    def test_private_codes_and_the_server_address_are_read_carefully(self):
        self.assertEqual(clean_code(f'  "{CODE}" '), CODE)
        for bad in ("short", "has spaces in it", "x" * 65, "semi;colon-here", None):
            with self.subTest(bad=bad):
                self.assertEqual(clean_code(bad), "")
        with mock.patch.dict(os.environ, {"ACTUALIC_CHAT_SERVER": "tls://mine.example:9000"}):
            self.assertEqual(server_address("saved:1"), "tls://mine.example:9000")
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(server_address("saved:1"), "saved:1")

    def test_server_addresses_are_read_or_explained(self):
        self.assertEqual(parse_address("192.168.1.20"), ("192.168.1.20", 8770, False))
        self.assertEqual(parse_address("chat.example.com:9000"), ("chat.example.com", 9000, False))
        self.assertEqual(parse_address("tls://chat.example.com"), ("chat.example.com", 8770, True))
        self.assertEqual(parse_address("[::1]:8771"), ("::1", 8771, False))
        for bad in ("", "http://x/y", "host:99999", "host:abc", "two words"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse_address(bad)


class AvatarTests(TempHome):
    def test_every_preset_draws_as_four_rows_of_eight(self):
        for name in avatars.PRESETS:
            with self.subTest(name=name):
                lines = avatars.render(name).plain.split("\n")
                self.assertEqual([len(line) for line in lines], [8, 8, 8, 8])

    def test_odd_pictures_fall_back_to_the_default(self):
        good = {"pixels": ["ff0000" * 8] * 8}
        self.assertEqual(avatars.clean_avatar(good), good)
        for bad in ("nobody", {"pixels": ["ff0000" * 8] * 7}, {"pixels": ["zz0000" * 8] * 8}, None, ["eye"]):
            with self.subTest(bad=bad):
                self.assertEqual(avatars.clean_avatar(bad), avatars.DEFAULT)

    def test_any_image_shrinks_to_eight_by_eight_keeping_transparency(self):
        from PIL import Image

        picture = self.home / "me.png"
        image = Image.new("RGBA", (64, 32), (255, 0, 0, 255))
        for x in range(16, 24):
            for y in range(4):
                image.putpixel((x, y), (0, 0, 0, 0))
        image.save(picture)
        rows = avatars.from_image(picture)["pixels"]
        self.assertEqual(len(rows), 8)
        self.assertTrue(rows[0].startswith(avatars.EMPTY))
        self.assertEqual(rows[7][:6], "ff0000")
        with self.assertRaisesRegex(ValueError, "no picture"):
            avatars.from_image(self.home / "missing.png")
        (self.home / "words.png").write_text("not a picture", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "isn't a picture"):
            avatars.from_image(self.home / "words.png")


class ProfileTests(TempHome):
    def test_profile_saves_cleanly_and_survives_a_broken_file(self):
        saved = profile.save({"name": " Ann\x1b ", "avatar": "citrus", "colour": "pink", "address": " h:1 "}, self.home)
        self.assertEqual(saved, {"name": "Ann", "avatar": "citrus", "colour": "purple", "address": "h:1",
                                 "autoconnect": False, "notify": True})
        self.assertEqual(profile.load(self.home), saved)
        (self.home / "chat.json").write_text("[1, 2]", encoding="utf-8")
        self.assertEqual(profile.load(self.home)["avatar"], avatars.DEFAULT)

    def test_private_code_is_locked_at_rest_and_never_shown_whole(self):
        profile.save_key(KEY, self.home, lock=FakeLock())
        stored = (self.home / "chat-private-code").read_text(encoding="utf-8")
        self.assertTrue(stored.startswith("dpapi:"))
        self.assertNotIn(KEY, stored)
        self.assertEqual(profile.load_key(self.home, lock=FakeLock()), KEY)
        self.assertEqual(profile.hidden(KEY), "a-p…ts")
        profile.save_key("", self.home, lock=FakeLock())
        self.assertEqual(profile.load_key(self.home, lock=FakeLock()), "")


class RoomCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.lobby = Lobby()
        opened = asyncio.get_running_loop().create_future()
        self.server = asyncio.create_task(serve(self.lobby, "127.0.0.1", 0, ready=opened.set_result))
        self.port = (await opened).sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for client, task in self.clients:
            client.stop()
            task.cancel()
        self.server.cancel()

    async def join(self, name, room=GLOBAL):
        heard = []
        client = ChatClient(f"127.0.0.1:{self.port}", room, {"name": name, "avatar": "citrus", "colour": "amber"},
                            lambda kind, data: heard.append((kind, data)))
        self.clients.append((client, asyncio.create_task(client.run())))
        for _ in range(100):
            if any(kind in ("welcome", "status") and (kind == "welcome" or data["state"] == "refused")
                   for kind, data in heard):
                break
            await asyncio.sleep(0.02)
        return client, heard

    async def settle(self):
        await asyncio.sleep(0.15)


class RoomTests(RoomCase):
    async def test_messages_reach_everyone_and_names_stay_unique(self):
        ann, ann_heard = await self.join("Ann")
        other, other_heard = await self.join("ann")
        await ann.say("hello there")
        await self.settle()
        welcome = next(data for kind, data in other_heard if kind == "welcome")
        self.assertEqual(welcome["you"]["name"], "ann 2")
        said = [data for kind, data in other_heard if kind == "message"]
        self.assertEqual([(m["name"], m["text"], m["avatar"]) for m in said], [("Ann", "hello there", "citrus")])
        self.assertTrue(any(kind == "joined" and data["name"] == "ann 2" for kind, data in ann_heard))

    async def test_private_chats_are_apart_from_global_and_vanish_when_empty(self):
        ann, ann_heard = await self.join("Ann")
        bea, bea_heard = await self.join("Bea", room=CODE)
        cat, _ = await self.join("Cat", room=CODE)
        await bea.say("just us")
        await self.settle()
        self.assertFalse(any(kind == "message" for kind, _ in ann_heard))
        welcome = next(data for kind, data in bea_heard if kind == "welcome")
        self.assertEqual((welcome["room"], welcome["private"]), ("Private chat", True))
        self.assertNotIn(CODE, self.lobby.rooms)  # only a fingerprint of the code is kept
        self.assertEqual(len(self.lobby.rooms), 2)
        bea.stop()
        cat.stop()
        await self.settle()
        self.assertEqual(list(self.lobby.rooms), [GLOBAL])

    async def test_a_bad_code_is_refused_and_does_not_retry(self):
        client, heard = await self.join("Mallory", room="no")
        await self.settle()
        self.assertTrue(client.refused)
        self.assertIn("code isn't right", heard[-1][1]["words"])
        self.assertEqual(self.lobby.global_room.people(), [])

    async def test_one_connection_cannot_open_endless_chat_windows(self):
        for n in range(MAX_PER_ADDRESS):
            await self.join(f"Tab {n}")
        extra, heard = await self.join("One too many")
        await self.settle()
        self.assertTrue(extra.refused)
        self.assertIn("Too many", heard[-1][1]["words"])

    async def test_newcomers_see_history_and_fast_talkers_slow_down(self):
        ann, ann_heard = await self.join("Ann")
        for n in range(7):
            await ann.say(f"message {n}")
        await self.settle()
        self.assertTrue(any(kind == "notice" for kind, _ in ann_heard))
        _, late = await self.join("Bea")
        history = next(data for kind, data in late if kind == "welcome")["history"]
        self.assertEqual([m["text"] for m in history], [f"message {n}" for n in range(5)])

    async def test_leaving_is_announced_and_the_list_updates(self):
        ann, ann_heard = await self.join("Ann")
        bea, _ = await self.join("Bea")
        bea.stop()
        await self.settle()
        left = [data for kind, data in ann_heard if kind == "left"]
        self.assertEqual(left[-1]["name"], "Bea")
        self.assertEqual([p["name"] for p in left[-1]["people"]], ["Ann"])


class HubTests(TempHome):
    def test_unseen_messages_are_counted_only_while_the_chat_is_closed(self):
        hub = ChatHub(home=self.home)
        hub._event("welcome", {"room": "R", "you": {"name": "Ann"}, "people": [], "history": []})
        hub._event("message", {"name": "Bea", "text": "hi", "at": 1.0})
        hub._event("message", {"name": "Ann", "text": "mine", "at": 2.0})
        self.assertEqual(hub.unread, 1)
        hub.watching = True
        hub._event("message", {"name": "Bea", "text": "seen", "at": 3.0})
        self.assertEqual((hub.unread, len(hub.messages)), (1, 3))

    def test_with_no_chat_server_it_says_so_instead_of_trying(self):
        hub = ChatHub(home=self.home)
        with mock.patch.dict(os.environ, {"ACTUALIC_CHAT_SERVER": ""}), \
                mock.patch("management.control_centre.chat.hub.server_address", return_value=""):
            self.assertIn("isn't online", hub.start())
        self.assertEqual(hub.status["state"], "off")

    def test_a_new_private_chat_is_joined_and_remembered(self):
        started = []
        hub = ChatHub(home=self.home)
        hub.start = lambda: started.append(hub.code) or "joining"
        with mock.patch.object(profile, "_lock", return_value=FakeLock()):
            code = hub.new_private()
            self.assertEqual(hub.last_private(), code)
        self.assertEqual((started, len(code) >= 16), ([code], True))
        with self.assertRaises(ValueError):
            hub.join_private("nope")
        hub.go_global()
        self.assertEqual(started[-1], GLOBAL)


@unittest.skipUnless(HAS_UI, "textual and numpy aren't installed")
class ScreenTests(TempHome):
    def app(self):
        from management.control_centre.app import ControlCentre
        from management.control_centre.demo import DemoBackend

        return ControlCentre(DemoBackend(), reduced_motion=True, quality="low")

    def test_j_opens_the_chat_and_escape_comes_back(self):
        from management.control_centre.chat.screen import ChatScreen

        async def go():
            app = self.app()
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause(0.3)
                await pilot.press("j")
                await pilot.pause(0.3)
                self.assertIsInstance(app.screen, ChatScreen)
                self.assertIn("Global", str(app.screen.query_one("#chat-top").render()))
                await pilot.press("escape")
                await pilot.pause(0.2)
                self.assertNotIsInstance(app.screen, ChatScreen)

        asyncio.run(go())

    def test_settings_save_the_profile_picture_and_eye(self):
        from management.control_centre.settings_screen import AvatarTile, SettingsScreen

        async def go():
            app = self.app()
            async with app.run_test(size=(120, 50)) as pilot:
                await pilot.pause(0.3)
                await pilot.press("comma")
                await pilot.pause(0.4)
                screen = app.screen
                self.assertIsInstance(screen, SettingsScreen)
                screen.query_one("#name").value = "Ann"
                next(t for t in screen.query(AvatarTile) if t.avatar == "citrus").action_pick()
                screen.query_one("#theme").value = "crimson"
                screen.action_save()
                await pilot.pause(0.3)
                self.assertNotIsInstance(app.screen, SettingsScreen)
                self.assertEqual(app.motion.theme, "crimson")

        asyncio.run(go())
        saved = json.loads((self.home / "chat.json").read_text(encoding="utf-8"))
        self.assertEqual((saved["name"], saved["avatar"]), ("Ann", "citrus"))
        self.assertEqual((self.home / "eye-theme").read_text(encoding="utf-8").strip(), "crimson")
