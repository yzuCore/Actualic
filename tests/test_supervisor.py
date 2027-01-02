import asyncio
import logging
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import os
import signal
from threading import Event, get_ident
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import tasks

from core import metrics, supervisor
from management.monitor import SafeEvents, online
from tests.fixtures import TempFolderCase


def said(name, message, *args, error=None):
    info = (type(error), error, None) if error else None
    return SafeEvents().format(logging.LogRecord(name, logging.WARNING, "", 0, message, args, info))


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.now, self.runs, self.broken = 1000.0, 0, True

        @tasks.loop(seconds=3600)
        async def fragile():
            self.runs += 1
            if self.broken:
                raise ValueError("a private detail")

        @fragile.error
        async def quiet(_):
            pass

        self.job = fragile
        self.bot = NS(fragile=fragile, cogs={})
        self.supervisor = supervisor.Supervisor(self.bot, clock=lambda: self.now)
        self.addCleanup(fragile.cancel)

    async def settle(self):
        for _ in range(5):
            await asyncio.sleep(0)

    async def test_a_job_that_failed_is_started_again_later(self):
        self.job.start()
        await self.settle()
        with self.assertLogs("actualic.supervisor") as logs:
            self.supervisor.check()
            self.assertEqual(self.supervisor.report()["down"], {"tests.test_supervisor.fragile": "ValueError"})
            self.broken = False
            self.now += 31
            self.supervisor.check()
            await self.settle()
        self.assertEqual((self.runs, self.job.is_running()), (2, True))
        self.assertEqual(self.supervisor.report(), {"down": {}, "restarts": 1})
        self.assertNotIn("private", "".join(logs.output))

    async def test_a_job_that_keeps_failing_is_tried_less_often(self):
        self.job.start()
        with self.assertLogs("actualic.supervisor"):
            for _ in range(40):
                await self.settle()
                self.supervisor.check()
                self.now += 31
        self.assertEqual(self.runs, 4)

    async def test_a_job_that_was_stopped_on_purpose_stays_stopped(self):
        self.broken = False
        self.job.start()
        await self.settle()
        self.job.cancel()
        await self.settle()
        self.supervisor.check()
        self.assertEqual((self.job.is_running(), self.supervisor.report()["down"]), (False, {}))

    async def test_a_finished_lastfm_import_is_started_again(self):
        worker = asyncio.get_running_loop().create_future()
        worker.set_exception(ValueError())
        worker.exception()
        self.bot.lastfm_service = NS(sync_worker=worker, start_sync_worker=Mock())
        with self.assertLogs("actualic.supervisor"):
            self.supervisor.check()
        self.bot.lastfm_service.start_sync_worker.assert_called_once_with()

    async def test_a_stopped_phishing_edit_check_is_started_again(self):
        async def broken():
            raise SystemError

        worker = asyncio.create_task(broken())
        await asyncio.wait([worker])
        cog = NS(edit_worker=worker, start_edit_worker=Mock())
        self.bot.cogs = {"Staff": cog, "Other": NS()}
        with self.assertLogs("actualic.supervisor") as logs:
            self.supervisor.check()
        cog.start_edit_worker.assert_called_once_with()
        self.assertIn("security.edit_worker", logs.output[0])
        cog.edit_worker = asyncio.create_task(asyncio.sleep(60))
        cog.edit_worker.cancel()
        await asyncio.wait([cog.edit_worker])
        self.now += 31
        self.supervisor.check()
        cog.start_edit_worker.assert_called_once_with()


