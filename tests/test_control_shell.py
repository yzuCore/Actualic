"""The control centre's shell, alerts, replay and release diff. Mocked: no bot, VPS or Discord."""

import asyncio
import io
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

from management.control_centre.backend import Action, LogLine
from management.control_centre.status import Mood, Snapshot


class Bots:
    """Two healthy bots and a log; actions record what ran."""

    title = "test"
    demo = False
    instances = ("production", "beta")
    poll_interval = 60

    def __init__(self):
        self.ran = []
        self.snaps = {name: Snapshot(name, service="active", discord=True, version="2026.12.12.8")
                      for name in self.instances}
        self.lines = [LogLine("10:00:00", "INFO", "beta", "Connected"),
                      LogLine("10:00:01", "WARNING", "production", "Slow gateway"),
                      LogLine("10:00:02", "ERROR", "beta", "Lookup failed")]

    def snapshots(self):
        return {name: Snapshot(**vars(snap)) for name, snap in self.snaps.items()}

    def logs(self):
        lines, self.lines = self.lines, []
        return lines

    def actions(self):
        def record(label):
            def run(instance, emit):
                self.ran.append((label, instance))
                if label == "Maintenance":
                    self.snaps[instance].maintenance = not self.snaps[instance].maintenance
                return f"{label} done"
            return run

        return [
            Action("s", "Start", record("Start")),
            Action("r", "Restart", record("Restart"), confirm="RESTART"),
            Action("n", "Maintenance", record("Maintenance"), confirm="MAINTENANCE", confirm_on=("production",)),
            Action("d", "Update", record("Update"), confirm="DEPLOY", details=lambda instance: ["2 commits since"]),
            Action("g", "Badges", record("Badges"), instances=("beta",)),
        ]


def plain_shell(backend=None, answers=(), interactive=True):
    from management.control_centre.shell import ReplHost, Shell

    backend = backend or Bots()
    out = io.StringIO()
    replies = iter(answers)
    host = ReplHost(backend, Console(file=out, width=100, color_system=None), ask=lambda prompt: next(replies),
                    interactive=interactive)
    return Shell(backend, host), backend, out


