"""The production status page feed."""
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError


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


class StatusDetailTests(unittest.TestCase):
    SLOT = 40 * 86400 + 3600

    def test_days_are_utc_dates_with_today_last_and_gaps_left_empty(self):
        samples = {self.SLOT: True, 40 * 86400: False, 40 * 86400 - 300: True, 10 * 86400: True}
        days = pulse.daily(samples, self.SLOT)
        self.assertEqual(len(days), 30)
        self.assertEqual((days[-1], days[-2], days[0]), ([1, 2], [1, 1], [0, 0]))
        self.assertEqual(sum(total for _, total in days), 3)

    def test_interruptions_join_failed_checks_and_put_the_newest_first(self):
        samples = {300: True, 600: False, 900: False, 1500: True, 1800: False}
        self.assertEqual(pulse.interruptions(samples), [{"start": 1800, "end": None}, {"start": 600, "end": 1500}])
        self.assertEqual(pulse.interruptions({300: True}), [])
        many = {300 * n: bool(n % 2) for n in range(1, 40)}
        self.assertEqual(len(pulse.interruptions(many)), 5)

    def test_response_times_are_averaged_by_hour_without_filling_gaps(self):
        hours = pulse.hourly_latency({self.SLOT: 100, self.SLOT - 300: 111, self.SLOT - 2 * 86400: 9000}, self.SLOT)
        self.assertEqual((len(hours), hours[-1], set(hours[:-1])), (24, 106, {None}))

    def test_an_address_counts_as_down_only_when_it_fails(self):
        def code(number):
            error = HTTPError("https://x.test", number, "", {}, io.BytesIO())
            self.addCleanup(error.close)
            return error

        for error, highest, expected in (
            (code(404), 499, "up"), (code(403), 399, "unknown"), (code(502), 499, "down"),
            (URLError("no route"), 399, "down"), (TimeoutError(), 399, "down"),
        ):
            with self.subTest(error=error, highest=highest), patch.object(pulse, "urlopen", side_effect=error):
                self.assertEqual(pulse.answer("https://x.test", highest), expected)

    def test_discords_own_status_is_never_guessed(self):
        for body, expected in (
            (b'{"status":{"indicator":"none"}}', "up"), (b'{"status":{"indicator":"minor"}}', "degraded"),
            (b'{"status":{"indicator":"critical"}}', "down"), (b'{"status":{"indicator":"new"}}', "unknown"),
            (b"<html>", "unknown"), (b"[]", "unknown"),
        ):
            with self.subTest(body=body), patch.object(pulse, "urlopen", return_value=io.BytesIO(body)):
                self.assertEqual(pulse.discord_state(), expected)

    def test_a_slow_check_cannot_hold_up_the_rest(self):
        began = time.monotonic()
        states = pulse.check_services({"slow": lambda: time.sleep(3) or "up", "fast": lambda: "up"}, seconds=0.2)
        self.assertEqual(states, {"slow": "unknown", "fast": "up"})
        self.assertLess(time.monotonic() - began, 2)

    def test_a_server_without_internet_blames_no_service(self):
        offline = {"dashboard": "down", "verification": "down", "discord": "unknown"}
        self.assertEqual(set(pulse.without_local_faults(offline).values()), {"unknown"})
        one = dict(offline, discord="up")
        self.assertEqual(pulse.without_local_faults(one), one)

    def test_service_history_counts_only_real_answers(self):
        saved = {"dashboard": {str(self.SLOT - 300): False, "bad": True, "300": True}}
        history, report = pulse.service_history(saved, self.SLOT, {"dashboard": "up", "discord": "unknown"})
        self.assertEqual(history["dashboard"], {self.SLOT - 300: False, self.SLOT: True})
        self.assertEqual(report, [{"id": "dashboard", "state": "up", "up": 1, "total": 2},
                                  {"id": "discord", "state": "unknown", "up": 0, "total": 0}])

    def test_running_details_need_a_trusted_heartbeat(self):
        beat, notes = {"created": 1000.7, "maintenance": True}, {"version": "2026.12.23.4"}
        self.assertEqual(pulse.running_details(beat, "up", notes, 2000),
                         {"started": 1000, "maintenance": True, "release": "2026.12.23.4"})
        self.assertEqual(pulse.running_details(beat, "unknown", {"version": "<b>"}, 2000),
                         {"started": None, "maintenance": False, "release": None})


class SamplerRunTests(unittest.TestCase):
    def run_sampler(self, now, heartbeat):
        sent = []

        class Accepted(io.BytesIO):
            status = 204

        def publish(request, timeout):
            sent.append(json.loads(request.data))
            return Accepted()

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "publish-token").write_text("fixture", encoding="utf-8")
            (base / "status.json").write_text(json.dumps(heartbeat), encoding="utf-8")
            (base / "release_notes.json").write_text('{"version": "2026.12.23.4"}', encoding="utf-8")
            settings = {"STATE_DIRECTORY": folder, "CREDENTIALS_DIRECTORY": folder,
                        "ACTUALIC_PULSE_HEARTBEAT": str(base / "status.json"),
                        "ACTUALIC_PULSE_RELEASE": str(base / "release_notes.json")}
            mask = os.umask(0)
            os.umask(mask)
            try:
                with patch.dict(os.environ, settings), patch.object(pulse, "urlopen", publish), \
                        patch.object(pulse.time, "time", return_value=now), \
                        patch.object(pulse, "check_services", side_effect=lambda checks: dict.fromkeys(checks, "up")), \
                        patch.object(pulse.subprocess, "check_output", return_value="ActiveState=active\nMainPID=37\n"), \
                        patch("builtins.print"):
                    pulse.main()
            finally:
                os.umask(mask)
        return sent[0]

    def test_a_report_from_the_same_second_still_counts(self):
        heartbeat = {"pid": 37, "ready": True, "updated": 1_798_000_000.8, "latency": 79, "created": 1_797_990_000.2,
                     "maintenance": False}
        sent = self.run_sampler(1_798_000_000.9, heartbeat)
        self.assertEqual((sent["current"], sent["latency"], sent["windows"][0]["total"]), ("up", 79, 1))
        detail = sent["detail"]
        self.assertEqual((detail["started"], detail["release"], detail["maintenance"]),
                         (1_797_990_000, "2026.12.23.4", False))
        self.assertEqual((detail["days"][-1], detail["speed"][-1], detail["interruptions"]), ([1, 1], 79, []))
        self.assertEqual([item["id"] for item in detail["services"]], ["dashboard", "verification", "discord"])