class WatchdogTests(unittest.TestCase):
    def dog(self, answers):
        calls = iter(answers)
        loop = NS(call_soon_threadsafe=lambda reply: next(calls) and reply())
        self.ended = Mock()
        dog = supervisor.Watchdog(loop, stop_process=self.ended)
        dog.ask()
        return dog

    def test_a_freeze_is_reported_once_with_the_place_and_then_the_recovery(self):
        dog = self.dog([False, True, True])
        with self.assertLogs("actualic.supervisor") as logs:
            for _ in range(10):
                dog.step()
            dog.answered.set()
            dog.step()
        self.assertEqual(len(logs.output), 2)
        self.assertRegex(logs.output[0], r"Not responding for 15 seconds, at (core|tests)/\w+\.py line \d+ in \w+")
        self.assertIn("Responding again after 50 seconds", logs.output[1])
        self.ended.assert_not_called()

    def test_only_a_freeze_of_three_minutes_ends_the_process(self):
        dog = self.dog([False])
        with self.assertLogs("actualic.supervisor"):
            for _ in range(35):
                dog.step()
            self.ended.assert_not_called()
            dog.step()
        self.ended.assert_called_once_with()

    def test_the_watchdog_notices_a_real_blocked_loop(self):
        async def freeze():
            dog = supervisor.Watchdog(asyncio.get_running_loop(), every=0.02).start()
            await asyncio.sleep(0.05)
            Event().wait(0.3)
            await asyncio.sleep(0.05)
            dog.stop()

        with self.assertLogs("actualic.supervisor") as logs:
            asyncio.run(freeze())
        self.assertIn("in freeze", logs.output[0])
        self.assertIn("Responding again", logs.output[1])

    def test_the_place_is_the_bots_own_line_not_a_library_one(self):
        with ThreadPoolExecutor(1) as other:
            self.assertIn("test_supervisor.py line", other.submit(supervisor.where, get_ident()).result())
        self.assertEqual(supervisor.where(-1), "an unknown place")


