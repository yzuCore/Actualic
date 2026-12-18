"""Станция 7: the story's rules, its pictures and sounds, and the two ways in from the Control Centre."""
import importlib.util
import random
import unittest

from management.control_centre.signal_lost import art
from management.control_centre.signal_lost.story import CLICK_GAP, Game, PupilClicks, is_phrase, signal_lines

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


class EntranceTests(unittest.TestCase):
    def test_six_quick_pupil_clicks_wake_it_and_then_it_resets(self):
        clock = Clock()
        clicks = PupilClicks(clock)
        results = []
        for _ in range(6):
            clock.now += 0.2
            results.append(clicks.click(True))
        self.assertEqual(results, [False] * 5 + [True])
        self.assertEqual(clicks.count, 0)

    def test_slow_or_missed_click_starts_the_count_again(self):
        clock = Clock()
        clicks = PupilClicks(clock)
        for _ in range(4):
            clock.now += 0.2
            clicks.click(True)
        clicks.click(False)
        self.assertEqual(clicks.count, 0)
        for _ in range(5):
            clock.now += 0.2
            clicks.click(True)
        clock.now += CLICK_GAP + 0.1
        self.assertFalse(clicks.click(True))
        self.assertEqual(clicks.count, 1)

    def test_signal_lines_never_name_a_real_address(self):
        for seed in range(200):
            lines = signal_lines(random.Random(seed))
            self.assertEqual(lines[0], "[!] signal detected")
            self.assertEqual(lines[1], "[!] source: null")
            self.assertEqual(lines[3], "[?] Establish connection? [Y/N]")
            where = lines[2].rsplit(" at ", 1)[1]
            if "°" not in where:
                self.assertTrue(any(int(part) > 255 for part in where.split(".")), where)

    def test_only_the_exact_phrase_counts(self):
        self.assertTrue(is_phrase("connect >> $null"))
        self.assertTrue(is_phrase("  connect >> $null "))
        for near in ("connect", "connect > $null", "Connect >> $null", "connect >> null"):
            self.assertFalse(is_phrase(near), near)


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

    def test_six_pupil_clicks_log_the_signal_and_ask(self):
        from management.control_centre.signal_lost.screen import SignalPrompt

        async def steps(app, pilot):
            region = app.eye_view.region
            middle = (region.width // 2, region.height // 2)
            for _ in range(6):
                await pilot.click("EyeView", offset=middle)
            squeeze = app.motion.squeeze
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
                await pilot.press("escape")
                await pilot.pause(0.2)
                return shown, app.screen is screen

        shown, still_there = asyncio.run(run())
        self.assertTrue(any("журнал_1.txt" in line for line in shown), shown)
        self.assertFalse(still_there)
        self.assertEqual(left, [False])