class ShellTests(unittest.TestCase):
    def test_eye_commands_save_and_reset_local_preferences(self):
        shell, bots, output = plain_shell()
        with tempfile.TemporaryDirectory() as folder:
            preference = Path(folder) / "theme"
            with mock.patch.dict(os.environ, ACTUALIC_EYE_PREFERENCES=str(preference)):
                self.assertIn("eye theme sentinel", shell.complete("eye theme sen"))
                shell.execute("eye theme sentinel")
                self.assertEqual(preference.read_text(encoding="utf-8").strip(), "sentinel")
                shell.execute("eye themes")
                self.assertIn("Sentinel (selected)", output.getvalue())
                shell.execute("eye theme reset")
                self.assertEqual(preference.read_text(encoding="utf-8").strip(), "original")
                shell.execute("eye theme unsupported")
                self.assertIn("Unknown eye theme", output.getvalue())
        self.assertEqual(bots.ran, [])

    def test_actions_become_commands_with_their_confirmation(self):
        shell, _, out = plain_shell()
        self.assertEqual(shell.resolve("deploy").name, "update")
        shell.execute("help")
        text = out.getvalue()
        self.assertIn("update", text)
        self.assertIn("(type DEPLOY)", text)
        self.assertIn("(type MAINTENANCE on production)", text)
        for group in ("Bots", "Releases", "Modules", "Control centre"):
            self.assertIn(group, text)

    def test_typed_word_is_required_and_scripts_never_confirm(self):
        shell, bots, out = plain_shell(answers=["deploy", "DEPLOY"])
        shell.execute("update @beta")
        self.assertEqual(bots.ran, [])
        self.assertIn("cancelled; nothing changed", out.getvalue())
        self.assertIn("2 commits since", out.getvalue())
        shell.execute("update beta")
        self.assertEqual(bots.ran, [("Update", "beta")])

        scripted, bots, out = plain_shell(interactive=False)
        scripted.execute("restart @production")
        self.assertEqual(bots.ran, [])
        self.assertIn("needs RESTART typed by a person", out.getvalue())
        scripted.execute("start")
        self.assertEqual(bots.ran, [("Start", "production")])

    def test_errors_are_grouped_by_command(self):
        from management.control_centre.shell import problem_key

        self.assertEqual(problem_key("Command failed: fm (KeyError)."), "?fm  KeyError")
        self.assertEqual(problem_key("Slash command failed: mydata (TimeoutError)."), "/mydata  TimeoutError")
        self.assertEqual(problem_key("Retry 3 of 10 for guild 123"), "Retry # of # for guild #")
        bots = Bots()
        bots.lines += [LogLine(f"10:01:0{n}", "WARNING", "beta", "Command failed: fm (KeyError).") for n in range(6)]
        bots.lines.append(LogLine("10:02:00", "WARNING", "production", "Command failed: ban (Forbidden)."))
        shell, _, out = plain_shell(bots)
        shell.execute("errors @beta")
        text = out.getvalue()
        self.assertIn("    6  beta  ?fm  KeyError   last 10:01:05", text)
        self.assertIn("Lookup failed", text)
        self.assertNotIn("?ban", text)
        self.assertNotIn("Connected", text)
        shell.execute("errors")
        self.assertIn("?ban  Forbidden", out.getvalue())

        quiet, _, out = plain_shell(type("Quiet", (Bots,), {"logs": lambda self: []})())
        quiet.execute("errors")
        self.assertIn("No warnings or errors", out.getvalue())

    def test_commands_run_on_the_chosen_bot_and_refuse_unknown_ones(self):
        shell, bots, out = plain_shell(interactive=False)
        shell.execute("use dev")
        shell.execute("start")
        shell.execute("start @prod")
        shell.execute("badges @production")
        shell.execute("use nowhere")
        self.assertEqual(bots.ran, [("Start", "beta"), ("Start", "production")])
        self.assertIn("Badges isn't available for production", out.getvalue())
        self.assertIn("No bot called nowhere", out.getvalue())

    def test_maintenance_on_off_and_status(self):
        shell, bots, out = plain_shell(answers=["MAINTENANCE"], interactive=True)
        shell.execute("maintenance status @beta")
        shell.execute("maintenance off @beta")
        self.assertEqual(bots.ran, [])
        shell.execute("maintenance on @beta")  # beta needs no typed word
        self.assertEqual(bots.ran, [("Maintenance", "beta")])
        bots.snaps["beta"].maintenance_reason = "work"
        shell.execute("maintenance on @beta")
        shell.execute("maintenance sideways")
        shell.execute("maintenance on @production")
        text = out.getvalue()
        self.assertIn("Maintenance on beta is off.", text)
        self.assertIn("Maintenance on beta is already off.", text)
        self.assertIn("Maintenance on beta is already on · code is being changed.", text)
        self.assertIn("Use: maintenance on", text)
        self.assertEqual(bots.ran[-1], ("Maintenance", "production"))

    def test_logs_filter_by_level_bot_and_words(self):
        shell, _, out = plain_shell()
        shell.execute("logs errors")
        shell.execute("logs @production")
        shell.execute("logs gateway")
        shell.execute("logs nothing-like-this")
        text = out.getvalue().splitlines()
        self.assertIn("Lookup failed", text[0])
        self.assertTrue(any("Slow gateway" in row for row in text[1:3]))
        self.assertIn("No matching log lines yet.", text[-1])

    def test_incident_filter_and_grouping_keep_reference_searchable(self):
        from types import SimpleNamespace

        from core.diagnostic_events import record_failure
        from management.control_centre.shell import problem_key

        shell, bots, out = plain_shell()
        with self.assertLogs("core.command_input", "WARNING") as logged:
            first = record_failure(SimpleNamespace(name="play"), TimeoutError("private input"), "service")
            second = record_failure(SimpleNamespace(name="play"), TimeoutError("private input"), "service")
        self.assertNotEqual(first["reference"], second["reference"])
        for item in logged.records:
            bots.lines.append(LogLine("10:00:00", "WARNING", "beta", item.getMessage()))
        self.assertEqual(problem_key(logged.records[0].getMessage()), problem_key(logged.records[1].getMessage()))
        shell.execute(f"logs incidents {first['reference']}")
        self.assertIn(f"ref {first['reference']}", out.getvalue())
        self.assertNotIn(second["reference"], out.getvalue())
        self.assertNotIn("private input", out.getvalue())

    def test_status_unknown_and_bad_input(self):
        shell, _, out = plain_shell()
        shell.execute("status")
        shell.execute("frobnicate")
        shell.execute('logs "unbalanced')
        text = out.getvalue()
        self.assertIn("production ONLINE", text)
        self.assertIn("release 2026.12.12.8", text)
        self.assertIn("No command called frobnicate", text)
        self.assertIn("Unbalanced quotes", text)

    def test_a_failing_command_reports_and_the_shell_carries_on(self):
        shell, _, out = plain_shell()
        with mock.patch.object(shell, "git_lines", side_effect=subprocess.TimeoutExpired(["git"], 20)):
            shell.execute("commits")
        shell.execute("status")
        self.assertIn("Commits timed out.", out.getvalue())
        self.assertIn("production ONLINE", out.getvalue())

    def test_tab_completion_suggests_commands_and_bots(self):
        shell, _, _ = plain_shell()
        self.assertEqual(shell.complete("res"), ["restart"])
        self.assertIn("maintenance on", shell.complete("maintenance o"))
        self.assertEqual(shell.complete("restart @b"), ["restart @beta"])
        self.assertIn("record start", shell.complete("record st"))
        self.assertEqual(shell.complete("zzz x"), [])

    def test_semicolons_separate_commands_except_inside_quotes(self):
        from management.control_centre.shell import split_commands

        self.assertEqual(split_commands("status; logs 5 ;; notes"), ["status", "logs 5", "notes"])
        self.assertEqual(split_commands("logs 'a;b'; status"), ["logs 'a;b'", "status"])

    def test_test_timeout_stops_a_process_with_no_output(self):
        shell, _, output = plain_shell()
        stopped = threading.Event()
        fake = mock.Mock()
        fake.poll.return_value = None
        fake.kill.side_effect = stopped.set

        def stdout():
            self.assertTrue(stopped.wait(2))
            yield ""

        fake.stdout = stdout()
        with mock.patch("subprocess.Popen", return_value=fake), \
                mock.patch("management.control_centre.shell.TEST_TIMEOUT", 0.01):
            self.assertEqual(shell.run_test_process(["fixture"]), "failed")
        self.assertIn("timed out", output.getvalue())
        fake.kill.assert_called_once()

    def test_tests_command_reports_the_summary_and_can_be_cancelled(self):
        shell, _, out = plain_shell()
        fake = mock.Mock()
        fake.stdout = iter(["..F\n", "FAIL: test_x (tests.test_demo.T.test_x)\n", "Ran 3 tests in 0.1s\n",
                            "FAILED (failures=1)\n"])
        fake.returncode = 1
        fake.poll.return_value = None
        with mock.patch("subprocess.Popen", return_value=fake) as popen:
            shell.execute("tests test_demo")
        command = popen.call_args.args[0]
        self.assertEqual(command[-1], "tests.test_demo")
        text = out.getvalue()
        self.assertIn("FAIL: test_x", text)
        self.assertIn("Ran 3 tests", text)
        self.assertIn("FAILED (failures=1)", text)
        self.assertFalse(shell.cancel())
        shell.process = fake
        self.assertTrue(shell.cancel())
        fake.terminate.assert_called_once()

    def test_test_process_reports_warnings_and_early_failures(self):
        shell, _, _ = plain_shell()
        warning = "fixture.py:42: DeprecationWarning: synthetic warning"
        shell.say = mock.Mock()
        with mock.patch("subprocess.Popen") as popen:
            process = popen.return_value
            process.stdout = iter([warning, "Ran 2 tests", "OK"])
            process.returncode = 0
            self.assertEqual(shell.run_test_process(["fixture"]), "warning")
            from management.control_centre.shell import AMBER, RED

            shell.say.assert_any_call(warning, AMBER)
            shell.say.assert_any_call("OK", AMBER)
            process.stdout = iter(["interrupted"])
            process.returncode = 2
            self.assertEqual(shell.run_test_process(["fixture"]), "failed")
            self.assertEqual(shell.say.call_args.args[1], RED)


