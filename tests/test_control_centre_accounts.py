"""Signing in to the Control Centre: accounts, roles, the screen, and the plain terminal."""

import asyncio
import importlib.util
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from management.control_centre import accounts as module
from management.control_centre.accounts import Accounts, Refused, ViewOnly, manage, needed, terminal_sign_in
from management.control_centre.backend import Action
from management.control_centre.status import Snapshot

GOOD = "correct horse battery"


class FakeLock:
    """Stands in for Windows' DPAPI: only the same "Windows account" (the same salt) opens what it locked."""

    def __init__(self, salt=7):
        self.salt = salt

    def lock(self, data):
        return b"L" + bytes(b ^ self.salt for b in data)

    def unlock(self, data):
        if data[:1] != b"L":
            raise OSError("not locked")
        opened = bytes(b ^ self.salt for b in data[1:])
        if not opened.startswith(b"{"):
            raise OSError("someone else's")
        return opened


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "accounts.json"
        self.now = 1000.0
        self.accounts = Accounts(self.path, clock=lambda: self.now, lock=FakeLock())
        quick = patch.object(module, "COST", 2**4)  # full-strength hashing is checked once, below
        quick.start()
        self.addCleanup(quick.stop)

    def refused(self, words, work, *args, **options):
        with self.assertRaisesRegex(Refused, words):
            work(*args, **options)


