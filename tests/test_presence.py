"""The status line: idle, with lines that take turns and only say what's true."""

import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from core import presence
from database.storage import _connection
from lastfm.listening import ListeningIndex, prepare


class PresenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.citrus = NS(scripts={"hug": object()})
        listed = [NS(hidden=False, parents=[]) for _ in range(1200)]
        self.bot = NS(change_presence=AsyncMock(), is_ready=lambda: True, latency=0.0416, guilds=[1, 2, 3, 4, 5],
                      get_cog=lambda name: self.citrus if name == "Citrus" else None,
                      walk_commands=lambda: iter([*listed, NS(hidden=True, parents=[]),
                                                  NS(hidden=False, parents=[NS(hidden=True)])]))
        self.plays = Mock(return_value=12345)
        self.bot.lastfm_service = NS(index=NS(plays_since=self.plays))
        self.cog = presence.Presence(self.bot)

    def shown(self):
        return [(call.kwargs["status"], call.kwargs["activity"].name) for call in self.bot.change_presence.await_args_list]

    async def turns(self, count):
        await self.cog.show()
        with patch.object(self.cog.rotate, "_current_loop", 1):
            for _ in range(count - 1):
                await self.cog.rotate.coro(self.cog)
        return [name for _, name in self.shown()]

    async def test_it_stays_idle_and_shows_every_line_in_turn(self):
        names = await self.turns(8)
        self.assertEqual({status for status, _ in self.shown()}, {discord.Status.idle})
        self.assertEqual(names, [
            "🔗 actualic.net", "🎵 scrobbles today: 12,345", "🍊 powered by citrus", "👁️ the machine is watching", "⚡ latency: 42 ms",
            "🧩 1,200 commands available", "🌐 serving 5 servers", "🔗 actualic.net"])
        self.assertEqual(self.cog.rotate.minutes, 3)
        since = self.plays.call_args.args[0]
        self.assertEqual(since % 86400, 0)
        self.assertLess(time.time() - since, 86401)

    async def test_lines_that_would_be_wrong_are_skipped(self):
        self.citrus, self.bot.latency, self.bot.guilds = None, float("nan"), []
        self.plays.side_effect = sqlite3.OperationalError("locked")
        self.assertEqual(await self.turns(4), [
            "🔗 actualic.net", "👁️ the machine is watching", "🧩 1,200 commands available", "🔗 actualic.net"])

    def test_scrobbles_need_two_people_and_leave_out_older_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            index = ListeningIndex(NS(root=Path(directory)))

            def add(member, stamp, copies):
                with _connection(index.service.root) as db:
                    prepare(db)
                    db.execute("INSERT OR IGNORE INTO fm_participants(member,username,generation) VALUES (?,?,'g')",
                               (member, f"user{member}"))
                    db.execute("INSERT INTO fm_listens VALUES (?,?,'a','t','',?)", (member, stamp, copies))

            self.assertIsNone(index.plays_since(100))
            add("1", 100, 2)
            add("1", 150, 1)
            add("2", 99, 9)
            self.assertIsNone(index.plays_since(100))
            add("2", 101, 4)
            self.assertEqual(index.plays_since(100), 7)

    def test_one_server_is_not_called_one_servers(self):
        self.bot.guilds = [1]
        self.assertEqual(presence.servers(self.bot), "🌐 serving 1 server")

    async def test_a_reconnect_shows_the_line_again_and_starts_one_loop(self):
        with patch.object(self.cog.rotate, "start") as start, patch.object(
                self.cog.rotate, "is_running", Mock(side_effect=[False, True])):
            await self.cog.on_ready()
            await self.cog.on_ready()
        start.assert_called_once()
        self.assertEqual(len(self.shown()), 2)

    async def test_a_lost_connection_is_left_for_the_next_turn(self):
        self.bot.change_presence.side_effect = ConnectionResetError
        await self.cog.show()


if __name__ == "__main__":
    unittest.main()