class AlertTests(unittest.TestCase):
    def setUp(self):
        from management.control_centre.alerts import Alerts

        self.now = [0.0]
        self.sent = []
        self.alerts = Alerts(notify=lambda title, body: self.sent.append(title), clock=lambda: self.now[0])

    def reading(self, **values):
        return {"beta": Snapshot("beta", **{"service": "active", "discord": True, **values})}

    def test_trouble_recovery_and_cooldown(self):
        self.alerts.observe(self.reading())
        self.assertEqual(self.sent, [])  # the first reading only sets the baseline
        self.alerts.observe(self.reading(reachable=False))
        self.alerts.observe(self.reading())
        self.now[0] = 30
        self.alerts.observe(self.reading(reachable=False))  # inside the cooldown, so not announced
        self.now[0] = 200
        self.alerts.observe(self.reading())  # nor its recovery
        self.alerts.observe(self.reading(service="failed"))
        self.assertEqual(self.sent, ["Actualic beta: connection lost", "Actualic beta is healthy again",
                                     "Actualic beta: error"])

    def test_actions_started_here_are_not_news(self):
        self.alerts.observe(self.reading())
        self.alerts.expect("beta")
        self.alerts.observe(self.reading(service="inactive", discord=False))
        self.alerts.observe(self.reading(service="failed"))
        self.alerts.observe(self.reading())  # its trouble wasn't announced, so neither is the recovery
        self.assertEqual(self.sent, [])
        self.now[0] = 1000  # long after the action
        self.alerts.observe(self.reading(service="failed"))
        self.alerts.observe(self.reading())
        self.assertEqual(self.sent, ["Actualic beta: error", "Actualic beta is healthy again"])

    def test_off_still_tracks_state(self):
        self.alerts.enabled = False
        self.alerts.observe(self.reading())
        self.assertEqual(self.alerts.observe(self.reading(reachable=False)), [])
        self.assertEqual(self.sent, [])

    def test_notification_text_never_reaches_the_command_line(self):
        from management.control_centre import alerts

        with mock.patch("subprocess.Popen") as popen, mock.patch.object(alerts.sys, "platform", "win32"):
            self.assertTrue(alerts.desktop("Title'; Remove-Item x", "Body $(evil)"))
        command, env = popen.call_args.args[0], popen.call_args.kwargs["env"]
        self.assertNotIn("Remove-Item x", " ".join(command))
        self.assertEqual(env["ACTUALIC_ALERT_TITLE"], "Title'; Remove-Item x")
        with mock.patch("subprocess.Popen", side_effect=OSError):
            self.assertFalse(alerts.desktop("a", "b"))


