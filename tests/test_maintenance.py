"""Maintenance requests from outside Discord. Local files and mocks only; no bot or VPS is contacted."""

import asyncio
import io
import json
import logging
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from management import maintenance as switch


class RequestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)

    def test_a_request_is_taken_once(self):
        switch.write_request(self.runtime, True, "update")
        self.assertEqual(switch.take_request(self.runtime), {"on": True, "reason": "update", "only_if": None})
        self.assertIsNone(switch.take_request(self.runtime))
        self.assertEqual([p.name for p in self.runtime.iterdir()], [])  # no temporary files left behind

    def test_bad_requests_are_refused_or_dropped(self):
        for args in ((1, "work"), (True, "panic"), (False, "manual", "later")):
            with self.subTest(args), self.assertRaises(ValueError):
                switch.write_request(self.runtime, *args)
        for raw in ("not json", json.dumps({"on": "yes", "reason": "work"}),
                    json.dumps({"on": True, "reason": "update", "only_if": "never"})):
            switch.request_path(self.runtime).write_text(raw, encoding="utf-8")
            with self.subTest(raw):
                self.assertIsNone(switch.take_request(self.runtime))
                self.assertFalse(switch.request_path(self.runtime).exists())

    def heartbeat(self, age=0, **fields):
        (self.runtime / "status.json").write_text(json.dumps({"updated": time.time() - age, **fields}))

    def test_heartbeat_state_needs_a_fresh_heartbeat(self):
        self.assertIsNone(switch.heartbeat_state(self.runtime))
        self.heartbeat(age=60, maintenance=True)
        self.assertIsNone(switch.heartbeat_state(self.runtime))
        self.heartbeat(maintenance=True, maintenance_reason="update")
        self.assertEqual(switch.heartbeat_state(self.runtime), (True, "update"))
        self.heartbeat(maintenance=False, maintenance_reason="update")
        self.assertEqual(switch.heartbeat_state(self.runtime), (False, None))

    def test_maintenance_state_is_described_in_plain_words(self):
        self.assertEqual(switch.describe((True, "work")), "Maintenance is on (code is being changed).")
        self.assertEqual(switch.describe((True, None)), "Maintenance is on (turned on by the owner).")
        self.assertEqual(switch.describe((False, None)), "Maintenance is off.")
        self.assertIn("next starts", switch.describe(None))

    def test_module_entry_point_writes_and_reports(self):
        self.heartbeat(maintenance=False)
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            switch.main(["on", "--wait", "0"], runtime=self.runtime)
            switch.main(["off", "--only-if", "update", "--wait", "0"], runtime=self.runtime)
        self.assertEqual(switch.take_request(self.runtime), {"on": False, "reason": "manual", "only_if": "update"})
        self.assertIn("Maintenance is off.", out.getvalue())
        with self.assertRaises(SystemExit):
            switch.main(["sideways"], runtime=self.runtime)


class FeatureStateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from utilities.utility_features import FeatureState

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = FeatureState(self.root)

    async def test_reason_is_kept_and_cleared(self):
        self.assertIsNone(self.state.maintenance_reason)
        self.assertTrue(await self.state.set_maintenance(True, "update"))
        self.assertEqual(self.state.maintenance_reason, "update")
        from utilities.utility_features import FeatureState

        reloaded = FeatureState(self.root)  # survives a restart
        self.assertEqual((reloaded.data.get("maintenance"), reloaded.maintenance_reason), (True, "update"))
        self.assertFalse(await self.state.set_maintenance(False))
        self.assertIsNone(self.state.maintenance_reason)
        self.assertNotIn("maintenance_reason", FeatureState(self.root).data)

    async def test_an_update_only_lifts_its_own_maintenance(self):
        await self.state.set_maintenance(True)  # the owner, through ?panel or ?maintenance
        self.assertTrue(await self.state.set_maintenance(False, only_if="update"))
        self.assertEqual(self.state.maintenance_reason, "manual")
        await self.state.set_maintenance(True, "update")
        self.assertFalse(await self.state.set_maintenance(False, only_if="update"))

    async def test_old_records_without_a_reason_read_as_manual(self):
        from database.storage import update_record

        update_record(self.root / "feature_state.json", "maintenance", lambda _: True)
        from utilities.utility_features import FeatureState

        self.assertEqual(FeatureState(self.root).maintenance_reason, "manual")

    def test_notices_match_the_reason(self):
        from utilities.utility_features import maintenance_notice

        self.assertIn("updating", maintenance_notice("update").description)
        self.assertIn("being worked on", maintenance_notice("work").description)
        self.assertIn("undergoing maintenance", maintenance_notice().description)
        self.assertIn("undergoing maintenance", maintenance_notice("manual").description)


class MonitorTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from utilities.utility_features import FeatureState

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        self.bot = NS(feature_state=FeatureState(self.runtime))
        self.logger = mock.Mock(spec=logging.Logger)

    async def apply(self):
        from management.monitor import apply_maintenance_request

        return await apply_maintenance_request(self.bot, self.logger, self.runtime)

    async def test_requests_switch_maintenance_and_are_logged_once(self):
        self.assertIsNone(await self.apply())
        switch.write_request(self.runtime, True, "work")
        self.assertTrue(await self.apply())
        self.logger.info.assert_called_once_with("Maintenance on")
        switch.write_request(self.runtime, True, "work")
        self.assertTrue(await self.apply())
        self.logger.info.assert_called_once()  # no change, no new log line
        switch.write_request(self.runtime, False, "manual", only_if="update")
        self.assertTrue(await self.apply())  # turned on for work, so an update can't lift it
        switch.write_request(self.runtime, False)
        self.assertFalse(await self.apply())
        self.logger.info.assert_called_with("Maintenance off")

    async def test_a_bot_still_starting_leaves_the_request_for_later(self):
        from management.monitor import apply_maintenance_request

        switch.write_request(self.runtime, True, "update")
        self.assertIsNone(await apply_maintenance_request(NS(), self.logger, self.runtime))
        self.assertTrue(switch.request_path(self.runtime).exists())

    def test_log_events_are_allowlisted(self):
        from management.monitor import SafeEvents

        record = logging.LogRecord("actualic.lifecycle", logging.INFO, "", 0, "Maintenance on", None, None)
        self.assertTrue(SafeEvents().format(record).endswith("INFO Maintenance on"))


class CommandLineTests(unittest.TestCase):
    def test_production_maintenance_needs_the_yes_flag(self):
        from management import cli

        out = io.StringIO()
        with mock.patch.object(cli, "vps_maintenance") as remote:
            self.assertEqual(cli.main(["maintenance", "on", "--on", "production"], out), 1)
            remote.assert_not_called()
            remote.return_value = "Maintenance is off."
            self.assertEqual(cli.main(["maintenance", "status", "--on", "production"], out), 0)
            cli.main(["maintenance", "off", "--on", "production", "--yes"], out)
        self.assertEqual(remote.call_args_list[-1].args, ("production", "off"))
        self.assertIn("--yes", out.getvalue())

    def test_local_switch_writes_a_request(self):
        from management import cli

        with tempfile.TemporaryDirectory() as tmp, mock.patch("core.paths.RUNTIME", Path(tmp)):
            out = io.StringIO()
            cli.main(["maintenance", "on", "--wait", "0"], out)
            self.assertEqual(switch.take_request(Path(tmp)), {"on": True, "reason": "work", "only_if": None})
            self.assertIn("isn't reporting", out.getvalue())


if __name__ == "__main__":
    unittest.main()
