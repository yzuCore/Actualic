import asyncio
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from management.control_centre import shell_agents
from management.release_manager.edits import Edit, Look
from tests.test_control_shell import Bots, plain_shell

FULL = all(importlib.util.find_spec(name) for name in ("textual", "numpy"))
OLD, NEW = b'x = "Made with Last.fm"\n', b'x = "Powered by Last.fm"\n'


class PretendManager:
    def __init__(self, *edits):
        self.found = Look(Path("upload"), "2026.01.01.1", "base", list(edits))
        self.on_beta, self.done = False, []
        self.server = mock.Mock(versions=lambda: {"production": "2026.01.01.1", "beta": "2026.01.01.2-dev"})

    def look(self):
        from management.release_manager.checks import judge

        return self.found, judge(self.found)

    def tried(self, found, live):
        if not self.on_beta:
            raise RuntimeError("Try these edits on beta first.")

    def state(self):
        return {}

    def last(self, state=None):
        return None

    def missing(self, entry):
        return []

    def undo_target(self, live=None):
        return ("beta", {"previous": "2026.01.01.2-dev"}) if self.on_beta else (None, "Nothing to undo.")

    def public_folder(self):
        return None

    def try_on_beta(self, title, description, emit):
        self.done.append(("beta", title, description))
        emit("All tests passed.")
        self.on_beta = True
        return "It's on beta."

    def release(self, emit):
        self.done.append("release")
        raise RuntimeError("The server refused it: a test failed")


@unittest.skipUnless(FULL, "needs textual and numpy")
class PageTests(unittest.TestCase):
    def open(self, manager, steps):
        from management.control_centre.app import ControlCentre

        async def drive():
            bots = Bots()
            bots.release_manager = lambda: manager
            app = ControlCentre(bots, reduced_motion=True, quality="low", releases=True)
            async with app.run_test(size=(150, 46)) as pilot:
                await self.settle(app, pilot)
                return await steps(app, app.screen, pilot)
        return asyncio.run(drive())

    async def settle(self, app, pilot):
        for _ in range(60):
            await pilot.pause(0.05)
            if not app.working and getattr(app.screen, "busy", False) is False:
                return
        self.fail("The page never finished.")

    def test_edits_show_before_and_after_with_their_checks(self):
        from management.release_manager.screen import dedent

        async def steps(app, page, pilot):
            texts = [str(page.query_one(name).render()) for name in ("#changes", "#checks", "#where")]
            return texts, page.query_one("#beta").disabled, page.query_one("#release").disabled

        (changes, verdict, where), beta, release = self.open(PretendManager(Edit("lastfm/card.py", OLD, NEW)), steps)
        self.assertIn("Made with Last.fm", changes)
        self.assertEqual(dedent([("@", "line 5"), (" ", "        if x:"), ("+", "            y()")]),
                         [("@", "line 5"), (" ", "if x:"), ("+", "    y()")])
        self.assertIn("Powered by Last.fm", changes)
        self.assertIn("Only wording or numbers changed", verdict)
        self.assertIn("2026.01.01.2-dev", where)
        self.assertEqual((beta, release), (False, True))

    def test_a_stopped_edit_has_no_way_to_be_released(self):
        async def steps(app, page, pilot):
            return str(page.query_one("#checks").render()), [page.query_one(f"#{name}").disabled for name in ("beta", "release", "undo")]

        verdict, disabled = self.open(PretendManager(Edit("security/x.py", OLD, NEW)), steps)
        self.assertIn("needs a proper look", verdict)
        self.assertEqual(disabled, [True] * 3)

    def test_beta_needs_the_typed_word_and_then_unlocks_release(self):
        manager = PretendManager(Edit("lastfm/card.py", OLD, NEW))

        async def steps(app, page, pilot):
            from textual.widgets import Input

            async def answer(button, word):
                page.query_one(button).press()
                await pilot.pause(0.1)
                app.screen.query_one(Input).value = word
                await pilot.press("enter")
                await pilot.pause(0.1)
                await self.settle(app, pilot)
            page.query_one("#title").value = "Better footer"
            await answer("#beta", "nope")
            self.assertEqual(manager.done, [])
            await answer("#beta", "DEPLOY")
            self.assertFalse(page.query_one("#release").disabled)
            await answer("#release", "DEPLOY")
            return "\n".join(line.text for line in page.query_one("#said").lines), app.working

        said, working = self.open(manager, steps)
        self.assertEqual(manager.done, [("beta", "Better footer", ""), "release"])
        self.assertIn("It's on beta.", said)
        self.assertIn("The server refused it", said)
        self.assertFalse(working)

    def test_someone_who_may_only_look_cannot_open_it(self):
        from management.control_centre.accounts import ViewOnly

        bots = Bots()
        bots.release_manager = lambda: self.fail("It opened.")
        shell, _, out = plain_shell(ViewOnly(bots))
        for command in ("edits", "claude", "codex what is this"):
            shell.execute(command)
        self.assertIn("signed in as the owner", out.getvalue())
        self.assertIn("Only the owner can use Claude Code", out.getvalue())
        self.assertIn("Only the owner can use Codex", out.getvalue())