class ReplayTests(unittest.TestCase):
    def test_record_then_replay_at_speed(self):
        from management.control_centre.replay import Recorder, ReplayBackend

        with tempfile.TemporaryDirectory() as tmp:
            stamps = iter([100.0, 101.0, 104.0])
            recorder = Recorder(tmp, "vps console · host cpu 3%", clock=lambda: next(stamps))
            recorder.write({"beta": Snapshot("beta", service="active", discord=True, version="1")},
                           [LogLine("10:00:00", "INFO", "beta", "Connected")])
            recorder.write(None, [LogLine("10:00:01", "ERROR", "beta", "Failed")])
            recorder.write({"beta": Snapshot("beta", reachable=False)}, [])
            recorder.write(None, [])  # nothing to record
            self.assertTrue(recorder.path.name.endswith("-vps-console-host-cpu-3.jsonl"))
            with recorder.path.open("a", encoding="utf-8") as stream:
                stream.write('{"t": 105, "snaps": {"beta"')  # cut off mid-line
            now = [0.0]
            replay = ReplayBackend(recorder.path, speed=2, clock=lambda: now[0])
            self.assertEqual(replay.instances, ("beta",))
            self.assertEqual(replay.actions(), [])
            self.assertEqual(replay.snapshots()["beta"].version, "1")
            self.assertEqual([line.text for line in replay.logs()], ["Connected"])
            now[0] = 0.6  # 1.2 recorded seconds
            self.assertEqual([line.text for line in replay.logs()], ["Failed"])
            self.assertTrue(replay.snapshots()["beta"].reachable)
            self.assertFalse(replay.finished())
            now[0] = 2.0
            self.assertFalse(replay.snapshots()["beta"].reachable)
            self.assertTrue(replay.finished())

    def test_size_limit_and_empty_recordings(self):
        from management.control_centre import replay

        with tempfile.TemporaryDirectory() as tmp:
            recorder = replay.Recorder(tmp)
            with mock.patch.object(replay, "LIMIT", 10):
                recorder.write({"beta": Snapshot("beta")}, [])
            self.assertTrue(recorder.full)
            empty = Path(tmp) / "empty.jsonl"
            empty.write_text("not json\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                replay.ReplayBackend(empty)


@unittest.skipUnless(all(__import__("importlib.util").util.find_spec(name) for name in ("numpy", "textual")),
                     "needs config/requirements-console.txt")
class AppShellTests(unittest.TestCase):
    def test_demo_showcase_and_cycling_do_not_change_bot_controls(self):
        from management.control_centre.demo import DemoBackend

        async def body(app, pilot):
            self.assertEqual(app.motion.theme, "original")
            await pilot.press("w")
            self.assertEqual(app.motion.theme, "sentinel")
            await pilot.press("y")
            self.assertEqual(app.motion.theme, "original")
            self.assertIsNotNone(app.theme_showcase)
            await pilot.press("y")
            self.assertIsNone(app.theme_showcase)
            self.assertEqual(app.motion.theme, "sentinel")
            await pilot.press("colon")
            app.submit_shell("eye theme crimson")
            await self.until(pilot, lambda: app.shell_busy is None)
            self.assertEqual(app.motion.theme, "crimson")

        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, ACTUALIC_EYE_PREFERENCES=str(Path(folder) / "theme")):
                self.run_app(body, DemoBackend())

    def run_app(self, body, backend=None):
        from management.control_centre.app import ControlCentre

        async def run():
            app = ControlCentre(backend or Bots(), reduced_motion=True, quality="low")
            app.alerts.notify = lambda title, body: True
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.3)
                await body(app, pilot)

        asyncio.run(run())

    @staticmethod
    async def until(pilot, check, seconds=3):
        async with asyncio.timeout(seconds):
            while not check():
                await pilot.pause(0.05)

    @staticmethod
    def shell_text(app):
        return "\n".join(line.text for line in app.shell_log.lines)

    def test_regression_hotkey_shows_testing_then_failure_on_the_selected_bot(self):
        from management.control_centre.status import classify, meaning

        async def body(app, pilot):
            release = threading.Event()

            def run_suite(command):
                release.wait(5)
                return "failed"

            with mock.patch.object(app.shell, "run_test_process", side_effect=run_suite) as runner:
                try:
                    await pilot.press("b", "t")
                    await self.until(pilot, lambda: app.motion.mood == Mood.TESTING)
                    self.assertIn("full regression suite", meaning(app.display_snapshot("beta"), Mood.TESTING))
                    self.assertEqual(classify(app.display_snapshot("production")), Mood.ONLINE)
                    self.assertIn("Source:", self.shell_text(app))
                finally:
                    release.set()
                await self.until(pilot, lambda: app.motion.mood == Mood.ERROR)
                self.assertIn("discover", runner.call_args.args[0])
                self.assertIn("-v", runner.call_args.args[0])
                app.set_test_status("beta", "passed", "the full regression suite")
                self.assertEqual(app.motion.mood, Mood.ONLINE)

        self.run_app(body)

    def test_shell_opens_takes_keys_and_closes(self):
        async def body(app, pilot):
            await pilot.press("colon")
            self.assertTrue(app.shell_panel.has_class("open"))
            self.assertIs(app.focused, app.shell_input)
            await pilot.press("q", "p", "b")  # typed, not quit or focus changes
            self.assertEqual(app.shell_input.value, "qpb")
            self.assertEqual(app.selected, "production")
            app.shell_input.value = "status"
            await pilot.press("enter")
            await self.until(pilot, lambda: app.shell_busy is None and "ONLINE" in self.shell_text(app))
            self.assertIn("production › status", self.shell_text(app))
            await pilot.press("up")
            self.assertEqual(app.shell_input.value, "status")
            app.shell_input.value = "use beta"
            await pilot.press("enter")
            await self.until(pilot, lambda: app.selected == "beta")
            app.shell_input.value = "rest"
            await pilot.press("tab")
            self.assertEqual(app.shell_input.value, "restart ")
            await pilot.press("escape")
            self.assertFalse(app.shell_panel.has_class("open"))
            await pilot.press("p")
            self.assertEqual(app.selected, "production")

        self.run_app(body)

    def test_shell_actions_use_the_confirmation_screen(self):
        from textual.widgets import Input

        bots = Bots()

        async def body(app, pilot):
            await pilot.press("colon")
            app.shell_input.value = "update @beta"
            await pilot.press("enter")
            await self.until(pilot, lambda: app.screen is not app.screen_stack[0])
            await self.until(pilot, lambda: "2 commits since" in str(app.screen.query_one("#details").render()))
            app.screen.query_one(Input).value = "update"
            await pilot.press("enter")
            await self.until(pilot, lambda: "cancelled; nothing changed" in self.shell_text(app))
            self.assertEqual(bots.ran, [])
            app.shell_input.value = "update beta"
            await pilot.press("enter")
            await self.until(pilot, lambda: app.screen is not app.screen_stack[0])
            app.screen.query_one(Input).value = "DEPLOY"
            await pilot.press("enter")
            await self.until(pilot, lambda: bots.ran == [("Update", "beta")] and not app.working)
            await self.until(pilot, lambda: "Update done" in self.shell_text(app))

        self.run_app(body, bots)

    def test_scripts_in_the_app_wait_for_bot_actions_and_refuse_typed_ones(self):
        bots = Bots()

        async def body(app, pilot):
            with tempfile.TemporaryDirectory() as folder:
                app.shell.home = Path(folder)
                (app.shell.home / "two.ash").write_text("start @beta\necho after $(instance current)\nupdate @beta\n",
                                                        encoding="utf-8")
                await pilot.press("colon")
                app.shell_input.value = "run two.ash"
                await pilot.press("enter")
                await self.until(pilot, lambda: "stopped at line 3" in self.shell_text(app))
                text = self.shell_text(app)
                self.assertLess(text.index("Start done"), text.index("after production"))
                self.assertIn("needs DEPLOY typed by a person", text)
                self.assertEqual(bots.ran, [("Start", "beta")])

        self.run_app(body, bots)

    def test_alerts_and_recording_from_the_shell(self):
        bots = Bots()

        async def body(app, pilot):
            sent = []
            app.alerts.notify = lambda title, text: sent.append(title) or True
            bots.snaps["beta"].reachable = False
            app.poll(refresh=True)
            await self.until(pilot, lambda: sent == ["Actualic beta: connection lost"])
            self.assertIn("Actualic beta: connection lost", [line.text.split(".")[0] for line in app.log_history])
            with tempfile.TemporaryDirectory() as tmp, mock.patch("core.paths.RUNTIME", Path(tmp)):
                self.assertIn("Recording to", app.shell_record("start"))
                app.poll(refresh=True)
                await self.until(pilot, lambda: app.recorder.size > 0)
                self.assertIn("Saved", app.shell_record("stop"))
                self.assertEqual(app.shell_record("stop"), "Not recording.")
                self.assertEqual(len(list(Path(tmp).rglob("*.jsonl"))), 1)
            self.assertEqual(app.shell_alerts("off"), "Alerts off.")
            self.assertFalse(app.alerts.enabled)

        self.run_app(body, bots)


