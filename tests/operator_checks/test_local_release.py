"""Local releases: swapping files, rolling back and recovering from a crash."""
from pathlib import Path
import subprocess
import sys
from database.storage import save_json
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from management import release


class ManifestNameTests(unittest.TestCase):
    def test_top_level_files_are_ones_the_vps_helper_accepts(self):
        # The VPS helper refuses any other top-level name, which fails the whole update.
        import re

        manifest = Path(__file__).resolve().parents[2] / "management/source-manifest.txt"
        top = [name for name in manifest.read_text(encoding="utf-8-sig").split() if "/" not in name]
        refused = [name for name in top if name != "bot.py" and not re.fullmatch(r"[A-Z0-9_]+\.md", name)]
        self.assertEqual(refused, [])

    def test_release_fits_the_vps_helpers_file_limit(self):
        # The helper skips these before counting, then refuses the update past 300 files.
        manifest = Path(__file__).resolve().parents[2] / "management/source-manifest.txt"
        # The release always carries this list too, whether or not the list names itself.
        names = {*manifest.read_text(encoding="utf-8-sig").splitlines(), "management/source-manifest.txt"}
        counted = [name for name in names
                   if name and name != "audio/diagnostics.xml" and not name.startswith(("audio/src/", "config/requirements"))]
        self.assertLessEqual(len(counted), 300)

    def test_every_bot_module_is_released(self):
        # A module missing here is left out of the release, and the bot fails to import it on the VPS.
        root = Path(__file__).resolve().parents[2]
        shipped = set((root / "management/source-manifest.txt").read_text(encoding="utf-8-sig").split())
        owner_tools = {"management/release_diff.py", "management/release_record.py", "management/public_export.py"}
        missing = [
            path.relative_to(root).as_posix()
            for folder in ("audio", "community", "core", "database", "lastfm", "moderation", "security", "utilities")
            for path in sorted((root / folder).glob("*.py"))
            if path.relative_to(root).as_posix() not in shipped
        ]
        missing += [name for name in sorted(p.relative_to(root).as_posix() for p in (root / "management").glob("*.py"))
                    if name not in shipped and name not in owner_tools]
        self.assertEqual(missing, [])


class LocalReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.dev = root / "Actualic-development"
        self.prod = root / "Dropbox"
        self.path = "utilities/utility_features.py"
        names = [
            self.path,
            "community/music.py",
            "utilities/diagnostic_eval.py",
            "sessions/backend.py",
            "config/.env",
            "bot.py",
        ]
        for index, project in enumerate((self.prod, self.dev)):
            for name in names + [release.MANIFEST]:
                path = project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(str(index), encoding="utf-8")
            (project / release.MANIFEST).write_text("\n".join(names), encoding="utf-8")
        context = patch.multiple(
            release, ROOT=self.dev, DEVELOPMENT=self.dev, PRODUCTION=self.prod
        )
        context.start()
        self.addCleanup(context.stop)

    def test_only_explicit_shared_safe_sources_are_eligible(self):
        self.assertEqual(list(release.candidates()), [self.path])
        with patch.object(release, "ROOT", self.prod):
            with self.assertRaises(RuntimeError):
                release.candidates()

    def test_dashboard_brand_files_are_eligible_but_not_the_public_site(self):
        from dashboard.server import ASSETS, ROOT

        project = ROOT.parent
        for path in ASSETS.values():
            name = path.relative_to(project).as_posix()
            self.assertTrue(release.release_path(name), name)
        for name in ("web/site/static/site.css", "web/site/tools/build_site.py",
                     "web/brand/README.md", "web/brand/../../config/.env"):
            self.assertFalse(release.release_path(name), name)

    def test_bundle_includes_new_import_and_restores_manifest_on_rollback(self):
        dependency = "utilities/new_helper.py"
        (self.dev / dependency).write_text("VALUE = 1", encoding="utf-8")
        (self.dev / self.path).write_text(
            "from utilities.new_helper import VALUE", encoding="utf-8"
        )
        (self.prod / release.MANIFEST).write_text(self.path, encoding="utf-8")
        (self.dev / release.MANIFEST).write_text(
            f"{self.path}\n{dependency}", encoding="utf-8"
        )
        for index, project in enumerate((self.prod, self.dev)):
            (project / "config/.env").write_text(
                f"DISCORD_TOKEN=fixture-{index}", encoding="utf-8"
            )
        (self.prod / "runtime").mkdir()
        (self.dev / "runtime").mkdir()
        choices = release.candidates()
        bundle = release.bundle({self.path: choices[self.path]}, choices)
        self.assertEqual(set(bundle), {self.path, dependency})

        def verify(audio):
            if (self.prod / dependency).exists():
                self.assertIn(dependency, release.manifest(self.prod))
                raise RuntimeError("fixture")
            self.assertNotIn(dependency, release.manifest(self.prod))

        with (
            patch.object(release, "run", return_value=0),
            patch.object(release, "run_suite", return_value=0),
            patch.object(release, "snapshot"),
            patch.object(release, "wait_ready", side_effect=verify),
            patch.object(release, "operation"),
        ):
            with self.assertRaisesRegex(RuntimeError, "restored and verified"):
                release.deploy(bundle, Mock())
        self.assertFalse((self.prod / dependency).exists())
        self.assertEqual((self.prod / self.path).read_text(), "0")


    def test_rollback_with_unverified_source_does_not_restart(self):
        backup = self.dev / "checkpoint"
        target = self.prod / self.path
        before = release.digest(target)
        previous = backup / "source" / self.path
        previous.parent.mkdir(parents=True)
        previous.write_bytes(target.read_bytes())
        target.write_text("interrupted version", encoding="utf-8")
        changes = {self.path: (before, release.digest(target))}

        with (
            patch.object(release, "operation") as operation,
            patch.object(release, "publish", return_value=None),
        ):
            with self.assertRaisesRegex(RuntimeError, "Could not verify restored source"):
                release.restore_cutover(backup, changes, False)
        operation.assert_called_once_with("stop")

    def test_stale_preview_stops_before_any_deployment(self):
        selection = release.candidates()
        (self.prod / self.path).write_text("new", encoding="utf-8")
        with patch.object(release, "operation") as operation:
            with self.assertRaisesRegex(RuntimeError, "preview"):
                release.deploy(selection, Mock())
        operation.assert_not_called()

    def test_release_runner_rejects_empty_partial_and_early_exit(self):
        tests = self.dev / "tests"
        group = tests / "operator"
        group.mkdir(parents=True)
        (tests / "__init__.py").touch()
        (group / "__init__.py").touch()
        case = group / "test_small.py"
        reports = []
        self.assertEqual(release.run_suite(self.dev, reports.append), 1)
        case.write_text(
            "import unittest\nclass Example(unittest.TestCase):\n def test_first(self): pass\n"
            " def test_second(self): pass\ndef load_tests(loader, tests, pattern):\n"
            " return unittest.TestSuite([Example('test_first')])\n",
            encoding="utf-8",
        )
        self.assertEqual(release.run_suite(self.dev, reports.append), 1)
        self.assertTrue(any("discovery missed" in item for item in reports))
        case.write_text(
            "import unittest, os\nclass Example(unittest.TestCase):\n def test_first(self): os._exit(0)\n",
            encoding="utf-8",
        )
        self.assertEqual(release.run_suite(self.dev, reports.append), 1)
        case.write_text(
            "import unittest\nclass Example(unittest.TestCase):\n def test_first(self): pass\n",
            encoding="utf-8",
        )
        self.assertEqual(release.run_suite(self.dev, reports.append), 0)

    def test_recovery_after_terminated_process_keeps_database(self):
        for index, project in enumerate((self.prod, self.dev)):
            (project / release.MANIFEST).write_text(self.path, encoding="utf-8")
            (project / "runtime").mkdir()
            (project / "config/.env").write_text(
                f"DISCORD_TOKEN=fixture-{index}", encoding="utf-8"
            )
        db = self.prod / "runtime" / "actualic.sqlite3"
        save_json(self.prod / "runtime" / "data.json", {"kept": {"fixture": True}})
        child = """
import os
from pathlib import Path
import sys
from unittest.mock import patch
from management import release
release.DEVELOPMENT, release.PRODUCTION = map(Path, sys.argv[1:3])
release.ROOT = release.DEVELOPMENT
original = release.publish
def publish(source, target):
    original(source, target)
    if target == release.PRODUCTION / 'utilities/utility_features.py':
        os._exit(81)
with patch.object(release,'publish',publish), patch.object(release,'run_suite',return_value=0), patch.object(release,'run',return_value=0), patch.object(release,'operation'):
    release.deploy(release.candidates(),lambda _: None)
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", child, str(self.dev), str(self.prod)],
            cwd=Path(__file__).resolve().parents[2],
            timeout=10,
            capture_output=True,
        )
        self.assertEqual(result.returncode, 81, result.stderr.decode(errors="replace"))
        self.assertTrue(release.journal_path().is_file())
        self.assertEqual((self.prod / self.path).read_text(), "1")
        unchanged_database = db.read_bytes()
        with (
            patch.object(release, "operation") as operation,
            patch.object(release, "wait_ready"),
        ):
            release.recover_interrupted(Mock())
        self.assertEqual((self.prod / self.path).read_text(), "0")
        self.assertEqual(db.read_bytes(), unchanged_database)
        self.assertFalse(release.journal_path().exists())
        self.assertEqual(
            [call.args[0] for call in operation.call_args_list], ["stop", "start"]
        )

    NEW_MODULE = "database/new_module.py"

    def prepare_full_release(self):
        """An old production copy and a release that adds a module. Returns the staged files and the changes."""
        from hashlib import sha256

        for project in (self.dev, self.prod):
            (project / "runtime").mkdir()
        save_json(self.prod / "runtime/data.json", {"fixture": {"preserve": True}})
        (self.prod / "bot.py").write_text("old", encoding="utf-8")
        (self.dev / "bot.py").write_text("new", encoding="utf-8")
        name = self.NEW_MODULE
        (self.dev / "database").mkdir()
        (self.dev / name).write_text("VALUE = 3", encoding="utf-8")
        (self.dev / release.MANIFEST).write_text(f"bot.py\n{name}\n", encoding="utf-8")
        (self.prod / release.MANIFEST).write_text("bot.py\n", encoding="utf-8")
        stage = self.dev.parent / "staged"
        for name_in_bundle in ("bot.py", name, release.MANIFEST):
            path = stage / name_in_bundle
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes((self.dev / name_in_bundle).read_bytes())
        changes = {}
        for path in ("bot.py", name, release.MANIFEST):
            original = self.prod / path
            changes[path] = (
                (
                    sha256(original.read_bytes()).hexdigest()
                    if original.exists()
                    else None
                ),
                sha256((self.dev / path).read_bytes()).hexdigest(),
            )
        return stage, changes

    def crash_during_release(self, stage, changes):
        """Runs the release in another process that stops dead just after the new module is copied."""
        import json

        child = """
