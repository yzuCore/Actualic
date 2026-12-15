"""The shell's language, background jobs and packages. No bot is contacted."""

import io
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

from management.control_centre.backend import Action, LogLine
from management.control_centre.demo import DemoBackend
from management.control_centre.live import LocalBackend, VpsBackend
from management.control_centre.shell import ReplHost, Shell
from management.control_centre.shell_language import ShellSyntax, parse
from management.control_centre.status import Snapshot
from tests.test_control_shell import Bots


class LanguageCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.runtime = Path(folder.name)
        self.bots = Bots()
        self.shell = self.new_shell()

    def new_shell(self, interactive=True):
        self.out = io.StringIO()
        host = ReplHost(self.bots, Console(file=self.out, width=200, color_system=None),
                        ask=lambda prompt: self.fail("Nothing here should ask for a confirmation."), interactive=interactive)
        return Shell(self.bots, host, runtime=self.runtime)

    def run_line(self, line):
        """What one line prints."""
        start = self.out.tell()
        self.worked = self.shell.execute(line)
        self.out.seek(start)
        return self.out.read().strip()

    def script(self, *lines, name="maintenance.ash"):
        self.shell.home.mkdir(parents=True, exist_ok=True)
        (self.shell.home / name).write_text("\n".join(lines), encoding="utf-8")


class PipeTests(LanguageCase):
    def test_logs_can_be_filtered_and_counted(self):
        self.assertEqual(self.run_line("logs @beta | filter ERROR | count"), "1")
        self.assertEqual(self.run_line("logs | count"), "3")
        self.assertIn("Slow gateway", self.run_line("logs | filter -v beta"))

    def test_count_of_nothing_is_zero(self):
        self.assertIn("0", self.run_line("logs nothing-like-this | count").splitlines())

    def test_piped_logs_are_not_cut_to_the_last_thirty(self):
        self.bots.lines = [LogLine("10:00:00", "ERROR", "beta", f"Failure {n}") for n in range(80)]
        self.assertEqual(self.run_line("logs | count"), "80")
        self.assertEqual(len(self.run_line("logs").splitlines()), 30)

    def test_first_last_sorted_and_unique_lines(self):
        self.script("c", "a", "b", "a", name="list.txt")
        self.assertEqual(self.run_line("cat list.txt | sort | unique").split(), ["a", "b", "c"])
        self.assertEqual(self.run_line("cat list.txt | head 2").split(), ["c", "a"])
        self.assertEqual(self.run_line("cat list.txt | tail 1"), "a")

    def test_mistakes_are_explained_and_run_nothing(self):
        for line, words in (("logs |", "missing"), ("filter x", "Try: logs | filter"), ("logs | status", "can't take input"),
                            ("logs > ", "which file"), ('echo "hi', "quotes"), ("echo $(status", "isn't closed"),
                            ("nope | count", "No command called nope")):
            self.assertIn(words, self.run_line(line), line)
            self.assertFalse(self.worked, line)


class SafetyTests(LanguageCase):
    def test_bot_actions_are_refused_in_pipes_saves_and_substitutions(self):
        for line in ("start | count", "start > out.txt", "echo $(start)", "update | count"):
            self.assertIn("on its own", self.run_line(line), line)
        self.assertEqual(self.bots.ran, [])
        self.assertFalse((self.shell.home / "out.txt").exists())

    def test_scripts_never_answer_a_typed_confirmation(self):
        self.script("restart @production", "start @beta")
        self.assertIn("needs RESTART typed by a person", self.run_line("run maintenance.ash"))
        self.assertEqual(self.bots.ran, [])
        self.shell.execute("alias go=restart")
        self.script("go @production")
        self.run_line("run maintenance.ash")
        self.assertEqual(self.bots.ran, [])

    def test_text_from_a_log_is_never_run_as_a_command(self):
        self.bots.lines = [LogLine("10:00:00", "INFO", "beta", "x; start @beta | count > stolen.txt $(start)")]
        self.assertIn("$(start)", self.run_line("echo $(logs)"))
        self.assertIn("No command called", self.run_line("$(logs)"))
        self.assertEqual(self.bots.ran, [])
        self.assertFalse((self.shell.home / "stolen.txt").exists())

    def test_files_outside_the_shell_folder_are_out_of_reach(self):
        (self.runtime / "secret.txt").write_text("private", encoding="utf-8")
        for name in ("../secret.txt", "/etc/passwd", "..\\secret.txt", "C:\\secret.txt", ".aliases.json", "a/../../secret.txt"):
            self.assertNotIn("private", self.run_line(f"cat '{name}'"), name)
            self.assertFalse(self.worked, name)
            self.run_line(f"echo hi > '{name}'")
            self.assertFalse(self.worked, name)
        self.assertEqual((self.runtime / "secret.txt").read_text(encoding="utf-8"), "private")


