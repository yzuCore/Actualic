import sqlite3
import subprocess
import sys
from types import SimpleNamespace as NS
from unittest import mock

from management.control_centre import looking
from management.control_centre.shell_looking import ask_vps
from tests.test_shell_language import LanguageCase


class LookingCase(LanguageCase):
    def setUp(self):
        super().setUp()
        self.root = self.runtime / "bot"
        for name, text in {"bot.py": "import radio\n" + "x = 1\n" * 400, "community/radio.py": "def play():\n    return 'song'\n",
                           "config/.env": "DISCORD_TOKEN=abc", "config/console.local.json": "{}", "runtime/notes.txt": "private",
                           "config/server.key": "abc"}.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        base = sqlite3.connect(self.root / "runtime/actualic.sqlite3")
        base.executescript("""
            CREATE TABLE economy (guild TEXT, member TEXT, wallet INTEGER);
            CREATE TABLE recovery_messages (author TEXT, content TEXT);
            CREATE TABLE state (collection TEXT, record_key TEXT, value TEXT, PRIMARY KEY (collection, record_key)) WITHOUT ROWID;
            INSERT INTO recovery_messages VALUES ('7', 'a private message');
        """)
        base.executemany("INSERT INTO economy VALUES ('1', ?, ?)", [(str(n), n * 10) for n in range(100)])
        base.executemany("INSERT INTO state VALUES (?, ?, ?)", [
            ("sessions.json", "7", '"abcdef"'), ("users.json", "7", '{"protected_key": "abcdef", "layout": "compact"}'),
            ("confessions.json", "8", '{"author": "7"}')])
        base.commit()
        base.close()
        self.bots.look = lambda instance, request: looking.answer(self.root, self.root / "runtime", request)


class FileTests(LookingCase):
    def test_a_bots_folder_lists_its_files_and_databases(self):
        self.run_line("cd /instances/beta")
        self.assertEqual(self.run_line("ls").split()[:2], ["files/", "databases/"])
        shown = self.run_line("ls files")
        self.assertIn("bot.py", shown)
        self.assertNotIn("runtime", shown)
        self.run_line("cd files/community")
        self.assertEqual(self.run_line("pwd"), "/instances/beta/files/community")
        self.assertIn("return 'song'", self.run_line("cat radio.py"))
        self.assertEqual(self.shell.complete("cat r"), ["cat radio.py"])
        self.run_line("cd ../..")
        self.assertEqual(self.run_line("pwd"), "/instances/beta")

    def test_a_long_file_comes_a_page_at_a_time(self):
        self.assertIn("Lines 1 to 300 of 401", self.run_line("cat /instances/beta/files/bot.py"))
        self.assertEqual(self.run_line("cat /instances/beta/files/bot.py 301 | count"), "101")

    def test_secrets_and_anything_outside_are_never_shown(self):
        for name in ("config/.env", "config/console.local.json", "config/server.key", "runtime/notes.txt", "../report.txt",
                     "..\\report.txt", "C:/Windows/win.ini", "config/.env/../.env"):
            answer = self.run_line(f"cat '/instances/beta/files/{name}'")
            self.assertFalse(self.worked, name)
            self.assertNotIn("abc", answer, name)
        self.assertEqual(self.run_line("ls /instances/beta/files/config"), "Nothing here.")
        self.assertIn("Nothing in", self.run_line("find DISCORD_TOKEN /instances/beta/files"))

    def test_words_are_found_in_names_and_lines(self):
        found = self.run_line("find radio /instances/beta/files")
        self.assertIn("community/radio.py", found)
        self.assertIn("bot.py:1  import radio", found)


class DatabaseTests(LookingCase):
    def test_tables_are_counted_and_read_newest_first(self):
        self.run_line("cd /instances/beta/databases")
        self.assertIn("actualic.sqlite3/", self.run_line("ls"))
        self.assertRegex(self.run_line("ls actualic.sqlite3"), r"economy\s+100 rows")
        self.assertEqual(self.run_line("ls actualic.sqlite3/economy").split()[:3], ["guild", "member", "wallet"])
        page = self.run_line("cat actualic.sqlite3/economy").splitlines()
        self.assertEqual(page[1].split(), ["1", "99", "990"])
        self.assertIn("economy 41", page[-1])
        self.assertEqual(self.run_line("find 990 actualic.sqlite3/economy").splitlines()[1:], ["1      99      990"])

    def test_private_values_are_hidden_and_cannot_be_searched_for(self):
        place = "/instances/beta/databases/actualic.sqlite3/"
        self.assertNotIn("private message", self.run_line(f"cat {place}recovery_messages"))
        self.assertIn("hidden", self.run_line(f"cat {place}recovery_messages"))
        self.assertIn("No rows", self.run_line(f"find private {place}recovery_messages"))
        states = self.run_line(f"cat {place}state")
        self.assertNotIn("abcdef", states)
        self.assertNotIn("author", states)
        self.assertIn('"protected_key": "hidden"', self.bots.look("beta", {
            "do": "read", "path": "databases/actualic.sqlite3/state"})["rows"][2][2])

    def test_a_database_cannot_be_changed(self):
        base = looking.opened(self.root / "runtime", "actualic.sqlite3")
        self.addCleanup(base.close)
        with self.assertRaises(sqlite3.OperationalError):
            base.execute("DELETE FROM economy")
        for table in ("economy; DROP TABLE economy", 'economy" --', "sqlite_master"):
            with self.assertRaises(LookupError):
                looking.rows(base, table, [], 0)


class RemoteTests(LookingCase):
    def test_the_same_code_answers_from_another_computer(self):
        def ssh(command, data, timeout, check):
            self.assertNotIn("economy", command)
            return subprocess.run([sys.executable, "-I", "-B", "-", str(self.root)], input=data, capture_output=True, timeout=30)

        self.assertEqual(ask_vps(ssh, "beta", {"do": "find", "path": "databases/actualic.sqlite3/economy", "words": ["990"]})["rows"],
                         [["1", "99", "990"]])
        with self.assertRaisesRegex(LookupError, "private"):
            ask_vps(ssh, "beta", {"do": "read", "path": "files/config/.env"})

    def test_a_vps_that_does_not_answer_is_explained(self):
        for reply in (mock.Mock(side_effect=subprocess.TimeoutExpired("ssh", 1)), mock.Mock(return_value=NS(stdout=b""))):
            with self.assertRaisesRegex(LookupError, "VPS"):
                ask_vps(reply, "beta", {"do": "list", "path": "files"})