import json, os, sys
from pathlib import Path
from management import full_release, release
from unittest.mock import patch
release.DEVELOPMENT, release.PRODUCTION = map(Path,sys.argv[1:3])
release.ROOT = release.DEVELOPMENT
original = release.publish
def publish(source, target):
    original(source, target)
    if target == release.PRODUCTION / 'database/new_module.py':
        os._exit(82)
with patch.object(release,'publish',publish), patch.object(release,'operation'), patch.object(release,'run',return_value=0):
    full_release.cutover(Path(sys.argv[4]), json.loads(sys.argv[3]), preflight=lambda: False, verify=lambda: None, show=lambda _:None)
"""
        return subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                child,
                str(self.dev),
                str(self.prod),
                json.dumps(changes),
                str(stage),
            ],
            cwd=Path(__file__).resolve().parents[2],
            timeout=12,
            capture_output=True,
        )

    def recover(self):
        with patch.object(release, "operation"), patch.object(release, "wait_ready"):
            release.recover_interrupted(Mock())

    def test_full_release_that_crashes_is_rolled_back_to_the_old_files(self):
        name = self.NEW_MODULE
        result = self.crash_during_release(*self.prepare_full_release())
        self.assertEqual(result.returncode, 82, result.stderr.decode(errors="replace"))
        self.assertEqual((self.prod / "bot.py").read_text(), "new")
        self.assertTrue((self.prod / name).exists())
        self.assertEqual(release.load_json(release.journal_path())["kind"], "full")
        database = self.prod / "runtime/actualic.sqlite3"
        original = database.read_bytes()
        self.recover()
        self.assertEqual((self.prod / "bot.py").read_text(), "old")
        self.assertFalse((self.prod / name).exists())
        self.assertEqual((self.prod / release.MANIFEST).read_text(), "bot.py\n")
        self.assertEqual(database.read_bytes(), original)
        self.assertFalse(release.journal_path().exists())

    def test_full_release_succeeds_after_an_earlier_crash_and_keeps_the_data(self):
        from management import full_release
        from contextlib import closing
        from database.database_backups import checked
        import sqlite3

        name = self.NEW_MODULE
        stage, changes = self.prepare_full_release()
        self.crash_during_release(stage, changes)
        self.recover()
        database = self.prod / "runtime/actualic.sqlite3"
        with patch.object(release, "operation"), patch.object(release, "wait_ready"), patch.object(release, "run", return_value=0):
            full_release.cutover(stage, changes, preflight=lambda: False, verify=lambda: None, show=Mock())
        self.assertEqual((self.prod / "bot.py").read_text(), "new")
        self.assertTrue((self.prod / name).exists())
        with closing(sqlite3.connect(database)) as live:
            checked(live)
            self.assertTrue(live.execute("SELECT 1 FROM state WHERE record_key='fixture'").fetchone())

    def test_release_check_fails_when_a_slash_command_is_missing(self):
        from management.full_release import verify_registration
        from database.json_files import save_json as write
        from time import time

        (self.prod / "runtime").mkdir()
        now = time()
        write(
            self.prod / "runtime/status.json",
            {
                "ready": True,
                "bot_id": "7",
                "updated": now,
                "prefix_commands": ["doctor"],
                "slash_commands": [],
            },
        )
        with self.assertRaisesRegex(RuntimeError, "slash"):
            verify_registration(
                self.prod,
                bot_id=7,
                prefix={"doctor"},
                slash={"fmreport"},
                started=now - 1,
            )

    def test_failed_health_check_restores_source_and_leaves_config(self):
        for index, project in enumerate((self.prod, self.dev)):
            (project / release.MANIFEST).write_text(self.path, encoding="utf-8")
            (project / "config/.env").write_text(
                f"DISCORD_TOKEN=fixture-{index}", encoding="utf-8"
            )
        (self.prod / "runtime").mkdir()
        (self.dev / "runtime").mkdir()
        with (
            patch.object(release, "run", return_value=0),
            patch.object(release, "run_suite", return_value=0),
            patch.object(release, "snapshot"),
            patch.object(release, "wait_ready", side_effect=[RuntimeError(), None]),
            patch.object(release, "operation") as operation,
        ):
            with self.assertRaisesRegex(RuntimeError, "restored and verified"):
                release.deploy(release.candidates(), Mock())
        self.assertEqual((self.prod / self.path).read_text(), "0")
        self.assertEqual(
            (self.prod / "config/.env").read_text(), "DISCORD_TOKEN=fixture-0"
        )
        self.assertEqual(
            [c.args[0] for c in operation.call_args_list],
            ["stop", "start", "stop", "start"],
        )
        self.assertFalse((self.prod / "runtime/local-release.lock").exists())
