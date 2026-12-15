"""The production status page feed."""
import importlib.util
from pathlib import Path
import unittest


path = Path(__file__).resolve().parents[1] / "web/pulse/sample.py"
spec = importlib.util.spec_from_file_location("pulse_sampler", path)
pulse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pulse)


class ProductionPulseTests(unittest.TestCase):
    def test_current_discord_status_requires_the_right_process_and_fresh_heartbeat(self):
        fresh = {"pid": 37, "ready": True, "updated": 1000, "latency": 79}
        self.assertEqual(pulse.service_sample("active", 37, fresh, 1010), ("up", 79))
        self.assertEqual(pulse.service_sample("active", 37, fresh, 1100), ("unknown", None))
        self.assertEqual(pulse.service_sample("active", 38, fresh, 1010), ("unknown", None))
        self.assertEqual(pulse.service_sample("failed", 0, fresh, 1010), ("down", None))
        self.assertEqual(pulse.service_sample("active", 37, dict(fresh, ready=False), 1010), ("down", None))

    def test_history_counts_only_observed_checks(self):
        slot = 30 * 86400
        samples, windows = pulse.sample_windows({"300": True, str(slot - 300): False}, slot, "unknown")
        self.assertNotIn(slot, samples)
        self.assertEqual((windows[0]["up"], windows[0]["total"]), (0, 1))
        _, windows = pulse.sample_windows({str(k): v for k, v in samples.items()}, slot, "up")
        self.assertEqual((windows[0]["up"], windows[0]["total"]), (1, 2))
