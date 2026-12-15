"""Reading members, roles and durations that people type."""
import unittest
from types import SimpleNamespace as NS

from core.command_input import (
    AmbiguousTarget,
    MemberOrRoleReference,
    RoleReference,
    duration_label,
    duration_seconds,
    retention_days,
)


class ArgumentTests(unittest.IsolatedAsyncioTestCase):
    def test_flexible_duration_and_legacy_days(self):
        self.assertEqual(duration_seconds("2 weeks", maximum=28 * 86400), 14 * 86400)
        self.assertEqual(duration_label(retention_days("5m", maximum=7) * 86400), "5m")
        self.assertEqual(retention_days("7", maximum=7), 7)

    async def test_cross_type_ambiguity_rejects_instead_of_selecting(self):
        member = NS(name="Support", display_name="Support", global_name=None, id=1)
        role = NS(name="SUPPORT", id=2)
        ctx = NS(guild=NS(chunked=True, members=[member], roles=[role]))
        with self.assertRaises(AmbiguousTarget):
            await MemberOrRoleReference().convert(ctx, '"support"')
        self.assertIs(await RoleReference().convert(ctx, '"support"'), role)
