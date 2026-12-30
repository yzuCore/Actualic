from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from community import music
from core import access, aliases
from core.command_input import send_command_error
from core.command_ui import UsageError
from tests.fixtures import CommunityCase, shown
from tests.support import Role


class AccessCase(CommunityCase):
    async def asyncSetUp(self):
        self.ran = []
        for name in ("play", "skip", "help", "roll", "prefix"):
            self.bot.remove_command(name)
            self.bot.add_command(commands.Command(self.runner(name), name=name))
        group = commands.Group(self.runner("voice"), name="voice", invoke_without_command=True)
        group.add_command(commands.Command(self.runner("voice lock"), name="lock"))
        self.bot.add_command(group)
        self.cog = access.Access(self.bot)
        await self.bot.add_cog(self.cog)
        self.dj = Role(700, 5, name="DJ")
        self.guild.roles.append(self.dj)
        self.music, self.general = self.guild.channel("music"), self.guild.channel("general")
        self.member = self.guild.members[5]

    def runner(self, name):
        async def run(ctx):
            self.ran.append(name)
        return run

    def ctx(self, member=1, channel=None):
        return NS(guild=self.guild, author=self.guild.members[member], channel=channel or self.general, clean_prefix=".",
                  bot=self.bot, send=AsyncMock(), message=NS(created_at=discord.utils.utcnow(), edited_at=None))

    def problem(self, name, member=5, channel="general"):
        return access.problem(self.bot, self.guild, self.guild.members[member], getattr(self, channel) if channel else None, name)


class RuleTests(AccessCase):
    async def test_a_command_needs_the_role_and_the_channel(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="play @DJ #music")
        self.assertIn("<@&700>", self.problem("play"))
        self.member.roles.append(self.dj)
        self.assertIn(self.music.mention, self.problem("play"))
        self.assertIsNone(self.problem("play", channel="music"))
        self.assertIsNone(self.problem("skip"))

    async def test_a_thread_counts_as_its_channel_and_a_channel_as_its_category(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="play #music")
        thread = NS(id=1, parent_id=self.music.id, parent=self.music, category_id=None)
        self.assertIsNone(access.problem(self.bot, self.guild, self.member, thread, "play"))
        area = self.guild.channel("bots", category=True)
        inside = self.guild.channel("spam", parent=area)
        await self.cog.access_command.callback(self.cog, self.ctx(), command="skip bots")
        self.assertIsNone(access.problem(self.bot, self.guild, self.member, inside, "skip"))
        self.assertIsNotNone(self.problem("skip"))

    async def test_module_and_command_rules_both_count(self):
        await self.cog.access_module.callback(self.cog, self.ctx(), module="music #music")
        await self.cog.access_command.callback(self.cog, self.ctx(), command="skip DJ")
        self.assertIsNone(self.problem("play", channel="music"))
        self.assertIn("<@&700>", self.problem("skip", channel="music"))
        self.member.roles.append(self.dj)
        self.assertIsNone(self.problem("skip", channel="music"))
        self.assertIsNotNone(self.problem("skip"))

    async def test_a_group_rule_covers_its_subcommands_but_not_the_other_way(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="voice lock @DJ")
        self.assertIsNotNone(self.problem("voice lock"))
        self.assertIsNone(self.problem("voice"))
        await self.cog.access_command.callback(self.cog, self.ctx(), command="voice #music")
        self.assertIn(self.music.mention, self.problem("voice"))

    async def test_nobody_can_lock_out_administrators_the_owner_or_access_itself(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="play @DJ")
        self.assertIsNone(self.problem("play", member=1))
        self.assertIsNone(self.problem("play", member=99))
        for name in ("access", "help", "prefix"):
            with self.subTest(name=name), self.assertRaisesRegex(UsageError, "can't be limited"):
                await self.cog.access_command.callback(self.cog, self.ctx(), command=f"{name} @DJ")
        self.svc.change(self.guild.id, access={"command help": {"roles": [700], "channels": []}, "module gettingstarted": {"roles": [700]}})
        self.assertIsNone(self.problem("help"))

    async def test_a_deleted_role_or_channel_keeps_the_command_closed(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="play @DJ")
        self.guild.roles.remove(self.dj)
        self.assertIn("deleted", self.problem("play"))
        ctx = self.ctx()
        await self.cog.access_list.callback(self.cog, ctx)
        self.assertIn("a deleted role", shown(ctx.send))

    async def test_one_role_or_channel_can_be_given_several_things(self):
        ctx = self.ctx()
        await self.cog.access_role.callback(self.cog, ctx, "@DJ", commands="play skip games")
        self.assertEqual(set(access.rules_of(self.bot, self.guild.id)), {"command play", "command skip", "module games"})
        await self.cog.access_role.callback(self.cog, ctx, "DJ")
        self.assertIn("`play`", shown(ctx.send))
        await self.cog.access_channel.callback(self.cog, ctx, self.music.mention, commands="play")
        self.assertEqual(access.rules_of(self.bot, self.guild.id)["command play"], {"roles": [700], "channels": [self.music.id]})
        with self.assertRaisesRegex(UsageError, "That's a channel"):
            await self.cog.access_role.callback(self.cog, ctx, "#music", commands="play")

    async def test_nothing_is_saved_when_part_of_it_is_wrong(self):
        for call, text, reason in ((self.cog.access_command, "play @DJ @nobody", "no role or channel"),
                                   (self.cog.access_command, "nonsuch @DJ", "nothing called"), (self.cog.access_module, "nonsuch @DJ", "Choose one of these"),
                                   (self.cog.access_command, "play <@&100>", "Everyone")):
            with self.subTest(text=text), self.assertRaisesRegex(UsageError, reason):
                await call.callback(self.cog, self.ctx(), **{"module" if call is self.cog.access_module else "command": text})
        self.assertEqual(access.rules_of(self.bot, self.guild.id), {})

    async def test_reset_removes_one_limit_and_asks_before_removing_all(self):
        ctx = self.ctx()
        await self.cog.access_role.callback(self.cog, ctx, "@DJ", commands="play skip")
        await self.cog.access_reset.callback(self.cog, ctx, name="play")
        self.assertEqual(set(access.rules_of(self.bot, self.guild.id)), {"command skip"})
        await self.cog.access_reset.callback(self.cog, ctx, name="all")
        self.assertEqual(set(access.rules_of(self.bot, self.guild.id)), {"command skip"})
        view = ctx.send.await_args.kwargs["view"]
        await view.confirm.callback(NS(user=self.guild.members[1], response=NS(defer=AsyncMock()), edit_original_response=AsyncMock()))
        self.assertEqual(access.rules_of(self.bot, self.guild.id), {})


