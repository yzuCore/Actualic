import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot as botmod
from core.command_ui import UsageError
from moderation import commands as mod_commands
from tests.fixtures import context, member


def target(number, role):
    return NS(id=number, mention=f"<@{number}>", top_role=Rank(role))


class Rank(int):
    @property
    def mention(self):
        return f"<@&{int(self)}>"


class TargetCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_cannot_act_on_yourself_the_owner_or_equal_and_higher_roles(self):
        ctx = context()
        ctx.author.top_role = Rank(10)
        for uid, role, said in [(1, 1, "to yourself"), (99, 1, "owns this server"), (3, 1, "do that to me"),
                                (4, 10, "the same as yours"), (4, 30, "is above yours, <@&10>")]:
            self.assertFalse(await botmod.check_target(ctx, target(uid, role)))
            reply = ctx.send.await_args.args[0]
            self.assertTrue(reply.startswith("⚠️ "))
            self.assertIn(said, reply)
        self.assertTrue(await botmod.check_target(ctx, target(4, 2)))

    async def test_only_kicking_or_banning_actualic_gets_nice_try_as_plain_text(self):
        ctx = context()
        for name, plain in (("kick", True), ("ban", True), ("mute", False)):
            ctx.command = NS(name=name)
            self.assertFalse(await botmod.check_target(ctx, target(3, 1)))
            self.assertEqual(ctx.send.await_args.args[0] == "Nice try.", plain)
            self.assertEqual(ctx.send.await_args.kwargs.get("as_written", False), plain)

    async def test_owner_may_moderate_lower_bot_role(self):
        ctx = context()
        ctx.author.id = 99
        self.assertTrue(await botmod.check_target(ctx, target(4, 15)))
        self.assertFalse(await botmod.check_target(ctx, target(4, 20)))
        self.assertIn("isn't below Actualic's", ctx.send.await_args.args[0])


