"""Станция 7: the story's rules, its pictures and sounds, and the two ways in from the Control Centre."""
import importlib.util
import random
import unittest

from management.control_centre.signal_lost import art
from management.control_centre.signal_lost.story import (
    HOLD_SECONDS, Game, PupilHold, file_name, is_phrase, real_game, signal_lines,
)

HAS_NUMPY = importlib.util.find_spec("numpy") is not None
HAS_CONSOLE = HAS_NUMPY and importlib.util.find_spec("textual") is not None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def said(beats):
    return " ".join(beat.text for beat in beats if beat.kind == "say")


def walk_to_the_watcher(game):
    """Read every journal, wait for the door, and walk the corridor to the target."""
    game.start()
    for name in ("журнал_1.txt", "журнал_2.txt", "журнал_3.txt", "журнал_4.txt"):
        game.send(f"cat {name}")
    game.clock.now += 10
    game.idle()
    game.send("cd дверь")
    game.send("n")
    game.send("n")
    return game.send("w" if game.target[0] == 0 else "e")


class StoryTests(unittest.TestCase):
    def test_story_can_be_played_from_start_to_end(self):
        game = Game(seed=4, clock=Clock())
        arrived = walk_to_the_watcher(game)
        self.assertEqual(game.place, "feeding")
        self.assertIn("ГОЛОДЕН", said(arrived))
        for memory in list(game.memories):
            self.assertTrue(said(game.send(f"feed {memory}")))
        game.send("feed глаз")
        self.assertEqual(game.place, "bells")
        game.beats_done()
        ending = game.send(str(game.bells))
        self.assertTrue(game.finished)
        self.assertEqual(ending[-1].kind, "end")

    def test_answering_while_the_bells_ring_starts_them_again(self):
        game = Game(seed=2, clock=Clock())
        game.place, game.memories, game.fed = "feeding", [], []
        game.send("feed глаз")
        self.assertTrue(game.ringing)
        punished = game.send("5")
        self.assertIn("НЕ ОТВЕЧАЙ", said(punished))
        self.assertTrue(game.ringing)
        self.assertGreaterEqual(game.bells, 3)

    def test_door_stays_shut_until_three_journals_are_read(self):
        game = Game(seed=1, clock=Clock())
        game.send("cat журнал_1.txt")
        game.clock.now += 60
        self.assertNotIn("дверь открыта.", said(game.idle()))
        self.assertIn("заперто", said(game.send("cd дверь")))
        self.assertEqual(game.place, "station")

    def test_exit_needs_asking_twice_before_it_quits(self):
        game = Game(seed=1, clock=Clock())
        self.assertIn("выхода нет", said(game.send("exit")))
        self.assertEqual(game.send("exit")[0].kind, "quit")

    def test_feeding_something_you_never_found_is_refused(self):
        game = Game(seed=1, clock=Clock())
        game.place, game.memories = "feeding", ["сигнал"]
        beats = game.send("feed имя")
        self.assertEqual(beats[0].kind, "scare")
        self.assertEqual(game.fed, [])


    def test_plain_english_typing_works_alongside_russian(self):
        game = Game(seed=3, clock=Clock())
        self.assertEqual(file_name("1"), "журнал_1.txt")
        self.assertEqual(file_name("journal_2.txt"), "журнал_2.txt")
        self.assertEqual(file_name("map"), "карта")
        self.assertEqual(file_name(".operator"), ".оператор")
        for line in ("cat 1", "cat journal_2", "read journal_3.txt", "cat журнал_4.txt"):
            self.assertTrue(said(game.send(line)), line)
        self.assertEqual(game.memories, ["сигнал", "голоса", "имя", "колокола"])
        game.place = "feeding"
        self.assertIn("signal", said(game.send("i")))
        game.send("feed signal")
        self.assertEqual(game.fed, ["сигнал"])

    def test_tab_finishes_names_as_far_as_they_agree(self):
        game = Game(seed=1, clock=Clock())
        self.assertEqual(game.complete("cat jo"), "cat journal_")
        self.assertEqual(game.complete("cat journal_3"), "cat journal_3 ")
        self.assertEqual(game.complete("he"), "help ")
        self.assertEqual(game.complete("cat zz"), "cat zz")
        game.place = "corridor"
        self.assertEqual(game.complete("lis"), "listen ")