class ShellTests(unittest.TestCase):
    def test_edits_command_prints_what_changed_and_the_verdict(self):
        bots = Bots()
        bots.release_manager = lambda: PretendManager(Edit("lastfm/card.py", OLD, NEW))
        shell, _, out = plain_shell(bots)
        self.assertTrue(shell.execute("edits"))
        self.assertIn("+ x = \"Powered by Last.fm\"", out.getvalue())
        self.assertIn("can be tried on beta", out.getvalue())

    def ask(self, program, line="claude what does ; rm do?", **agent):
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / "agent.py"
            script.write_text(program, encoding="utf-8")
            pretend = {**shell_agents.AGENTS["claude"], "ask": [str(script)], **agent}
            shell, _, out = plain_shell()
            shell.host.console.file = out = io.StringIO()
            with mock.patch.dict(shell_agents.AGENTS, claude=pretend), \
                 mock.patch.object(shell_agents.shutil, "which", return_value=sys.executable):
                worked = shell.execute(line)
            return worked, out.getvalue()

    def test_a_question_goes_in_through_stdin_and_streams_back(self):
        program = "import sys\nprint('asked:', sys.stdin.read())\nprint('options:', sys.argv[1:])\n"
        worked, said = self.ask(program, "claude 'what does --danger do?'")
        self.assertTrue(worked)
        self.assertIn("asked: what does --danger do?", said)
        self.assertIn("options: []", said)
        worked, said = self.ask("import sys\nsys.stderr.write('Not signed in')\nsys.exit(1)\n", "claude hello")
        self.assertFalse(worked)
        self.assertIn("Claude Code stopped: Not signed in", said)

    def test_questions_can_only_read_and_missing_programs_explain_themselves(self):
        self.assertIn("Read,Grep,Glob", shell_agents.AGENTS["claude"]["ask"])
        self.assertIn("read-only", shell_agents.AGENTS["codex"]["ask"])
        shell, _, out = plain_shell()
        with mock.patch.object(shell_agents.shutil, "which", return_value=None):
            self.assertFalse(shell.execute("codex"))
        self.assertIn("Codex isn't installed", out.getvalue())

    def test_opening_an_agent_uses_the_project_folder_and_a_person(self):
        shell, _, out = plain_shell()
        with mock.patch.object(shell_agents.shutil, "which", return_value="agent"), \
             mock.patch("management.control_centre.shell.subprocess.run") as started:
            self.assertTrue(shell.execute("claude"))
            started.assert_called_once_with(["agent"], cwd=shell.root)
            shell.host.interactive = False
            self.assertFalse(shell.execute("codex"))
            started.assert_called_once()
        self.assertIn("needs a person at the keyboard", out.getvalue())


if __name__ == "__main__":
    unittest.main()