class AccountTests(Folder):
    def test_the_first_account_owns_it_and_later_ones_only_look(self):
        self.assertTrue(self.accounts.empty())
        self.assertEqual(self.accounts.create("Yzu", GOOD)[1], "owner")
        self.assertEqual(self.accounts.create("Friend", GOOD)[1], "viewer")
        self.assertEqual(self.accounts.sign_in("  yZU ", GOOD), ("Yzu", "owner"))
        self.refused("taken", self.accounts.create, "yzu", GOOD)

    def test_the_file_holds_no_password_or_recovery_code(self):
        codes = self.accounts.create("Yzu", GOOD)[2]
        words = self.path.read_text("utf-8")
        for secret in (GOOD, *codes):
            self.assertNotIn(secret, words)

    def test_passwords_are_hashed_at_full_strength(self):
        with patch.object(module, "COST", 2**15):
            stored = module.hash_password(GOOD)
        self.assertTrue(stored.startswith("32768$") and module.check_password(GOOD, stored))
        self.assertFalse(module.check_password(GOOD + "x", stored) or module.check_password(GOOD, "damaged"))

    def test_weak_passwords_and_odd_names_are_refused(self):
        for password in ("short", "aaaaaaaaaaaaaa", "Yzuzu12345"):
            with self.subTest(password):
                self.refused("password", self.accounts.create, "Yzuzu", password)
        self.refused("letters", self.accounts.create, "<b>", GOOD)

    def test_wrong_tries_lead_to_longer_and_longer_waits(self):
        self.accounts.create("Yzu", GOOD)
        for _ in range(4):
            self.refused("don't match", self.accounts.sign_in, "Yzu", "wrong")
        self.refused("Wait", self.accounts.sign_in, "Yzu", GOOD)
        self.now += 5
        self.assertEqual(self.accounts.sign_in("Yzu", GOOD)[0], "Yzu")
        self.refused("^That name and password don't match.$", self.accounts.sign_in, "Nobody", GOOD)

    def test_a_recovery_code_works_once(self):
        code = self.accounts.create("Yzu", GOOD)[2][0]
        self.assertEqual(self.accounts.sign_in("Yzu", code.lower().replace("-", " "), code=True)[0], "Yzu")
        self.refused("don't match", self.accounts.sign_in, "Yzu", code, code=True)
        self.accounts.set_password("Yzu", "another good password")
        self.refused("don't match", self.accounts.sign_in, "Yzu", GOOD)

    def test_there_is_always_an_owner(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.create("Friend", GOOD)
        self.refused("at least one owner", self.accounts.change, "Yzu", "viewer")
        self.refused("at least one owner", self.accounts.change, "Yzu")
        self.accounts.change("Friend", "owner")
        self.accounts.change("Yzu")
        self.assertEqual(self.accounts.everyone(), [("Friend", "owner")])

    def test_a_damaged_file_never_lets_a_new_owner_in(self):
        for words in ("", "{", "[]", '{"accounts": 1}'):
            with self.subTest(words):
                self.path.write_text(words, "utf-8")
                self.refused("can't be read", self.accounts.empty)
                self.refused("can't be read", self.accounts.create, "Thief", GOOD)
                self.assertEqual(self.path.read_text("utf-8"), words)


class RememberTests(Folder):
    def test_a_remembered_pc_skips_the_password_and_keeps_no_key_in_the_clear(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.remember("yzu")
        self.assertEqual(self.accounts.recall(), ("Yzu", "owner"))
        locked = self.accounts.remembered_path.read_bytes()
        self.assertNotIn(b"key", locked)
        self.assertNotIn(b"key", self.path.read_bytes())

    def test_remembering_lasts_thirty_days_from_the_last_visit(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.remember("Yzu")
        self.now += 29 * 86400
        self.assertIsNotNone(self.accounts.recall())  # starts the thirty days again
        self.now += 29 * 86400
        self.assertIsNotNone(self.accounts.recall())
        self.now += 31 * 86400
        self.assertIsNone(self.accounts.recall())
        self.assertFalse(self.accounts.remembered_path.exists())

    def test_sign_out_and_a_new_password_both_forget_the_pc(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.remember("Yzu")
        self.assertTrue(self.accounts.forget())
        self.assertIsNone(self.accounts.recall())
        self.assertFalse(self.accounts.forget())
        self.accounts.remember("Yzu")
        self.accounts.set_password("Yzu", "another good password")
        self.assertIsNone(self.accounts.recall())

    def test_another_windows_account_or_a_removed_person_gets_nothing(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.create("Friend", GOOD)
        self.accounts.remember("Friend")
        stranger = Accounts(self.path, clock=lambda: self.now, lock=FakeLock(salt=99))
        self.assertIsNone(stranger.recall())
        self.accounts.remember("Friend")
        self.accounts.change("Friend")
        self.assertIsNone(self.accounts.recall())

    def test_without_a_lock_nothing_is_remembered(self):
        accounts = Accounts(self.path, clock=lambda: self.now, lock=None)
        accounts.create("Yzu", GOOD)
        accounts.remember("Yzu")
        self.assertFalse(accounts.can_remember or accounts.remembered_path.exists())
        self.assertIsNone(accounts.recall())

    def test_the_terminal_sign_in_uses_a_remembered_pc(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.remember("Yzu")
        never = lambda *_: self.fail("asked for a password")  # noqa: E731
        self.assertEqual(terminal_sign_in(self.accounts, never, never, lambda _: None), ("Yzu", "owner"))

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_windows_lock_opens_only_what_it_locked(self):
        lock = module.WindowsLock()
        locked = lock.lock(b'{"name": "yzu"}')
        self.assertNotIn(b"yzu", locked)
        self.assertEqual(lock.unlock(locked), b'{"name": "yzu"}')
        with self.assertRaises(OSError):
            lock.unlock(b"not locked at all")


class TerminalTests(Folder):
    def test_signing_in_from_a_terminal_gives_up_after_three_tries(self):
        self.accounts.create("Yzu", GOOD)
        said = []
        self.assertIsNone(terminal_sign_in(self.accounts, lambda _: "Yzu", lambda *_: "wrong", said.append))
        self.assertEqual(len(said), 3)
        self.assertEqual(terminal_sign_in(self.accounts, lambda _: "Yzu", lambda *_: GOOD, said.append), ("Yzu", "owner"))

    def test_the_first_terminal_sign_in_makes_the_owner(self):
        said = []
        person = terminal_sign_in(self.accounts, lambda _: "Yzu", lambda *_: GOOD, said.append)
        self.assertEqual((person, len(said)), (("Yzu", "owner"), 8))

    def test_an_owner_manages_people_and_a_viewer_cannot(self):
        self.accounts.create("Yzu", GOOD)
        typed = iter(["Yzu", "add Best Friend", "role Best Friend owner", "role Best Friend viewer", "list", "exit"])
        said = []
        manage(self.accounts, lambda _: next(typed), lambda *_: GOOD, said.append)
        self.assertIn(("Best Friend", "viewer"), self.accounts.everyone())
        typed = iter(["Best Friend", "remove Yzu", "role Best Friend owner", "exit"])
        manage(self.accounts, lambda _: next(typed), lambda *_: GOOD, said.append)
        self.assertEqual(said[-2:], ["Only an owner can do that."] * 2)

    def test_scripts_can_look_but_not_change_anything(self):
        from management.control_centre import __main__ as entry

        backend = SimpleNamespace(demo=False, actions=lambda: ["stop"], title="x")
        with patch.dict(os.environ, {"ACTUALIC_CENTRE_ACCOUNTS": str(self.path)}), patch.object(entry, "interactive", return_value=False):
            os.environ.pop("SSH_CONNECTION", None)
            self.assertEqual((entry.guarded(backend).actions(), entry.guarded(backend).title), ([], "x"))

    def test_demo_data_and_ssh_need_no_sign_in(self):
        live = SimpleNamespace(demo=False)
        with patch.dict(os.environ):
            os.environ.pop("SSH_CONNECTION", None)
            self.assertIsNotNone(needed(live))
            self.assertIsNone(needed(SimpleNamespace(demo=True)))
            self.assertIsNone(needed(SimpleNamespace(demo=False, replay=True)))
            os.environ["SSH_CONNECTION"] = "somewhere"
            self.assertIsNone(needed(live))


class LiveBackend:
    title, demo, instances, classic = "test", False, ("production",), True

    def __init__(self):
        self.ran, self.read = [], 0

    def snapshots(self):
        self.read += 1
        return {"production": Snapshot("production", reachable=True, running=True)}

    def logs(self):
        return []

    def actions(self):
        return [Action("x", "Stop", lambda *_: self.ran.append("stop"), instances=self.instances)]


@unittest.skipUnless(all(importlib.util.find_spec(name) for name in ("textual", "numpy")), "needs the console packages")
class ScreenTests(Folder, unittest.IsolatedAsyncioTestCase):
    def centre(self, still=True):
        from management.control_centre.app import ControlCentre

        self.backend = LiveBackend()
        return ControlCentre(self.backend, reduced_motion=still, quality="low", accounts=self.accounts)

    async def fill(self, app, pilot, **values):
        from textual.widgets import Input

        for name, value in values.items():
            app.screen.query_one("#" + name, Input).value = value
        await pilot.click("#go")
        await self.until(app, pilot, lambda: not getattr(app.screen, "busy", False))

    async def until(self, app, pilot, ready):
        for _ in range(200):
            await pilot.pause(0.02)
            if ready():
                return
        self.fail("the screen never got there")

    async def test_nothing_is_read_or_run_before_signing_in(self):
        self.accounts.create("Yzu", GOOD)
        app = self.centre()
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause(0.1)
            app.screen.query_one("#go").focus()
            await pilot.press("x", "c", "q", "colon")
            await self.fill(app, pilot, name="Yzu", secret="wrong password")
            self.assertEqual((self.backend.read, self.backend.ran, app.person), (0, [], None))
            await self.fill(app, pilot, name="Yzu", secret=GOOD)
            await self.until(app, pilot, lambda: self.backend.read)
            self.assertEqual(app.person, ("Yzu", "owner"))
            await pilot.press("x")
            await self.until(app, pilot, lambda: self.backend.ran)

    async def test_a_viewer_has_no_actions_in_the_app_or_its_shell(self):
        self.accounts.create("Yzu", GOOD)
        self.accounts.create("Friend", GOOD)
        app = self.centre()
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause(0.1)
            await self.fill(app, pilot, name="Friend", secret=GOOD)
            await self.until(app, pilot, lambda: self.backend.read)
            await pilot.press("x", "c")
            await pilot.pause(0.1)
            self.assertTrue(app.is_running)
            self.assertEqual((app.ops, app.shell.actions, self.backend.ran), ([], {}, []))
            self.assertIsNone(app.shell.resolve("stop"))
            self.assertIsInstance(app.shell.backend, ViewOnly)

    async def test_the_owner_is_made_on_the_first_visit_with_codes(self):
        app = self.centre()
        async with app.run_test(size=(130, 44)) as pilot:
            await pilot.pause(0.1)
            await self.fill(app, pilot, name="Yzu", secret=GOOD, again="something else")
            self.assertTrue(self.accounts.empty())
            await self.fill(app, pilot, name="Yzu", secret=GOOD, again=GOOD)
            await self.until(app, pilot, lambda: app.screen.mode == "codes")
            await pilot.click("#go")
            await self.until(app, pilot, lambda: app.person)
            self.assertEqual(app.person, ("Yzu", "owner"))

    async def test_a_forgotten_password_is_replaced_with_a_code(self):
        code = self.accounts.create("Yzu", GOOD)[2][0]
        app = self.centre()
        async with app.run_test(size=(80, 40)) as pilot:
            await pilot.pause(0.1)
            await pilot.press("f2")
            await self.fill(app, pilot, name="Yzu", secret=code)
            await self.until(app, pilot, lambda: app.screen.mode == "renew")
            await self.fill(app, pilot, secret="another good password", again="another good password")
            await self.until(app, pilot, lambda: app.screen.mode == "codes")
        self.assertEqual(self.accounts.sign_in("Yzu", "another good password")[1], "owner")

    async def test_the_welcome_plays_and_then_lets_you_in(self):
        self.accounts.create("Yzu", GOOD)
        app = self.centre(still=False)
        with patch("management.control_centre.sign_in.WELCOME_SECONDS", 0.2):
            async with app.run_test(size=(130, 40)) as pilot:
                await pilot.pause(0.1)
                await self.fill(app, pilot, name="Yzu", secret=GOOD)
                await self.until(app, pilot, lambda: self.backend.read)
                self.assertEqual(app.person, ("Yzu", "owner"))

    async def test_leaving_the_sign_in_closes_the_app(self):
        self.accounts.create("Yzu", GOOD)
        app = self.centre()
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause(0.1)
            await pilot.press("escape")
            await pilot.pause(0.1)
        self.assertEqual((app.return_value, self.backend.read), (None, 0))

    async def test_ticking_remember_skips_the_next_sign_in_until_sign_out(self):
        from textual.widgets import Checkbox

        self.accounts.create("Yzu", GOOD)
        app = self.centre()
        async with app.run_test(size=(130, 40)) as pilot:
            await pilot.pause(0.1)
            app.screen.query_one("#remember", Checkbox).value = True
            await self.fill(app, pilot, name="Yzu", secret=GOOD)
            await self.until(app, pilot, lambda: self.backend.read)
        again = self.centre()
        async with again.run_test(size=(130, 40)) as pilot:
            await self.until(again, pilot, lambda: self.backend.read)
            self.assertEqual(again.person, ("Yzu", "owner"))
            await asyncio.to_thread(again.shell.run_line, "sign out")
            await self.until(again, pilot, lambda: not self.accounts.remembered_path.exists())
        third = self.centre()
        async with third.run_test(size=(130, 40)) as pilot:
            await pilot.pause(0.2)
            self.assertEqual((third.person, self.backend.read), (None, 0))
