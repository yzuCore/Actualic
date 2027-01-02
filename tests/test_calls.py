import asyncio
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from community import calls
from core.command_ui import BriefUsageError, UsageError


class CallCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.configs, self.modules, self.words = {}, {"calls"}, {}
        community = NS(config=lambda guild: self.configs.get(guild, {}), enabled=lambda guild, module: module in self.modules,
                       guild_prefix=lambda guild: ".", state=NS(mutate=self.mutate))
        self.protection = NS(staff_channel=Mock(return_value=object()), alert=AsyncMock())
        self.bot = NS(community=community, protection=self.protection, get_prefix=AsyncMock(return_value=["."]),
                      get_cog=lambda name: NS(config=lambda guild: self.words.get(guild, {})))
        self.cog = calls.Calls(self.bot)
        self.count = 0

    async def asyncTearDown(self):
        await self.cog.cog_unload()

    def mutate(self, guild, commit):
        self.configs[guild] = commit(self.configs.get(guild))

    def channel(self, guild_id, **settings):
        channel = Mock(spec=discord.TextChannel, id=guild_id * 10, mention=f"<#{guild_id * 10}>")
        channel.guild = NS(id=guild_id, me=NS(id=7), get_channel=lambda wanted: channel if wanted == channel.id else None)
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = NS(view_channel=True, send_messages=True, embed_links=True)
        channel.send = AsyncMock(side_effect=lambda *a, **k: NS(delete=AsyncMock()))
        self.configs[guild_id] = {"calls": {"channel": channel.id, **settings}}
        return channel

    def ctx(self, channel):
        return NS(guild=channel.guild, channel=channel, author=NS(id=11, mention="<@11>"), clean_prefix=".", send=AsyncMock())

    async def connected(self, first=None, second=None):
        self.one, self.two = self.channel(1, **(first or {})), self.channel(2, **(second or {}))
        await self.cog.dial(self.one, ".")
        await self.cog.dial(self.two, ".")
        for channel in (self.one, self.two):
            channel.send.reset_mock()

    async def say(self, text, channel=None, name="Sam", **values):
        self.count += 1
        channel = channel or self.one
        message = NS(**{**dict(id=self.count, guild=channel.guild, channel=channel, content=text, clean_content=text, webhook_id=None,
                               author=NS(id=11, display_name=name), type=discord.MessageType.default, add_reaction=AsyncMock()), **values})
        self.cog.hear(message)
        for _ in range(8):
            await asyncio.sleep(0)
        return message

    def said(self, channel=None):
        return [call.args[0] for call in (channel or self.two).send.await_args_list if call.args]

    @staticmethod
    def notices(channel):
        return " ".join(call.kwargs["embed"].description for call in channel.send.await_args_list if "embed" in call.kwargs)