class EntranceTests(unittest.TestCase):
    def test_six_second_hold_wakes_it_and_then_it_resets(self):
        clock = Clock()
        hold = PupilHold(clock)
        hold.press()
        clock.now += HOLD_SECONDS / 2
        self.assertAlmostEqual(hold.progress(), 0.5)
        self.assertFalse(hold.woke())
        clock.now += HOLD_SECONDS / 2
        self.assertTrue(hold.woke())
        self.assertIsNone(hold.progress())

    def test_letting_go_early_starts_the_hold_again(self):
        clock = Clock()
        hold = PupilHold(clock)
        hold.press()
        clock.now += HOLD_SECONDS - 0.5
        hold.release()
        clock.now += 1.0
        self.assertFalse(hold.woke())
        hold.press()
        clock.now += 1.0
        self.assertLess(hold.progress(), 0.5)

    def test_signal_lines_use_valid_addresses_nobody_owns(self):
        for seed in range(200):
            lines = signal_lines(random.Random(seed))
            self.assertEqual(lines[0], "[!] signal detected")
            self.assertEqual(lines[1], "[!] source: null")
            self.assertEqual(lines[3], "[?] Establish connection? [Y/N]")
            where = lines[2].rsplit(" at ", 1)[1]
            if "°" not in where:
                parts = [int(part) for part in where.split(".")]
                self.assertTrue(all(0 <= part <= 255 for part in parts), where)
                self.assertIn(".".join(map(str, parts[:3])), ("192.0.2", "198.51.100", "203.0.113"))

    def test_only_the_exact_phrase_counts(self):
        self.assertTrue(is_phrase("connect >> $null"))
        self.assertTrue(is_phrase("  connect >> $null "))
        for near in ("connect", "connect > $null", "Connect >> $null", "connect >> null"):
            self.assertFalse(is_phrase(near), near)


    def test_real_game_is_found_only_beside_the_checkout(self):
        import sys
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder, "Actualic-studio")
            root.mkdir()
            self.assertIsNone(real_game(root))
            build = Path(folder, "Station7-VR", "build")
            build.mkdir(parents=True)
            game = build / ("station7.exe" if sys.platform == "win32" else "station7.x86_64")
            game.write_bytes(b"")
            self.assertEqual(real_game(root), game)


class PictureTests(unittest.TestCase):
    def test_every_scene_fills_the_grid_at_odd_sizes(self):
        for scene in ("connect", "station", "corridor", "feeding", "bells", "end", "unknown"):
            for width, height in ((1, 1), (13, 5), (97, 31)):
                for motion in (True, False):
                    rows = art.draw(scene, width, height, 12.3, motion=motion, level=2, chewing=True,
                                    since_bell=0.4, frame=3)
                    self.assertEqual(len(rows), height)
                    self.assertTrue(all(sum(len(text) for text, _ in row) == width for row in rows), scene)

    def test_reduced_motion_never_shows_the_flash(self):
        calm = art.draw("station", 40, 12, 5.0, motion=False, scare=True)
        self.assertNotIn("СМОТРИ НА МЕНЯ", "".join(text for row in calm for text, _ in row))
        loud = art.draw("station", 40, 12, 5.0, motion=True, scare=True)
        self.assertIn("СМОТРИ НА МЕНЯ", "".join(text for row in loud for text, _ in row))


