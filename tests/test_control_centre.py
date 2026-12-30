import importlib.util
import io
import json
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

from management import maintenance as switch
from management.control_centre.status import Mood, Snapshot, classify, health_note

HAS_NUMPY = importlib.util.find_spec("numpy") is not None


class GitHubChecksTests(unittest.TestCase):
    def test_checks_are_scoped_to_the_two_release_branches(self):
        self.assertEqual(self.states({"tests.yml main": "failure"}, steps=[{"name": "Run"}]),
                         {"production": "failed", "beta": "passed"})

    def states(self, conclusions, steps=()):
        from management.control_centre.live import github_regressions

        def result(request, *, timeout):
            url = request.full_url
            if "/jobs" in url:
                answer = {"jobs": [{"conclusion": "failure", "steps": list(steps)}, {"conclusion": "cancelled", "steps": []}]}
            else:
                self.assertIn("status=completed", url)
                key = f"{url.split('/workflows/')[1].split('/')[0]} {'main' if 'branch=main&' in url else 'development'}"
                answer = {"workflow_runs": [{"id": 7, "conclusion": conclusions.get(key, "success")}]}
            response = mock.MagicMock()
            response.__enter__.return_value.read.return_value = json.dumps(answer).encode()
            return response

        with mock.patch.dict("os.environ", {"ACTUALIC_GITHUB_ACTIONS_TOKEN": "fixture"}):
            with mock.patch("management.control_centre.live.urlopen", side_effect=result):
                return github_regressions()

    def test_tests_github_refused_to_start_are_not_called_failures(self):
        self.assertEqual(self.states({"tests.yml main": "failure"}), {"production": "not_run", "beta": "passed"})
        snap = Snapshot(name="production", service="active", discord=True, uptime=3600, github_checks="not_run")
        self.assertEqual(classify(snap), Mood.ONLINE)
        self.assertEqual(health_note(snap), "GitHub couldn't run the tests")

    def test_windows_control_centre_failures_count_but_refused_runs_do_not(self):
        broken = {"control-centre.yml main": "failure"}
        self.assertEqual(self.states(broken, steps=[{"name": "Run"}])["production"], "failed")
        self.assertEqual(self.states(broken)["production"], "passed")

    def test_unreachable_github_does_not_report_a_regression(self):
        from management.control_centre.live import github_regressions

        with mock.patch.dict("os.environ", {"ACTUALIC_GITHUB_ACTIONS_TOKEN": "fixture"}):
            with mock.patch("management.control_centre.live.urlopen", side_effect=OSError):
                self.assertEqual(github_regressions(), {})


class ClassifyTests(unittest.TestCase):
    def snap(self, **fields):
        base = dict(name="production", service="active", discord=True, uptime=3600)
        base.update(fields)
        return Snapshot(**base)

    def test_healthy_bot_is_online(self):
        self.assertEqual(classify(self.snap()), Mood.ONLINE)

    def test_github_failure_leaves_a_healthy_bot_green_with_a_note(self):
        from dataclasses import replace

        from management.control_centre.status import health_note

        failed = replace(self.snap(github_checks="failed"), name="production")
        self.assertEqual(classify(failed), Mood.ONLINE)
        self.assertEqual(health_note(failed), "GitHub tests failing on main")
        self.assertEqual(health_note(replace(failed, name="beta")), "GitHub tests failing on development")
        self.assertIsNone(health_note(self.snap(github_checks="passed")))
        self.assertEqual(classify(self.snap(github_checks="passed")), Mood.ONLINE)
        self.assertEqual(classify(replace(failed, service="failed")), Mood.ERROR)
        self.assertEqual(classify(self.snap(github_checks="failed", tests="running")), Mood.TESTING)

    def test_new_github_failure_flashes_amber_then_settles_back(self):
        from management.control_centre.status import checks_flashing

        self.assertTrue(checks_flashing(105.0, Mood.ONLINE, now=100.0))
        self.assertTrue(checks_flashing(105.0, Mood.MAINTENANCE, now=100.0))
        self.assertFalse(checks_flashing(None, Mood.ONLINE, now=100.0), "nothing new has failed")
        self.assertFalse(checks_flashing(105.0, Mood.ERROR, now=100.0), "a real error stays red")
        self.assertFalse(checks_flashing(105.0, Mood.ONLINE, now=106.0), "the flash has ended")

    def test_local_test_warnings_keep_the_bot_online_and_explain_the_result(self):
        warned = self.snap(tests="warning")
        self.assertEqual(classify(warned), Mood.ONLINE)
        self.assertEqual(health_note(warned), "Local regression tests passed with warnings")

    def test_a_few_errors_are_a_note_not_a_failure(self):
        snap = self.snap(recent_errors=2, recent_warnings=4)
        self.assertEqual(classify(snap), Mood.ONLINE)
        self.assertIn("recoverable", health_note(snap))

    def test_error_burst_failed_tests_and_fatal_events_are_errors(self):
        self.assertEqual(classify(self.snap(recent_errors=5)), Mood.ERROR)
        self.assertEqual(classify(self.snap(tests="failed")), Mood.ERROR)
        self.assertEqual(classify(self.snap(fatal_event="Startup failed")), Mood.ERROR)
        self.assertEqual(classify(self.snap(service="failed")), Mood.ERROR)

    def test_unreachable_host_is_lost_even_if_last_reading_was_healthy(self):
        self.assertEqual(classify(self.snap(reachable=False)), Mood.LOST)

    def test_discord_gets_a_grace_period_after_start(self):
        self.assertEqual(classify(self.snap(discord=False, uptime=20)), Mood.STARTING)
        self.assertEqual(classify(self.snap(discord=False, uptime=600)), Mood.LOST)
        self.assertEqual(classify(self.snap(discord=None, uptime=20)), Mood.STARTING)
        self.assertEqual(classify(self.snap(discord=None, uptime=600)), Mood.LOST)

    def test_deploy_tests_maintenance_and_offline(self):
        self.assertEqual(classify(self.snap(deploy_step="Uploading release")), Mood.STARTING)
        self.assertEqual(classify(self.snap(service="failed", deploy_step="Restarting")), Mood.STARTING)
        self.assertEqual(classify(self.snap(tests="running")), Mood.TESTING)
        self.assertEqual(classify(self.snap(maintenance=True)), Mood.MAINTENANCE)
        self.assertEqual(classify(self.snap(service="inactive", discord=False)), Mood.OFFLINE)


