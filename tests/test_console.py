"""The operator console, its log filters and its Lavalink version check."""
from contextlib import closing
from datetime import date
import logging
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from database.storage import load_json, save_json
from management import operations
from management.migrate import relocate
from management.monitor import SafeEvents


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_configured_export_uses_development_vps_without_local_fallback(self):
        from management.console import export_source

        entrypoint = self.root / "vps.py"
        entrypoint.touch()
        save_json(self.root / "vps-console.local.json", {
            "entrypoint": str(entrypoint), "export_instance": "development",
        })
        with (
            patch("core.paths.CONFIG", self.root),
            patch("subprocess.run", side_effect=[None, OSError("SSH unavailable")]) as run,
            patch("management.export.source_export") as local,
        ):
            export_source()
            self.assertEqual(run.call_args.args[0][2:], [str(entrypoint), "--instance", "development", "export"])
            with self.assertRaises(OSError):
                export_source()
            entrypoint.unlink()
            with self.assertRaises(ValueError):
                export_source()
            local.assert_not_called()

    def test_unconfigured_export_still_archives_local_installation(self):
        from management.console import export_source

        with (
            patch("core.paths.CONFIG", self.root),
            patch("management.console.screen"),
            patch("management.export.source_export") as local,
        ):
            export_source()
            local.assert_called_once_with()

    def test_move_database_and_backups_verbatim(self):
        save_json(self.root / "user_data.json", {"1": {"verified": True}})
        operations.backup(self.root, date(2026, 11, 26))
        path = self.root / "actualic.sqlite3"
        before = path.read_bytes()
        relocate(self.root)
        relocate(self.root)
        self.assertEqual((self.root / "runtime" / path.name).read_bytes(), before)
        self.assertTrue(
            (
                self.root / "runtime/actualic_backups/actualic-2026-11-26.sqlite3"
            ).exists()
        )

    def test_json_only_install_and_old_fallback(self):
        (self.root / "json").mkdir()
        (self.root / "json/data.json").write_text('{"legacy":"ok"}')
        relocate(self.root)
        self.assertEqual(load_json(self.root / "runtime/data.json"), {"legacy": "ok"})
        self.assertTrue((self.root / "legacy/json/data.json").exists())

    def test_conflicting_paths_do_not_partially_move_data(self):
        (self.root / "legacy").mkdir()
        for path in ("user_data.json", "legacy/user_data.json", ".env"):
            (self.root / path).write_text("fixture")
        with self.assertRaises(RuntimeError):
            relocate(self.root)
        self.assertTrue((self.root / ".env").exists())

    def test_log_payloads_never_written(self):
        record = logging.LogRecord(
            "discord.gateway",
            logging.WARNING,
            "",
            0,
            "secret=%s",
            ("fixture-token",),
            None,
        )
        line = SafeEvents().format(record)
        self.assertNotIn("fixture-token", line)
        self.assertNotIn("secret=", line)
        self.assertIn("Discord", line)

    def test_command_diagnostics_only_keep_the_known_name_and_exception_type(self):
        record = logging.LogRecord(
            "core.command_input", logging.WARNING, "", 0, "Command failed: %s (%s).",
            ("play", "ClientError"), None,
        )
        formatter = SafeEvents()
        self.assertTrue(formatter.format(record).endswith("Command failed: play (ClientError)."))
        for args in (("fixture_secret", "ClientError"), ("panel", "https://example.invalid/secret")):
            record.args = args
            self.assertTrue(formatter.format(record).endswith("Application warning (details withheld)"))

    def test_diagnostics_finds_manual_and_release_backups(self):
        backups = self.root / "actualic_backups"
        backups.mkdir()
        manual = backups / "manual-2026-11-29.sqlite3"
        manual.touch()
        pending = self.root / "pending_moderation"
        pending.mkdir()
        (pending / "unknown.intent").touch()
        with (
            patch.object(operations, "RUNTIME", self.root),
            patch.object(operations.audio_node, "process", return_value=None),
        ):
            self.assertEqual(operations.diagnostics()["Latest backup"], manual.name)
            self.assertIn(
                "1 need audit log review",
                operations.diagnostics()["Moderation journal"],
            )
            release = backups / "release-fixture" / "before-cutover.sqlite3"
            release.parent.mkdir()
            release.touch()
            import os

            os.utime(manual, (1, 1))
            self.assertEqual(
                operations.diagnostics()["Latest backup"],
                str(release.relative_to(backups)),
            )

    def test_duplicate_start_and_offline_stop(self):
        with (
            patch.object(operations, "bot_process", return_value=object()),
            patch.object(operations.audio_node, "start", return_value=False),
            patch.object(operations.subprocess, "Popen") as popen,
        ):
            self.assertEqual(operations.start(), "Already running.")
            popen.assert_not_called()
        with (
            patch.object(operations, "bot_process", return_value=None),
            patch.object(operations.audio_node, "stop"),
        ):
            self.assertEqual(operations.stop(), "Already stopped.")
            self.assertEqual(operations.stats(), {"Process": "Offline"})


