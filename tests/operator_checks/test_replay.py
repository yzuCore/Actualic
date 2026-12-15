"""Replay files saved by the Control Centre."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from management.control_centre.replay import Recorder, ReplayBackend
from management.control_centre.status import Snapshot


class ReplayFileTests(unittest.TestCase):
    def test_malformed_readings_do_not_interrupt_later_updates(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "fixture.jsonl"
            path.write_bytes(
                b'{"t": NaN, "snaps":[]}\n'
                b'{"t":10,"snaps":{"beta":{"name":"beta","discord":true,"future":9}}}\n'
                b'{"t":11,"snaps":{"beta":{"name":"beta","uptime":"unknown"}},"logs":[null,{}]}\n'
                b'{"t":9,"logs":[{"stamp":"10:00","text":"continued","level":"INFO","instance":null}]}\n'
                b'\xff\n'
                b'{"t":12,"snaps":{"beta":{"name":"beta","discord":false}}}\n'
                b'{"t":13,'
            )
            now = [0]
            replay = ReplayBackend(path, clock=lambda: now[0])
            self.assertEqual(replay.instances, ("beta",))
            self.assertTrue(replay.snapshots()["beta"].discord)
            self.assertEqual([line.text for line in replay.logs()], ["continued"])
            now[0] = 2
            self.assertFalse(replay.snapshots()["beta"].discord)
            self.assertTrue(replay.finished())
            with self.assertRaisesRegex(ValueError, "finite replay speed"):
                ReplayBackend(path, speed=float("nan"))

    def test_recorder_counts_disk_bytes(self):
        with TemporaryDirectory() as tmp:
            recorder = Recorder(tmp)
            recorder.write({"beta": Snapshot("beta", notes=["Café"])}, [])
            self.assertEqual(recorder.size, recorder.path.stat().st_size)
            replay = ReplayBackend(recorder.path)
            self.assertEqual(replay.snapshots()["beta"].notes, ["Café"])