@unittest.skipUnless(HAS_NUMPY, "numpy is optional; install config/requirements-console.txt")
class EyeTests(unittest.TestCase):
    def test_frames_match_the_requested_size_at_every_detail(self):
        from management.control_centre import eye

        for detail in (0, 1, 2):
            for width, height in ((124, 46), (61, 17), (12, 6)):
                frame = eye.render(width, height, eye.Look(detail=detail, gaze_x=0.7, gaze_y=-0.4), 1.5)
                self.assertEqual(frame.chars.shape, (height, width))
                self.assertEqual(frame.rgb.shape, (height, width, 3))

    def test_tiny_or_extreme_input_never_raises(self):
        from management.control_centre import eye

        self.assertEqual(eye.render(5, 3, eye.Look()).chars.shape, (3, 5))
        looks = (
            eye.Look(openness=0.0, squint=1.0, pupil=3.0, gaze_x=5, gaze_y=-5),
            eye.Look(glitch=1.0, flicker=0.2, tint=(1, 0, 0), scan=0.5, accent=(1, 0.6, 0.2)),
        )
        for look in looks:
            frame = eye.render(80, 30, look, 2.0, aspect=2.4)
            self.assertTrue(set(frame.chars.ravel()) <= set(eye.GLYPHS) | set("#%&$/\\|=+<>"))

    def test_centre_of_the_eye_stays_dark(self):
        from management.control_centre import eye

        frame = eye.render(124, 46, eye.Look(), 0.0)
        centre = frame.chars[22:25, 60:64]
        self.assertTrue((centre == " ").all())

    def test_closed_eye_shows_no_iris(self):
        from management.control_centre import eye

        frame = eye.render(124, 46, eye.Look(openness=0.0, iris=(0.0, 1.0, 0.0)), 0.0)
        green = (frame.rgb[..., 1].astype(int) - frame.rgb[..., 0] - frame.rgb[..., 2] > 60) & (frame.chars != " ")
        self.assertLess(green.sum(), 5)


@unittest.skipUnless(HAS_NUMPY, "numpy is optional; install config/requirements-console.txt")
class AnimatorTests(unittest.TestCase):
    def run_for(self, motion, seconds):
        for _ in range(int(seconds * 30)):
            motion.update(1 / 30)

    def test_reduced_motion_has_no_glitch_flicker_scan_or_blink(self):
        from management.control_centre.animator import Animator

        for mood in Mood:
            motion = Animator(seed=1)
            motion.reduced_motion = True
            motion.set_mood(mood)
            for frame in range(240):
                motion.update(1 / 30)
                look = motion.look()
                self.assertEqual(look.glitch, 0.0)
                self.assertEqual(look.flicker, 1.0)
                self.assertIsNone(look.scan)
                if mood != Mood.OFFLINE and frame > 45:
                    self.assertGreater(look.openness, 0.5)

    def test_error_glitches_and_eye_blinks_in_full_motion(self):
        from management.control_centre.animator import Animator

        motion = Animator(seed=2)
        motion.set_mood(Mood.ERROR)
        glitched = shut = False
        for _ in range(30 * 12):
            motion.update(1 / 30)
            look = motion.look()
            glitched |= look.glitch > 0
            shut |= look.openness < 0.2
        self.assertTrue(glitched)
        self.assertTrue(shut)

    def test_pointer_moves_the_gaze_towards_it(self):
        from management.control_centre.animator import Animator

        motion = Animator(seed=3)
        motion.set_mood(Mood.ONLINE)
        for _ in range(60):
            motion.point(0.8, -0.5)
            motion.update(1 / 30)
        self.assertGreater(motion.gaze[0], 0.6)
        self.assertLess(motion.gaze[1], -0.3)


class PlainFallbackTests(unittest.TestCase):
    def test_plain_view_works_without_numpy_or_textual(self):
        import sys
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock

        from management.control_centre.__main__ import plain
        from management.control_centre.demo import DemoBackend

        blocked = {name: None for name in ("numpy", "textual", "management.control_centre.eye",
                                           "management.control_centre.animator", "management.control_centre.app")}
        out = StringIO()
        with mock.patch.dict(sys.modules, blocked), redirect_stdout(out):
            plain(DemoBackend(tour=False))
        self.assertIn("DEMO DATA", out.getvalue())
        self.assertIn("production", out.getvalue())


class DemoTests(unittest.TestCase):
    def test_demo_can_show_every_mood(self):
        from management.control_centre.demo import DemoBackend

        demo = DemoBackend(tour=False)
        for mood in Mood:
            demo.force("beta", mood)
            self.assertEqual(classify(demo.snapshots()["beta"]), mood)
        self.assertTrue(demo.logs())


class StillBackend:
    title = "test"
    demo = False
    instances = ("production", "beta")
    poll_interval = 3600

    def snapshots(self):
        return {name: Snapshot(name, service="active", discord=True, latency_ms=104) for name in self.instances}

    def logs(self):
        return []

    def actions(self):
        return []


