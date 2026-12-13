from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import discord

from community.music_library import LIBRARY, add_favourite, record_play, save_queue
from core.command_ui import UsageError
from database import cases, data_manager
from database.ops_store import OpsStore, event
from database.storage import _connection, get_record, update_record
from lastfm.listening import prepare
from lastfm.wrapped import summarize
from moderation.reconciliation import review, review_incident, incident_detail
from security.doctor import lastfm_health, local_health
from community.privacy import erase_profile


class MajorReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    async def test_review_checks_evidence_and_is_idempotent(self):
        intent = data_manager.prepare_intent(
            self.root,
            guild_id=42,
            member=5,
            moderator=6,
            severity="med",
            action="kick",
            reason="fixture",
            counters=("kicks",),
        )
        entry = NS(
            id=123,
            user=NS(id=7),
            target=NS(id=5),
            reason=f"Fixture [Actualic:{intent.stem}]",
            action=discord.AuditLogAction.kick,
        )

        async def audit(**kwargs):
            self.assertEqual(kwargs["limit"], 1)
            yield entry

        actor = NS(guild_permissions=NS(administrator=False))
        guild = NS(
            id=42,
            me=NS(id=7, guild_permissions=NS(view_audit_log=True)),
            audit_logs=audit,
            fetch_member=AsyncMock(return_value=actor),
        )
        with self.assertRaisesRegex(UsageError, "Administrator"):
            await review(guild, 8, intent.stem, 123, self.root)
        actor.guild_permissions.administrator = True
        with patch.object(guild, "id", 43):
            with self.assertRaisesRegex(UsageError, "No pending"):
                await review(guild, 8, intent.stem, 123, self.root)
        entry.user.id = 99
        with self.assertRaisesRegex(UsageError, "does not confirm"):
            await review(guild, 8, intent.stem, 123, self.root)
        entry.user.id = 7
        self.assertEqual(await review(guild, 8, intent.stem, 123, self.root), (1, None))
        with self.assertRaisesRegex(UsageError, "No pending"):
            await review(guild, 8, intent.stem, 123, self.root)
        (record,) = cases.read(self.root, 42, 5)
        self.assertEqual(
            record["reconciliation"], {"audit_entry": "123", "reviewer": "8"}
        )

    async def test_incident_reviews_are_guild_scoped_and_resolution_is_once(self):
        store = OpsStore(self.root)
        await store.start()
        identifier = await store.write(
            lambda db: event(db, 42, "incident", 7, 5, {"event": "fixture"}, 90)
        )
        with self.assertRaisesRegex(UsageError, "unavailable"):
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

    def test_personal_export_allows_profile_fields_and_never_loads_sessions(self):
        from community.privacy import export_profile
        from database.storage import update_record

        update_record(self.root / "user_data.json", 1, lambda _: {
            "lastfm_username": "test", "verified": True, "secret": "secret-fixture",
        })
        update_record(self.root / ".lastfm_sessions.json", 1, lambda _: {"token": "session-fixture"})
        update_record(self.root / "passport.json", 1, lambda _: {"bio": "Hello", "private": True})
        data = export_profile(self.root, 1)
        self.assertEqual(data["lastfm_account"], {
            "lastfm_username": "test", "verified": True, "allow_linked_comparison": False,
        })
        self.assertEqual(data["passport"]["bio"], "Hello")
        self.assertIsNone(data["birthday"])
        self.assertNotIn("fixture", str(data))
        update_record(self.root / "birthdays.json", 1, lambda _: {"month": 3, "day": 14})
        self.assertEqual(export_profile(self.root, 1)["birthday"], {"day": 14, "month": 3})

    def test_music_library_is_private_bounded_and_history_is_opt_in(self):
        path = self.root / LIBRARY
        save_queue(path, 15, "mix", [("audio", "Track")])
        add_favourite(path, 15, ("audio", "Track"))
        add_favourite(path, 15, ("audio", "Track"))
        record_play(path, 15, "Untracked")
        self.assertIsNone(get_record(path, 16))
        self.assertNotIn("history", get_record(path, 15))
        self.assertEqual(len(get_record(path, 15)["favourites"]), 1)
        update_record(path, 15, lambda current: dict(current, keep_history=True))
        for play in range(22):
            record_play(path, 15, str(play))
        self.assertEqual(len(get_record(path, 15)["history"]), 20)
        with _connection(self.root) as db:
            db.execute("CREATE TABLE activity(member INTEGER)")
        erase_profile(self.root, 15)
        self.assertIsNone(get_record(path, 15))

    def test_worker_order_and_lastfm_success_in_same_second(self):
        from core import metrics
        from security.doctor import worker_health

        with patch.object(metrics, "time_ns", return_value=2_000_000_000_000):
            metrics.event("lastfm_error")
            metrics.event("lastfm_success")
            metrics.event("starboard_retries_success")
            metrics.event("starboard_retries_error")
        report = metrics.snapshot()
        self.assertIn("Healthy", lastfm_health(True, report, 2000))
        starboard = NS(is_running=lambda: True)
        self.assertIn(
            "Degraded", worker_health(NS(starboard_retries=starboard), report, 2000)
        )
        self.assertIn(
            "Stale", worker_health(NS(starboard_retries=starboard), report, 3000)
        )

    def test_doctor_distinguishes_stale_success_and_recent_failure(self):
        recent = {"last_seen": {"lastfm_success": 1000, "lastfm_429": 1002}}
        self.assertIn("Degraded", lastfm_health(True, recent, 1003))
        self.assertIn("<t:1000:R>", lastfm_health(True, recent, 1003))
        self.assertIn("Unverified", lastfm_health(True, recent, 3000))
        recent["last_seen"]["lastfm_success"] = 1004
        self.assertIn("Healthy", lastfm_health(True, recent, 1005))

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
                ctx.send.await_args.args, ("Sent the incident timeline by DM.",)
            )

    def test_doctor_report_summarises_severity_and_backup_timestamps(self):
        from core import theme
        from security.doctor import report

        sections = (
            ("Server setup", (("Moderation", "Healthy · Details"), ("Tickets", "Off"))),
            (
                "Services",
                (
                    ("Database", "Healthy · Last verified <t:200:R>."),
                    ("Backups", "Present · Newest copy <t:100:R>."),
                ),
            ),
        )
        summary = report(".", sections)
        self.assertEqual(summary.colour.value, theme.SUCCESS)
        self.assertIn("All checked systems ready", summary.description)
        self.assertIn(".setup", summary.description)
        self.assertEqual(summary.fields[0].value, "🟢 **Moderation**")
        self.assertIn("<t:200:R>", summary.fields[1].value)
        self.assertIn("<t:100:R>", summary.fields[1].value)
        details = report(".", sections, detailed=True)
        self.assertIn("**Tickets** · Off", details.fields[0].value)
        self.assertIn("Details", details.fields[0].value)
        warning = report(
            ".", (("Services", (("Last.fm", "Degraded · Try again later"),)),)
        )
        self.assertEqual(warning.colour.value, theme.WARNING)
        self.assertIn("Needs attention", warning.description)
        failed = report(
            ".", (("Services", (("Database", "Unavailable · Check the backup"),)),)
        )
        self.assertEqual(failed.colour.value, theme.CRITICAL)
        self.assertIn("Critical issue", failed.description)

    def test_doctor_uses_newest_backup_age(self):
        import os
        from time import time

        folder = self.root / "actualic_backups"
        folder.mkdir(exist_ok=True)
        for name, age in (
            ("actualic-2026-01-01.sqlite3", 200000),
            ("manual-example.sqlite3", 300),
        ):
            copy = folder / name
            copy.touch()
            stamp = int(time()) - age
            os.utime(copy, (stamp, stamp))
        self.assertEqual(
            local_health(self.root)[1], f"Present · Newest copy <t:{stamp}:R>."
        )

    async def test_doctor_controls_keep_details_private_and_recheck_permissions(self):
        from discord.ext import commands
        from security.doctor import install

        with _connection(self.root):
            pass
        user = NS(
            id=42,
            guild_permissions=discord.Permissions(manage_guild=True),
            send=AsyncMock(),
        )
        guild = NS(
            id=1,
            me=NS(guild_permissions=discord.Permissions.all()),
            get_channel=lambda _: None,
            get_member=lambda _: user,
            fetch_member=AsyncMock(return_value=user),
        )
        async with commands.Bot(
            command_prefix=".", intents=discord.Intents.none()
        ) as bot:
            bot.get_guild = lambda _: guild
            bot.community = NS(config=lambda _: {}, enabled=lambda *_: False)
            bot.protection = NS(config=lambda _: {})
            install(bot, self.root, NS(api_key=None))
            ctx = NS(author=user, guild=guild, clean_prefix=".", send=AsyncMock())
            await bot.get_command("doctor").callback(ctx)
            view = user.send.await_args.kwargs["view"]
            self.assertIn("by DM", ctx.send.await_args.args[0])
            stranger = NS(user=NS(id=43), response=NS(send_message=AsyncMock()))
            self.assertFalse(await view.interaction_check(stranger))
            interaction = NS(
                user=user,
                response=NS(defer=AsyncMock()),
                edit_original_response=AsyncMock(),
                followup=NS(send=AsyncMock()),
            )
            self.assertTrue(await view.interaction_check(interaction))
            await view.details.callback(interaction)
            interaction.response.defer.assert_awaited_once()
            self.assertIn(
                "Details",
                interaction.edit_original_response.await_args.kwargs["embed"].title,
            )
            self.assertEqual(view.details.label, "Summary")
            user.guild_permissions = discord.Permissions.none()
            view.next_refresh = 0
            interaction.edit_original_response.reset_mock()
            await view.refresh.callback(interaction)
            interaction.edit_original_response.assert_not_awaited()
            self.assertIn("Manage Server", interaction.followup.send.await_args.args[0])
            view.stop()

    def test_doctor_does_not_create_a_missing_database(self):
        database, backup = local_health(self.root)
        self.assertIn("Unavailable", database)
        self.assertIn("Degraded", backup)
        self.assertFalse((self.root / "actualic.sqlite3").exists())
        with _connection(self.root):
            pass
        self.assertIn("Healthy", local_health(self.root)[0])

    def test_wrapped_counts_duplicate_plays_only_for_participant(self):
        with _connection(self.root) as db:
            prepare(db)
            db.execute(
                "INSERT INTO fm_participants VALUES('3','listener',200,200,0,'epoch')"
            )
            db.execute("INSERT INTO fm_reconciled VALUES('3','epoch')")
            db.executemany(
                "INSERT INTO fm_listens VALUES(?,?,?,?,?,?)",
                [
                    ("3", 150, "Artist", "Song", "Album", 2),
                    ("3", 180, "Artist", "Song", "Album", 1),
                    ("4", 150, "Other", "Song", "Album", 50),
                ],
            )
        row, charts, _, total, discoveries, buckets = summarize(self.root, 3, 100, 200)
        self.assertEqual(row[0], "epoch")
        self.assertEqual(charts[0], [("Artist", 3)])
        self.assertEqual((total, discoveries), (3, ["Artist"]))
        self.assertEqual(sum(count for _, count in buckets), 3)
        self.assertIsNone(summarize(self.root, 4, 100, 200))
