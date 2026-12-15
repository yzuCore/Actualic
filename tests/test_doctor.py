"""actualic doctor: each check on synthetic folders. Changes nothing and never shows a setting's value."""

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

from management import doctor


class DoctorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_settings_report_names_never_values(self):
        secret = "mfa.SECRETVALUE-do-not-print"
        self.write("config/.env.example", "DISCORD_TOKEN=\nLASTFM_API_KEY=\nLASTFM_API_SECRET=\n")
        self.write("config/.env", f"DISCORD_TOKEN={secret}\nLASTFM_API_KEY={secret}\nLASTFM_API_SECRT={secret}\n")
        findings = doctor.check_settings(self.root / "config")
        text = "\n".join(doctor.report(findings))
        self.assertNotIn(secret, text)
        self.assertIn("DISCORD_TOKEN is set.", text)
        self.assertIn("Last.fm is half set up: LASTFM_API_SECRET empty.", text)
        self.assertIn("Not in .env.example: LASTFM_API_SECRT.", text)

    def test_missing_and_half_finished_settings_are_reported(self):
        self.assertEqual(doctor.check_settings(self.root / "config")[0].level, doctor.FAIL)
        self.write("config/.env", "DISCORD_TOKEN=\nACTUALIC_VERIFY_ORIGIN=https://example.invalid\n")
        text = "\n".join(item.message for item in doctor.check_settings(self.root / "config"))
        self.assertIn("DISCORD_TOKEN is empty", text)
        self.assertIn("Web verification is half set up", text)
        self.assertIn("needs ACTUALIC_DASHBOARD_SECRET", text)

    def test_packages_compare_with_the_release_pins(self):
        self.write("config/requirements.txt", "discord.py==2.7.1\nrich==15.0.0\ncryptography>=46\n")
        self.write("config/requirements-image.txt", "onnxruntime==1.26.0\n")
        versions = {"discord.py": "2.7.1", "rich": "14.0.0"}
        findings = doctor.check_packages(self.root, versions.get)
        messages = [item.message for item in findings]
        self.assertIn("Missing: cryptography.", messages)
        self.assertIn("Different from the release: rich 14.0.0 (releases use 15.0.0).", messages)
        self.assertIn("Without onnxruntime: no ImageScan on this machine.", messages)
        self.assertEqual(doctor.check_packages(self.root, lambda name: "15.0.0" if name == "rich" else "2.7.1"
                                               if name == "discord.py" else "46.1")[0].level, doctor.OK)

    def test_manifest_keeps_sessions_out_and_files_present(self):
        self.write("management/source-manifest.txt", "bot.py\nsessions/server.py\ngone.py\n")
        self.write("bot.py", "")
        self.write("sessions/server.py", "")
        self.write("config/release_notes.json", '{"version": "2026.12.12.9"}')
        findings = doctor.check_manifest(self.root)
        text = "\n".join(item.message for item in findings)
        self.assertIn("Sessions files are listed for release: sessions/server.py.", text)
        self.assertIn("Listed but missing: gone.py.", text)
        self.assertIn("Release notes are for 2026.12.12.9.", text)

    def test_runtime_is_checked_without_writing(self):
        runtime = self.root / "runtime"
        self.assertIn("doesn't exist yet", doctor.check_runtime(runtime, self.root)[0].message)
        self.assertFalse(runtime.exists())
        runtime.mkdir()
        (self.root / "tmpabc").mkdir()
        messages = [item.message for item in doctor.check_runtime(runtime, self.root)]
        self.assertIn("runtime/ is writable.", messages)
        self.assertIn("1 leftover tmp* folders in the repository.", messages)
        self.assertEqual(list(runtime.iterdir()), [])

    def test_modules_off_here_say_why(self):
        module = NS(name="lastfm", title="Last.fm")
        registry = NS(modules=[module], ready=lambda m: False, states={"lastfm": "env:LASTFM_API_KEY missing"})
        finding = doctor.check_modules(lambda: registry)[0]
        self.assertEqual(finding.message, "Off here: lastfm (env:LASTFM_API_KEY missing).")

    def test_one_broken_check_does_not_hide_the_rest(self):
        def broken():
            raise RuntimeError("boom")

        findings = doctor.run_checks((broken, doctor.check_python))
        self.assertEqual(findings[0].message, "This check failed: RuntimeError.")
        self.assertEqual(findings[1].area, "python")
        self.assertEqual(doctor.report(findings)[-1], "0 problems, 1 warning.")


if __name__ == "__main__":
    unittest.main()