class VariableTests(LanguageCase):
    def test_variables_fill_in_words_and_quotes_decide_when(self):
        self.run_line("set TARGET=beta")
        self.assertEqual(self.run_line("logs @$TARGET | count"), "2")
        self.assertEqual(self.run_line('echo "on ${TARGET}"'), "on beta")
        self.assertEqual(self.run_line("echo '$TARGET'"), "$TARGET")
        self.assertIn("MISSING isn't set", self.run_line("echo $MISSING"))
        self.run_line("unset TARGET")
        self.assertIn("isn't set", self.run_line("echo $TARGET"))

    def test_one_command_can_use_what_another_prints(self):
        self.run_line("use beta")
        self.assertIn("beta", self.run_line("inspect $(instance current) | filter bot"))
        self.assertEqual(self.run_line("echo $(echo $(instance current))"), "beta")

    def test_aliases_work_with_more_words_and_are_remembered(self):
        self.run_line("alias trouble='logs | filter ERROR'")
        self.assertIn("Lookup failed", self.run_line("trouble lookup"))
        self.assertEqual(self.run_line("trouble | count"), "1")
        self.shell = self.new_shell()
        self.assertIn("trouble", self.shell.complete("tro"))
        self.run_line("unalias trouble")
        self.assertIn("No command called", self.run_line("trouble"))

    def test_an_alias_cannot_replace_a_command_or_loop(self):
        self.assertIn("already a command", self.run_line("alias status=stop"))
        self.run_line("alias one=two")
        self.run_line("alias two=one")
        self.assertIn("refers to itself", self.run_line("one"))


class ScriptTests(LanguageCase):
    def test_script_runs_each_line_and_skips_comments(self):
        self.script("# check beta", "set TARGET=beta", "", "echo checking $TARGET", "start @$TARGET")
        self.assertIn("checking beta", self.run_line("run maintenance.ash"))
        self.assertTrue(self.worked)
        self.assertEqual(self.bots.ran, [("Start", "beta")])
        self.assertEqual(self.shell.history, ["run maintenance.ash"])

    def test_script_stops_at_the_first_failure(self):
        self.script("nope", "start @beta")
        self.assertIn("stopped at line 1", self.run_line("run maintenance.ash"))
        self.assertEqual(self.bots.ran, [])

    def test_script_stops_when_a_bot_action_fails(self):
        def broken(instance, emit):
            raise RuntimeError("no")
        self.bots.actions = lambda: [Action("s", "Start", broken), Action("b", "Backup", lambda *_: self.bots.ran.append("backup"))]
        self.shell = self.new_shell()
        self.script("start @beta", "backup @beta")
        self.assertIn("stopped at line 1", self.run_line("run maintenance.ash"))
        self.assertEqual(self.bots.ran, [])

    def test_script_that_runs_itself_is_stopped(self):
        self.script("run maintenance.ash")
        self.assertIn("too many scripts", self.run_line("run maintenance.ash"))

    def test_cancel_stops_a_script_between_lines(self):
        self.script("stopnow", "start @beta")
        self.shell.add(type(self.shell.resolve("pwd"))("stopnow", "", lambda args: self.shell.cancel()))
        self.assertIn("stopped before line 2", self.run_line("run maintenance.ash"))
        self.assertEqual(self.bots.ran, [])


