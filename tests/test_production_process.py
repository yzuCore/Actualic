"""Finding the running production bot."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from management import operations


class ProductionProcessTests(unittest.IsolatedAsyncioTestCase):
    def test_versioned_process_keeps_exact_entrypoint_matching(self):
        bogus = NS(
            info={"name": "python3.14"},
            cwd=lambda: str(operations.ROOT.parent),
            cmdline=lambda: ["python3.14", "bot.py"],
        )
        correct = NS(
            info={"name": "python3.14.exe"},
            cwd=lambda: str(operations.ROOT),
            cmdline=lambda: ["python3.14", "bot.py"],
        )
        with patch.object(
            operations.psutil, "process_iter", return_value=[bogus, correct]
        ):
            self.assertIs(operations.bot_process(), correct)