@unittest.skipUnless(HAS_NUMPY and importlib.util.find_spec("textual"), "needs config/requirements-console.txt")
class AppTests(unittest.TestCase):
    def test_switching_cards_adds_no_ping_samples(self):
        import asyncio

        from management.control_centre.app import ControlCentre

        async def run():
            app = ControlCentre(StillBackend(), reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.5)
                before = len(app.cards["beta"].history)
                for key in "bpbpbp":
                    await pilot.press(key)
                await pilot.pause(0.2)
                return before, len(app.cards["beta"].history)

        before, after = asyncio.run(run())
        self.assertEqual(before, 1)
        self.assertEqual(after, before)

    def test_a_key_that_needs_the_other_bot_says_which_one(self):
        import asyncio

        from management.control_centre.app import ControlCentre
        from management.control_centre.backend import Action

        done = []

        class Backend(StillBackend):
            def actions(self):
                return [Action("g", "Badges", lambda instance, emit: done.append(instance), instances=("beta",))]

        async def run():
            app = ControlCentre(Backend(), reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)) as pilot:
                app.notice = mock.Mock(wraps=app.notice)
                await pilot.press("p", "g")
                said = app.notice.call_args.args[0]
                self.assertEqual(done, [])
                await pilot.press("b", "g")
                await pilot.pause(0.3)
                return said

        self.assertEqual(asyncio.run(run()), "Badges only works on beta. Press b, then g.")
        self.assertEqual(done, ["beta"])

    def test_slow_poll_is_serial_and_explicit_refresh_keeps_drained_logs(self):
        import asyncio
        from threading import Event

        from management.control_centre.app import ControlCentre
        from management.control_centre.backend import LogLine

        entered, release = Event(), Event()

        class SlowBackend(StillBackend):
            calls = 0

            def logs(self):
                self.calls += 1
                if self.calls == 1:
                    entered.set()
                    release.wait(3)
                    return [LogLine("00:00:00", "INFO", "beta", "Drained once")]
                return []

            def snapshots(self):
                return {"beta": Snapshot("beta", version=str(self.calls))}

        async def run():
            backend = SlowBackend()
            app = ControlCentre(backend, reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)) as pilot:
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    app.poll()
                    app.poll()
                    app.poll(refresh=True)
                    await pilot.pause(0.1)
                    self.assertEqual(backend.calls, 1)
                    self.assertFalse(app.snaps)
                finally:
                    release.set()
                async with asyncio.timeout(3):
                    while app.polling:
                        await pilot.pause(0.05)
                self.assertEqual(app.snaps["beta"].version, "2")
                self.assertEqual([line.text for line in app.log_history], ["Drained once"])

        asyncio.run(run())

    def slow_restart(self):
        from threading import Event

        from management.control_centre.app import ControlCentre
        from management.control_centre.backend import Action
        from management.control_centre.live import Jobs

        entered, release = Event(), Event()
        seen = []

        class ActionBackend(StillBackend):
            classic = True

            def __init__(self):
                self.jobs = Jobs()
                self.action_status = self.jobs.apply

            def actions(self):
                def restart(instance, emit):
                    def work():
                        seen.append(instance)
                        entered.set()
                        release.wait(3)
                        raise subprocess.TimeoutExpired(["ssh.exe"], 1)
                    return self.jobs.run(instance, "Restarting", work, restarts=True)
                return [Action("r", "Restart", restart, confirm="RESTART")]
        return ControlCentre(ActionBackend(), reduced_motion=True, quality="low"), entered, release, seen

    def test_action_does_not_run_until_the_exact_word_is_typed(self):
        import asyncio

        from textual.widgets import Input

        app, _, _, seen = self.slow_restart()

        async def run():
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.press("b", "r")
                app.screen.query_one(Input).value = "wrong"
                await pilot.press("enter")
                self.assertFalse(seen)

        asyncio.run(run())

    def test_running_action_tracks_confirmed_instance_and_prevents_leaving(self):
        import asyncio

        from textual.widgets import Input

        app, entered, release, seen = self.slow_restart()

        async def run():
            async with app.run_test(size=(140, 46)) as pilot:
                notice = mock.Mock(wraps=app.notice)
                app.notice = notice
                await pilot.press("b", "r")
                app.screen.query_one(Input).value = "RESTART"
                await pilot.press("enter")
                try:
                    self.assertTrue(await asyncio.to_thread(entered.wait, 2))
                    await pilot.press("p")
                    async with asyncio.timeout(3):
                        while classify(app.display_snapshot("beta")) != Mood.STARTING:
                            await pilot.pause(0.05)
                    self.assertEqual(classify(app.display_snapshot("beta")), Mood.STARTING)
                    self.assertEqual(classify(app.display_snapshot("production")), Mood.ONLINE)
                    await pilot.press("r", "c", "q")
                    self.assertTrue(app.working)
                    self.assertEqual(seen, ["beta"])
                finally:
                    release.set()
                async with asyncio.timeout(3):
                    while app.working:
                        await pilot.pause(0.05)
                notice.assert_any_call("Restart timed out. Check its status before retrying.")
                self.assertIsNone(app.display_snapshot("beta").deploy_step)

        asyncio.run(run())

    def test_suspend_resumes_on_back_without_a_second_prompt(self):
        import asyncio
        from contextlib import contextmanager, redirect_stdout
        from io import StringIO

        from management.control_centre.app import ControlCentre
        from management.control_centre.backend import Action, Back

        stages = []

        @contextmanager
        def suspend():
            stages.append("suspended")
            yield
            stages.append("resumed")

        def back(instance, emit):
            stages.append(instance)
            raise Back

        async def run():
            app = ControlCentre(StillBackend(), reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)):
                action = Action("e", "Export", back, terminal=True)
                with mock.patch.object(app, "suspend", suspend), mock.patch("builtins.input") as ask:
                    with redirect_stdout(StringIO()):
                        app._start(action, "beta")
                    ask.assert_not_called()
                self.assertFalse(app.working)
                self.assertEqual(stages, ["suspended", "beta", "resumed"])

        asyncio.run(run())

    def test_filter_cycles_and_replays_existing_and_new_lines(self):
        import asyncio

        from management.control_centre.app import ControlCentre
        from management.control_centre.backend import LogLine

        async def run():
            app = ControlCentre(StillBackend(), reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)) as pilot:
                with mock.patch.object(app.log_view, "write") as write:
                    def displayed():
                        return [call.args[0].plain.split()[-1] for call in write.call_args_list]

                    for level in ("INFO", "WARNING", "ERROR", "CRITICAL"):
                        app.write_log(LogLine("00:00:00", level, None, level))
                    self.assertEqual(displayed(), ["INFO", "WARNING", "ERROR", "CRITICAL"])
                    write.reset_mock()
                    await pilot.press("f")
                    self.assertEqual(displayed(), ["WARNING", "ERROR", "CRITICAL"])
                    write.reset_mock()
                    await pilot.press("f")
                    app.write_log(LogLine("00:00:00", "WARNING", None, "new-warning"))
                    app.write_log(LogLine("00:00:00", "ERROR", None, "new-error"))
                    self.assertEqual(displayed(), ["ERROR", "CRITICAL", "new-error"])
                    write.reset_mock()
                    await pilot.press("f")
                    self.assertEqual(app.log_filter, "incidents")
                    self.assertEqual(displayed(), [])
                    await pilot.press("f")
                    self.assertEqual(displayed(), ["INFO", "WARNING", "ERROR", "CRITICAL",
                                                  "new-warning", "new-error"])

        asyncio.run(run())