@unittest.skipUnless(HAS_NUMPY, "numpy is optional; install config/requirements-console.txt")
class SoundTests(unittest.TestCase):
    def test_every_sound_is_stereo_audible_and_never_clips(self):
        from management.control_centre.signal_lost.sound import RATE, SOUNDS

        for name, make in SOUNDS.items():
            samples = make()
            self.assertEqual(samples.shape[1], 2, name)
            self.assertGreater(len(samples), RATE // 2, name)
            peak = float(abs(samples).max())
            self.assertGreater(peak, 0.05, name)
            self.assertLessEqual(peak, 1.0, name)

    def test_muted_player_plays_nothing_and_never_fails(self):
        from management.control_centre.signal_lost.sound import Player

        player = Player(muted=True)
        self.assertFalse(player.available)
        self.assertIsNone(player.play("sting"))
        player.loop("buzz", "bg")
        player.tick()
        player.stop_all()


@unittest.skipUnless(HAS_CONSOLE, "needs config/requirements-console.txt")
class ControlCentreEntranceTests(unittest.TestCase):
    def run_app(self, steps):
        import asyncio

        from management.control_centre.app import ControlCentre
        from tests.test_control_centre import StillBackend

        async def run():
            app = ControlCentre(StillBackend(), reduced_motion=True, quality="low")
            async with app.run_test(size=(140, 46)) as pilot:
                await pilot.pause(0.5)
                return await steps(app, pilot)

        return asyncio.run(run())

    def test_holding_the_pupil_logs_the_signal_and_asks(self):
        from management.control_centre.signal_lost.screen import SignalPrompt

        async def steps(app, pilot):
            await pilot.pause(1.5)  # long enough for the eye to open and draw
            x, y = app.eye_view.pupil_cell()
            middle = (x - app.eye_view.region.x, y - app.eye_view.region.y)
            await pilot.mouse_down("EyeView", offset=middle)
            await pilot.pause(6.4)
            squeeze = app.motion.squeeze
            await pilot.mouse_up("EyeView", offset=middle)
            await pilot.pause(3.8)
            asked = isinstance(app.screen, SignalPrompt)
            await pilot.press("n")
            await pilot.pause(0.2)
            return asked, [line.text for line in app.log_history], squeeze

        asked, log, squeeze = self.run_app(steps)
        self.assertTrue(asked)
        self.assertIn("[!] signal detected", log)
        self.assertIn("[!] source: null", log)
        self.assertTrue(any(text.startswith("[!!!] unidentified connection at ") for text in log))
        self.assertIn("[?] Establish connection? [Y/N]", log)
        self.assertIn("[!] connection refused", log)
        self.assertGreater(squeeze, 0.9)

    def test_shell_phrase_logs_the_signal_and_a_double_click_still_opens_the_eye(self):
        from management.control_centre.eye_screen import EyeScreen

        async def steps(app, pilot):
            app.submit_shell("connect >> $null")
            await pilot.pause(3.8)
            await pilot.press("escape")
            await pilot.pause(0.2)
            log = [line.text for line in app.log_history]
            await pilot.click("EyeView", offset=(2, 2), times=2)
            await pilot.pause(0.6)
            return log, isinstance(app.screen, EyeScreen)

        log, full_eye = self.run_app(steps)
        self.assertIn("[!] signal detected", log)
        self.assertTrue(full_eye)

    def test_game_screen_answers_typing_and_escape_leaves(self):
        import asyncio

        from textual.app import App

        from management.control_centre.signal_lost.screen import SignalLostScreen
        from management.control_centre.signal_lost.sound import Player

        left = []

        async def run():
            app = App()
            async with app.run_test(size=(100, 36)) as pilot:
                screen = SignalLostScreen(reduced_motion=True, on_leave=left.append, player=Player(muted=True))
                await app.push_screen(screen)
                await pilot.pause(7.5)
                await pilot.press(*"ls", "enter")
                await pilot.pause(1.0)
                shown = [text for text, _ in screen.lines]
                await pilot.press(*"cat jo", "tab")
                completed = screen.query_one("#sl-in").value
                await pilot.press("escape")
                await pilot.pause(0.2)
                return shown, completed, app.screen is screen

        shown, completed, still_there = asyncio.run(run())
        self.assertEqual(completed, "cat journal_")
        self.assertTrue(any("журнал_1.txt" in line for line in shown), shown)
        self.assertFalse(still_there)
        self.assertEqual(left, [False])

    def test_pupil_opens_the_real_game_but_the_shell_keeps_the_terminal_one(self):
        from pathlib import Path
        from unittest import mock

        from management.control_centre.signal_lost.screen import SignalLostScreen
        from management.control_centre.signal_lost.sound import Player

        game = Path("C:/games/Station7-VR/build/station7.exe")

        async def steps(app, pilot):
            quiet = mock.patch("management.control_centre.signal_lost.screen.Player", lambda: Player(muted=True))
            with mock.patch("management.control_centre.app.real_game", return_value=game), quiet, \
                    mock.patch("management.control_centre.app.subprocess.Popen") as popen:
                app.signal_detected("pupil")
                await pilot.pause(3.6)
                await pilot.press("y")
                await pilot.pause(0.3)
                launched = popen.call_args
                popen.reset_mock()
                app.signal_waiting = False
                app.signal_detected("shell")
                await pilot.pause(3.6)
                await pilot.press("y")
                await pilot.pause(0.3)
                terminal = isinstance(app.screen, SignalLostScreen)
                return launched, popen.called, terminal, [line.text for line in app.log_history]

        launched, called_again, terminal, log = self.run_app(steps)
        self.assertEqual(launched.args[0], [str(game), "--xr-mode", "off"])
        self.assertIn("[!] connection established", log)
        self.assertFalse(called_again)
        self.assertTrue(terminal)