class LogTests(unittest.TestCase):
    def test_lost_connections_are_logged_with_a_reason_and_no_private_detail(self):
        closed = discord.ConnectionClosed(NS(close_code=1006), shard_id=None, code=1006)
        self.assertTrue(said("discord.client", "Attempting a reconnect in %.2fs", 2.0, error=closed)
                        .endswith("Connection lost: ConnectionClosed 1006"))
        self.assertTrue(said("discord.gateway", "Shard ID %s heartbeat blocked for more than %s seconds.", None, 20)
                        .endswith("Discord heartbeat blocked for 20 seconds"))
        resumed = said("discord.gateway", "Shard ID %s has successfully RESUMED session %s.", None, "session-secret")
        self.assertNotIn("session-secret", resumed)
        self.assertTrue(said("discord.http", "Something else %s", "detail").endswith("Discord event"))

    def test_a_failed_button_says_where_it_broke_and_nothing_else(self):
        try:
            raise ValueError("a member's private words")
        except ValueError as error:
            line = said("discord.ui.view", "Ignoring exception in view %r for item %r", "view", "item", error=error)
        self.assertRegex(line, r"Something failed at test_supervisor\.py line \d+ \(ValueError\)$")
        self.assertNotIn("private words", line)

    def test_supervisor_lines_only_hold_names_from_the_code(self):
        self.assertTrue(said("actualic.supervisor", supervisor.JOB_STOPPED, "core.x.sweep", "ValueError")
                        .endswith("Background job stopped: core.x.sweep (ValueError)"))
        for message, args in ((supervisor.JOB_RESTARTED, ("https://private.example",)), ("Free text %s", ("x",))):
            self.assertNotIn(args[0] + "\n", said("actualic.supervisor", message, *args) + "\n")

    def test_lines_reach_the_file_in_order_and_already_cleaned(self):
        from management import monitor

        with patch.object(monitor, "LOG", self.path), patch.object(monitor.atexit, "register"):
            root, before = logging.getLogger(), list(logging.getLogger().handlers)
            level = root.level
            writer = monitor.start_logging()
            try:
                logging.getLogger("actualic.lifecycle").info("Connected")
                logging.getLogger("community.x").warning("secret %s", "words")
            finally:
                writer.stop()
                for handler in set(root.handlers) - set(before):
                    root.removeHandler(handler)
                root.setLevel(level)
                for handler in writer.handlers:
                    handler.close()
        lines = self.path.read_text("utf-8").splitlines()
        self.assertTrue(lines[0].endswith("INFO Connected"))
        self.assertTrue(lines[1].endswith("WARNING Community warning (details withheld)"))

    def setUp(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "console.log"


class MetricsTests(unittest.TestCase):
    def test_recent_timings_forget_an_old_spike(self):
        with (patch.dict(metrics._TIMINGS, sqlite=deque(maxlen=256)), patch.dict(metrics._RECENT, clear=True),
              patch.object(metrics, "monotonic") as clock):
            clock.return_value = 1000.0
            metrics.observe("sqlite", 36.5)
            clock.return_value = 2000.0
            self.assertNotIn("recent_p95_ms", metrics.snapshot()["sqlite"])
            metrics.observe("sqlite", 0.004)
            found = metrics.snapshot()["sqlite"]
        self.assertEqual((found["max_ms"], found["recent_max_ms"], found["recent_p95_ms"]), (36500.0, 4.0, 4.0))

    def test_a_dropped_connection_is_not_reported_as_online(self):
        bot = NS(is_ready=lambda: True, is_closed=lambda: False, latency=0.1)
        self.assertTrue(online(bot))
        bot.latency = float("inf")
        self.assertFalse(online(bot))


class ClosingTests(TempFolderCase):
    def client(self):
        import bot as botmod

        client = botmod.ActualicBot(command_prefix=".", intents=discord.Intents.none())
        client.update_announcer = None
        return client

    async def test_one_failing_step_does_not_stop_the_others(self):
        client = self.client()
        client.dashboard_runner = NS(cleanup=AsyncMock(side_effect=RuntimeError("private")))
        client.audio = NS(close=AsyncMock())
        with self.assertLogs("actualic.supervisor") as logs:
            await client.close()
        self.assertTrue(client.is_closed())
        client.audio.close.assert_awaited_once()
        self.assertNotIn("private", "".join(logs.output))

    async def test_a_step_that_hangs_is_left_behind(self):
        with self.assertLogs("actualic.supervisor"):
            await supervisor.finish(asyncio.sleep(60), 0.01)

    async def test_a_job_can_save_its_work_while_the_bot_stops(self):
        client, saved = self.client(), []

        @tasks.loop(seconds=60)
        async def holding():
            pass

        @holding.after_loop
        async def save():
            await asyncio.sleep(0.02)
            saved.append(holding.is_being_cancelled())

        client.holding = holding
        holding.start()
        await asyncio.sleep(0.01)
        await client.close()
        self.assertEqual(saved, [True])

    @unittest.skipIf(os.name == "nt", "Windows has no stop signal")
    async def test_the_services_stop_signal_closes_the_bot_properly(self):
        from management.monitor import close_on_stop_signal

        client, logger = self.client(), Mock()
        close_on_stop_signal(client, logger)
        self.addCleanup(asyncio.get_running_loop().remove_signal_handler, signal.SIGTERM)
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.sleep(0.05)
        await asyncio.wait_for(client.stopping, 10)
        self.assertTrue(client.is_closed())
        logger.info.assert_called_once_with("Stopping")

    async def test_slash_commands_are_synced_again_after_an_outage(self):
        client = self.client()
        down = discord.HTTPException(NS(status=503, reason="Unavailable"), "fixture")
        with patch.object(client.tree, "sync", AsyncMock(side_effect=[down, down, [NS(name="fm")]])) as sync, patch("builtins.print"):
            self.assertFalse(await client.sync_slash_commands())
            await client.keep_syncing(waits=(0,))
        self.assertEqual((sync.await_count, client.release_synced_slash), (3, {"fm"}))
        await client.close()


class NodeRecoveryTests(unittest.IsolatedAsyncioTestCase):
    def player(self):
        import lavalink

        from community.music_voice import search_player_type

        players = {}
        client = NS(player_manager=players, _dispatch_event=Mock())
        node = NS(manager=NS(client=client), update_player=AsyncMock(), destroy_player=AsyncMock())
        player = players[100] = search_player_type(lavalink)(100, node)
        return players, node, player

    async def test_a_player_that_cannot_be_restored_does_not_raise(self):
        from lavalink.errors import ClientError

        _, node, player = self.player()
        player.current = NS(track="encoded", uri="https://soundcloud.com/a/b")
        node.update_player.side_effect = ClientError()
        with self.assertLogs("community.music", level="WARNING"):
            await player.change_node(node)
        self.assertIn("restarted", player.fetch("last_problem"))

    async def test_a_waiting_queue_starts_once_the_node_is_back(self):
        _, node, player = self.player()
        player.queue.append(object())
        with patch.object(type(player), "play", AsyncMock()) as play:
            await player.change_node(node)
        play.assert_awaited_once_with(None)

    async def test_a_player_that_left_voice_is_not_brought_back(self):
        players, node, player = self.player()
        players.clear()
        await player.change_node(node)
        node.destroy_player.assert_not_awaited()
        node.update_player.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