class ConnectingTests(CallCase):
    async def test_two_waiting_servers_are_joined_and_told_what_is_shared(self):
        one, two = self.channel(1), self.channel(2)
        await self.cog.dial(one, ".")
        self.assertIn("Ringing", self.notices(one))
        await self.cog.dial(two, ".")
        for channel in (one, two):
            self.assertIn("goes to another server with your name", self.notices(channel))
        self.assertIs(self.cog.lines[1].other, self.cog.lines[2])

    async def test_a_third_server_waits_instead_of_joining_a_call(self):
        await self.connected()
        await self.cog.dial(self.channel(3), ".")
        self.assertIsNone(self.cog.lines[3].other)

    async def test_avoided_servers_are_never_joined_from_either_side(self):
        for first, second in (({"avoid": [2]}, {}), ({}, {"avoid": [1]})):
            with self.subTest(first=first):
                self.cog.lines.clear()
                await self.connected(first, second)
                self.assertIsNone(self.cog.lines[2].other)

    async def test_someone_new_is_chosen_before_the_last_server(self):
        self.cog.last[3] = 1
        for guild in (1, 2):
            channel = self.channel(guild)
            self.cog.lines[guild] = calls.Line(channel)
        await self.cog.dial(self.channel(3), ".")
        self.assertEqual(self.cog.lines[3].other.guild.id, 2)

    async def test_calls_need_the_module_and_the_chosen_channel(self):
        channel = self.channel(1)
        self.cog.check(self.ctx(channel))
        other = self.channel(1)
        other.id = 99
        self.configs[1]["calls"]["channel"] = channel.id
        with self.assertRaises(BriefUsageError):
            self.cog.check(NS(guild=channel.guild, channel=other, clean_prefix="."))
        channel.is_nsfw.return_value = True
        with self.assertRaises(BriefUsageError):
            self.cog.check(self.ctx(channel))
        channel.is_nsfw.return_value = False
        self.modules.clear()
        with self.assertRaises(BriefUsageError):
            self.cog.check(self.ctx(channel))

    async def test_calls_end_when_nobody_answers_or_talks(self):
        one = self.channel(1)
        await self.cog.dial(one, ".")
        await self.cog.tidy(time.monotonic() + calls.RINGING + 1)
        self.assertIn("Nobody picked up", self.notices(one))
        await self.connected()
        await self.cog.tidy(time.monotonic() + calls.QUIET - 5)
        self.assertEqual(len(self.cog.lines), 2)
        await self.cog.tidy(time.monotonic() + calls.QUIET + 1)
        self.assertFalse(self.cog.lines)

    async def test_hanging_up_tells_both_sides_and_stops_messages(self):
        await self.connected()
        await self.cog.hangup.callback(self.cog, self.ctx(self.one))
        self.assertIn("Hung up", self.notices(self.one))
        self.assertIn("They hung up", self.notices(self.two))
        await self.say("still there?")
        self.assertEqual(self.said(), [])


class PassingOnTests(CallCase):
    async def test_messages_go_both_ways_without_pinging_anyone(self):
        await self.connected()
        await self.say("hello @everyone")
        await self.say("hi back", self.two, name="Al*ex")
        self.assertEqual(self.said(), ["📞 **Sam**: hello @\u200beveryone"])
        self.assertEqual(self.said(self.one), ["📞 **Al\\*ex**: hi back"])
        options = self.two.send.await_args.kwargs
        self.assertFalse(options["allowed_mentions"].everyone or options["allowed_mentions"].users)
        self.assertTrue(options["suppress_embeds"])

    async def test_commands_private_notes_and_other_channels_stay_here(self):
        await self.connected()
        await self.say(".hangup")
        await self.say("// just for us")
        await self.say("webhook", webhook_id=5)
        await self.say("elsewhere", channel=NS(id=55, guild=self.one.guild))
        await self.say("... what")
        self.assertEqual(self.said(), ["📞 **Sam**: ... what"])

    async def test_either_servers_blocked_words_stop_a_message(self):
        for first, second in (({"words": [".gg/48ms2k1l"], "links": True}, {"links": True}),
                              ({"links": True}, {"words": [".gg/48ms2k1l"], "links": True})):
            with self.subTest(first=first):
                self.cog.lines.clear()
                await self.connected(first, second)
                for text in ("join discord.gg/48MS2k1l", "discord . gg / 48ms2k1l", "discord.gg/48\u200bms**2k1l**"):
                    message = await self.say(text)
                    message.add_reaction.assert_awaited_with("🚫")
                    self.cog.lines[1].reacted = 0
                await self.say("discord.gg/friendly")
                self.assertEqual(self.said(), ["📞 **Sam**: discord.gg/friendly"])

    async def test_blocked_words_only_match_whole_words(self):
        self.assertTrue(calls.blocked(["cat"], "my CAT, obviously"))
        self.assertTrue(calls.blocked(["bad idea"], "a **bad**  idea"))
        self.assertTrue(calls.blocked(["a_b"], "a_b"))
        self.assertFalse(calls.blocked(["cat"], "a category"))

    async def test_links_need_both_servers_and_the_invite_filter_wins(self):
        await self.connected({"links": True})
        await self.say("look at example.com/page")
        await self.say("discord.gg/abc")
        self.configs[2]["calls"]["links"] = True
        await self.say("now example.com/page")
        self.modules.add("invitelinks")
        await self.say("discord.gg/abc")
        self.assertEqual(self.said(), ["📞 **Sam**: now example.com/page"])

    async def test_the_other_servers_word_filter_applies_too(self):
        await self.connected()
        self.words[2] = {"normal": {"words": ["violet"]}}
        await self.say("violet is a colour")
        await self.say("so is red", name="violet")
        self.assertEqual(self.said(), ["📞 **Someone**: so is red"])

    async def test_deleting_a_message_deletes_its_copy(self):
        await self.connected()
        copy = NS(delete=AsyncMock())
        self.two.send.side_effect = None
        self.two.send.return_value = copy
        message = await self.say("oops")
        await self.cog.on_raw_message_delete(NS(guild_id=1, message_id=message.id))
        copy.delete.assert_awaited_once()
        await self.cog.on_raw_message_delete(NS(guild_id=1, message_id=self.count + 1))
        self.two.send.reset_mock()
        await self.say("already deleted")
        self.assertEqual(self.said(), [])

    async def test_a_flood_is_dropped_and_turning_calls_off_ends_one(self):
        await self.connected()
        for _ in range(calls.WAITING + 5):
            self.cog.hear(NS(id=1, guild=self.one.guild, channel=self.one, content="x", webhook_id=None, type=discord.MessageType.default))
        self.assertEqual(self.cog.lines[1].queue.qsize(), calls.WAITING)
        self.cog.lines.clear()
        await self.connected()
        self.modules.clear()
        await self.say("anyone?")
        self.assertEqual(self.said(), [])
        self.assertFalse(self.cog.lines)


