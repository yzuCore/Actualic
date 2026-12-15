"""Hangman, memory, scramble and board games."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from tests.fixtures import TempFolderCase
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
            "tictactoe", [NS(id=1, display_name="Host"), NS(id=2, display_name="Guest")]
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
