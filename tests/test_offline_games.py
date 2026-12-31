import asyncio
import random
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from PIL import Image

from tests.fixtures import TempFolderCase
from utilities import offline_games as machines
from utilities.offline_games import Game, round_question


class OfflineGameTests(TempFolderCase):
    async def test_hangman_stale_selection_cannot_change_round(self):
        player = NS(id=1, display_name="Test")
        game = Game("hangman", [player])
        stale = game.generation
        game.reset()
        interaction = NS(user=player, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await game.choose(interaction, "e", stale)
        self.assertFalse(game.guesses)
        interaction.followup.send.assert_awaited_once()
        game.stop()

    async def test_memory_pair_and_old_controls(self):
        player = NS(id=1)
        game = Game("memory", [player])
        first, second = next((0, i) for i, letter in enumerate(game.memory) if i and game.memory[0] == letter)
        interaction = NS(user=player, response=NS(defer=AsyncMock()),
                         edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        previous = game.generation
        await game.choose(interaction, first, previous)
        await game.choose(interaction, second, previous)
        self.assertEqual(game.picked, [first])
        await game.choose(interaction, second, game.generation)
        self.assertEqual(game.found, {first, second})
        self.assertEqual(game.turns, 1)
        game.stop()

    def test_scramble_has_one_reconstructable_choice(self):
        for _ in range(25):
            prompt, choices, answer, _ = round_question("scramble")
            mixed = prompt.split("**")[1].casefold()
            self.assertNotEqual(mixed, choices[answer].casefold())
            self.assertEqual([i for i, choice in enumerate(choices) if sorted(choice.casefold()) == sorted(mixed)], [answer])

    async def test_board_turn_and_multiplayer_consent(self):
        game = Game(
            "tictactoe", [NS(id=1, mention="<@1>"), NS(id=2, mention="<@2>")]
        )

        def click(user):
            return NS(
                user=NS(id=user),
                response=NS(defer=AsyncMock(), send_message=AsyncMock()),
                edit_original_response=AsyncMock(),
                followup=NS(send=AsyncMock()),
            )

        await game.choose(click(1), "accept")
        self.assertEqual(game.state, "invite")
        await game.choose(click(2), "accept")
        self.assertEqual(game.board_move(1, 0), "Wait for your turn.")
        for user, position in ((0, 0), (1, 3), (0, 1), (1, 4), (0, 2)):
            self.assertIsNone(game.board_move(user, position))
        self.assertTrue(game.done)
        self.assertIn("X wins", game.description)
        game.stop()


class CalculatorTests(unittest.TestCase):
    def test_sums_follow_the_usual_order_and_percentages_work(self):
        for text, answer in (("2+3*4", "14"), ("(2+3)*4", "20"), ("-5 * -2", "10"), ("0.1+0.2", "0.3"), ("50+10%", "55"),
                             ("200-10%", "180"), ("50*10%", "5"), ("1/3", "0.33333333333"), ("2(3)", "6"), ("7-10", "−3"),
                             ("1,000,000 x 3", "3000000"), ("999999999999*10", "1E+13")):
            self.assertEqual(machines.readable(machines.calculate(text)), answer, text)

    def test_anything_that_is_not_a_sum_is_refused(self):
        for text in ("", "2+", "1.2.3", "((1)", "__import__('os')", "a", "9" * 61, "1/0", "()", "2**3"):
            with self.assertRaises((ValueError, ArithmeticError), msg=text):
                machines.calculate(text)

    def pressed(self, keys):
        model = machines.Calculator()
        for key in keys.split():
            model.press(key)
        return model

    def test_pressing_the_keys_works_like_a_real_calculator(self):
        for keys, small, big in (
                ("1 2 × 4 =", "12×4=", "48"), ("1 2 × 4 = + 2 =", "48+2=", "50"), ("5 + × 2 =", "5×2=", "10"), ("9 = 4", "4", "4"),
                ("5 ÷ 0 =", "5÷0=", "Error"), ("5 ÷ 0 = 7", "7", "7"), (". 5 . 5", "0.55", "0.55"), ("0 0 7", "7", "7"),
                ("8 ±", "−8", "8"), ("8 ± ±", "8", "8"), ("6 − 2 ± =", "6−−2=", "8"), ("1 2 3 DEL", "12", "12"), ("4 AC", "", "0"),
                ("5 0 + 1 0 % =", "50+10%=", "55")):
            self.assertEqual(self.pressed(keys).screen()[:2], (small, big), keys)

    def test_no_order_of_keys_breaks_it_or_overfills_the_screen(self):
        rng, keys = random.Random(1), [key for row in machines.KEYPAD for key in row]
        for _ in range(300):
            model = machines.Calculator()
            for _ in range(60):
                model.press(rng.choice(keys))
                small, big, pressed = model.screen()
                self.assertLessEqual(len(big.replace(".", "")), 14)
        self.assertEqual(Image.open(machines.draw_calculator(small, big, pressed)).size, (472, 650))


class HandheldTests(unittest.IsolatedAsyncioTestCase):
    def start(self, title, seed=1):
        console = machines.Handheld(random.Random(seed))
        console.choice = [game.title for game in machines.CARTRIDGES].index(title)
        console.press("a")
        return console, console.game

    def test_snake_eats_grows_and_stops_at_a_wall(self):
        console, game = self.start("SNAKE")
        game.food = (5, 4)
        console.press("right")
        self.assertEqual((game.score, len(game.body)), (1, 4))
        console.press("left")
        self.assertEqual(game.body[0], (5, 4))
        game.food = (0, 0)
        console.press("a")
        self.assertEqual((game.body[0], game.over), ((9, 4), ""))
        console.press("right")
        self.assertEqual(game.over, "GAME OVER")
        self.assertEqual(console.best["SNAKE"], 1)
        console.press("a")
        self.assertIsNot(console.game, game)

    def test_a_full_line_of_blocks_clears_and_scores(self):
        console, game = self.start("BLOCKS")
        game.well[-1] = [1] * 6 + [0] * 4
        game.kind, game.shape, game.x, game.y = "I", machines.SHAPES["I"], 6, 0
        console.press("up")
        self.assertEqual((game.lines, game.score, any(map(any, game.well))), (1, 40, False))
        shape = game.shape
        for _ in range(4):
            console.press("b")
        self.assertEqual(game.shape, shape)

    def test_tiles_merge_once_each_slide(self):
        console, game = self.start("2048")
        game.board = [2, 2, 2, 2] + [0] * 12
        self.assertEqual(game.slid("left"), ([4, 4] + [0] * 14, 8))
        self.assertEqual(game.slid("right")[0][:4], [0, 0, 4, 4])
        game.board = [2, 4, 2, 4, 4, 2, 4, 2, 2, 4, 2, 4, 4, 2, 4, 2]
        console.press("up")
        self.assertEqual(game.score, 0)

    def test_the_first_dig_is_never_a_mine_and_flags_protect(self):
        for seed in range(20):
            console, game = self.start("MINES", seed)
            console.press("a")
            self.assertFalse(game.over)
            self.assertGreaterEqual(game.score, 9)
        mine = game.at = next(iter(game.hidden))
        console.press("b")
        console.press("a")
        self.assertEqual((game.flags, game.over), ({mine}, ""))
        console.press("b")
        console.press("a")
        self.assertEqual(game.over, "BOOM!")

    def test_random_play_never_breaks_any_game(self):
        rng, keys = random.Random(2), ["up", "down", "left", "right", "a", "b"]
        for game in machines.CARTRIDGES:
            console, _ = self.start(game.title)
            for turn in range(600):
                console.press(rng.choice(keys))
                if turn % 20 == 0:
                    self.assertEqual(console.screen().size, (160, 144))
            console.press("select")
            self.assertIsNone(console.game)
        self.assertEqual(Image.open(machines.draw_handheld(console.screen(), "a")).size, (480, 750))

    async def test_quick_presses_all_count_and_share_a_picture(self):
        ctx = NS(author=NS(id=1))
        view = machines.Machine(ctx, machines.Calculator(), "calculator.png", machines.keypad())
        self.assertEqual([[button.label for button in row.children] for row in view.rows], [list(keys) for keys in machines.KEYPAD])
        started, go_on = asyncio.Event(), asyncio.Event()

        async def slow(**_):
            started.set()
            await go_on.wait()

        first = NS(user=NS(id=1), response=NS(edit_message=AsyncMock(side_effect=slow)), edit_original_response=AsyncMock())
        later = [NS(user=NS(id=1), response=NS(defer=AsyncMock())) for _ in range(3)]
        running = asyncio.create_task(view.presses("1")(first))
        await started.wait()
        for number, click in enumerate(later, 2):
            await view.presses(str(number))(click)
            click.response.defer.assert_awaited_once()
        go_on.set()
        await running
        self.assertEqual(view.model.sum, "1234")
        first.edit_original_response.assert_awaited_once()
        self.assertFalse(view.drawing)
        view.stop()

    async def test_the_buttons_fit_discord_and_belong_to_one_person(self):
        view = machines.Machine(NS(author=NS(id=1)), machines.Handheld(), "gameboy.png", machines.console_buttons())
        self.assertLessEqual(view.total_children_count, 40)
        self.assertEqual([len(row.children) for row in view.rows], [5, 5, 5])
        stranger = NS(user=NS(id=2), response=AsyncMock())
        self.assertFalse(await view.interaction_check(stranger))
        await view.on_timeout()
        self.assertTrue(all(button.disabled for row in view.rows for button in row.children))
        view.stop()
