"""What message recovery keeps, for how long, and who agreed."""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core.command_input import retention_days
from database.storage import _connection
from security import recovery_store as recovery
from security.message_recovery import MessageRecovery
from security.recovery_store import (
    configure,
    confirm_channel_loss,
    expire,
    read_saved,
    recovery_status,
    remember,
    scope_policy,
    transfer_policy,
)
from tests.fixtures import TempFolderCase


class RecoveryPolicyTests(TempFolderCase):
    def test_saved_text_is_complete_bounded_and_policy_moves(self):
        configure(self.root, 1, 20, 7)
        original = "x" * 3800
        for number in range(1, 18):
            remember(self.root, 1, 20, number, 5, original, 1000, "online")
        confirm_channel_loss(self.root, 1, 20, "online", 1000)
        self.assertFalse(remember(self.root, 1, 20, 19, 5, original, 1001, "online"))
        transfer_policy(self.root, 1, 20, 21)
        policies, count, _, _ = recovery_status(self.root, 1, 5, 1001)
        self.assertEqual(policies, [(21, 7)])
        self.assertEqual(count, 17)
        self.assertEqual(read_saved(self.root, 1, 20, 5, 1001), [(original,)] * 17)
        expire(self.root, 1000 + 7 * 86400)
        self.assertEqual(read_saved(self.root, 1, 20, 5, 1000 + 7 * 86400), [])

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


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    def test_category_retention_only_changes_its_inherited_copies(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            scope_policy(root, 1, 0, 7)
            scope_policy(root, 1, 10, 7)
            scope_policy(root, 1, 20, 7)
            configure(root, 1, 12, 7)
            for idx, (channel, category) in enumerate(
                [(11, 10), (12, 10), (21, 20), (31, 30)], 1
            ):
                self.assertTrue(
                    remember(
                        root,
                        1,
                        channel,
                        idx,
                        99,
                        "text",
                        100,
                        "live",
                        category=category,
                    )
                )
            scope_policy(root, 1, 10, 1)
            scope_policy(root, 1, 0, 2)
            with _connection(root) as db:
                rows = db.execute(
                    "SELECT channel,expires FROM recovery_messages ORDER BY channel"
                ).fetchall()
                self.assertEqual(
                    rows, [(11, 86500), (12, 604900), (21, 604900), (31, 172900)]
                )
                db.execute("DELETE FROM recovery_messages WHERE guild=1 AND channel=11")
                self.assertEqual(
                    db.execute(
                        "SELECT count(*) FROM recovery_capture_policy"
                    ).fetchone(),
                    (3,),
                )

    async def test_recovery_locks_are_guild_scoped(self):
        recovery = MessageRecovery(None, Path("."))
        first = recovery.guild_guard(1)
        async with first:
            self.assertIs(first, recovery.guild_guard(1))
            self.assertFalse(recovery.guild_guard(2).locked())

    def test_availability_toggle_does_not_change_retention(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            scope_policy(root, 1, 0, retention_days("2h", maximum=7))
            self.assertTrue(remember(root, 1, 2, 3, 4, "text", 1000, "live"))
            scope_policy(root, 1, -1, 0)
            self.assertFalse(remember(root, 1, 2, 5, 4, "text", 1100, "live"))
            scope_policy(root, 1, -1, 1)
            with _connection(root) as db:
                self.assertEqual(
                    db.execute("SELECT expires FROM recovery_messages").fetchone(),
                    (8200,),
                )
            self.assertTrue(remember(root, 1, 2, 6, 4, "text", 1200, "live"))