class FakeVps:
    D = "development source"
    P = "production source"

    def __init__(self):
        self.calls = []
        self.up = True
        self.journal = ["Started actualic-prod.service - Actualic production Discord bot."]

    def remote(self, instance, action, data=None):
        self.calls.append((instance, action, data))
        if not self.up:
            raise OSError("ssh failed")
        if action == "status":
            bot = dict(service="active", discord=True, latency_ms=110, version="2026.12.12.3",
                       memory_bytes=90_000_000, cpu_percent=0.5)
            return json.dumps(dict(cpu_percent=3.0, used_ram=2**30, total_ram=4 * 2**30, uptime_seconds=90000,
                                   bots={"production": bot, "development": dict(bot, version="dev")}))
        if action == "logs":
            return "\n".join([*self.journal, "Recent failures (types only)", "RuntimeError"])
        return f"{action} done\nok"

    def archive(self, source):
        return f"archive of {source}".encode()


class LiveTests(unittest.TestCase):
    def setUp(self):
        from management.control_centre.live import local_regression_running

        self.real_local_scan = local_regression_running
        scanner = mock.patch("management.control_centre.live.local_regression_running", return_value=False)
        self.mock_local_scan = scanner.start()
        self.addCleanup(scanner.stop)

    def local(self, root):
        from management.control_centre.live import Jobs, LocalBackend, Recent

        backend = LocalBackend.__new__(LocalBackend)
        backend.root = root
        backend.ops = mock.Mock()
        backend.log_path = root / "console.log"
        backend.offset = backend.log_identity = backend.process = backend.last_event = None
        backend.recent = Recent()
        backend.jobs = Jobs()
        return backend

    def test_console_log_lines_parse_and_lifecycle_events_are_significant(self):
        from management.control_centre.live import parse_line

        when, line = parse_line("2026-12-12 05:11:01,123 INFO Connected", "local")
        self.assertIsNotNone(when)
        self.assertEqual((line.stamp, line.level, line.text, line.significant), ("05:11:01", "INFO", "Connected", True))
        self.assertFalse(parse_line("2026-12-12 05:11:02,000 INFO Music node ready", "local")[1].significant)
        self.assertEqual(parse_line("not a log line", "local"), (None, None))

    def test_only_new_journal_lines_are_reported(self):
        from management.control_centre.live import new_lines, split_failures

        self.assertEqual(new_lines(["a", "b", "c"], ["b", "c", "d"]), ["d"])
        self.assertEqual(new_lines(["a", "b"], ["a", "b"]), [])
        self.assertEqual(new_lines([], ["a"]), ["a"])
        self.assertEqual(new_lines(["a", "b", "c"], ["a", "b"]), [])
        self.assertEqual(new_lines(["a", "b", "a"], ["b", "a", "a"]), ["a"])
        self.assertEqual(new_lines(["time 1\ta"], ["time 1\ta", "time 2\ta"]), ["time 2\ta"])
        self.assertEqual(split_failures("x\nRecent failures (types only)\nRuntimeError"), (["x"], ["RuntimeError"]))

    def test_old_errors_leave_the_window(self):
        from management.control_centre.live import WINDOW, Recent

        recent = Recent()
        recent.add(1000.0, "ERROR")
        for _ in range(600):
            recent.add(1000.0 + WINDOW, "WARNING")
        recent.add(1000.0 + WINDOW, "CRITICAL")
        recent.add(1000.0 + WINDOW, "INFO")
        self.assertEqual(recent.counts(now=1000.0 + WINDOW + 1), (1, 600))

    def test_journal_levels_match_systemd_and_the_sanitised_health_messages(self):
        from management.control_centre.live import journal_level

        self.assertEqual(journal_level("Dashboard unavailable. Port busy"), "WARNING")
        self.assertEqual(journal_level("actualic-prod.service: Main process exited, status=2/INVALIDARGUMENT"), "ERROR")
        self.assertEqual(journal_level("actualic-prod.service: Main process exited, status=0/SUCCESS"), "INFO")
        self.assertEqual(journal_level("Started actualic-prod.service - Previously failed service."), "INFO")

    def test_local_log_rotation_and_partial_records_do_not_lose_lines(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        with TemporaryDirectory() as folder:
            backend = self.local(Path(folder))
            path = backend.log_path
            path.write_bytes(b"2026-12-12 05:11:01,123 INFO Connected\n")
            self.assertEqual([line.text for line in backend.logs()], ["Connected"])
            path.rename(path.with_name("console.log.1"))
            path.write_bytes(b"2026-12-12 05:11:02,123 WARNING Application event in rotated log")
            self.assertEqual(backend.logs(), [])
            with path.open("ab") as stream:
                stream.write(b" completed\n")
            self.assertEqual([line.text for line in backend.logs()], ["Application event in rotated log completed"])
            self.assertEqual(backend.logs(), [])

    def test_local_process_exit_and_old_fatal_events_do_not_leave_wrong_state(self):
        from pathlib import Path

        import psutil

        backend = self.local(Path("."))
        process = backend.ops.bot_process.return_value
        process.create_time.side_effect = psutil.NoSuchProcess(123)
        backend.last_event = (time.time() - 601, "Startup failed")
        with mock.patch("management.control_centre.live.release_version", return_value=None):
            self.assertEqual(classify(backend.snapshots()["local"]), Mood.OFFLINE)

            process.create_time.side_effect = None
            process.create_time.return_value = time.time() - 1
            backend.last_event = (time.time() - 15, "Startup failed")
            backend.ops.fresh_heartbeat.return_value = False
            self.assertEqual(classify(backend.snapshots()["local"]), Mood.STARTING)

    def test_local_vps_view_reports_child_exit_failure(self):
        from pathlib import Path

        backend = self.local(Path("."))
        failure = subprocess.CalledProcessError(1, ["python"])
        with mock.patch("management.console.vps_console_path", return_value=Path("fake.py")):
            action = next(a for a in backend.actions() if a.label == "VPS")
        with mock.patch("management.control_centre.live.subprocess.run", side_effect=failure) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                action.run("local", lambda _: None)
        self.assertTrue(run.call_args.kwargs["check"])

    def test_vps_eye_tracks_maintenance_per_instance(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        data = json.loads(vps.remote("development", "status"))
        data["bots"]["production"]["maintenance"] = True
        backend = VpsBackend(vps)
        backend.remote = lambda *_: json.dumps(data)

        snapshots = backend.snapshots()
        self.assertEqual(classify(snapshots["production"]), Mood.MAINTENANCE)
        self.assertEqual(classify(snapshots["beta"]), Mood.ONLINE)
        data["bots"]["production"]["maintenance"] = False
        self.assertEqual(classify(backend.snapshots()["production"]), Mood.ONLINE)

    def test_vps_snapshots_map_beta_to_development_and_failures_stay_warnings(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        backend = VpsBackend(vps)
        backend.logs()
        snaps = backend.snapshots()
        self.assertEqual(snaps["beta"].version, "dev")
        self.assertEqual(classify(snaps["production"]), Mood.ONLINE)
        self.assertEqual(snaps["production"].recent_warnings, 1)
        self.assertIn("host cpu 3%", backend.title)

    def test_uptime_comes_from_each_process_once(self):
        from management.control_centre.live import VpsBackend, parse_ages

        self.assertEqual(parse_ages(" 361832  7200\n363507 60\nbad line\n"), {361832: 7200, 363507: 60})
        vps = FakeVps()
        status = vps.remote

        def with_pids(instance, action, data=None):
            reply = status(instance, action, data)
            if action == "status":
                parsed = json.loads(reply)
                parsed["bots"]["production"]["pid"] = 11
                parsed["bots"]["development"]["pid"] = 22
                reply = json.dumps(parsed)
            return reply

        vps.remote = with_pids
        asked = []
        backend = VpsBackend(vps, ages=lambda pids: asked.append(pids) or {11: 7200, 22: 30})
        snaps = backend.snapshots()
        backend.snapshots()
        self.assertEqual(asked, [[11, 22]])
        self.assertAlmostEqual(snaps["production"].uptime, 7200, delta=2)
        self.assertAlmostEqual(snaps["beta"].uptime, 30, delta=2)

    def test_unreachable_vps_is_lost_and_keeps_last_reading(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        backend = VpsBackend(vps)
        good = backend.snapshots()
        vps.up = False
        snaps = backend.snapshots()
        self.assertEqual(classify(snaps["production"]), Mood.LOST)
        self.assertEqual(snaps["production"].version, "2026.12.12.3")
        self.assertTrue(good["production"].reachable)
        vps.up = True
        self.assertTrue(backend.snapshots()["production"].reachable)

    def test_bad_status_payload_and_timeouts_keep_previous_reading(self):
        from management.control_centre.live import VpsBackend

        backend = VpsBackend(FakeVps())
        backend.snapshots()
        for reply in ("null", "{}", "{", '{"bots": {"development": {}, "production": []}}'):
            with mock.patch.object(backend, "remote", return_value=reply):
                self.assertEqual(classify(backend.snapshots()["production"]), Mood.LOST)
        with mock.patch.object(backend, "remote", side_effect=subprocess.TimeoutExpired(["ssh.exe"], 8)):
            snap = backend.snapshots()["production"]
        self.assertEqual(classify(snap), Mood.LOST)
        self.assertEqual(snap.version, "2026.12.12.3")

    def test_optional_uptime_lookup_failure_backs_off_and_recovers(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        data = json.loads(vps.remote("development", "status"))
        data["bots"]["production"]["pid"] = 11
        vps.remote = lambda *_: json.dumps(data)
        ages = mock.Mock(side_effect=[subprocess.TimeoutExpired(["ssh.exe"], 8), {}, {11: 7200}])
        backend = VpsBackend(vps, ages)
        with mock.patch("management.control_centre.live.time.monotonic", return_value=100) as clock:
            self.assertTrue(backend.snapshots()["production"].reachable)
            self.assertIsNone(backend.snapshots()["production"].uptime)
            self.assertEqual(ages.call_count, 1)
            clock.return_value = 161
            self.assertIsNone(backend.snapshots()["production"].uptime)
            backend.snapshots()
            self.assertEqual(ages.call_count, 2)
            clock.return_value = 222
            self.assertAlmostEqual(backend.snapshots()["production"].uptime, 7200, delta=2)

    def test_log_failure_is_reported_once_and_preserves_journal_position(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        backend = VpsBackend(vps)
        backend.LOG_EVERY = 1
        backend.logs()
        vps.up = False
        self.assertEqual([line.level for line in backend.logs()], ["WARNING", "WARNING"])
        self.assertEqual(backend.logs(), [])
        vps.up = True
        vps.journal.append("Dashboard unavailable. Port busy")
        self.assertEqual([line.text for line in backend.logs()], [vps.journal[-1]] * 2)
        self.assertEqual(backend.snapshots()["beta"].recent_warnings, 2)

    def test_first_journal_read_is_history_and_later_failures_are_significant(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        backend = VpsBackend(vps)
        backend.LOG_EVERY = 1
        self.assertFalse(any(line.significant for line in backend.logs()))
        vps.journal = [*vps.journal, "actualic-prod.service: Failed with result 'exit-code'."]
        lines = [line for line in backend.logs() if line.instance == "production"]
        self.assertEqual([line.level for line in lines], ["ERROR"])
        self.assertTrue(lines[0].significant)

    def test_new_vps_fields_use_event_time_and_fresh_maintenance(self):
        from datetime import datetime, timezone

        from management.control_centre.live import VpsBackend

        now = 1800000000.0

        def dated(age, text):
            stamp = datetime.fromtimestamp(now - age, timezone.utc).isoformat()
            return f"{stamp}\t{text}"

        vps = FakeVps()
        status = json.loads(vps.remote("development", "status"))
        status["bots"]["development"]["maintenance"] = True
        reply = "\n".join([
            dated(601, "Slash command sync failed: TimeoutError"),
            dated(5, "Slash command sync failed: TimeoutError"),
            "Recent failures (UTC times and types)",
            dated(601, "RuntimeError"),
            dated(10, "ValueError"),
        ])
        vps.remote = lambda _, action: json.dumps(status) if action == "status" else reply
        backend = VpsBackend(vps)
        backend.LOG_EVERY = 1
        with mock.patch("management.control_centre.live.time.time", return_value=now) as clock:
            lines = backend.logs()
            beta = backend.snapshots()["beta"]
            self.assertEqual((beta.recent_errors, beta.recent_warnings), (1, 1))
            self.assertEqual(classify(beta), Mood.MAINTENANCE)
            self.assertFalse(backend.snapshots()["production"].maintenance)
            self.assertIn("Recent failures: ValueError", [line.text for line in lines])
            self.assertEqual(backend.logs(), [])
            clock.return_value = now + 601
            backend.logs()
            beta = backend.snapshots()["beta"]
            self.assertEqual((beta.recent_errors, beta.recent_warnings), (0, 0))

    def test_legacy_failures_expire_even_if_the_server_keeps_returning_them(self):
        from management.control_centre.live import VpsBackend

        backend = VpsBackend(FakeVps())
        backend.LOG_EVERY = 1
        with mock.patch("management.control_centre.live.time.time", return_value=1000) as clock:
            backend.logs()
            self.assertEqual(backend.snapshots()["beta"].recent_warnings, 1)
            clock.return_value = 1601
            backend.logs()
            self.assertEqual(backend.snapshots()["beta"].recent_warnings, 0)

    def test_failed_job_clears_step_without_granting_start_grace(self):
        from management.control_centre.live import Jobs

        jobs = Jobs()
        snap = Snapshot("beta", service="active", discord=False)
        work = mock.Mock(side_effect=OSError)
        with self.assertRaises(OSError):
            jobs.run("beta", "Restarting", work, restarts=True)
        self.assertIsNone(jobs.apply(snap).deploy_step)
        self.assertEqual(classify(jobs.apply(snap)), Mood.LOST)

    def test_vps_actions_keep_typed_confirmations_and_badges_work_on_both(self):
        from management.control_centre.live import VpsBackend

        actions = {a.label: a for a in VpsBackend(FakeVps()).actions()}
        self.assertEqual(actions["Update"].confirm, "DEPLOY")
        self.assertEqual(actions["Rollback"].confirm, "ROLLBACK")
        self.assertEqual(actions["Stop"].confirm, "STOP")
        self.assertEqual(actions["Restart"].confirm, "RESTART")
        self.assertEqual(actions["Badges"].instances, ("production", "beta"))

    @staticmethod
    def release_package(version):
        raw = json.dumps({"version": version}).encode()
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w:gz") as archive:
            entry = tarfile.TarInfo("config/release_notes.json")
            entry.size = len(raw)
            archive.addfile(entry, io.BytesIO(raw))
        return out.getvalue()

    def test_update_uploads_the_matching_source_and_shows_as_starting_meanwhile(self):
        from pathlib import Path
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        backend = VpsBackend(vps)
        seen = []
        original = backend.remote
        package = self.release_package("2026.12.12.4-dev")

        def remote(instance, action, data=None):
            if action == "status":
                payload = json.loads(original(instance, action, data))
                payload["bots"]["development"]["version"] = "2026.12.12.4-dev"
                return json.dumps(payload)
            if action == "update":
                seen.append(classify(backend.snapshots()["beta"]))
            return original(instance, action, data)

        backend.remote = remote
        with tempfile.TemporaryDirectory() as tmp:
            vps.D = Path(tmp)
            (vps.D / "config").mkdir()
            (vps.D / "config/release_notes.json").write_text('{"version":"2026.12.12.4-dev"}')
            vps.archive = mock.Mock(return_value=package)
            update = next(a for a in backend.actions() if a.label == "Update")
            update.run("beta", lambda text: None)
            vps.archive.assert_called_once_with(vps.D)
        self.assertIn(("development", "update", package), vps.calls)
        self.assertEqual(seen, [Mood.STARTING])
        self.assertIsNone(backend.snapshots()["beta"].deploy_step)

    def test_stale_production_source_is_refused_even_if_cached_status_is_old(self):
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        vps.archive = mock.Mock()
        backend = VpsBackend(vps)
        backend.last["production"].version = "2026.12.04.1"
        with mock.patch("management.control_centre.release_guard.release_version", return_value="2026.12.05.3"):
            update = next(a for a in backend.actions() if a.label == "Update")
            self.assertIn("2026.12.12.3", update.run("production", lambda _: None))
        vps.archive.assert_not_called()
        self.assertEqual([call[1] for call in vps.calls], ["status"])

    def test_update_rejects_unknown_equal_beta_and_mismatched_archives_for_production(self):
        from management.control_centre.release_guard import prepare_update

        package = self.release_package("2026.12.12.3")
        for local, live, reason in (
            ("2026.12.12.4", None, "live version"),
            ("2026.12.12.3", "2026.12.12.3", "nothing was sent"),
            ("2026.12.12.4-dev", "2026.12.12.3", "production release"),
            ("2026.12.12.10", "2026.12.12.9", "archive version"),
        ):
            with self.subTest(local=local, live=live):
                call = mock.Mock(return_value=json.dumps({"bots": {"production": {"version": live}}}))
                with mock.patch("management.control_centre.release_guard.release_version", return_value=local):
                    archive, problem = prepare_update("production", "source", call, lambda _: package)
                self.assertIsNone(archive)
                self.assertIn(reason, problem)

    def test_remote_test_scan_is_scoped_and_eye_returns_to_online(self):
        from management.control_centre.live import VpsBackend, parse_vps_regression_processes

        rows = ("\nubuntu /home/ubuntu/Actualic-development/.venv/bin/python -m unittest discover\n"
                "ubuntu /home/ubuntu/unrelated/.venv/bin/python -m unittest discover\n"
                "actualic-prod /srv/actualic-production/.venv/bin/python -B -m pytest\n")
        self.assertEqual(parse_vps_regression_processes(rows), {"beta", "production"})
        backend = VpsBackend(FakeVps(), regression_processes=mock.Mock(side_effect=[
            {"production"}, set(), subprocess.TimeoutExpired("ps", 8),
        ]))
        backend.jobs.steps["production"] = ("Deploying", time.monotonic())
        snap = backend.snapshots()
        self.assertEqual(classify(snap["production"]), Mood.TESTING)
        self.assertIsNone(snap["beta"].tests)
        del backend.jobs.steps["production"]
        self.assertEqual(classify(backend.snapshots()["production"]), Mood.ONLINE)
        self.assertEqual(classify(backend.snapshots()["production"]), Mood.ONLINE)

    def test_deploys_started_elsewhere_move_the_eye(self):
        from management.control_centre.live import VpsBackend, parse_vps_regression_processes

        rows = ("/opt/actualic-management/remote.py production update\n"
                "/opt/actualic-management/remote.py development rollback \n"
                "/opt/actualic-management/remote.py production status\n")
        self.assertEqual(parse_vps_regression_processes(rows), {"production:update", "beta:rollback"})
        backend = VpsBackend(FakeVps(), regression_processes=mock.Mock(side_effect=[
            {"production:update", "beta:rollback"}, {"production", "production:update"}, set(),
        ]))
        snap = backend.snapshots()
        self.assertEqual(classify(snap["production"]), Mood.STARTING)
        self.assertIn("started elsewhere", snap["production"].deploy_step)
        self.assertIn("Rolling back", snap["beta"].deploy_step)
        self.assertEqual(classify(backend.snapshots()["production"]), Mood.TESTING)
        self.assertEqual(classify(backend.snapshots()["production"]), Mood.ONLINE)

    def test_local_test_detection_ignores_other_checkouts(self):
        from pathlib import Path
        process = mock.Mock(info={"cmdline": ["python.exe", "-B", "-m", "unittest", "discover"]})
        root = Path("checkout").resolve()
        process.cwd.return_value = str(root.parent / "unrelated")
        with mock.patch("management.control_centre.live.psutil.process_iter", return_value=[process]):
            self.assertFalse(self.real_local_scan(root))
            process.cwd.return_value = str(root / "tests")
            self.assertTrue(self.real_local_scan(root))

    def test_badges_can_be_left_at_every_step_and_check_input(self):
        from contextlib import redirect_stdout
        from io import StringIO

        from management.control_centre.backend import Back
        from management.control_centre.live import VpsBackend

        vps = FakeVps()
        vps.COMMAND = "remote.py"
        sent = []
        backend = VpsBackend(vps)
        vps.ssh = lambda command, capture=False: sent.append(command) or b"legacy"
        badges = next(a for a in backend.actions() if a.label == "Badges").run

        def answers(*values):
            queue = list(values)
            return lambda prompt: queue.pop(0)

        with redirect_stdout(StringIO()) as shown:
            for steps in ([""], ["123", ""], ["123", "add", ""]):
                with self.assertRaises(Back):
                    badges("beta", print, ask=answers(*steps))
            self.assertIn("early-supporter", shown.getvalue())
            self.assertIn("numbers only", badges("beta", print, ask=answers("12; rm")))
            self.assertIn("listed badge", badges("beta", print, ask=answers("123", "add", "admin")))
            self.assertEqual(sent, [])
            for instance in ("beta", "production"):
                self.assertEqual(badges(instance, print, ask=answers("123", "add", "legacy")), "123 has: legacy")
        self.assertEqual(sent, [f"sudo -n remote.py {name} badges add 123 legacy" for name in ("development", "production")])

        real_backend = VpsBackend(vps)
        badges = next(a for a in real_backend.actions() if a.label == "Badges").run
        with redirect_stdout(StringIO()), mock.patch("management.control_centre.live.quiet_ssh") as ssh:
            ssh.return_value.stdout = b"No custom badges.\n"
            self.assertEqual(badges("beta", print, ask=answers("123", "list")), "123 has no badges on beta.")
        ssh.assert_called_once_with("sudo -n remote.py development badges list 123 ", timeout=30)
        self.assertEqual(len(sent), 2)

    def test_ssh_never_shares_the_console(self):
        import sys
        import types

        from management.control_centre.live import READ_TIMEOUT, quiet_remote

        common = types.SimpleNamespace(OPTS=["-o", "StrictHostKeyChecking=yes"], HOST="user@host")
        console = types.SimpleNamespace(ACTIONS=("status", "start", "stop", "restart", "logs", "backup", "update",
                                                 "rollback"), COMMAND="remote.py")
        done = subprocess.CompletedProcess([], 0, b"{}", b"")
        with mock.patch.dict(sys.modules, {"vps_common": common}), \
                mock.patch("subprocess.run", return_value=done) as run:
            remote = quiet_remote(console)
            self.assertEqual(remote("production", "status"), "{}")
            args, kwargs = run.call_args
            self.assertEqual(kwargs["timeout"], READ_TIMEOUT)
            self.assertEqual(remote("development", "logs"), "{}")
            self.assertEqual(run.call_args.kwargs["timeout"], READ_TIMEOUT)
            self.assertEqual(remote("development", "update", b"archive"), "{}")
            self.assertIsNone(run.call_args.kwargs["timeout"])
            self.assertEqual(run.call_args.kwargs["input"], b"archive")
            remote("production", "rollback")
            self.assertIsNone(run.call_args.kwargs["timeout"])
            with self.assertRaises(ValueError):
                remote("production", "badges")
            self.assertEqual(run.call_count, 4)
        self.assertEqual(args[0], ["ssh.exe", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={READ_TIMEOUT}",
                                   "-o", "StrictHostKeyChecking=yes", "user@host",
                                   "sudo -n remote.py production status"])
        self.assertEqual(kwargs["input"], b"")
        self.assertEqual(kwargs["stderr"], subprocess.PIPE)
        self.assertTrue(kwargs["check"])

    def test_uptime_ssh_distinguishes_missing_pids_from_failed_connections(self):
        from management.control_centre.live import process_ages

        missing = subprocess.CompletedProcess(["ssh.exe"], 1, b"", b"")
        failure = subprocess.CompletedProcess(["ssh.exe"], 255, b"", b"connection lost")
        with mock.patch("management.control_centre.live.quiet_ssh", side_effect=[missing, failure]):
            ages = process_ages()
            self.assertEqual(ages([123]), {})
            with self.assertRaises(subprocess.CalledProcessError):
                ages([123])


class MaintenanceSwitchTests(unittest.TestCase):
    def test_the_eye_says_why(self):
        from management.control_centre.status import Mood, Snapshot, classify, meaning

        snap = Snapshot("beta", service="active", discord=True, maintenance=True, maintenance_reason="update")
        self.assertEqual(classify(snap), Mood.MAINTENANCE)
        self.assertEqual(meaning(snap, Mood.MAINTENANCE), "maintenance mode · updating")
        snap.maintenance_reason = None
        self.assertEqual(meaning(snap, Mood.MAINTENANCE), "maintenance mode")
        self.assertEqual(meaning(snap, Mood.ONLINE), "healthy")

    def test_confirmation_can_apply_to_some_instances(self):
        from management.control_centre.backend import Action

        action = Action("n", "Maintenance", lambda i, e: None, confirm="MAINTENANCE", confirm_on=("production",))
        self.assertTrue(action.needs_confirm("production"))
        self.assertFalse(action.needs_confirm("beta"))
        self.assertTrue(Action("d", "Update", None, confirm="DEPLOY").needs_confirm("beta"))
        self.assertFalse(Action("k", "Backup", None).needs_confirm("production"))

    def vps(self):
        vps = FakeVps()
        vps.COMMAND = "python remote.py"
        vps.sent = []
        return vps

    def with_ssh(self, vps, reply=b"Maintenance is on (code is being changed).\n"):
        vps.ssh = lambda command, capture=False: vps.sent.append(command) or reply

    def test_vps_toggle_asks_the_helper_and_production_needs_the_word(self):
        from management.control_centre.live import VpsBackend

        vps = self.vps()
        backend = VpsBackend(vps)
        self.with_ssh(vps)
        backend.snapshots()
        action = next(a for a in backend.actions() if a.key == "n")
        self.assertTrue(action.needs_confirm("production") and not action.needs_confirm("beta"))
        self.assertEqual(action.run("beta", lambda line: None), "Maintenance is on (code is being changed).")
        self.assertEqual(vps.sent, ["sudo -n python remote.py development maintenance on work"])
        backend.last["beta"].maintenance = True
        action.run("beta", lambda line: None)
        self.assertEqual(vps.sent[-1], "sudo -n python remote.py development maintenance off")

    def test_vps_toggle_explains_an_old_helper(self):
        from management.control_centre import live

        backend = live.VpsBackend(self.vps())
        backend.quiet = True
        failed = NS(returncode=1, stdout=b"", stderr=b"VPS action failed (ValueError).")
        with mock.patch.object(live, "quiet_ssh", return_value=failed):
            reply = next(a for a in backend.actions() if a.key == "n").run("production", lambda line: None)
        self.assertEqual(reply, live.MAINTENANCE_UNSUPPORTED)

    def test_vps_status_carries_the_reason(self):
        from management.control_centre.live import VpsBackend

        vps = self.vps()
        status = vps.remote

        def remote(instance, action, data=None):
            reply = status(instance, action, data)
            if action == "status":
                data = json.loads(reply)
                data["bots"]["development"].update(maintenance=True, maintenance_reason="work")
                reply = json.dumps(data)
            return reply
        vps.remote = remote
        snaps = VpsBackend(vps).snapshots()
        self.assertEqual((snaps["beta"].maintenance, snaps["beta"].maintenance_reason), (True, "work"))
        self.assertEqual((snaps["production"].maintenance, snaps["production"].maintenance_reason), (False, None))

    def test_local_toggle_writes_a_request(self):
        from management.control_centre import live

        with tempfile.TemporaryDirectory() as tmp:
            backend = live.LocalBackend.__new__(live.LocalBackend)
            backend.runtime, backend.root, backend.jobs = Path(tmp), Path(tmp), live.Jobs()
            backend.ops = NS(bot_process=lambda: None)
            with mock.patch("management.release.available", return_value=False), \
                    mock.patch("management.console.vps_console_path", return_value=None):
                action = next(a for a in backend.actions() if a.key == "n")
            self.assertIn("when it starts", action.run("local", lambda line: None))
            self.assertEqual(switch.take_request(Path(tmp))["on"], True)


if __name__ == "__main__":
    unittest.main()
