"""config/.env.example lists every setting the bot reads.

Neither file is in management/source-manifest.txt: the VPS agent accepts only two named files
under config/, so the example is for people who clone the repository.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READS = re.compile(
    r"""(?:getenv|environ\.get|environ\[|dotenv_values\([^)]*\)\.get|cfg\.get)\(?\s*["']([A-Z][A-Z0-9_]{2,})["']"""
)
# Read by the local control centre or the operating system, not set in config/.env.
NOT_SETTINGS = {"JAVA_HOME", "LOCALAPPDATA", "SSH_CONNECTION", "TERM", "CREDENTIALS_DIRECTORY", "STATE_DIRECTORY",
                "INVOCATION_ID", "ACTUALIC_REPOSITORY"}
# runtime/ is never committed, and can hold copies of the bot installed with pkg.
SKIP = ("runtime/", "tests", "management/control_centre", "web/pulse", "legacy", "sessions", ".venv", "node_modules")


def settings_read():
    found = {}
    for path in ROOT.rglob("*.py"):
        relative = path.relative_to(ROOT).as_posix()
        if relative.startswith(SKIP) or relative.split("/")[0].startswith(("tmp", ".")):
            continue
        for name in READS.findall(path.read_text(encoding="utf-8", errors="replace")):
            if name not in NOT_SETTINGS:
                found.setdefault(name, relative)
    return found


class EnvExampleTests(unittest.TestCase):
    def setUp(self):
        text = (ROOT / "config/.env.example").read_text(encoding="utf-8")
        self.lines = text.splitlines()
        self.listed = [line.split("=", 1)[0] for line in self.lines if line and not line.startswith("#")]

    def test_every_setting_the_code_reads_is_listed(self):
        read = settings_read()
        self.assertIn("DISCORD_TOKEN", read)  # the scan itself works
        missing = {name: where for name, where in read.items() if name not in self.listed}
        self.assertEqual(missing, {}, "add these to config/.env.example")

    def test_nothing_listed_is_unused_or_repeated(self):
        self.assertEqual(len(self.listed), len(set(self.listed)))
        self.assertEqual(sorted(set(self.listed) - set(settings_read())), [])

    def test_the_example_holds_no_values(self):
        for line in self.lines:
            if line and not line.startswith("#"):
                with self.subTest(line=line):
                    self.assertRegex(line, r"^[A-Z][A-Z0-9_]+=$")

    def test_git_keeps_the_example_and_ignores_the_real_file(self):
        rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(".env", rules)
        self.assertIn("!.env.example", rules)


if __name__ == "__main__":
    unittest.main()
