"""Voting to skip a track."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

from community import music
from community.music import Voice
from community.player_controls import queue_matches, skip_listeners, vote_bar, votes_needed
from community.settings import Community
from core.command_ui import UsageError
from tests.support import Guild


def person(uid, deaf=False, bot=False):
    return NS(id=uid, bot=bot, voice=NS(self_deaf=deaf, deaf=False), guild_permissions=discord.Permissions())


class VoteHelperTests(unittest.TestCase):
    def test_only_people_who_can_hear_count(self):
        channel = NS(members=[person(1), person(2, deaf=True), person(3, bot=True), person(4)])
        self.assertEqual(skip_listeners(channel), {1, 4})

    def test_votes_needed_rounds_up_and_never_zero(self):
        self.assertEqual(votes_needed({1, 2, 3}, 50), 2)
        self.assertEqual(votes_needed({1, 2, 3, 4}, 50), 2)
        self.assertEqual(votes_needed({1, 2, 3}, 100), 3)
        self.assertEqual(votes_needed(set(), 50), 1)
        self.assertEqual(vote_bar(1, 3), "▰▱▱")

    def test_queue_search_matches_every_word_and_keeps_positions(self):
        queue = [NS(title="Hysteria", author="Muse"), NS(title="Creep", author="Radiohead"),
                 NS(title="Uprising", author="MUSE live")]
        self.assertEqual([p for p, _ in queue_matches(queue, "muse")], [1, 3])
        self.assertEqual([p for p, _ in queue_matches(queue, "muse live")], [3])
        self.assertEqual(queue_matches(queue, "abba"), [])


class VoteSkipCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.svc = Community(Path(tmp.name))
        self.guild = Guild()
        self.bot = commands.Bot(command_prefix="?", intents=discord.Intents.all())
        self.bot.community = self.svc
        self.addAsyncCleanup(self.bot.close)
        music.install(self.bot)
        self.svc.change(self.guild.id, modules={"music": True})
        self.people = {uid: person(uid) for uid in (1, 2, 3)}
        self.channel = Mock(spec=discord.VoiceChannel)
        self.channel.guild = self.guild
        self.channel.members = list(self.people.values())
        for member in self.people.values():
            member.voice.channel = self.channel
        vc = Mock(spec=Voice)
        vc.channel = self.channel
        self.guild.voice_client = vc
        self.track = NS(title="Song", requester=99)
        self.player = Mock(queue=[], current=self.track, _next=None, loop=0, skip=AsyncMock())
        self.bot.audio = Mock()
        self.bot.audio.player_manager.get.return_value = self.player
        self.command = self.bot.get_command("voteskip").callback

    def ctx(self, uid):
        return NS(guild=self.guild, author=self.people[uid], clean_prefix="?", send=AsyncMock())

    async def vote(self, uid):
        ctx = self.ctx(uid)
        await self.command(ctx)
        return ctx.send.await_args.kwargs["embed"]

    async def test_majority_skips_and_repeat_votes_count_once(self):
        first = await self.vote(1)
        self.assertIn("1/2", str(first.to_dict()))
        await self.vote(1)
        self.player.skip.assert_not_awaited()
        done = await self.vote(2)
        self.player.skip.assert_awaited_once()
        self.assertIn("2 of 3 listeners voted", done.description)

    async def test_a_new_track_resets_the_vote(self):
        await self.vote(1)
        self.player.current = NS(title="Next", requester=99)
        embed = await self.vote(2)
        self.assertIn("1/2", str(embed.to_dict()))
        self.player.skip.assert_not_awaited()

    async def test_votes_from_members_who_left_drop_out(self):
        self.svc.change(self.guild.id, music_vote_quorum=100)
        await self.vote(1)
        self.channel.members = [self.people[2], self.people[3]]
        embed = await self.vote(2)
        self.assertIn("1/2", str(embed.to_dict()))  # member 1's vote went with them
        self.player.skip.assert_not_awaited()

    async def test_whoever_queued_it_can_skip_alone(self):
        self.player.current = NS(title="Mine", requester=3)
        embed = await self.vote(3)
        self.player.skip.assert_awaited_once()
        self.assertIn("You queued it", embed.description)

    async def test_deafened_members_and_idle_player_are_refused(self):
        self.people[1].voice.self_deaf = True
        with self.assertRaisesRegex(UsageError, "Undeafen"):
            await self.command(self.ctx(1))
        self.people[1].voice.self_deaf = False
        self.player.current = None
        with self.assertRaisesRegex(UsageError, "Nothing is playing"):
            await self.command(self.ctx(1))

    async def test_queue_search_lists_positions_and_next_steps(self):
        self.bot.audio.node_manager.available_nodes = [object()]
        self.bot.audio.player_manager.create.return_value = self.player
        self.player.queue = [NS(title="Creep", author="Radiohead", duration=1000, uri="a", requester=1),
                             NS(title="Hysteria", author="Muse", duration=1000, uri="b", requester=1)]
        ctx = self.ctx(1)
        await self.bot.get_command("music").callback(ctx, "queue", query="muse")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertIn("2.", embed.description)
        self.assertNotIn("Creep", embed.description)
        self.assertIn("movequeue 2 1", embed.fields[0].value)

    async def test_quorum_needs_manage_server_and_is_bounded(self):
        with self.assertRaises(commands.MissingPermissions):
            await self.command(self.ctx(1), "quorum", "75")
        self.people[1].guild_permissions = discord.Permissions(manage_guild=True)
        with self.assertRaisesRegex(UsageError, "25 to 100"):
            await self.command(self.ctx(1), "quorum", "10")
        await self.command(self.ctx(1), "quorum", "100")
        self.assertEqual(self.svc.config(self.guild.id)["music_vote_quorum"], 100)
        embed = await self.vote(2)
        self.assertIn("1/3", str(embed.to_dict()))


if __name__ == "__main__":
    unittest.main()
