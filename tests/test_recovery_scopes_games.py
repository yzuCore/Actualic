from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from security import message_recovery as recovery
from utilities.offline_games import Game


class ScopesGamesTests(IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_scope_precedence_consent_quota_and_revocation(self):
        recovery.scope_policy(self.root, 1, 0, 7)
        recovery.scope_policy(self.root, 1, 8, 0)

        def save(uid, number, *, automatic=False):
            return recovery.remember(
                self.root,
                1,
                2,
                number,
                uid,
                "text",
                50,
                "live",
                category=8,
                automatic=automatic,
            )

        self.assertFalse(save(3, 4))
        recovery.configure(self.root, 1, 2, 1)
        self.assertFalse(save(3, 4, automatic=True))
        recovery.consent(self.root, 1, 3, True, 49)
        with patch.object(recovery, "GUILD_MESSAGE_LIMIT", 1):
            self.assertTrue(save(3, 4, automatic=True))
            self.assertTrue(save(3, 5))
            self.assertFalse(save(9, 5, automatic=True))
            self.assertEqual(recovery.recovery_status(self.root, 1, 3, 50)[1], 1)
        recovery.consent(self.root, 1, 3, False, 55)
        recovery.confirm_channel_loss(self.root, 1, 2, "live", 55)
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 3, 55), [])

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
