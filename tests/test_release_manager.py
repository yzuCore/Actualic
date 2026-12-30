import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from management.release_manager import checks, suite, wording
from management.release_manager.edits import Edit, Look, look
from management.release_manager.manager import Manager, Stop, next_version

NOTES = "config/release_notes.json"
MANIFEST = "management/source-manifest.txt"
CARD = 'def footer():\n    return "Made with Last.fm"\n\n\ndef title(name):\n    return f"Now playing for {name}"\n'
QUOTES = """import unittest
from lastfm.card import footer, title


class CardTests(unittest.TestCase):
    def test_footer(self):
        self.assertIn('Made with Last.fm', footer())

    def test_title(self):
        self.assertEqual(title('Sam'), 'Now playing for Sam')

    def test_unrelated(self):
        self.assertTrue('Made with Last.fm')
"""
LISTED = ["bot.py", "lastfm/card.py", "core/words.py", "tests/test_card.py", NOTES]


def run(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def notes(version):
    return json.dumps({"version": version, "title": "A release", "description": "Things.", "sections": []}, indent=2) + "\n"


class Bots:
    def __init__(self, production, beta):
        self.now = {"production": dict(production), "beta": dict(beta)}
        self.before = {}
        self.sent = []
        self.refuse = False

    def versions(self):
        return {bot: json.loads(files[NOTES])["version"] for bot, files in self.now.items()}

    def files(self, bot):
        return dict(self.now[bot])

    def update(self, bot, package):
        import io
        import tarfile

        self.sent.append(bot)
        if self.refuse:
            raise RuntimeError("The server refused it: a test failed")
        with tarfile.open(fileobj=io.BytesIO(package), mode="r:gz") as bundle:
            files = {item.name: bundle.extractfile(item).read() for item in bundle.getmembers()}
        self.before[bot], self.now[bot] = self.now[bot], files
        return "update complete"

    def rollback(self, bot):
        self.now[bot], self.before[bot] = self.before[bot], self.now[bot]
        return "rollback complete"


class ReleaseCase(unittest.TestCase):
    prepared = None

    @classmethod
    def setUpClass(cls):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(scratch.cleanup)
        cls.prepared = Path(scratch.name).resolve()
        cls().prepare(cls.prepared)

    def setUp(self):
        scratch = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(scratch.cleanup)
        self.home = Path(scratch.name).resolve() / "home"
        shutil.copytree(self.prepared, self.home)
        self.origin, self.root, self.folder = (self.home / name for name in ("origin.git", "work", "upload"))
        run(self.root, "remote", "set-url", "origin", str(self.origin))
        code = json.loads((self.home / "bots.json").read_text(encoding="utf-8"))
        self.bots = Bots(*({name: text.encode() for name, text in code[bot].items()} for bot in ("production", "beta")))
        self.results = (5, [])
        self.manager = Manager(self.folder, self.root, self.bots, self.home / "runtime",
                               tests=lambda tree, times, emit: self.results)

    def prepare(self, home):
        self.home = home
        self.origin, self.root, self.folder = (self.home / name for name in ("origin.git", "work", "upload"))
        run(self.home, "init", "-q", "--bare", "-b", "main", str(self.origin))
        run(self.home, "init", "-q", "-b", "main", str(self.root))
        for key, value in (("user.name", "someone"), ("user.email", "someone@users.noreply.github.com"), ("core.autocrlf", "false")):
            run(self.root, "config", key, value)
        run(self.root, "remote", "add", "origin", str(self.origin))
        self.write(self.root, {"bot.py": "print('hello')\n", "lastfm/card.py": CARD, "core/words.py": "HELLO = 'Hello there'\n",
                               "lastfm/__init__.py": "", "tests/__init__.py": "", "tests/test_card.py": QUOTES, NOTES: notes("2026.01.01.1"), MANIFEST: "\n".join(LISTED) + "\n"})
        self.save("Release", "main")
        run(self.root, "tag", "v2026.01.01.1")
        run(self.root, "push", "-q", "origin", "main", "--tags")
        production = self.files(self.root)
        run(self.root, "switch", "-q", "-c", "beta/2026.01.01.2-dev")
        self.write(self.root, {"lastfm/card.py": CARD + "\n\ndef beta_only():\n    return 1\n", NOTES: notes("2026.01.01.2-dev")})
        self.save("Beta", "beta/2026.01.01.2-dev")
        code = {"production": production, "beta": self.files(self.root)}
        (home / "bots.json").write_text(json.dumps({bot: {name: data.decode() for name, data in files.items()}
                                                    for bot, files in code.items()}), encoding="utf-8")
        run(self.root, "switch", "-q", "-c", "work")
        shutil.copytree(self.root, self.folder, ignore=shutil.ignore_patterns(".git"))
        for name, data in production.items():
            (self.folder / name).write_bytes(data)

    def write(self, folder, files):
        for name, text in files.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_text(text, encoding="utf-8", newline="\n")

    def save(self, message, branch):
        run(self.root, "add", "-A")
        run(self.root, "commit", "-q", "-m", message)

    def files(self, folder):
        return {name: (folder / name).read_bytes() for name in [*LISTED, MANIFEST]}

    def edit(self, old="Made with Last.fm", new="Powered by Last.fm", name="lastfm/card.py"):
        path = self.folder / name
        path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


class LookTests(ReleaseCase):
    def test_only_real_edits_to_listed_files_are_found(self):
        path = self.folder / "core/words.py"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        self.write(self.folder, {"config/.env": "TOKEN=private\n", "lastfm/extra.py": "x = 1\n"})
        self.assertEqual(look(self.folder, self.root).edits, [])
        self.edit()
        found = look(self.folder, self.root)
        self.assertEqual([edit.name for edit in found.edits], ["lastfm/card.py"])
        self.assertEqual(found.edits[0].changed(), (['    return "Made with Last.fm"'], ['    return "Powered by Last.fm"']))
        self.assertEqual(found.unlisted, ["lastfm/extra.py"])

    def test_a_folder_that_cannot_be_compared_says_why(self):
        self.assertIn("doesn't exist", look(self.home / "nowhere", self.root).problem)
        (self.folder / NOTES).write_text(notes("2020.01.01.1"), encoding="utf-8")
        self.assertIn("no release called 2020.01.01.1", look(self.folder, self.root).problem)
        (self.folder / NOTES).write_text("{", encoding="utf-8")
        self.assertIn("can't be read", look(self.folder, self.root).problem)

    def test_version_numbers_never_repeat_or_go_backwards(self):
        from datetime import datetime, timezone

        now = datetime(2026, 1, 2, tzinfo=timezone.utc)
        self.assertEqual(next_version(["2026.01.01.9"], now), "2026.01.02.1")
        self.assertEqual(next_version(["2026.01.02.3-dev", "2026.01.02.4", "nonsense"], now), "2026.01.02.5")
        self.assertEqual(next_version(["2026.01.03.2"], now), "2026.01.03.3")


class JudgeTests(unittest.TestCase):
    def verdict(self, old, new, name="lastfm/card.py"):
        found = Look(Path("."), "1", "base", [Edit(name, old.encode(), new.encode())])
        return checks.judge(found)

    def stops(self, *args, **kwargs):
        return " ".join(finding.text for finding in self.verdict(*args, **kwargs) if finding.stop)

    def test_changing_wording_or_numbers_is_allowed_straight_away(self):
        self.assertEqual(self.verdict(CARD, CARD.replace("Made with", "Powered by")), [])
        self.assertEqual(self.verdict("LIMIT = 5\n", "LIMIT = 6\n"), [])

    def test_changing_code_is_allowed_with_a_warning(self):
        found = self.verdict("x = a + b\n", "x = a - b\n")
        self.assertTrue(checks.allowed(found))
        self.assertIn("changes code", found[0].text)

    def test_anything_risky_is_stopped_with_its_reason(self):
        wrapped = "@commands.has_permissions(ban_members=True)\nasync def ban(ctx): pass\n"
        for old, new, reason in (
            (wrapped, "async def ban(ctx): pass\n", "permission"),
            ("x = 1\n", "x = (\n", "won't run"),
            ("x = 1\n", "import os\nos.remove('a')\nx = 1\n", "deletes files"),
            ('x = "Hi {name}"\n', 'x = "Hi {user}"\n', "placeholder"),
            ('x = "fm_bar"\n', 'x = "fm bar"\n', "name the code uses"),
            ('x = "SELECT a FROM b"\n', 'x = "SELECT c FROM b"\n', "database query"),
            ('x = "Hi"\n', 'x = "@everyone hi"\n', "@everyone"),
            ('x = "Hi"\n', 'x = "ghp_' + "a1" * 15 + '"\n', "GitHub token"),
            ('x = "Hi"\n', 'x = "Call 93.184.215.14"\n', "public IP address"),
        ):
            with self.subTest(reason=reason):
                self.assertIn(reason, self.stops(old, new))

    def test_protected_places_and_large_edits_need_a_proper_look(self):
        for name in ("security/badwords.py", "moderation/x.py", "database/x.py", "config/requirements.txt", "tests/test_x.py", "bot.py"):
            with self.subTest(name=name):
                self.assertTrue(self.stops('x = "a b"\n', 'x = "c d"\n', name=name))
        big = "\n".join(f'a{n} = "one two"' for n in range(150))
        self.assertIn("lines changed", self.stops(big, big.replace("two", "three")))
        many = Look(Path("."), "1", "b", [Edit(f"core/a{n}.py", b"x = 1\n", b"x = 2\n") for n in range(11)])
        self.assertFalse(checks.allowed(checks.judge(many)))
        self.assertFalse(checks.allowed(checks.judge(Look(Path("."), "1", "b", [], ["core/gone.py"]))))


class WordingTests(unittest.TestCase):
    def follow(self, new, tests=QUOTES):
        with tempfile.TemporaryDirectory() as folder:
            for name, text in (("lastfm/__init__.py", ""), ("lastfm/card.py", new), ("tests/__init__.py", ""), ("tests/test_card.py", tests)):
                (Path(folder) / name).parent.mkdir(exist_ok=True)
                (Path(folder) / name).write_text(text, encoding="utf-8")
            changed = wording.follow(folder, [Edit("lastfm/card.py", CARD.encode(), new.encode())])
            return changed, (Path(folder) / "tests/test_card.py").read_text(encoding="utf-8")

    def test_a_failing_quote_follows_the_new_words(self):
        changed, text = self.follow(CARD.replace("Made with", "Powered by"))
        self.assertEqual(changed, ["tests/test_card.py"])
        self.assertEqual(text, QUOTES.replace("'Made with Last.fm', footer", "'Powered by Last.fm', footer"))

    def test_a_failure_that_is_not_a_quote_is_left_alone(self):
        counted = QUOTES + "\n    def test_length(self):\n        self.assertEqual(len(footer()), 17)\n"
        self.assertEqual(self.follow(CARD.replace("Made with", "Powered by"), counted), ([], counted))
        self.assertEqual(self.follow(CARD.replace('return "Made with Last.fm"', "return None")), ([], QUOTES))
        self.assertEqual(self.follow(CARD.replace("Made with", "Sam's work with")), ([], QUOTES))

    def test_part_of_a_quote_or_an_unclear_one_is_never_guessed(self):
        changes = wording.swaps([Edit("a.py", b'x = "Nothing here yet. Try again."', b'x = "Empty for now. Try again."')])
        self.assertEqual(wording.reworded("Nothing here yet.", changes), "Empty for now.")
        for quote in ("here yet", "Try again.", "yet", "Something else"):
            with self.subTest(quote=quote):
                self.assertIsNone(wording.reworded(quote, changes))


class ReleaseTests(ReleaseCase):
    def test_an_edit_goes_to_beta_then_production_then_everywhere(self):
        before = self.bots.files("production")
        self.edit()
        said = []
        self.manager.try_on_beta("Better footer", "", said.append)
        beta = self.bots.files("beta")["lastfm/card.py"].decode()
        self.assertIn("Powered by", beta)
        self.assertIn("beta_only", beta)
        self.assertEqual(self.bots.files("production"), before)
        self.manager.release(said.append)
        live = self.bots.files("production")
        version = self.bots.versions()["production"]
        self.assertIn(b"Powered by", live["lastfm/card.py"])
        self.assertNotIn(b"beta_only", live["lastfm/card.py"])
        self.assertEqual({name for name in live if live[name] != before[name]}, {"lastfm/card.py", "tests/test_card.py", NOTES})
        self.assertIn(b"'Powered by Last.fm', footer", live["tests/test_card.py"])
        self.assertTrue(any("quoted the old words" in line for line in said))
        self.assertEqual(json.loads(live[NOTES])["title"], "Better footer")
        self.assertIn("Updated through Release Manager", json.loads(live[NOTES])["description"])
        self.assertIn(b"Powered by", (self.folder / "lastfm/card.py").read_bytes())
        self.assertEqual(look(self.folder, self.root).edits, [])
        self.assertIn(f"v{version}", run(self.root, "ls-remote", "--tags", "origin"))
        self.assertIn("Powered by", run(self.root, "show", "origin/main:lastfm/card.py"))
        self.assertIn("Powered by", (self.root / "lastfm/card.py").read_text(encoding="utf-8"))
        self.assertEqual(self.manager.missing(self.manager.last()), [])
        self.assertEqual(len(run(self.root, "worktree", "list").splitlines()), 1)

    def test_undo_puts_the_bot_and_every_copy_back(self):
        before = self.bots.files("production")
        self.edit()
        self.manager.try_on_beta()
        self.manager.release()
        said = self.manager.undo()
        self.assertNotIn("But", said)
        self.assertEqual(self.bots.files("production"), before)
        self.assertIn("Made with", (self.folder / "lastfm/card.py").read_text(encoding="utf-8"))
        self.assertIn("Made with", run(self.root, "show", "origin/main:lastfm/card.py"))
        self.assertIn("Made with", (self.root / "lastfm/card.py").read_text(encoding="utf-8"))
        self.assertEqual(self.manager.undo_target()[0], "beta")
        self.edit(new="Thanks to Last.fm")
        self.manager.try_on_beta()
        self.assertNotIn(b"Powered by", self.bots.files("beta")["lastfm/card.py"])
        self.manager.release()
        self.assertIn(b"Thanks to", self.bots.files("production")["lastfm/card.py"])

    def test_undoing_beta_keeps_the_edits_in_the_folder(self):
        before = self.bots.files("beta")
        self.edit()
        self.manager.try_on_beta()
        self.assertIn("still in the folder", self.manager.undo())
        self.assertEqual(self.bots.files("beta"), before)
        self.assertEqual(len(look(self.folder, self.root).edits), 1)
        self.assertIsNone(self.manager.undo_target()[0])

    def test_a_second_try_replaces_the_first_one_on_beta(self):
        self.edit()
        self.manager.try_on_beta()
        self.edit("Powered by Last.fm", "Made with Last.fm")
        self.edit("Hello there", "Hi there", "core/words.py")
        self.manager.try_on_beta()
        beta = self.bots.files("beta")
        self.assertIn(b"Made with", beta["lastfm/card.py"])
        self.assertIn(b"beta_only", beta["lastfm/card.py"])
        self.assertIn(b"Hi there", beta["core/words.py"])

    def test_production_only_gets_exactly_what_beta_tried(self):
        self.edit()
        with self.assertRaisesRegex(Stop, "on beta first"):
            self.manager.release()
        self.manager.try_on_beta()
        self.edit("Hello there", "Hi there", "core/words.py")
        with self.assertRaisesRegex(Stop, "changed since"):
            self.manager.release()
        self.assertEqual(self.bots.sent, ["beta"])

    def test_nothing_is_sent_when_a_check_or_test_fails(self):
        with self.assertRaisesRegex(Stop, "no edits"):
            self.manager.try_on_beta()
        self.edit()
        self.results = (5, ["test_footer: AssertionError: old words"])
        with self.assertRaisesRegex(Stop, "test_footer"):
            self.manager.try_on_beta()
        self.results = (5, [])
        self.edit("print", "exit", "bot.py")
        with self.assertRaisesRegex(Stop, "proper look"):
            self.manager.try_on_beta()
        self.assertEqual(self.bots.sent, [])

    def test_a_live_file_that_differs_from_git_is_never_replaced(self):
        self.edit()
        self.bots.now["beta"]["lastfm/card.py"] += b"# fixed by hand\n"
        with self.assertRaisesRegex(Stop, "isn't what Git says"):
            self.manager.try_on_beta()
        self.assertEqual(self.bots.sent, [])

    def test_a_refused_release_leaves_everything_as_it_was(self):
        self.edit()
        self.manager.try_on_beta()
        self.bots.refuse = True
        with self.assertRaisesRegex(RuntimeError, "refused"):
            self.manager.release()
        self.assertIsNone(self.manager.last())
        self.assertEqual(len(look(self.folder, self.root).edits), 1)
        self.bots.refuse = False
        self.manager.release()
        self.assertIn(b"Powered by", self.bots.files("production")["lastfm/card.py"])

    def test_an_interrupted_release_is_finished_and_not_repeated(self):
        self.edit()
        self.manager.try_on_beta()
        away = self.home / "away.git"
        real = self.bots.update

        def update(bot, package):
            said = real(bot, package)
            self.origin.rename(away)
            return said
        self.bots.update = update
        self.assertIn("Still to do", self.manager.release())
        self.assertIn("recorded", self.manager.missing(self.manager.last()))
        away.rename(self.origin)
        self.assertEqual(self.manager.finish(), "")
        self.assertEqual(self.manager.missing(self.manager.last()), [])
        self.assertIn("Powered by", run(self.root, "show", "origin/main:lastfm/card.py"))
        self.assertEqual(self.bots.sent, ["beta", "production"])

    def test_edits_and_unfinished_work_made_meanwhile_are_left_alone(self):
        self.edit()
        self.manager.try_on_beta()
        real = self.bots.update

        def update(bot, package):
            self.edit("Hello there", "My new edit", "core/words.py")
            return real(bot, package)
        self.bots.update = update
        (self.root / "bot.py").write_text("print('half done')\n", encoding="utf-8")
        said = []
        self.assertIn("words.py", self.manager.release(said.append))
        self.assertIn("My new edit", (self.folder / "core/words.py").read_text(encoding="utf-8"))
        self.assertIn("half done", (self.root / "bot.py").read_text(encoding="utf-8"))
        self.assertTrue(any("unfinished work" in line for line in said))


class SuiteTests(unittest.TestCase):
    def test_every_test_runs_once_and_failures_are_named(self):
        with tempfile.TemporaryDirectory() as folder:
            tests = Path(folder) / "tests"
            tests.mkdir()
            (tests / "__init__.py").write_text("", encoding="utf-8")
            for name, check in (("one", "self.assertTrue(True)"), ("two", "self.assertEqual(1, 2)")):
                (tests / f"test_{name}.py").write_text(
                    f"import unittest\nclass T(unittest.TestCase):\n    def test_{name}(self):\n        {check}\n", encoding="utf-8")
            ran, wrong = suite.run(folder, Path(folder) / "times.json", processes=2)
            self.assertEqual(ran, 2)
            self.assertEqual(len(wrong), 1)
            self.assertIn("test_two: AssertionError: 1 != 2", wrong[0])
            (tests / "test_two.py").unlink()
            self.assertEqual(suite.run(folder, processes=2), (1, []))


if __name__ == "__main__":
    unittest.main()
