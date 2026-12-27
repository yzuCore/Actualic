import asyncio
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from citrus import engine, link
from citrus.link import Link, LinkError

DONE = 'command { name = "done", run = function(ctx) ctx:reply("done") end }'


class LinkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_the_config_file_is_optional_and_checked(self):
        path = self.root / "bot.json"
        self.assertIsNone(Link.load(path))
        path.write_text('{"folder": "/bot", "host": "me@example.com", "options": ["-i", "k"]}', encoding="utf-8-sig")
        loaded = Link.load(path)
        self.assertEqual((loaded.folder, loaded.host, loaded.options, loaded.name),
                         ("/bot", "me@example.com", ["-i", "k"], "the bot"))
        for bad in ("{", "[]", "{}", '{"folder": 3}', '{"folder": "/b", "options": "-i"}',
                    '{"folder": "/b", "host": "-oProxyCommand=x"}'):
            path.write_text(bad, encoding="utf-8")
            with self.subTest(bad=bad), self.assertRaises(LinkError):
                Link.load(path)

    def test_unsafe_file_names_never_reach_the_bot(self):
        with mock.patch.object(Link, "_change") as change:
            for name in ("up/bot.lua", "a b.lua", "$(x).lua", ".hidden.lua", "x.py", "a.lua\n"):
                with self.subTest(name=name), self.assertRaises(LinkError):
                    Link("/bot").send(name, DONE)
        change.assert_not_called()

    def test_the_server_command_keeps_every_value_in_its_place(self):
        digest = hashlib.sha256(DONE.encode()).hexdigest()
        reply = json.dumps({"files": {"done.lua": {"sha256": digest, "commands": ["done"], "problems": []}}}).encode()
        done = subprocess.CompletedProcess([], 0, reply, b"")
        far = Link("/srv/it's here", "Actualic", "me@example.com", ["-i", "key"], "bot user")
        with mock.patch.object(link.subprocess, "run", return_value=done) as run:
            self.assertEqual(far.send("done.lua", DONE), ["done"])
        words = run.call_args.args[0]
        self.assertEqual(words[-2], "me@example.com")
        parts = shlex.split(words[-1])
        self.assertEqual(parts[:8], ["cd", "/", "&&", "sudo", "-n", "-u", "bot user", "sh"])
        self.assertEqual(parts[11:13], ["/srv/it's here", "done.lua"])
        self.assertEqual(run.call_args.kwargs["input"], DONE.encode())

    def test_taking_off_needs_the_bot_to_say_so(self):
        far = Link("/bot", "Actualic", "me@example.com")
        gone = json.dumps({"files": {"other.lua": {}}}).encode()
        still = json.dumps({"files": {"done.lua": {}}}).encode()
        for reply, words in ((b"", "hasn't confirmed"), (b"{", "hasn't confirmed"), (b"[]", "hasn't confirmed"),
                             (b'{"files": []}', "hasn't confirmed"), (still, "still loaded"), (gone, None)):
            done = subprocess.CompletedProcess([], 0, reply, b"")
            with self.subTest(reply=reply), mock.patch.object(link.subprocess, "run", return_value=done):
                if words is None:
                    far.remove("done.lua")
                else:
                    with self.assertRaisesRegex(LinkError, words):
                        far.remove("done.lua")

    def test_taking_off_a_bot_on_this_computer_waits_for_its_report(self):
        (self.root / "done.lua").write_text(DONE, encoding="utf-8")
        near = Link(str(self.root), "Actualic")
        with mock.patch.object(link, "WAIT", 0.3), self.assertRaisesRegex(LinkError, "hasn't confirmed"):
            near.remove("done.lua")
        self.assertFalse((self.root / "done.lua").exists())
        report = threading.Timer(0.3, (self.root / link.LOADED).write_text, ('{"files": {}}',))
        report.start()
        self.addCleanup(report.join)
        near.remove("done.lua")

    @unittest.skipIf(os.name == "nt", "the server side is a shell script for Linux")
    def test_the_server_waits_for_a_missing_report(self):
        report = threading.Timer(0.7, (self.root / link.LOADED).write_text, ('{"files": {}}',))
        report.start()
        self.addCleanup(report.join)
        done = subprocess.run(["sh", "-c", link.REMOVE, "sh", str(self.root), "done.lua", '"done.lua": {', "8"], capture_output=True, timeout=10)
        self.assertEqual((done.returncode, done.stdout), (0, b'{"files": {}}'))

    def test_server_problems_are_explained_in_plain_words(self):
        far = Link("/bot", "Actualic", "me@example.com")
        for outcome, words in ((subprocess.CompletedProcess([], 255, b"", b"secret detail"), "sign in"),
                               (subprocess.CompletedProcess([], 4, b"", b""), "wouldn't change"),
                               (subprocess.CompletedProcess([], 0, b"", b""), "hasn't loaded it"),
                               (subprocess.TimeoutExpired("ssh", 1), "in time"), (FileNotFoundError(), "have ssh")):
            effect = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
            with (self.subTest(words=words), mock.patch.object(link.subprocess, "run", **effect),
                  self.assertRaises(LinkError) as caught):
                far.send("done.lua", DONE)
            self.assertIn(words, str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))

    @unittest.skipUnless(engine.available(), "lupa isn't installed")
    def test_a_real_bot_folder_loads_updates_and_drops_a_script(self):
        try:
            import discord
            from discord.ext import commands

            from utilities import citrus_scripts as citrus
        except ImportError:
            self.skipTest("the bot isn't here")
        started, stop, held = threading.Event(), threading.Event(), {}

        async def bot_side():
            cog = held["cog"] = citrus.Citrus(commands.Bot(command_prefix="?", intents=discord.Intents.none()), self.root)
            await cog.cog_load()
            started.set()
            while not stop.is_set():
                await asyncio.sleep(0.02)
            await cog.cog_unload()

        with (mock.patch.dict(os.environ, {"ACTUALIC_CITRUS_SCRIPTS": str(self.root)}),
              mock.patch.object(citrus, "CHECK_EVERY", 0.05)):
            running = threading.Thread(target=lambda: asyncio.run(bot_side()))
            running.start()
            try:
                self.assertTrue(started.wait(10))
                near, group = Link(str(self.root), "Actualic"), held["cog"].citrus
                self.assertEqual(near.send("done.lua", DONE), ["done"])
                self.assertIsNotNone(group.get_command("done"))
                self.assertEqual(near.send("done.lua", DONE.replace('"done", run', '"finished", run')), ["finished"])
                self.assertIsNone(group.get_command("done"))
                with self.assertRaises(LinkError) as caught:
                    near.send("other.lua", DONE.replace('"done", run', '"reload", run'))
                self.assertIn("already a Citrus command", str(caught.exception))
                near.remove("done.lua")
                self.assertIsNone(group.get_command("finished"))
            finally:
                stop.set()
                running.join(10)


if __name__ == "__main__":
    unittest.main()