class JobTests(LanguageCase):
    def hold(self):
        """A command that waits until the test lets it finish."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        add = Shell._builtins

        def builtins(shell):
            add(shell)

            def wait(args):
                shell.say("working")
                while not gate.wait(0.01):
                    if shell.cancelled:
                        return shell.complain("stopped early")
                shell.say("finished")
            shell.add(type(shell.resolve("pwd"))("hold", "", wait))
        patcher = mock.patch.object(Shell, "_builtins", builtins)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.shell = self.new_shell()
        return gate

    def test_job_runs_behind_the_prompt_and_can_be_watched(self):
        gate = self.hold()
        self.assertIn("[1] started", self.run_line("hold &"))
        self.assertIn("running", self.run_line("jobs"))
        self.assertEqual(self.run_line("echo still here"), "still here")
        gate.set()
        shown = self.run_line("fg 1")
        self.assertIn("working", shown)
        self.assertIn("finished", shown)
        self.assertIn("done", self.run_line("jobs"))

    def test_job_can_be_cancelled_by_number(self):
        self.hold()
        self.run_line("hold &")
        self.run_line("cancel 1")
        self.shell.jobs[0].thread.join(5)
        self.assertEqual(self.shell.jobs[0].state, "cancelled")
        self.assertIn("already finished", self.run_line("cancel 1"))
        self.assertIn("no job with that number", self.run_line("fg 9"))

    def test_job_keeps_its_own_bot_and_variables(self):
        gate = self.hold()
        self.run_line("set TARGET=beta")
        self.run_line("hold; use $TARGET; start &")
        self.run_line("set TARGET=production")
        gate.set()
        self.shell.jobs[0].thread.join(5)
        self.assertEqual(self.bots.ran, [("Start", "beta")])
        self.assertEqual(self.shell.host.selected(), "production")

    def test_jobs_never_answer_a_typed_confirmation_or_start_more_jobs(self):
        self.run_line("restart @production &")
        self.shell.jobs[0].thread.join(5)
        self.assertIn("typed by a person", self.run_line("fg 1"))
        self.assertEqual(self.bots.ran, [])
        self.script("start @beta &")
        self.assertIn("not inside a script", self.run_line("run maintenance.ash"))
        self.assertEqual(self.run_line("echo 'a &'"), "a &")

    def test_only_five_jobs_run_at_once(self):
        self.hold()
        for _ in range(5):
            self.run_line("hold &")
        self.assertIn("already running", self.run_line("hold &"))
        self.shell.stop_jobs()
        self.shell.wait_for_jobs()
        self.assertEqual({job.state for job in self.shell.jobs}, {"cancelled"})


class PackageTests(LanguageCase):
    """Uses a small throwaway Git repository with two releases."""

    def setUp(self):
        super().setUp()
        self.repo = self.runtime / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        self.commit("old")
        self.git("tag", "v2026.12.9.2")
        self.commit("stable")
        self.git("tag", "v2026.12.15.1")
        self.commit("newest")
        self.shell.root = self.repo

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def commit(self, text):
        (self.repo / "ecosystem").mkdir(exist_ok=True)
        (self.repo / "ecosystem/__main__.py").write_text(text, encoding="utf-8")
        (self.repo / "config").mkdir(exist_ok=True)
        (self.repo / "config/readme.txt").write_text(text, encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", text)

    def copy(self):
        return (self.shell.package_folder("studio") / "ecosystem/__main__.py").read_text(encoding="utf-8")

    def test_stable_is_the_newest_release_and_dev_the_latest_commit(self):
        self.assertIn("Installed studio 2026.12.15.1", self.run_line("pkg install studio --stable"))
        self.assertEqual(self.copy(), "stable")
        self.assertIn("already installed", self.run_line("pkg install studio"))
        self.assertIn("Updated studio dev", self.run_line("pkg install studio --dev"))
        self.assertEqual(self.copy(), "newest")
        self.assertIn("dev", self.run_line("pkg list | filter studio"))

    def test_updating_and_removing_keep_what_the_app_saved(self):
        self.run_line("pkg install studio")
        saved = self.shell.package_folder("studio") / "runtime/notes.txt"
        saved.parent.mkdir()
        saved.write_text("mine", encoding="utf-8")
        self.run_line("pkg install studio --dev")
        self.assertEqual(saved.read_text(encoding="utf-8"), "mine")
        self.assertIn("still in", self.run_line("pkg remove studio"))
        self.assertEqual(saved.read_text(encoding="utf-8"), "mine")
        self.assertIn("isn't installed", self.run_line("pkg open studio"))

    def test_failed_install_leaves_the_old_copy_working(self):
        self.run_line("pkg install studio")
        with mock.patch("zipfile.ZipFile.extractall", side_effect=OSError):
            self.run_line("pkg install studio --dev")
        self.assertFalse(self.worked)
        self.assertEqual(self.copy(), "stable")
        self.run_line("pkg install studio --dev")
        self.assertEqual(self.copy(), "newest")

    def test_unknown_packages_and_missing_releases_are_explained(self):
        self.assertIn("Choose one of", self.run_line("pkg install ../../x"))
        self.assertIn("No production release has museum", self.run_line("pkg install museum"))
        self.assertIn("--stable", self.run_line("pkg install studio --nightly"))
        self.assertEqual(self.shell.complete("pkg install stu"), ["pkg install studio"])


class ReadingTests(LanguageCase):
    def save(self, *rows):
        for minute, version, memory in rows:
            self.shell.remember([Snapshot("beta", version=version, memory_bytes=memory)], now=1_800_000_000 + minute * 60)

    def graph(self, *args, minute=59):
        start = self.out.tell()
        self.shell.graph(args, now=1_800_000_000 + minute * 60)
        self.out.seek(start)
        return self.out.read()

    def test_graph_shows_the_range_and_compares_releases(self):
        self.save((0, "1.1", 100 << 20), (1, "1.1", 120 << 20), (30, "1.2", 300 << 20))
        shown = self.graph("memory", "@beta", "1")
        self.assertIn("█", shown)
        self.assertRegex(shown, r"1\.1 +average 110\S* MB +highest 120")
        self.assertRegex(shown, r"1\.2 +average 300")
        self.assertIn("No discord delay readings", self.graph("ping", "@beta"))
        self.assertIn("Use: graph", self.graph("money"))

    def test_one_reading_a_minute_is_kept_for_a_week(self):
        self.save((0, "1.1", 1 << 20), (0.5, "1.1", 2 << 20), (2, "1.1", 3 << 20))
        self.assertEqual(len(self.shell.saved_readings()), 2)
        with (self.shell.home / ".readings.jsonl").open("a", encoding="utf-8") as file:
            file.write('{"at": 18')
        later = self.new_shell()
        later.remember([Snapshot("beta", memory_bytes=4 << 20)], now=1_800_000_000 + 7 * 86400 + 90)
        self.assertEqual([row["memory"] >> 20 for row in later.saved_readings()], [3, 4])

    def test_only_real_connections_save_readings(self):
        self.assertTrue(LocalBackend.keeps_readings and VpsBackend.keeps_readings)
        self.assertFalse(getattr(DemoBackend, "keeps_readings", False))

    def test_unreachable_bot_and_full_disk_are_harmless(self):
        self.shell.remember([Snapshot("beta", reachable=False)], now=1_800_000_000)
        self.assertEqual(self.shell.saved_readings(), [])
        with mock.patch("pathlib.Path.open", side_effect=OSError):
            self.save((5, "1.1", 1 << 20))


class PlaceTests(LanguageCase):
    def test_moving_into_a_bots_folder_selects_it(self):
        self.run_line("cd /instances/beta")
        self.assertEqual(self.shell.host.selected(), "beta")
        self.assertEqual(self.run_line("pwd"), "/instances/beta")
        self.run_line("use production")
        self.assertEqual(self.run_line("pwd"), "/instances/production")
        self.run_line("cd ..")
        self.assertIn("beta/", self.run_line("ls"))
        self.assertIn("There's no folder", self.run_line("cd /nowhere"))

    def test_saved_files_can_be_listed_and_read_back(self):
        self.assertIn("Saved 2 lines", self.run_line("errors > report.txt"))
        self.assertIn("Added 1 line ", self.run_line("echo done >> report.txt"))
        self.assertIn("report.txt", self.run_line("ls /files"))
        self.assertIn("Lookup failed", self.run_line("cat report.txt"))

    def test_manual_shows_examples_and_the_confirmation(self):
        self.assertIn("type DEPLOY", self.run_line("man deploy"))
        self.assertIn("report.txt", self.run_line("man errors"))
        for name, command in self.shell.commands.items():
            self.assertTrue(command.summary, name)

    def test_tab_completes_after_a_pipe_and_in_folders(self):
        self.assertEqual(self.shell.complete("logs | fi"), ["logs | filter"])
        self.assertEqual(self.shell.complete("cd /instances/b"), ["cd /instances/beta"])
        self.assertEqual(self.shell.complete("logs | sta"), [])


class ParserTests(unittest.TestCase):
    def test_parts_of_a_line_are_split_correctly(self):
        first, second = parse("logs @beta|filter 'a | b';status > out.txt")
        self.assertEqual(first.stages, [[[("text", "logs")], [("text", "@beta")]], [[("text", "filter")], [("text", "a | b")]]])
        self.assertEqual(second.target, [("text", "out.txt")])
        self.assertEqual(parse("echo C:\\new $5 $(a ')' b)")[0].stages[0][1:], [
            [("text", "C:\\new")], [("text", "$5")], [("run", "a ')' b")]])
        for bad in ("a | | b", "> x", "a > b c", "a > b > c", "a >| b", "echo ${A"):
            with self.assertRaises(ShellSyntax, msg=bad):
                parse(bad)


if __name__ == "__main__":
    unittest.main()
