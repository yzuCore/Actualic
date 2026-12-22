"""Staff incidents and setting snapshots."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from core.command_ui import UsageError
from database.ops_store import OpsStore, event
from moderation.reconciliation import incident_detail, review_incident
from tests.fixtures import TempFolderCase


class IncidentTests(TempFolderCase):
    async def test_incident_reviews_are_guild_scoped_and_resolution_is_once(self):
        store = OpsStore(self.root)
        await store.start()
        identifier = await store.write(
            lambda db: event(db, 42, "incident", 7, 5, {"event": "fixture"}, 90)
        )
        with self.assertRaisesRegex(UsageError, "no security incident"):
            await review_incident(store, 43, 8, identifier, "note", "out of scope")
        self.assertIsNone(
            await store.read(lambda db: incident_detail(db, 43, identifier))
        )
        await review_incident(store, 42, 8, identifier, "note", "checked")
        await review_incident(store, 42, 9, identifier, "resolve", "done")
        with self.assertRaisesRegex(UsageError, "already resolved"):
            await review_incident(store, 42, 8, identifier, "resolve", "duplicate")
        info, history = await store.read(lambda db: incident_detail(db, 42, identifier))
        self.assertTrue(info["resolved"])
        self.assertEqual([actor for actor, _ in history], [9, 8])

    async def test_incident_command_pages_past_old_store_cap_privately(self):
        from discord.ext import commands
        from moderation.reconciliation import install

        store = OpsStore(self.root)
        await store.start()

        def fixtures(db):
            for index in range(65):
                event(db, 42, "incident", 1, None, {"event": f"fixture-{index}"}, 90)
            event(db, 43, "incident", 7, None, {"event": "Other server"}, 90)

        await store.write(fixtures)
        async with commands.Bot(
            command_prefix="?", intents=discord.Intents.none()
        ) as bot:
            bot.staff_ops = NS(store=store)
            install(bot, self.root)
            actor = NS(id=1, send=AsyncMock(), guild_permissions=NS(administrator=True))
            guild = NS(id=42, fetch_member=AsyncMock(return_value=actor))
            ctx = NS(author=actor, guild=guild, clean_prefix=".", send=AsyncMock())
            await bot.get_command("incidents").callback(ctx, "security", 6)
            embed = actor.send.await_args.kwargs["embed"]
            self.assertIn("fixture-14", embed.description)
            self.assertNotIn("Other server", embed.description)
            self.assertIn(".incidents security 7", embed.footer.text)
            self.assertEqual(
                ctx.send.await_args.args, ("📬 Sent the incident timeline by DM.",)
            )

    async def test_configuration_snapshots_record_only_safe_values(self):
        store = OpsStore(self.root)
        await store.start()
        await store.configure(
            4,
            12,
            "scam",
            {"enabled": True, "trusted": ["fixture.test"]},
            lambda _: None,
        )
        await store.configure(
            4,
            13,
            "scam",
            {"enabled": False, "trusted": ["private.test"]},
            lambda _: None,
        )
        earlier, *_ = await store.records(4, ("audit",))
        self.assertEqual(earlier["actor"], "13")
        self.assertEqual(earlier["details"]["before"], {"enabled": True})
        self.assertEqual(earlier["details"]["after"], {"enabled": False})
        self.assertNotIn("private.test", str(earlier))
        self.assertFalse(await store.records(5, ("audit",)))
