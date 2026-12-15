import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import discord

import bot as botmod
from database import data_manager as dm
from moderation import commands as mod_commands
from database.storage import load_json, _connection
from lastfm.listening import ListeningIndex
from lastfm.sync_checkpoints import REVIEW_INTERVAL
from tests.test_actualic import context
from tests.test_modern_ui import member


class ModerationAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_severity_requires_both_delegated_scopes(self):
        ctx, target = context(), member()
        guild = ctx.guild
        guild.default_role = object()
        ctx.author.guild = guild
        ctx.author.roles = [NS(id=44)]
        ctx.author.guild_permissions.administrator = False
        policy = {
            "enabled": True,
            "restrict_moderation": True,
            "grants": {"44": ["mod_warn"]},
        }
        ctx.bot = NS(staff_ops=NS(config=lambda _: {"delegation": policy}))
        for severity in ("LOW", "severe"):
            with self.assertRaisesRegex(botmod.UsageError, "delegated"):
                await botmod.mw.callback(ctx, target, severity)
        target.timeout.assert_not_awaited()
        target.ban.assert_not_awaited()
        policy["grants"]["44"] = ["mod_warn", "mod_timeout"]
        with patch.object(
            mod_commands, "confirm_intent", return_value=(4, None)
        ), patch.object(mod_commands, "prepare_intent", return_value=None):
            await botmod.mw.callback(ctx, target, "LOW")
        target.timeout.assert_awaited_once()

    async def test_kick_rechecks_after_advance_notice(self):
        ctx, target = context(), member()
        ctx.guild.kick = AsyncMock()
        revoked = NS(guild_permissions=discord.Permissions.none())
        ctx.guild.fetch_member = AsyncMock(side_effect=[revoked, target])
        with self.assertRaisesRegex(botmod.UsageError, "permission changed"):
            await botmod.kick.callback(ctx, target)
        ctx.guild.kick.assert_not_awaited()
        self.assertIn(
            "Unconfirmed", target.send.return_value.edit.call_args.kwargs["embed"].title
        )

    async def test_journal_failure_blocks_dispatch(self):
        ctx, target = context(), member()
        action = AsyncMock()
        with patch.object(mod_commands, "prepare_intent", side_effect=OSError):
            with self.assertRaisesRegex(botmod.UsageError, "No action was sent"):
                await botmod.apply_recorded_action(
                    ctx,
                    target,
                    "Kicked",
                    "Spam",
                    action,
                    severity="med",
                    action="kick",
                    counters=("kicks",),
                )
        action.assert_not_awaited()

    async def test_unconfirmed_intent_survives_and_is_not_replayed(self):
        ctx, target = context(), member()
        with TemporaryDirectory() as folder:
            root = Path(folder)

            async def interrupted(audit_reason):
                self.assertEqual(
                    len(list((root / "pending_moderation").glob("*.intent"))), 1
                )
                self.assertRegex(audit_reason, r"\[Actualic:[a-f0-9]{32}\]$")
                raise TimeoutError()

            with patch.object(mod_commands, "BASE_DIR", root):
                with self.assertRaises(TimeoutError):
                    await botmod.apply_recorded_action(
                        ctx,
                        target,
                        "Kicked",
                        "Spam",
                        interrupted,
                        severity="med",
                        action="kick",
                        counters=("kicks",),
                    )
            dm.recover_actions(root)
            self.assertEqual(dm.cases.read(root, ctx.guild.id, target.id), [])
            self.assertEqual(
                len(list((root / "pending_moderation").glob("*.intent"))), 1
            )

    async def test_successful_kick_recovers_case_and_stats_exactly_once(self):
        ctx, target = context(), member()
        ctx.guild.kick = AsyncMock()
        ctx.guild.fetch_member = AsyncMock(side_effect=[ctx.author, target])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.object(mod_commands, "BASE_DIR", root),
                patch.object(dm.cases, "append_with_stats", side_effect=OSError),
            ):
                await botmod.kick.callback(ctx, target, reason="Spam")
            self.assertEqual(ctx.send.call_args.kwargs["embed"].title, "Kicked")
            self.assertIn(
                "Queued for recovery", str(ctx.send.call_args.kwargs["embed"].to_dict())
            )
            ctx.guild.kick.assert_awaited_once()
            (pending,) = (root / "pending_moderation").glob("*.json")
            # Recreate the journal after a commit as if cleanup had been interrupted.
            serialized = pending.read_bytes()
            dm.recover_actions(root)
            pending.write_bytes(serialized)
            dm.recover_actions(root)
            self.assertFalse(pending.exists())
            (record,) = dm.cases.read(root, ctx.guild.id, target.id)
            self.assertEqual(record["case_id"], 1)
            stats = load_json(root / "data.json")["moderator_stats"]
            self.assertEqual(stats[str(ctx.guild.id)][str(ctx.author.id)]["kicks"], 1)

    async def test_unmute_is_journaled_without_mute_counters(self):
        ctx, target = context(), member()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(mod_commands, "BASE_DIR", root):
                await botmod.unmute.callback(ctx, target, reason="Appeal accepted")
            reason = target.timeout.call_args.kwargs["reason"]
            self.assertIsNone(target.timeout.call_args.args[0])
            self.assertRegex(reason, r"^Appeal accepted \[Actualic:[a-f0-9]{32}\]$")
            (record,) = dm.cases.read(root, ctx.guild.id, target.id)
            self.assertEqual(record["action"], "unmute")
            self.assertEqual(record["moderator_id"], ctx.author.id)
            self.assertEqual(ctx.send.call_args.kwargs["embed"].title, "Timeout removed")
            self.assertNotIn("Queued", str(ctx.send.call_args.kwargs["embed"].to_dict()))
            stats = load_json(root / "data.json")["moderator_stats"]
            self.assertNotIn("mutes", stats.get(str(ctx.guild.id), {}).get(str(ctx.author.id), {}))
            self.assertEqual(list((root / "pending_moderation").iterdir()), [])

    async def test_unmute_rejection_abandons_and_uncertain_outcome_stays_reviewable(self):
        from moderation.reconciliation import review

        ctx, target = context(), member()
        with TemporaryDirectory() as folder:
            root = Path(folder)
            target.timeout.side_effect = discord.Forbidden(NS(status=403, reason="Forbidden"), "no")
            with patch.object(mod_commands, "BASE_DIR", root):
                with self.assertRaisesRegex(botmod.UsageError, "Discord refused to lift the timeout"):
                    await botmod.unmute.callback(ctx, target)
            self.assertEqual(list((root / "pending_moderation").iterdir()), [])

            target.timeout.side_effect = discord.HTTPException(NS(status=500, reason="Error"), "lost")
            with patch.object(mod_commands, "BASE_DIR", root):
                with self.assertRaisesRegex(botmod.UsageError, "couldn’t confirm the timeout removal"):
                    await botmod.unmute.callback(ctx, target)
            (intent,) = (root / "pending_moderation").glob("*.intent")
            # A restart replays only confirmed records, never an unconfirmed removal.
            dm.recover_actions(root)
            self.assertEqual(dm.cases.read(root, ctx.guild.id, target.id), [])

            def entry(before, after):
                return NS(
                    id=55, user=NS(id=ctx.guild.me.id), target=NS(id=target.id),
                    reason=f"x [Actualic:{intent.stem}]",
                    action=discord.AuditLogAction.member_update,
                    before=before, after=after,
                )

            timed = NS(timed_out_until=discord.utils.utcnow())
            current = []

            async def audit(**kwargs):
                yield current[0]

            guild = NS(
                id=ctx.guild.id,
                me=NS(id=ctx.guild.me.id, guild_permissions=NS(view_audit_log=True)),
                audit_logs=audit,
                fetch_member=AsyncMock(return_value=NS(guild_permissions=NS(administrator=True))),
            )
            # A new timeout, or an update without a timeout change, cannot confirm a removal.
            for candidate in (entry(NS(timed_out_until=None), timed), entry(NS(nick="a"), NS(nick="b"))):
                current[:] = [candidate]
                with self.assertRaisesRegex(botmod.UsageError, "does not confirm"):
                    await review(guild, 1, intent.stem, 55, root)
            current[:] = [entry(timed, NS(timed_out_until=None))]
            self.assertEqual((await review(guild, 1, intent.stem, 55, root))[1], None)
            (record,) = dm.cases.read(root, ctx.guild.id, target.id)
            self.assertEqual(record["action"], "unmute")
            self.assertEqual(record["reconciliation"]["audit_entry"], "55")

    def test_timeout_removal_entry_cannot_confirm_a_mute(self):
        from moderation.reconciliation import matches

        record = {"id": "a" * 32, "member": 4, "case": {"action": "mute"}}
        removal = NS(
            action=discord.AuditLogAction.member_update, target=NS(id=4), user=NS(id=3),
            reason="x [Actualic:" + "a" * 32 + "]",
            before=NS(timed_out_until=discord.utils.utcnow()), after=NS(timed_out_until=None),
        )
        self.assertFalse(matches(removal, record, 3))
        removal.before, removal.after = removal.after, removal.before
        self.assertTrue(matches(removal, record, 3))

    def test_recovery_sweeps_progress_past_persistent_failures(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            pending = root / "pending_moderation"
            pending.mkdir()
            # Three records that can never be replayed sort ahead of a valid one.
            stuck = [pending / f"{index:032x}.json" for index in range(3)]
            for path in stuck:
                path.write_text('{"id": "mismatch"}', encoding="utf-8")
            record = dm.action_record(
                guild_id=1, member=2, moderator=3, severity="low",
                action="warn", reason="Spam", counters=["warns"],
            )
            record["id"] = "f" * 32
            dm.write_file(pending / (record["id"] + ".json"), record)
            for _ in range(2):
                self.assertTrue(dm.recover_actions(root, limit=2))
            self.assertEqual(len(dm.cases.read(root, 1, 2)), 1)
            # Failing records stay queued rather than being dropped.
            self.assertTrue(all(path.exists() for path in stuck))
            self.assertEqual(len(list(pending.glob("*.json"))), 3)


class ListeningReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_review_replaces_edited_and_deleted_scrobbles_after_restart(
        self,
    ):
        import asyncio

        now = int(time.time())
        clock = now

        def track(title, stamp):
            return {
                "artist": "Artist",
                "name": title,
                "album": "Album",
                "date": {"uts": stamp},
            }

        older = track("older", now - 31 * 86400)
        original = track("original", now - 300)
        deleted = track("deleted", now - 120)
        data = [deleted, original, original, older]

        async def provider(method, **args):
            rows = [t for t in data if args["from"] < t["date"]["uts"] < args["to"]]
            return {
                "recenttracks": {
                    "@attr": {
                        "totalPages": 1 if rows else 0,
                        "page": 1,
                        "perPage": 100,
                        "total": len(rows),
                    },
                    "track": rows,
                }
            }

        with TemporaryDirectory() as folder:
            users = {"8": {"authenticated": True, "lastfm_username": "Tester"}}
            service = NS(
                root=Path(folder),
                request=AsyncMock(side_effect=provider),
                write_lock=asyncio.Lock(),
                users=lambda: users,
            )
            index = ListeningIndex(service)
            await index.participation(8, True)
            with patch("lastfm.listening.time.time", side_effect=lambda: clock):
                self.assertEqual(await index.sync(8), (4, False))
                await index.sync(8)
                data[:] = [track("edited", now - 300)] * 2
                clock += REVIEW_INTERVAL + 5
                valid = service.request.side_effect
                service.request.side_effect = None
                service.request.return_value = {
                    "recenttracks": {
                        "@attr": {
                            "totalPages": 1,
                            "page": 1,
                            "perPage": 100,
                            "total": 5,
                        },
                        "track": data,
                    }
                }
                from lastfm.lastfm_client import LastFmError

                with self.assertRaises(LastFmError):
                    await index.sync(8)
                self.assertEqual(index.totals("artist", "original", "track")[0][2], 2)
                service.request.side_effect = valid
                clock += 3601
                await index.sync(8)
                self.assertEqual(index.totals("artist", "original", "track")[0][2], 2)
                restarted = ListeningIndex(service)
                service.request.reset_mock()
                await restarted.sync(8)
                self.assertEqual(
                    sum(
                        call.kwargs["from"] < now - 300
                        for call in service.request.await_args_list
                    ),
                    1,
                )
                self.assertEqual(restarted.totals("artist", "edited", "track")[0][2], 2)
                self.assertFalse(restarted.totals("artist", "deleted", "track"))
                self.assertFalse(restarted.totals("artist", "original", "track"))
                self.assertEqual(restarted.totals("artist", "older", "track")[0][2], 1)
            await index.participation(8, False)
            with _connection(service.root) as db:
                self.assertFalse(db.execute("SELECT 1 FROM fm_review").fetchall())
