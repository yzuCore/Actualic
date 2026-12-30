import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
import discord

from core.command_ui import UsageError
from dashboard.staff_api import staff_api
from database import cases
from security.ops_cog import StaffOperations
from security.operations import Operations
from security.ops_policy import access, normalize
from security.threat_feed import ThreatFeed, canonical


def fixtures(gid=100):
    everyone = NS(id=gid)
    guild = NS(id=gid, owner_id=42, default_role=everyone, name="Fixture")
    owner = NS(id=42, guild=guild, guild_permissions=discord.Permissions.all())
    role = NS(id=99)
    staff = NS(
        id=43,
        guild=guild,
        roles=[role],
        guild_permissions=discord.Permissions(manage_messages=True),
    )
    return guild, owner, staff


class ThreatTests(unittest.TestCase):
    def test_exact_match_and_exception_boundary(self):
        feed = ThreatFeed()
        feed.fetched = datetime.now(timezone.utc)
        feed.entries = frozenset([canonical("https://bad.example/login?token=1")])
        self.assertEqual(
            feed.match("Visit <https://BAD.example/login?token=1>", [], feed.fetched),
            "bad.example",
        )
        self.assertIsNone(
            feed.match("https://bad.example/login?token=2", [], feed.fetched)
        )
        self.assertIsNone(
            feed.match(
                "https://bad.example/login?token=1", ["bad.example"], feed.fetched
            )
        )
        self.assertEqual(
            feed.match("https://bad.example/login?token=1", ["example"], feed.fetched),
            "bad.example",
        )
        self.assertIsNone(
            feed.match(
                "https://bad.example/login?token=1",
                [],
                feed.fetched + timedelta(hours=25),
            )
        )
        self.assertIsNone(canonical("https://trusted.example@bad.example/login"))

    def test_automation_rejects_unknown_action_and_invalid_flags(self):
        with self.assertRaises(ValueError):
            normalize(
                "automation",
                {"rules": [{"trigger": "join", "action": "exec", "text": "bad"}]},
            )
        with self.assertRaises(ValueError):
            normalize("staff", {"enabled": "yes"})
        with self.assertRaises(ValueError):
            normalize("delegation", {"grants": {"99": ["delegation"]}})


class OpsTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.bot = Mock()
        self.bot.get_command.return_value = None
        self.guild, self.owner, self.staff = fixtures()
        self.other, self.other_owner, _ = fixtures(101)
        self.ops = Operations(self.bot, self.root)
        await self.ops.store.start()

    def test_delegation_requires_native_and_local_permissions(self):
        policy = {
            "delegation": {"enabled": True, "grants": {"99": ["scam", "incidents"]}}
        }
        self.assertTrue(access(self.guild, self.staff, "scam", policy))
        self.assertFalse(access(self.guild, self.staff, "incidents", policy))
        self.assertFalse(access(self.other, self.staff, "scam", policy))
        self.assertFalse(access(self.guild, self.staff, "delegation", policy))

    async def test_concurrent_patches_are_persisted_and_audited(self):
        await asyncio.gather(
            self.ops.configure(self.guild, self.owner, "staff", {"enabled": True}),
            self.ops.configure(
                self.guild, self.owner, "staff", {"infraction_days": 10}
            ),
        )
        restarted = Operations(self.bot, self.root)
        await restarted.store.start()
        self.assertEqual(
            restarted.config(self.guild)["staff"],
            {"enabled": True, "infraction_days": 10},
        )
        self.assertEqual(restarted.config(self.other), {})
        events = await restarted.store.records(self.guild.id, ("audit",))
        self.assertEqual([row["actor"] for row in events], ["42", "42"])
        self.assertFalse(await restarted.store.records(self.other.id, ("audit",)))

    async def test_retired_shifts_stay_out_of_history_and_activity(self):
        from database.ops_store import event

        for kind in ("shift", "shift_open", "note"):
            await self.ops.store.write(lambda db: event(
                db, self.guild.id, kind, self.owner.id, self.owner.id, {"seconds": 3600}, 1,
            ))
        self.assertEqual(await self.ops.stats(self.guild, self.owner), [(self.owner.id, 1, 0)])
        self.assertEqual([row["kind"] for row in await self.ops.list_records(self.guild, self.owner, "staff")], ["note"])
        self.assertEqual(len(await self.ops.store.records(self.guild.id, ("shift", "shift_open"))), 2)

    async def test_appeal_case_and_review_stay_in_guild(self):
        self.guild.fetch_ban = AsyncMock()
        self.guild.me = NS(guild_permissions=discord.Permissions(ban_members=True))
        self.guild.get_channel = lambda _: None
        user = NS(id=88)
        await asyncio.to_thread(
            cases.append, self.root, self.guild.id, user.id, {"action": "ban"}
        )
        self.ops.store.settings[self.guild.id] = {
            "appeals": {"enabled": True, "channel": "123"}
        }
        self.ops.store.settings[self.other.id] = {
            "appeals": {"enabled": True, "channel": "123"}
        }
        with patch.object(self.ops, "private"):
            aid = await self.ops.submit_appeal(self.guild, user, "Review this ban.")
            with self.assertRaises(UsageError):
                await self.ops.submit_appeal(self.guild, user, "Duplicate appeal.")
        with self.assertRaises(UsageError):
            await self.ops.review(
                self.other, self.other_owner, aid, "approve", "Other guild."
            )
        row = (await self.ops.store.records(self.guild.id, ("appeal_open",)))[0]
        self.assertEqual(row["details"]["case"], 1)
        await self.ops.review(self.guild, self.owner, aid, "approve", "Reviewed.")
        self.assertIn("approve", await self.ops.appeal_status(self.guild, user.id))
        self.assertIn("No current", await self.ops.appeal_status(self.guild, 89))

    async def test_automation_ignores_bots_and_limits_repeated_events(self):
        self.bot.feature_state = NS(data={})
        cog = StaffOperations(self.bot, self.root)
        self.addCleanup(cog.link_checks.close)
        cog.ops = self.ops
        channel = Mock(spec=discord.TextChannel)
        channel.permissions_for.return_value = discord.Permissions(
            view_channel=True, send_messages=True
        )
        channel.send = AsyncMock()
        self.guild.me, self.guild.member_count = NS(id=55), 12
        self.staff.bot, self.staff.mention = False, "<@3>"
        self.staff.created_at = datetime.now(timezone.utc) - timedelta(days=500)
        await self.ops.configure(
            self.guild,
            self.owner,
            "automation",
            {"enabled": True, "rules": [{"template": "rules"}]},
        )
        self.assertTrue(
            await cog.automate(self.guild, self.staff, "command", "rules", channel)
        )
        self.assertTrue(
            await cog.automate(self.guild, self.staff, "command", "rules", channel)
        )
        self.staff.bot = True
        self.assertFalse(
            await cog.automate(self.guild, self.staff, "command", "rules", channel)
        )
        channel.send.assert_awaited_once()
        self.assertFalse(channel.send.await_args.kwargs["allowed_mentions"].everyone)

    async def test_dashboard_returns_only_authorized_fields_and_denies_history(self):
        self.ops.store.settings[self.guild.id] = {
            "delegation": {"enabled": True, "grants": {"99": ["scam"]}}
        }
        req = NS(method="GET", query={})
        payload = await staff_api(req, self.guild, self.staff, self.ops)
        import json

        self.assertEqual(list(json.loads(payload.text)["modules"]), ["scam"])
        req.query["history"] = "staff"
        with self.assertRaises(web.HTTPForbidden):
            await staff_api(req, self.guild, self.staff, self.ops)

    async def test_private_staff_records_require_hierarchy_and_can_be_deleted(self):
        await self.ops.configure(self.guild, self.owner, "staff", {"enabled": True})
        target = NS(id=55, guild=self.guild)
        await self.ops.staff_action(self.guild, self.owner, "note", target, "private")
        with self.assertRaises(UsageError):
            await self.ops.staff_action(
                self.guild, self.staff, "note", self.owner, "invalid"
            )
        self.assertEqual(await self.ops.purge(self.guild, self.owner, target.id), 1)
        self.assertFalse(await self.ops.store.records(self.guild.id, ("note",)))

    async def test_infractions_keep_case_details_and_respect_configured_expiry(self):
        from unittest.mock import patch

        await self.ops.configure(self.guild, self.owner, "staff", {"enabled": True})
        target = NS(id=55, guild=self.guild)
        kept = await self.ops.staff_action(self.guild, self.owner, "infraction", target, "Private reason", outcome="termination")
        await self.ops.configure(self.guild, self.owner, "staff", {"infraction_days": 1})
        expires = await self.ops.staff_action(self.guild, self.owner, "infraction", target, "Short retention", outcome="strike")
        with patch("database.ops_store.time.time", return_value=__import__("time").time() + 2 * 86400):
            await self.ops.store.sweep()
            records = await self.ops.store.records(self.guild.id, ("infraction",), record_id=kept)
            self.assertFalse(await self.ops.store.records(self.guild.id, ("infraction",), record_id=expires))
            self.assertFalse(await self.ops.store.records(self.guild.id + 1, ("infraction",), record_id=kept))
        [row] = records
        self.assertEqual(int(row["actor"]), self.owner.id)
        self.assertEqual(int(row["subject"]), target.id)
        self.assertGreater(row["created"], 0)
        self.assertEqual(row["details"], {"text": "Private reason", "outcome": "termination"})

    async def test_delete_mode_skips_stale_or_disabled_feed(self):
        cog = StaffOperations(self.bot, self.root)
        self.addCleanup(cog.link_checks.close)
        cog.ops = self.ops
        self.ops.store.settings[self.guild.id] = {
            "scam": {"enabled": True, "mode": "delete", "channel": "123"}
        }
        self.guild.me = NS(id=55)
        item = NS(
            id=33,
            guild=self.guild,
            author=NS(id=88, bot=False),
            webhook_id=None,
            channel=Mock(id=111),
            content="https://bad.example/",
            delete=AsyncMock(),
        )
        item.channel.permissions_for.return_value = discord.Permissions(
            manage_messages=True
        )
        self.guild.get_channel = lambda _: None
        cog.feed.entries = frozenset(["https://bad.example/"])
        cog.feed.fetched = datetime.now(timezone.utc) - timedelta(hours=25)
        with patch.dict("os.environ", {"ACTUALIC_OPENPHISH": "1"}):
            self.assertFalse(await cog.scan(item))
            item.delete.assert_not_awaited()
            cog.feed.fetched = datetime.now(timezone.utc)
            with patch.object(self.ops, "private", return_value=NS(send=AsyncMock())):
                self.assertTrue(await cog.scan(item))
            item.delete.assert_awaited_once()

    async def test_delegated_staff_cannot_edit_their_own_grants(self):
        self.ops.store.settings[self.guild.id] = {
            "delegation": {"enabled": True, "grants": {"99": ["scam"]}}
        }
        with self.assertRaises(UsageError):
            await self.ops.configure(
                self.guild, self.staff, "delegation", {"enabled": False}
            )
        self.assertTrue(self.ops.enabled(self.guild, "delegation"))
        self.assertFalse(await self.ops.store.records(self.guild.id, ("audit",)))

    async def test_departure_clears_grants_but_retains_audit(self):
        await self.ops.configure(self.guild, self.owner, "incidents", {"enabled": True})
        await self.ops.leave(self.guild)
        restarted = Operations(self.bot, self.root)
        await restarted.store.start()
        self.assertEqual(restarted.config(self.guild), {})
        self.assertEqual(
            len(await restarted.store.records(self.guild.id, ("audit",))), 1
        )
        with self.assertRaises(UsageError):
            await self.ops.configure(self.guild, self.owner, "staff", {"enabled": True})

    async def test_staff_totals_include_guild_moderation_cases(self):
        case = {"moderator_id": 42, "action": "ban"}
        await asyncio.to_thread(cases.append, self.root, self.guild.id, 55, dict(case))
        await asyncio.to_thread(cases.append, self.root, self.other.id, 55, dict(case))
        rows = await self.ops.stats(self.guild, self.owner)
        self.assertEqual(rows, [(42, 1, 1)])

    async def test_optional_record_failure_does_not_propagate(self):
        with patch.object(self.ops, "record", side_effect=OSError("locked")):
            await self.ops.optional_record(self.guild, "audit", actor=42)

    async def test_raw_edit_fetches_only_when_uncached_and_exact_match(self):
        cog = StaffOperations(self.bot, self.root)
        self.addCleanup(cog.link_checks.close)
        cog.ops = self.ops
        self.bot.get_guild.return_value = self.guild
        self.bot.feature_state = NS(data={})
        self.ops.store.settings[self.guild.id] = {"scam": {"enabled": True}}
        cog.feed.entries = frozenset(["https://bad.example/"])
        cog.feed.fetched = datetime.now(timezone.utc)
        channel = NS(fetch_message=AsyncMock(return_value=NS(id=7)))
        self.guild.get_channel_or_thread = lambda _: channel
        payload = NS(
            guild_id=self.guild.id,
            channel_id=11,
            message_id=7,
            cached_message=None,
            data={"content": "https://good.example/"},
        )
        with patch.dict("os.environ", {"ACTUALIC_OPENPHISH": "1"}), patch.object(
            cog, "scan", new_callable=AsyncMock
        ) as scan:
            await cog.on_raw_message_edit(payload)
            channel.fetch_message.assert_not_awaited()
            payload.data["content"] = "https://bad.example/"
            await cog.on_raw_message_edit(payload)
            await cog.on_raw_message_edit(payload)
            payload.message_id = 8
            await cog.on_raw_message_edit(payload)
            payload.cached_message = NS(id=9)
            payload.message_id = 9
            await cog.on_raw_message_edit(payload)
            self.assertEqual(cog.edit_queue.qsize(), 2)
            channel.fetch_message.assert_not_awaited()
            await cog.process_uncached_edit()
            await cog.process_uncached_edit()
            self.assertEqual(
                [call.args for call in channel.fetch_message.await_args_list],
                [(7,), (8,)],
            )
            self.assertEqual(scan.await_count, 2)
            self.assertFalse(cog.pending_edits)

    async def test_an_unexpected_error_does_not_stop_later_edit_checks(self):
        cog = StaffOperations(self.bot, self.root)
        self.addCleanup(cog.link_checks.close)
        self.bot.get_guild.return_value = self.guild
        self.bot.feature_state = NS(data={})
        cog.ops = NS(enabled=lambda *_: True)
        self.guild.get_channel_or_thread = lambda _: NS(fetch_message=AsyncMock(side_effect=lambda number: number))
        checked = asyncio.Event()

        async def scan(number):
            if number == 7:
                raise sqlite3.OperationalError("database is locked")
            checked.set()

        for number in (7, 8):
            cog.edit_queue.put_nowait((self.guild.id, 11, number))
            cog.pending_edits.add((self.guild.id, 11, number))
        with patch.dict("os.environ", {"ACTUALIC_OPENPHISH": "1"}), patch.object(cog, "scan", scan), \
                patch("security.ops_cog.asyncio.sleep", AsyncMock()), self.assertLogs("security.ops_cog", "WARNING") as logs:
            cog.start_edit_worker()
            worker = cog.edit_worker
            cog.start_edit_worker()
            self.assertIs(cog.edit_worker, worker)
            await asyncio.wait_for(checked.wait(), 5)
            await cog.edit_queue.join()
            worker.cancel()
            await asyncio.wait([worker])
        self.assertTrue(worker.cancelled())
        self.assertFalse(cog.pending_edits)
        self.assertIn("OperationalError", logs.output[0])
        self.assertNotIn("locked", logs.output[0])

    def test_moderation_scopes_add_to_native_permissions_only_when_enabled(self):
        from security.ops_policy import moderation_allowed

        settings = {"delegation": {"enabled": True, "grants": {"99": ["mod_ban"]}}}
        self.assertTrue(moderation_allowed(self.guild, self.staff, "ban", settings))
        settings["delegation"]["restrict_moderation"] = True
        self.assertFalse(moderation_allowed(self.guild, self.staff, "ban", settings))
        self.staff.guild_permissions.ban_members = True
        self.assertTrue(moderation_allowed(self.guild, self.staff, "ban", settings))
        self.assertFalse(moderation_allowed(self.guild, self.staff, "kick", settings))

    def test_verification_cannot_open_a_ticket_or_unlisted_channel(self):
        from tests.support import Guild

        guild = Guild()
        role = guild.mod
        role.permissions = discord.Permissions.none()
        self.bot.community.config.return_value = {}
        self.bot.protection.config.return_value = {
            "staff_roles": [],
            "exempt_roles": [],
        }
        self.bot.protection.legacy.return_value = {}
        self.bot.protection.exemption_ids.return_value = set()
        self.bot.protection.quarantine.state.data = {}
        owner = NS(id=guild.owner_id)
        channel = guild.channel(
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                role: discord.PermissionOverwrite(view_channel=True),
            }
        )
        channel.permissions_for = lambda role: discord.Permissions(
            view_channel=channel.overwrites_for(role).view_channel is True
        )
        with self.assertRaisesRegex(UsageError, "can't see one of the channels"):
            self.ops.role(guild, owner, role.id, verification=True, gates=["99999"])
        with patch.object(
            channel, "permissions_for", return_value=discord.Permissions.none()
        ):
            with self.assertRaisesRegex(UsageError, "can't see one of the channels"):
                self.ops.role(
                    guild, owner, role.id, verification=True, gates=[str(channel.id)]
                )
        with self.assertRaises(UsageError):
            self.ops.role(guild, owner, role.id, verification=True, gates=[])
        self.assertIs(
            self.ops.role(
                guild, owner, role.id, verification=True, gates=[str(channel.id)]
            ),
            role,
        )
        self.bot.community.config.return_value = {
            "tickets": {str(channel.id): {"staff": 0}}
        }
        with self.assertRaises(UsageError):
            self.ops.role(
                guild, owner, role.id, verification=True, gates=[str(channel.id)]
            )

    async def test_staff_initialization_failure_blocks_scoped_guild_commands(self):
        import bot as botmod

        client = botmod.ActualicBot(command_prefix="?", intents=discord.Intents.none())
        client.update_announcer = None
        await client.__aenter__()
        self.addAsyncCleanup(client.__aexit__, None, None, None)
        guild, owner, _ = fixtures()
        ctx = NS(
            bot=client,
            guild=guild,
            author=owner,
            command=NS(name="ban", root_parent=None),
        )

        async def broken_load(cog):
            cog.bot.staff_ops = cog.ops
            with self.assertRaisesRegex(UsageError, "couldn't load"):
                await botmod.guild_context(ctx)
            raise OSError("Fixture staff storage failure")

        with (
            patch.object(StaffOperations, "cog_load", broken_load),
            patch.object(client.tree, "sync", new_callable=AsyncMock),
            patch(
                "dashboard.server.start_dashboard",
                new_callable=AsyncMock,
                return_value=None,
            ),
            self.assertLogs("security.ops_cog", level="ERROR"),
        ):
            await client.setup_hook()
        self.assertTrue(client.staff_ops_unavailable)
        self.assertIsNone(client.staff_ops)
        self.assertIsNone(client.get_cog("StaffOperations"))
        with self.assertRaisesRegex(UsageError, "couldn't load"):
            await botmod.guild_context(ctx)
        ctx.command.name = "ping"
        self.assertTrue(await botmod.guild_context(ctx))
