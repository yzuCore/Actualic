import asyncio
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import zipfile

from ecosystem import museum, samples

COMMAND = '@bot.command(name="{0}")\nasync def {0}(ctx): pass\n'


def packed(files, day=(2026, 6, 1)):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, text in files.items():
            archive.writestr(zipfile.ZipInfo(name, (*day, 12, 0, 0)), text)
    return museum.ZipShelf(stream.getvalue)


class CollectionTests(unittest.TestCase):
    def test_reading_a_version_never_runs_it(self):
        with TemporaryDirectory() as folder:
            mark = Path(folder) / "ran"
            source = f"open({str(mark)!r}, 'w').close()\n" + COMMAND.format("ping")
            version = museum.read_version(packed({"bot.py": source}), "old.zip")
            self.assertEqual(version.commands, {"ping"})
            self.assertFalse(mark.exists())

    def test_databases_and_settings_are_counted_but_never_listed_or_opened(self):
        private = {".env": "DISCORD_TOKEN=x", "data.json": "{}", "runtime/actualic.sqlite3": "x", "runtime/state.py": "x",
                   "old.db": "x", ".env.backup": "x"}
        version = museum.read_version(packed({"bot.py": COMMAND.format("ping"), **private}), "old.zip")
        self.assertEqual(list(version.files), ["bot.py"])
        self.assertEqual(version.private, len(private))
        for name in private:
            with self.subTest(name=name), self.assertRaises(ValueError):
                version.text(name)
        with self.assertRaises(ValueError):
            version.text("../../config/.env")

    def test_credentials_left_in_old_code_are_blanked(self):
        token = ".".join(("M" + "a1" * 12, "Gabc12", "x" * 30))
        secrets = {
            f'bot.run("{token}")': token, 'LASTFM_API_KEY = "0123abcd"': "0123abcd",
            '{"password": "hunter22"}': "hunter22", 'url = "https://discord.com/api/webhooks/1/abc"': "webhooks",
            "# ask someone@example.com": "someone@", f'KEY = "{"a1b2" * 10}"': "a1b2a1b2",
            'db = "postgres://user:letmein@host/db"': "letmein",
        }
        for line, secret in secrets.items():
            with self.subTest(line=line):
                self.assertNotIn(secret, museum.redact(line))
        plain = 'TOKEN = os.getenv("DISCORD_TOKEN")\nembed = discord.Embed(title="Now playing")\n'
        self.assertEqual(museum.redact(plain), plain)

    def test_command_names_come_from_decorators(self):
        source = b'''
@bot.group(name="sticky")
async def sticky_group(ctx): pass
@sticky_group.command()
async def clear(ctx): pass
@register("wk", "Who knows")
async def whoknows(ctx): pass
@commands.hybrid_command()
async def roll(self, ctx): pass
@helper("not a command")
def other(): pass
'''
        self.assertEqual(museum.commands_in(source), {"sticky", "sticky clear", "wk", "roll"})
        self.assertEqual(museum.commands_in(b"def broken(:"), frozenset())

    def test_versions_are_sorted_merged_and_compared(self):
        old = {"corgi.py": COMMAND.format("ping") + COMMAND.format("joke")}
        new = {"Bot/bot.py": "from lastfm import fm\n" + COMMAND.format("ping"), "Bot/lastfm/fm.py": COMMAND.format("fm"),
               "Bot/config/release_notes.json": '{"version": "2026.06.01.1"}'}
        versions, unreadable = museum.collect([
            ("new.zip", packed(new), None), ("old.zip", packed(old, (2025, 2, 4)), None),
            ("copy.zip", packed(old, (2025, 2, 5)), None), ("notes.zip", packed({"readme.md": "hello"}), None),
            ("broken.zip", museum.ZipShelf(lambda: b"not a zip"), None)])
        self.assertEqual([item.title for item in versions], ["Corgi", "2026.06.01.1"])
        self.assertEqual((versions[0].also, unreadable), (["copy.zip"], ["broken.zip"]))
        found = museum.compare(*versions)
        self.assertEqual((found["added"], found["removed"]), (["fm"], ["joke"]))
        self.assertIs(museum.first_seen(versions, "fm"), versions[1])

    def test_a_save_with_missing_packages_is_marked_partial(self):
        files = {"bot.py": "from core import theme\n" + COMMAND.format("ping")}
        self.assertTrue(museum.read_version(packed(files), "part.zip").partial)
        files["core/theme.py"] = "BLUE = 1\n"
        self.assertFalse(museum.read_version(packed(files), "whole.zip").partial)

    def test_oversized_archives_are_refused(self):
        with patch.object(museum, "MAX_TOTAL", 10):
            versions, unreadable = museum.collect([("big.zip", packed({"bot.py": COMMAND.format("ping")}), None)])
        self.assertEqual((versions, unreadable), ([], ["big.zip"]))

    def test_a_copy_installed_with_pkg_uses_its_checkout(self):
        from ecosystem.__main__ import home_of

        home = Path("C:/work/Actualic")
        self.assertEqual(home_of(home / "runtime" / "shell" / "packages" / "museum"), home)
        self.assertEqual(home_of(home), home)

    def test_shelves_skip_checkouts_and_checkpoints(self):
        with TemporaryDirectory() as folder:
            near = Path(folder)
            for name in ("checkout/.git", "old-bot", "shelf", "checkpoints", "Actualic"):
                (near / name).mkdir(parents=True)
            for name in ("checkout/bot.py", "old-bot/corgi.py", "shelf/a.zip", "checkpoints/b.zip", "c.zip"):
                (near / name).write_text("")
            with patch.object(museum, "tagged", return_value=[]):
                places = [place for place, _, _ in museum.shelves(near / "Actualic")]
        self.assertEqual(sorted(places), ["a.zip", "c.zip", "old-bot"])


@unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
class MuseumRoomTests(unittest.TestCase):
    def test_browsing_searching_comparing_and_reading_a_file(self):
        from ecosystem.__main__ import ROOT
        from ecosystem.studio.launch import build
        from ecosystem.studio.parts import ChoiceScreen, SourceScreen
        from textual.widgets import DataTable, Input, Static

        async def drive():
            app = build("museum", None, root=ROOT, reduced_motion=True)
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()
                room = app.room
                self.assertEqual([item.title for item in room.versions], ["Corgi", "2026.06.20.1", "2026.12.14.1"])
                self.assertIn("+ giveaway", str(app.query_one("#museum-changes", Static).content))
                app.query_one("#versions", DataTable).focus()
                await pilot.press("up")
                await pilot.pause()
                self.assertEqual(room.current.title, "2026.06.20.1")
                self.assertIn("1 database or settings file", str(app.query_one("#museum-head", Static).content))
                await pilot.press("c")
                await pilot.pause()
                self.assertIsInstance(app.screen, ChoiceScreen)
                await pilot.press("down", "enter")
                await pilot.pause()
                self.assertIn("− giveaway", str(app.query_one("#museum-changes", Static).content))
                await room.read(room.current, "bot.py")
                await pilot.pause()
                self.assertIsInstance(app.screen, SourceScreen)
                await pilot.press("escape")
                app.query_one("#museum-search", Input).value = "wk"
                await pilot.pause()
                self.assertIn(".wk first appeared in 2026.06.20.1", str(app.query_one("#museum-summary", Static).content))

        asyncio.run(drive())

    def test_old_versions_are_only_looked_for_when_the_room_is_opened(self):
        from types import SimpleNamespace

        from ecosystem.studio.rooms.museum import Museum

        room = Museum(samples.museum())
        with patch.object(room, "run_worker", side_effect=lambda work, **_: work.close()) as worker:
            room.connect(SimpleNamespace(root=Path.cwd()))
            worker.assert_not_called()
            room.shown = True
            room.first_show()
            worker.assert_called_once()


class LauncherTests(unittest.TestCase):
    def test_every_launcher_opens_a_module_that_exists(self):
        root = Path(__file__).resolve().parents[1]
        launchers = sorted((root / "apps").glob("*.bat"))
        self.assertEqual([path.stem for path in launchers],
                         ["Archive", "Atlas", "Blueprint", "Composer", "Control Centre (demo)", "Control Centre", "Eye",
                          "Frequencies", "Laboratory", "Museum", "Studio", "Timeline"])
        for path in launchers:
            with self.subTest(launcher=path.name):
                call = path.read_text(encoding="utf-8").splitlines()[-1]
                self.assertIn(r"%~dp0..\scripts\open-app.bat", call)
                module = call.split('" ')[-1].split()[0]
                self.assertIsNotNone(find_spec(f"{module}.__main__"))

    @unittest.skipUnless(__import__("os").name == "nt", "batch files are for Windows")
    def test_a_launcher_passes_its_options_on(self):
        root = Path(__file__).resolve().parents[1]
        result = subprocess.run(["cmd", "/c", str(root / "apps" / "Studio.bat"), "--help"], capture_output=True,
                                text=True, timeout=60, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--sample", result.stdout)


if __name__ == "__main__":
    unittest.main()
