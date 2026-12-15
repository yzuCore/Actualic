"""The New Year message."""
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import discord
from tests.fixtures import context
from utilities import service_commands as service


class NewYearTests(unittest.IsolatedAsyncioTestCase):
    async def test_persisted_schedule_delivers_after_restart(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = context()
            ctx.send.return_value = NS(id=20, channel=NS(id=10))
            now = datetime(2028, 2, 29, tzinfo=timezone.utc)
            target = datetime(2029, 1, 1, tzinfo=timezone.utc)
            with patch.object(service, "RUNTIME", root), patch.object(
                discord.utils, "utcnow", return_value=now
            ):
                await service.newyear.callback(ctx)
            ctx.send.assert_awaited_once()
            self.assertIn(
                discord.utils.format_dt(target, "R"),
                ctx.send.await_args.kwargs["embed"].description,
            )
            edit = AsyncMock()
            bot = NS(
                get_partial_messageable=lambda _: NS(
                    get_partial_message=lambda _: NS(edit=edit)
                )
            )
            await service.deliver_countdowns(bot, root, int(target.timestamp()) - 1)
            edit.assert_not_awaited()
            await service.deliver_countdowns(bot, root, int(target.timestamp()))
            await service.deliver_countdowns(bot, root, int(target.timestamp()) + 30)
            edit.assert_awaited_once()
            self.assertIn("2029", edit.await_args.kwargs["embed"].description)

    async def test_retries_transient_errors_and_drops_missing_messages(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            service.countdown_jobs(root, schedule=(10, 20, 1000))
            edit = AsyncMock(
                side_effect=[
                    discord.HTTPException(NS(status=503, reason="Unavailable"), ""),
                    discord.NotFound(NS(status=404, reason="Missing"), ""),
                ]
            )
            bot = NS(
                get_partial_messageable=lambda _: NS(
                    get_partial_message=lambda _: NS(edit=edit)
                )
            )
            await service.deliver_countdowns(bot, root, 1000)
            await service.deliver_countdowns(bot, root, 1299)
            edit.assert_awaited_once()
            await service.deliver_countdowns(bot, root, 1300)
            self.assertEqual(edit.await_count, 2)
            self.assertEqual(service.countdown_jobs(root, now=2000), [])