@unittest.skipUnless(shutil.which("git"), "release diffs need git")
class ReleaseDiffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.root / "management").mkdir()
        (self.root / "config").mkdir()
        self.write("management/source-manifest.txt", "bot.py\nconfig/release_notes.json\n")
        self.write("bot.py", "one\n")
        self.write("README.md", "docs\n")
        self.notes("2026.12.12.8")
        self.commit("Release 8")
        self.write("bot.py", "two\n")
        self.write("README.md", "more docs\n")
        self.notes("2026.12.12.9")
        self.commit("Release 9")

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                       cwd=self.root, check=True, capture_output=True)

    def write(self, name, text):
        (self.root / name).write_bytes(text.encode())

    def notes(self, version):
        self.write("config/release_notes.json", json.dumps({"version": version, "title": "T"}, indent=2) + "\n")

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def test_commits_and_shipped_files_since_the_live_version(self):
        from management.release_diff import build, describe

        diff = build("2026.12.12.8", self.root)
        self.assertEqual([row.split(" ", 1)[1] for row in diff.commits], ["Release 9"])
        self.assertEqual(sorted(diff.files), [("M", "bot.py"), ("M", "config/release_notes.json")])
        self.assertEqual(diff.other_files, 1)
        text = "\n".join(describe(diff))
        self.assertIn("Live 2026.12.12.8 → this release 2026.12.12.9 (T)", text)
        self.assertIn("1 commit since the live version; 2 shipped files changed, 1 other.", text)
        self.assertIn("No commit here has release notes", "\n".join(describe(build("2025.1.1", self.root))))

    def test_upload_folder_compared_ignoring_line_endings(self):
        from management.release_diff import build

        with tempfile.TemporaryDirectory() as upload:
            upload = Path(upload)
            (upload / "config").mkdir()
            (upload / "management").mkdir()
            shutil.copy(self.root / "management/source-manifest.txt", upload / "management")
            (upload / "bot.py").write_bytes(b"two\r\n")  # same text, Windows line endings
            self.assertEqual(build("2026.12.12.8", self.root, upload).folder_missing, ["config/release_notes.json"])
            (upload / "config/release_notes.json").write_text('{"version": "old"}', encoding="utf-8")
            (upload / "bot.py").write_bytes(b"three\n")
            diff = build("2026.12.12.8", self.root, upload)
            self.assertEqual(diff.folder_differs, ["bot.py", "config/release_notes.json"])
            self.assertEqual(diff.folder_missing, [])
        gone = build("2026.12.12.8", self.root, self.root / "no-such-folder")
        self.assertIn("The upload folder doesn't exist", gone.problem)
        self.assertFalse(gone.folder_checked)

    def test_outside_a_checkout_it_says_so_and_claims_nothing(self):
        from management import release_diff

        with tempfile.TemporaryDirectory() as parent, mock.patch.dict(os.environ, {"ACTUALIC_REPOSITORY": ""}):
            plain = Path(parent) / "working-copy"
            plain.mkdir()
            diff = release_diff.build("2026.12.12.8", plain, folder=plain)
            text = "\n".join(release_diff.describe(diff))
            self.assertIn("isn't a git checkout", text)
            self.assertNotIn("matches the commits", text)
            with mock.patch.dict(os.environ, {"ACTUALIC_REPOSITORY": str(self.root)}):
                self.assertEqual(len(release_diff.build("2026.12.12.8", plain).commits), 1)
            shell, _, out = plain_shell()
            shell.root = plain
            shell.execute("commits")
            self.assertIn("isn't a git checkout", out.getvalue())
            # The only checkout beside the working copy is found without any setting; two would be a guess.
            shutil.copytree(self.root, Path(parent) / "repository")
            self.assertEqual(release_diff.repository(plain), Path(parent).resolve() / "repository")
            shutil.copytree(self.root, Path(parent) / "another")
            self.assertIsNone(release_diff.repository(plain))
            self.assertIn("Several Actualic checkouts sit beside this folder (another, repository)",
                          release_diff.missing_checkout(plain))
            (plain / "config").mkdir()
            (plain / "config/control-centre.local.json").write_text(
                json.dumps({"repository": str(Path(parent) / "another")}), encoding="utf-8")
            self.assertEqual(release_diff.repository(plain), Path(parent) / "another")

    def test_uncommitted_shipped_files_are_named(self):
        from management.release_diff import build

        self.write("bot.py", "edited\n")
        self.write("README.md", "edited\n")
        self.assertEqual(build("2026.12.12.8", self.root).uncommitted, ["bot.py"])


class LauncherTests(unittest.TestCase):
    def test_scripted_shell_and_missing_recording(self):
        from management.control_centre import __main__ as centre

        out = io.StringIO()
        with mock.patch("management.control_centre.demo.DemoBackend.actions", return_value=[]), \
                mock.patch("rich.console.Console", lambda **kwargs: Console(file=out, width=100, color_system=None)):
            centre.main(["--demo", "--shell", "-c", "status; use beta"])
        self.assertIn("production", out.getvalue())
        self.assertIn("Commands now go to beta.", out.getvalue())
        with self.assertRaises(SystemExit) as stop:
            centre.main(["--replay", "no-such-recording.jsonl"])
        self.assertIn("Can't play no-such-recording.jsonl", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