class MuteAndWarnTests(unittest.IsolatedAsyncioTestCase):
    async def test_mute_invalid_durations_do_not_act(self):
        ctx = context()
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        for duration in [
            None,
            "0s",
            "29d",
            "1hgarbage",
            "99999999999999999999999999999999999999999999999999d",
        ]:
            await botmod.mute.callback(ctx, member, duration)
        member.timeout.assert_not_awaited()

    async def test_mute_valid_duration_and_logging(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>", timeout=AsyncMock())
        with (
            patch.object(mod_commands, "confirm_intent", return_value=(1, None)) as add,
            patch.object(mod_commands, "prepare_intent", return_value=None) as prepare,
        ):
            await botmod.mute.callback(ctx, member, "1h30m")
            member.timeout.assert_awaited_once()
            self.assertEqual(prepare.call_args.kwargs["guild_id"], 100)

    async def test_warn_logs_correct_server(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>")
        with patch.object(mod_commands, "record_action", return_value=(1, None)) as record:
            await botmod.warn.callback(ctx, member)
        self.assertEqual(record.call_args.kwargs["guild_id"], 100)
        self.assertEqual(record.call_args.kwargs["counters"], ("warns",))

    async def test_mw_requires_timeout_permission(self):
        ctx = context()
        ctx.author.guild_permissions.moderate_members = False
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        await botmod.mw.callback(ctx, member, "low")
        member.timeout.assert_not_awaited()


    async def test_severe_warning_does_not_delete_their_messages(self):
        ctx, target = context(), member()
        target.guild_permissions = NS(administrator=False)
        ctx.guild.fetch_member = AsyncMock(side_effect=lambda uid: ctx.author if uid == ctx.author.id else target)
        with (patch.object(mod_commands, "confirm_intent", return_value=(13, None)),
              patch.object(mod_commands, "prepare_intent", return_value=None)):
            await botmod.mw.callback(ctx, target, "severe")
        self.assertEqual(target.ban.await_args.kwargs["delete_message_seconds"], 0)

    async def test_unmute_uses_saved_reasons_like_the_other_commands(self):
        ctx, target = context(), member()
        with (patch.object(mod_commands, "expand_reason", return_value="Appeal accepted") as expand,
              patch.object(mod_commands, "confirm_intent", return_value=(13, None)),
              patch.object(mod_commands, "prepare_intent", return_value=None)):
            await botmod.unmute.callback(ctx, target, reason="appeal")
        self.assertEqual(expand.call_args.args[2], "appeal")
        self.assertIn("Appeal accepted", target.timeout.await_args.kwargs["reason"])



class UnbanTests(unittest.IsolatedAsyncioTestCase):
    async def test_unban_only_works_in_a_server(self):
        with self.assertRaises(commands.NoPrivateMessage):
            await botmod.guild_context(NS(guild=None, command=botmod.unban))

    async def test_unban_fetches_exact_user_without_first_page_limit(self):
        ctx = context()
        user = NS(id=5000)
        ctx.guild.fetch_ban = AsyncMock(return_value=NS(user=user))
        ctx.guild.unban = AsyncMock()
        ctx.guild.bans = Mock(
            side_effect=AssertionError("Must not scan a limited ban page")
        )
        await botmod.unban.callback(ctx, 5000)
        ctx.guild.fetch_ban.assert_awaited_once()
        self.assertEqual(ctx.guild.fetch_ban.call_args.args[0].id, 5000)
        ctx.guild.unban.assert_awaited_once_with(user)

    async def test_unban_missing_user_is_not_an_unexpected_failure(self):
        ctx = context()
        ctx.guild.unban = AsyncMock()
        ctx.guild.fetch_ban = AsyncMock(
            side_effect=discord.NotFound(
                NS(status=404, reason="Not Found"),
                {"code": 10026, "message": "Unknown Ban"},
            )
        )
        with self.assertRaisesRegex(UsageError, "isn't banned"):
            await botmod.unban.callback(ctx, 5000)
        ctx.guild.unban.assert_not_awaited()


class PurgeAndNukeTests(unittest.IsolatedAsyncioTestCase):
    async def test_purge_refuses_more_than_one_thousand_messages(self):
        ctx = context()
        ctx.channel.purge = AsyncMock()
        with self.assertRaises(botmod.UsageError):
            await botmod.purge.callback(ctx, 1001)
        ctx.channel.purge.assert_not_awaited()

    async def test_purge_counts_only_messages_before_invocation(self):
        ctx = context()
        ctx.message = object()
        ctx.channel.purge = AsyncMock(return_value=[object(), object()])
        await botmod.purge.callback(ctx, 2)
        ctx.channel.purge.assert_awaited_once_with(limit=2, before=ctx.message)
        self.assertIn("Deleted 2", ctx.send.await_args.kwargs["embed"].description)

    async def refused_nuke(self, **copy):
        ctx, told = context(), AsyncMock()
        ctx.author.display_name = "Owner"
        refusal = discord.HTTPException(NS(status=400, reason="no"), "Cannot delete a community channel")
        clone = NS(mention="<#201>", edit=AsyncMock(), send=AsyncMock(), delete=AsyncMock(), **copy)
        ctx.channel = NS(id=200, name="rules", mention="<#200>", position=0, clone=AsyncMock(return_value=clone),
                         delete=AsyncMock(side_effect=refusal), permissions_for=lambda _: NS(manage_channels=True))

        async def press(**kwargs):
            if kwargs.get("view"):
                click = NS(user=ctx.author, response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
                           followup=NS(send=told))
                with patch.object(botmod.discord, "TextChannel", NS):
                    await kwargs["view"].children[0].callback(click)
            return NS(edit=AsyncMock())

        ctx.send = AsyncMock(side_effect=press)
        await botmod.nuke.callback(ctx)
        return clone, told

    async def test_nuke_refused_by_discord_leaves_nothing_behind(self):
        clone, told = await self.refused_nuke()
        clone.delete.assert_awaited_once()
        clone.send.assert_not_awaited()
        self.assertIn("nothing was deleted", told.await_args.args[0])

    async def test_nuke_confirmation_consumed_before_action(self):
        ctx = context()
        ctx.author.display_name = "Owner"
        ctx.channel.mention = "<#200>"
        ctx.channel.clone = AsyncMock()
        ctx.channel.delete = AsyncMock()

        async def capture(**kwargs):
            view = kwargs.get("view")
            if view:
                self.assertIn("permanently deleted", kwargs["embed"].description)
                self.assertIn(ctx.channel.mention, kwargs["embed"].description)
                i = NS(
                    user=ctx.author,
                    response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
                    followup=NS(send=AsyncMock()),
                )
                with patch.object(botmod.discord, "TextChannel", type(ctx.channel)):
                    ctx.channel.permissions_for = lambda _: NS(manage_channels=True)
                    ctx.channel.position = 0
                    ctx.channel.name = "general"
                    clone = NS(edit=AsyncMock(), send=AsyncMock())
                    ctx.channel.clone.return_value = clone
                    await view.children[0].callback(i)
                    await view.children[0].callback(i)
            return NS(edit=AsyncMock())

        ctx.send = AsyncMock(side_effect=capture)
        await botmod.nuke.callback(ctx)
        ctx.channel.clone.assert_awaited_once()
        ctx.channel.delete.assert_awaited_once()
