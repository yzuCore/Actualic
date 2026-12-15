"""The setup helper for people who host the bot themselves."""
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from cryptography.fernet import Fernet
from dotenv import dotenv_values

from management.setup import CALLBACK, configure


class SelfHostSetupTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        self.config = Path(directory) / "Owner's config"
        self.config.mkdir()
        self.out = io.StringIO()

    def configure(self, choices, credentials):
        return configure(self.config, self.out, ask=Mock(side_effect=choices), hidden=Mock(side_effect=credentials))

    def test_default_setup_creates_only_the_required_settings_and_a_private_key(self):
        self.assertEqual(self.configure(["", "", ""], ["test-token"]), 0)
        settings = dotenv_values(self.config / ".env")
        key = self.config / "session.key"
        self.assertEqual(settings, {"DISCORD_TOKEN": "test-token", "ACTUALIC_SESSION_KEY_FILE": key.as_posix()})
        Fernet(key.read_bytes().strip())
        if os.name != "nt":
            self.assertEqual(key.stat().st_mode & 0o077, 0)
            self.assertEqual((self.config / ".env").stat().st_mode & 0o077, 0)
        self.assertNotIn("test-token", self.out.getvalue())

    def test_selected_integrations_are_written_and_the_dashboard_callback_is_shown(self):
        credentials = ["test-token", "api-test", "secret-test", "oauth-test", "node-test"]
        self.assertEqual(self.configure(["yes", "y", "y", "2444"], credentials), 0)
        settings = dotenv_values(self.config / ".env")
        self.assertEqual(settings["ACTUALIC_DASHBOARD_SECRET"], "oauth-test")
        self.assertEqual(settings["LAVALINK_PASSWORD"], "node-test")
        self.assertEqual(settings["ACTUALIC_LAVALINK_PORT"], "2444")
        self.assertEqual(settings["LASTFM_API_SECRET"], "secret-test")
        self.assertIn(CALLBACK, self.out.getvalue())
        for value in credentials:
            self.assertNotIn(value, self.out.getvalue())

    def test_existing_configuration_is_left_intact_and_never_prompts(self):
        original = self.config / ".env"
        original.write_text("existing", encoding="utf-8")
        self.assertEqual(self.configure([], []), 1)
        self.assertEqual(original.read_text(encoding="utf-8"), "existing")
        self.assertFalse((self.config / "session.key").exists())

    def test_invalid_or_cancelled_setup_leaves_no_files(self):
        self.assertEqual(self.configure(["n", "n", "y", "-1"], ["test-token"]), 1)
        self.assertEqual(self.configure([], [KeyboardInterrupt()]), 1)
        self.assertEqual(self.configure(["", "", ""], ["${OTHER}"]), 1)
        self.assertEqual(list(self.config.iterdir()), [])
