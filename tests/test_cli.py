"""The actualic command line: listing, checking and creating modules."""
import asyncio
import importlib.util
import io
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from discord.ext import commands

from core import modules as m
from core import paths
from management import cli

ROOT = Path(__file__).resolve().parents[1]


def run(*argv):
    out = io.StringIO()
    code = cli.main(list(argv), out)
    return code, out.getvalue()


class PortableOperationsTests(unittest.TestCase):
    def test_operator_paths_use_the_checkout_and_preserve_fallbacks(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(paths, "CONFIG", root), patch.object(paths, "ROOT", root):
                self.assertEqual(paths.operator_path("production_source", root / "fallback"), root / "fallback")
                config = root / "targets.toml"
                config.write_text('development_source = "source/dev"\n', encoding="utf-8")
                self.assertEqual(paths.operator_path("development_source"), root / "source" / "dev")
                self.assertIsNone(paths.operator_path("vps_console"))
                config.write_text("production_source = true\n", encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "production_source"):
                    paths.operator_path("production_source")

    def test_service_commands_reuse_existing_local_operations(self):
        with patch("management.operations.start", return_value="Started") as start:
            self.assertEqual(run("start"), (0, "Started\n"))
        start.assert_called_once_with()
        with patch("management.operations.stop", return_value="Stopped") as stop:
            self.assertEqual(run("stop"), (0, "Stopped\n"))
        stop.assert_called_once_with()
        with patch("management.operations.stats", return_value={"Process": "Offline"}):
            self.assertEqual(run("status"), (0, "Process · Offline\n"))


class Broken(commands.Cog):
    def __init__(self, ctx):
        raise RuntimeError("bad template")


class ListAndCheckTests(unittest.TestCase):
    def test_list_shows_builtin_modules(self):
        code, text = run("module", "list")
        self.assertEqual(code, 0)
        self.assertRegex(text, r"suggestions\s+Community\s+loads\s+member/server")
        self.assertRegex(text, r"saved-reasons\s+Moderation\s+loads\s+-")

    def test_check_loads_builtin_modules_offline(self):
        code, text = run("module", "check")
        self.assertEqual(code, 0, text)
        self.assertIn("✓ suggestions", text)
        self.assertIn("suggestions channel", text)
        self.assertIn("✓ web-verification", text)
        self.assertRegex(text, r"✓ listening-milestones\s+\([1-9]")
        count = len(cli.registry().modules)
        self.assertIn(f"{count} of {count} modules passed.", text)

    def test_checking_an_unknown_module_reports_an_error(self):
        self.assertEqual(run("module", "check", "nope")[0], 2)

    def test_check_reports_each_problem(self):
        modules = [
            m.Module(name="broken", title="Broken", cogs=(Broken,), files=("bot.py",)),
            m.Module(name="unshipped", title="Unshipped", files=("community/new.py",)),
            m.Module(name="no-files", title="No files"),
        ]
        with patch.object(cli, "registry", lambda: m.Registry(modules)):
            code, text = run("module", "check")
        self.assertEqual(code, 1)
        self.assertIn("doesn't load: RuntimeError: bad template", text)
        self.assertIn("community/new.py is missing", text)
        self.assertIn("lists no files", text)
        self.assertIn("0 of 3 modules passed.", text)


class NewModuleTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        (self.root / "core").mkdir()
        shutil.copy(ROOT / "core/builtin_modules.py", self.root / "core/builtin_modules.py")
        (self.root / "management").mkdir()
        (self.root / cli.MANIFEST).write_text("bot.py\ncore/modules.py\n", encoding="utf-8")
        patcher = patch.object(cli, "ROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def load(self, relative, name):
        spec = importlib.util.spec_from_file_location(name, self.root / relative)
        loaded = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(loaded)
        return loaded

    def test_local_module_is_written_and_loads(self):
        code, text = run("module", "new", "hello-world", "--category", "Community", "--summary", 'Says "hi".')
        self.assertEqual(code, 0, text)
        self.assertIn("local module", text)
        self.assertTrue((self.root / "modules/__init__.py").is_file())
        source = self.load("modules/hello_world/__init__.py", "scaffold_hello")
        module = source.MODULE
        self.assertEqual((module.name, module.category, module.summary), ("hello-world", "Community", "Says 'hi'."))
        self.assertEqual(module.files, ("modules/hello_world/__init__.py", "tests/test_module_hello_world.py"))
        self.assertIsNone(module.forget_member(None, 1))
        loaded = asyncio.run(cli.load_offline([module]))
        self.assertEqual(loaded["hello-world"], ["helloworld"])
        compile((self.root / "tests/test_module_hello_world.py").read_text(encoding="utf-8"), "test", "exec")
        self.assertEqual((self.root / cli.MANIFEST).read_text(encoding="utf-8"), "bot.py\ncore/modules.py\n")

    def test_builtin_module_is_registered_and_listed_for_release(self):
        old = (self.root / "core/builtin_modules.py").read_text(encoding="utf-8")
        code, text = run("module", "new", "polls", "--into", "community", "--category", "Community")
        self.assertEqual(code, 0, text)
        self.assertTrue((self.root / "community/polls.py").is_file())
        builtin = (self.root / "core/builtin_modules.py").read_text(encoding="utf-8")
        self.assertTrue(builtin.rstrip().endswith('"community.polls",\n)'), builtin)
        self.assertEqual(builtin.replace('    "community.polls",\n', ""), old)
        manifest = (self.root / cli.MANIFEST).read_text(encoding="utf-8").splitlines()
        self.assertEqual(manifest[-2:], ["community/polls.py", "tests/test_polls.py"])

    def test_refused_new_module_creates_no_files(self):
        for argv, message in (
            (("Bad_Name",), "lowercase"),
            (("fine", "--category", "Misc"), "Choose a help category"),
            (("suggestions",), "already a module"),
        ):
            with self.subTest(argv=argv):
                code, text = run("module", "new", *argv)
                self.assertEqual(code, 2)
                self.assertIn(message, text)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["core", "management"])

    def test_existing_files_are_never_overwritten(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/test_module_hello.py").write_text("keep", encoding="utf-8")
        code, text = run("module", "new", "hello")
        self.assertEqual(code, 2)
        self.assertIn("already exists", text)
        self.assertEqual((self.root / "tests/test_module_hello.py").read_text(encoding="utf-8"), "keep")
        self.assertFalse((self.root / "modules").exists())


if __name__ == "__main__":
    unittest.main()
