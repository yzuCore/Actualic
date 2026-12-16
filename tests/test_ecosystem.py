"""The offline HTML apps."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from ecosystem.__main__ import APPS, ROOT, build
from ecosystem.blueprint import blueprint
from ecosystem.simulation import atlas, laboratory
from ecosystem.workflows import composer, frequencies


class BlueprintWithoutABot(unittest.TestCase):
    def test_a_folder_without_a_bot_is_explained(self):
        with TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "there isn't one here"):
            blueprint(Path(tmp))


class EcosystemTests(unittest.TestCase):
    def test_laboratory_uses_the_saved_checkpoint_after_interrupted_write(self):
        scenarios = laboratory()
        self.assertEqual(scenarios["Member with equal role"][-1][1], "Blocked")
        self.assertEqual(scenarios["Discord still unavailable"][-1][1], "lost")
        self.assertEqual(dict(scenarios["Interrupted SQLite write"])["Reopened store"], "True")
        self.assertEqual(dict(scenarios["Restore a database checkpoint"]), {
            "Current store": "False", "Restored store": "True", "Integrity and schema": "Verified",
        })

    def test_atlas_applies_default_and_role_specific_overwrites(self):
        before, after = atlas()
        studio = before["channels"][1]
        self.assertEqual(studio["roles"]["Visitors"], [])
        self.assertIn("connect", studio["roles"]["Hosts"])
        self.assertIn("send_messages", after["channels"][0]["roles"]["Visitors"])
        self.assertNotIn("connect", after["channels"][0]["roles"]["Visitors"])

    def test_blueprint_indexes_sources_schema_and_tests_without_source_contents(self):
        index = blueprint(ROOT)["modules"]
        self.assertIn("database.storage", index["database.ops_store"]["imports"])
        self.assertIn("ops_records", index["database.ops_store"]["tables"])
        self.assertIn("tests.storage.test_ops_store", index["database.ops_store"]["tests"])
        self.assertIn("fm", index["lastfm.now_playing"]["commands"])
        self.assertFalse(any("config." in key or "runtime." in key for key in index))

    def test_composer_runs_the_shared_matcher_and_preserves_snowflakes(self):
        data = composer({
            "rules": [{"template": "welcome", "channel": "123456789012345678", "min_days": 10}],
            "trigger": "join", "accountDays": 9,
        })
        self.assertEqual(data["matches"], ["No match"])
        self.assertEqual(data["rules"][0]["channel"], "123456789012345678")
        data["accountDays"] = 10
        self.assertEqual(composer(data)["matches"], ["send"])

    def test_frequencies_exports_only_the_selected_diagnostic_fields(self):
        result = frequencies({
            "info": {"version": {"semver": "0.0.0"}, "password": "private"},
            "queue": [{"title": "One", "encoded": "private"}],
        })
        self.assertIsNotNone(result["warning"])
        self.assertNotIn("private", json.dumps(result))

    def test_build_outputs_independent_apps_and_escapes_script_data(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "generated" / "apps"
            for name in APPS:
                build(name, root)
                content = (root / f"{name}.html").read_text(encoding="utf-8")
                self.assertIn(f'data-app="{name}"', content)
                self.assertIn("default-src 'none'", content)
            build("atlas", root, payload=[{"name": "</script>", "roles": {"Visitor": []}, "channels": []}])
            content = (root / "atlas.html").read_text(encoding="utf-8")
            self.assertIn(r"\u003c/script>", content)
