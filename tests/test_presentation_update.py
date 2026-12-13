from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from types import SimpleNamespace as NS

import discord
from core.command_input import duration_label, duration_seconds, retention_days
from database.storage import _connection
from security.message_recovery import remember, scope_policy
from security.security_features import QuarantineRecords


class PresentationTests(IsolatedAsyncioTestCase):
    def test_flexible_duration_and_legacy_days(self):
        self.assertEqual(duration_seconds("2 weeks", maximum=28 * 86400), 14 * 86400)
        self.assertEqual(duration_label(retention_days("5m", maximum=7) * 86400), "5m")
        self.assertEqual(retention_days("7", maximum=7), 7)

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

    async def test_details_denied_after_admin_revocation(self):
        member = NS(id=42, guild_permissions=discord.Permissions.none())
        guild = NS(id=2, fetch_member=AsyncMock(return_value=member))
        view = QuarantineRecords(NS(author=member, guild=guild), NS())
        view.selection = ("12", 30)
        interaction = NS(
            user=member, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock())
        )
        await view.details.callback(interaction)
        self.assertIn("Administrator", interaction.followup.send.await_args.args[0])