class ControlCentreFallbackTests(unittest.TestCase):
    def test_a_release_without_the_control_centre_opens_the_menu_quietly(self):
        from management import console

        real = __import__("importlib.util").util.find_spec
        missing = lambda name, *args: None if name == "management.control_centre" else real(name, *args)
        with patch("importlib.util.find_spec", side_effect=missing), patch.object(console.screen, "print") as said:
            self.assertFalse(console.centre())
        said.assert_not_called()


class LogFilteringTests(unittest.TestCase):
    def test_filters_exact_severity_and_ignores_missing_logs(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        from management import console

        with TemporaryDirectory() as temp:
            target = Path(temp) / "console.log"
            with patch.object(console, "LOG", target):
                self.assertEqual(console.recent_logs(), [])
                target.write_text(
                    "2026-11-28 20:00:00 INFO ERROR is message text\n"
                    "2026-11-28 20:01:00 WARNING Application event\n"
                    "2026-11-28 20:02:00 ERROR Discord event\n",
                    encoding="utf8",
                )
                self.assertEqual(len(console.recent_logs("warnings")), 2)
                self.assertEqual(len(console.recent_logs("errors")), 1)


class LavalinkVersionPinTests(unittest.TestCase):
    def info(self, semver="4.2.2", lavaplayer="2.2.6"):
        import io
        import json

        body = json.dumps({
            "version": {"semver": semver}, "lavaplayer": lavaplayer,
            "sourceManagers": ["soundcloud"], "plugins": [{"name": "dizzybot-sources"}],
        }).encode()
        # urlopen() is used as a context manager yielding a readable response.
        return patch(
            "management.audio_node.urllib.request.urlopen",
            side_effect=lambda *a, **k: io.BytesIO(body),
        )

    def test_pinned_versions_are_ready_without_warning(self):
        from management import audio_node

        with self.info(), self.assertNoLogs("management.audio_node", "WARNING"):
            self.assertTrue(audio_node.ready("fixture"))

    def test_unpinned_lavalink_warns_but_stays_ready(self):
        from management import audio_node

        with self.info(semver="4.3.0", lavaplayer="2.3.0"), self.assertLogs(
            "management.audio_node", "WARNING"
        ) as logs:
            self.assertTrue(audio_node.ready("fixture"))
        self.assertIn("4.3.0", logs.output[0])
        self.assertIn(audio_node.LAVAPLAYER_VERSION, logs.output[0])

    def test_malformed_version_info_does_not_crash(self):
        from management import audio_node

        self.assertIn("unknown", audio_node.version_mismatch({"version": "4.2.2"}))
        self.assertIsNone(audio_node.version_mismatch(
            {"version": {"semver": audio_node.LAVALINK_VERSION},
             "lavaplayer": audio_node.LAVAPLAYER_VERSION}
        ))