class AdminTests(CallCase):
    async def test_every_setting_needs_administrator(self):
        for name in ("settings", "channel", "block", "unblock", "links", "avoid"):
            with self.subTest(name=name):
                checks = self.cog.call.get_command(name).checks
                ctx = NS(guild=object(), author=NS(guild_permissions=discord.Permissions(manage_guild=True)))
                with self.assertRaises(discord.ext.commands.MissingPermissions):
                    for check in checks:
                        check(ctx)

    async def test_words_can_be_blocked_once_and_unblocked(self):
        ctx = self.ctx(self.channel(1))
        await self.cog.block.callback(self.cog, ctx, word=".GG/Abc")
        self.assertEqual(self.configs[1]["calls"]["words"], [".gg/abc"])
        for word in (".gg/abc", "**", "x" * 61):
            with self.subTest(word=word), self.assertRaises(UsageError):
                await self.cog.block.callback(self.cog, ctx, word=word)
        await self.cog.unblock.callback(self.cog, ctx, word=".gg/ABC")
        self.assertEqual(self.configs[1]["calls"]["words"], [])

    async def test_avoiding_a_server_hangs_up_and_can_be_cleared(self):
        await self.connected()
        await self.cog.avoid.callback(self.cog, self.ctx(self.one))
        self.assertEqual(self.configs[1]["calls"]["avoid"], [2])
        self.assertFalse(self.cog.lines)
        await self.cog.avoid.callback(self.cog, self.ctx(self.one), "clear")
        self.assertNotIn("avoid", self.configs[1]["calls"])

    async def test_a_report_hangs_up_and_tells_only_these_staff(self):
        await self.connected()
        await self.cog.report.callback(self.cog, self.ctx(self.one), reason="rude @everyone")
        self.assertIs(self.protection.alert.await_args.args[0], self.one.guild)
        self.assertNotIn("@everyone", self.protection.alert.await_args.args[2])
        self.assertIn("They hung up", self.notices(self.two))
        self.assertFalse(self.cog.lines)


if __name__ == "__main__":
    unittest.main()
