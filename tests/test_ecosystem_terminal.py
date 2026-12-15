"""The terminal version of the offline apps."""
import unittest

from ecosystem.simulation import hierarchy

from ecosystem.terminal import LaboratoryBackend


class TerminalLaboratoryTests(unittest.TestCase):
    def test_custom_hierarchy_checks_the_bot_role_and_owner(self):
        self.assertEqual(hierarchy(70, 30, 30)[-1][1], "Blocked")
        self.assertEqual(hierarchy(70, 10, 30, target_owner=True)[-1][1], "Blocked")
        self.assertEqual(hierarchy(70, 10, 30)[-1][1], "Within hierarchy")
        with self.assertRaises(ValueError):
            hierarchy(300, 10, 30)

    def test_restore_uses_synthetic_checkpoint_and_updates_console_state(self):
        backend = LaboratoryBackend()
        restore = next(action for action in backend.actions() if action.key == "r")
        lines = []
        message = restore.run("synthetic", lines.append)
        self.assertIn("Restore a checkpoint complete", message)
        self.assertIn("  Restored store · True", lines)
        self.assertEqual(backend.snapshots()["synthetic"].tests, "passed")
        self.assertEqual(set(action.key for action in backend.actions()), {"p", "j", "i", "r"})


    @unittest.skipUnless(all(__import__("importlib.util").util.find_spec(name) for name in ("numpy", "textual")),
                         "needs console dependencies")
    def test_checkpoint_key_runs_from_the_animated_control_centre(self):
        import asyncio
        from management.control_centre.app import ControlCentre

        async def drive():
            backend = LaboratoryBackend()
            app = ControlCentre(backend, reduced_motion=True)
            async with app.run_test(size=(115, 32)) as pilot:
                await pilot.press("r")
                for _ in range(500):
                    if backend.snapshots()["synthetic"].tests == "passed" and not app.working:
                        break
                    await pilot.pause(0.04)
                self.assertEqual(backend.snapshots()["synthetic"].tests, "passed")
                self.assertTrue(any("Restored store" in line.text for line in app.log_history))
                self.assertIsNotNone(app.eye_view)

        asyncio.run(drive())

    @unittest.skipUnless(all(__import__("importlib.util").util.find_spec(name) for name in ("numpy", "textual")),
                         "needs console dependencies")
    def test_native_laboratory_runs_rehearsals_and_validates_custom_inputs(self):
        import asyncio

        from textual.widgets import Input, Static

        from ecosystem.__main__ import ROOT
        from ecosystem.studio.launch import build
        from management.control_centre.status import Mood

        async def drive():
            app = build("laboratory", root=ROOT, reduced_motion=True)
            async with app.run_test(size=(115, 38)) as pilot:
                await app.workers.wait_for_complete()
                room = app.room
                self.assertEqual(room.runs, 1)
                ladder = app.query_one("#ladder-view", Static)
                app.query_one("#target", Input).value = "250"
                await pilot.pause()
                self.assertIn("Blocked", str(ladder.content))
                app.query_one("#target", Input).value = "251"
                await pilot.pause()
                self.assertIn("0 to 250", str(ladder.content))
                app.query_one("#target", Input).value = "10"
                await pilot.pause()
                self.assertIn("Allowed", str(ladder.content))
                app.query_one("#scenarios").focus()
                await pilot.press("ctrl+r")
                await app.workers.wait_for_complete()
                await pilot.pause()
                self.assertEqual(room.runs, 2)
                await pilot.pause()
                self.assertIn("8 of 8 behaved as expected", str(app.query_one("#lab-status", Static).content))
                self.assertIs(room.motion.mood, Mood.ONLINE)

        asyncio.run(drive())
