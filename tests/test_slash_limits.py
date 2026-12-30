import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOAD = """
import asyncio, json, tempfile
from pathlib import Path
import bot
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    asyncio.run(bot.bot.setup_features(Path(folder), offline=True))
    print(json.dumps([command.to_dict(bot.bot.tree) for command in bot.bot.tree.get_commands()]))
"""


def problems(entry, path=""):
    path, options = f"{path}/{entry['name']}", entry.get("options") or []
    text = entry.get("description") or ""
    menu = entry.get("type") in (2, 3) and "options" not in entry and not text
    if len(entry["name"]) > 32:
        yield f"{path}: the name is {len(entry['name'])} characters, and the limit is 32"
    if not menu and not 1 <= len(text) <= 100:
        yield f"{path}: the description is {len(text)} characters, and the limit is 100"
    if len(options) > 25 or len(entry.get("choices") or []) > 25:
        yield f"{path}: more than 25 options or choices"
    optional = False
    for option in options:
        if option["type"] > 2 and option.get("required") and optional:
            yield f"{path}: {option['name']} is required but comes after an optional one"
        optional |= option["type"] > 2 and not option.get("required")
        yield from problems(option, path)


def characters(entry):
    return len(entry["name"]) + len(entry.get("description") or "") + sum(
        characters(option) for option in entry.get("options") or [])


class SlashLimitTests(unittest.TestCase):
    def test_every_slash_command_fits_what_discord_accepts(self):
        reply = subprocess.run([sys.executable, "-B", "-c", LOAD], cwd=ROOT, capture_output=True, text=True,
                               encoding="utf-8", timeout=90)
        self.assertEqual(reply.returncode, 0, reply.stderr[-800:])
        commands = json.loads(reply.stdout.splitlines()[-1])
        self.assertGreater(len(commands), 20)
        self.assertLessEqual(len(commands), 100)
        self.assertEqual([problem for command in commands for problem in problems(command)], [])
        self.assertEqual([command["name"] for command in commands if characters(command) > 7000], [])

    def test_the_check_notices_a_description_that_is_too_long(self):
        option = {"name": "setup", "type": 1, "description": "x" * 101}
        self.assertEqual(len(list(problems({"name": "voice", "description": "Rooms", "options": [option]}))), 1)