class EnforcementTests(AccessCase):
    async def typed(self, text, member=5, channel=None):
        message = Mock(spec=discord.Message)
        message.content, message.guild, message.author = text, self.guild, self.guild.members[member]
        message.channel, message.attachments = channel or self.general, []
        message.created_at, message.edited_at = discord.utils.utcnow(), None
        ctx = aliases.apply(await self.bot.get_context(message))
        with patch.object(self.bot, "dispatch") as dispatch:
            await self.bot.invoke(ctx)
        return [call.args[2] for call in dispatch.call_args_list if call.args[0] == "command_error"]

    async def test_typed_commands_aliases_and_subcommands_are_all_stopped(self):
        self.bot.command_prefix = "."
        self.bot._connection.user = NS(id=3)
        self.svc.change(self.guild.id, command_aliases={"tune": "play"})
        await self.cog.access_role.callback(self.cog, self.ctx(), "@DJ", commands="play")
        await self.cog.access_role.callback(self.cog, self.ctx(), "@DJ", commands="voice lock")
        for text in (".play", ".tune", ".voice lock"):
            with self.subTest(text=text):
                self.assertIsInstance((await self.typed(text))[0], access.AccessDenied)
        self.assertEqual(self.ran, [])
        await self.typed(".voice")
        await self.typed(".play", member=1)
        self.assertEqual(self.ran, ["voice", "play"])

    async def test_the_reason_is_shown_once_not_every_time(self):
        await self.cog.access_role.callback(self.cog, self.ctx(), "@DJ", commands="play")
        ctx = self.ctx(5)
        ctx.command = self.bot.get_command("play")
        for expected in (1, 1):
            with self.assertRaises(access.AccessDenied) as caught:
                await self.cog.bot_check(ctx)
            await send_command_error(ctx, caught.exception)
            self.assertEqual(ctx.send.await_count, expected)
        self.assertIn("<@&700>", shown(ctx.send))

    async def test_menus_without_a_typed_version_are_stopped_too(self):
        from bot import ActualicTree

        self.bot.add_command(commands.Command(self.runner("quote"), name="quote"))
        await self.cog.access_role.callback(self.cog, self.ctx(), "@DJ", commands="quote")
        tree = NS(client=self.bot)
        for member, allowed in ((5, False), (1, True)):
            interaction = NS(command=NS(name="Quote message"), guild=self.guild, user=self.guild.members[member], channel=self.general,
                             response=NS(send_message=AsyncMock()))
            with self.subTest(member=member):
                self.assertEqual(await ActualicTree.has_access(tree, interaction), allowed)
                self.assertEqual(interaction.response.send_message.await_count, 0 if allowed else 1)

    async def test_music_buttons_and_the_website_follow_the_same_limits(self):
        for name in ("play", "skip"):
            self.bot.remove_command(name)
        music.install(self.bot)
        await self.cog.access_role.callback(self.cog, self.ctx(), "@DJ", commands="skip pause musicfilter")
        for action in ("skip", "toggle", "filter:bass", "preset"):
            with self.subTest(action=action), self.assertRaisesRegex(UsageError, "limited here"):
                access.require_music(self.bot, self.guild, self.member, self.general, action)
        access.require_music(self.bot, self.guild, self.member, self.general, "loop")

    async def test_the_website_allows_a_channel_limit_only_when_they_can_use_the_channel(self):
        await self.cog.access_command.callback(self.cog, self.ctx(), command="play #music")
        self.assertIsNone(self.problem("play", channel=None))
        self.music.permissions_for = lambda member: discord.Permissions.none()
        self.assertIsNotNone(self.problem("play", channel=None))
