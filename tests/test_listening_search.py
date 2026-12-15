"""Searching and reviewing imported listening history."""
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from database.storage import _connection
from lastfm.lastfm_client import LastFmError
from lastfm.lastfm_features import install_lastfm_commands
from lastfm.listening import ListeningIndex, prepare
from lastfm.sync_checkpoints import REVIEW_INTERVAL
from lastfm.wrapped import summarize
from tests.fixtures import LastFmCase, TempFolderCase


class ListeningSearchTests(LastFmCase):
    async def test_discovery_date_search_uses_only_current_account_index(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.executemany(
                "INSERT INTO fm_participants(member,username,generation) VALUES(?,?,?)",
                [("1", "tester", "one"), ("2", "another", "two")],
            )
            db.executemany(
                "INSERT INTO fm_listens VALUES(?,?,?,?,?,?)",
                [("1", 400, "artist", "song", "", 2), ("2", 100, "artist", "song", "", 99)],
            )
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("dd").callback(self.ctx, artist="ARTIST")
            self.assertIn("<t:400:D> · <t:400:R>", self.ctx.send.call_args.kwargs["embed"].description)
            self.users["1"]["lastfm_username"] = "newaccount"
            self.ctx.clean_prefix = "?"
            with self.assertRaisesRegex(LastFmError, "opt into"):
                await bot.get_command("dd").callback(self.ctx, artist="artist")

    async def test_empty_partial_listening_index_explains_import(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.execute("INSERT INTO fm_participants(member,username,generation) VALUES('1','tester','one')")
        self.ctx.clean_prefix = "?"
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("discoveries").callback(self.ctx)
            self.assertIn("still importing", self.ctx.send.call_args.args[0])
            # Numbered milestones no longer wait for the import: they page through
            # Last.fm directly, where #N of T is page T-N+1 at one scrobble per page.
            calls = []

            async def history(method, **params):
                calls.append(params)
                return {"recenttracks": {"@attr": {"total": "1500"}, "track": [
                    {"@attr": {"nowplaying": "true"}, "name": "Now", "artist": {"#text": "Live"}},
                    {"name": "Thousandth", "artist": {"#text": "Some ARTIST"}, "date": {"uts": "900"}},
                ]}}

            self.request.side_effect = history
            self.service.artwork_colours.get = AsyncMock(return_value=None)
            await bot.get_command("milestone").callback(self.ctx, number="1000")
            embed = self.ctx.send.call_args.kwargs["embed"]
            self.assertEqual(embed.title, "1,000th scrobble")
            self.assertIn("### Thousandth\nby **Some ARTIST**", embed.description)
            self.assertIn("<t:900:D> · <t:900:R>", embed.description)
            self.assertIn("`#1,000` of `1,500`", embed.description)
            history_calls = [c for c in calls if "page" in c]  # Not the artwork lookup.
            self.assertEqual(history_calls[-1]["page"], 501)
            self.assertEqual(history_calls[-1]["limit"], 1)
            self.assertEqual({c["to"] for c in history_calls}, {history_calls[0]["to"]})
            self.ctx.send.call_args.kwargs["view"].stop()
            with self.assertRaisesRegex(LastFmError, "from 1 to 1,500"):
                await bot.get_command("milestone").callback(self.ctx, number="1501")

    async def test_numbered_milestones_count_duplicate_scrobbles_and_navigate(self):
        from database.storage import _connection
        from lastfm.listening import prepare

        with _connection(self.root) as db:
            prepare(db)
            db.execute("INSERT INTO fm_participants(member,username,generation) VALUES('1','tester','one')")
            db.executemany("INSERT INTO fm_listens VALUES(?,?,?,?,?,?)", [
                ("1", 10, "artist", "earliest", "", 2), ("1", 40, "artist", "next", "", 1),
                ("1", 20, "other", "other artist", "", 1),
            ])
        async with commands.Bot(command_prefix="?", intents=discord.Intents.none()) as bot:
            install_lastfm_commands(bot, self.service)
            await bot.get_command("artistmilestone").callback(self.ctx, artist="Artist | 2")
            reply = self.ctx.send.call_args.kwargs
            self.assertIn("earliest", reply["embed"].description)
            view = reply["view"]
            interaction = self.interaction()
            await view.next.callback(interaction)
            self.assertIn("next", interaction.edit_original_response.call_args.kwargs["embed"].description)
            self.assertTrue(view.next.disabled)
            view.stop()


def scrobble(title, stamp):
    return {"artist": "Artist", "name": title, "album": "Album", "date": {"uts": stamp}}


def history_page(rows, *, total=None, pages=1):
    """One page of recent tracks, as Last.fm sends it."""
    return {"recenttracks": {
        "@attr": {"totalPages": pages, "page": 1, "perPage": 100, "total": len(rows) if total is None else total},
        "track": rows,
    }}


class ListeningReviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_review_replaces_edited_and_deleted_scrobbles_after_restart(self):
        import asyncio

        now = int(time.time())
        clock = now
        original = scrobble("original", now - 300)
        data = [scrobble("deleted", now - 120), original, original, scrobble("older", now - 31 * 86400)]

        async def provider(method, **args):
            rows = [t for t in data if args["from"] < t["date"]["uts"] < args["to"]]
            return history_page(rows, pages=1 if rows else 0)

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
                data[:] = [scrobble("edited", now - 300)] * 2
                clock += REVIEW_INTERVAL + 5
                valid = service.request.side_effect
                service.request.side_effect = None
                # Five scrobbles are promised but two arrive, so nothing may be replaced.
                service.request.return_value = history_page(data, total=5)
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


class WrappedCountTests(TempFolderCase):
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
