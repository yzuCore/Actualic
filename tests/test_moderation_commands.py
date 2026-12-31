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

    async def purged(self, amount, options="", *, reply=None):
        ctx, bot, person = context(), NS(id=7, bot=True), NS(id=123456789012345678, bot=False)
        posts = [NS(id=1000 - n, author=bot if n % 3 == 0 else person, attachments=[], embeds=[],
                    content="https://example.com" if n % 4 == 0 else "hi") for n in range(60)]
        gone = []
        ctx.message, ctx.clean_prefix = NS(id=2000, reference=reply and NS(message_id=reply, channel_id=200)), "."

        async def purge(*, limit, before, check=lambda _: True):
            gone.extend(post for post in [post for post in posts if post.id < before.id][:limit] if check(post))
            return gone

        ctx.channel.purge = purge
        with patch.object(mod_commands, "SEARCH", 50):
            await botmod.purge.callback(ctx, amount, options=options)
        return [1000 - post.id for post in gone], ctx.send.await_args.kwargs["embed"].description

    async def test_purge_can_keep_the_newest_messages(self):
        gone, text = await self.purged(40, "skip 20")
        self.assertEqual(gone, list(range(20, 60)))
        self.assertEqual(text, "Deleted 40 messages. Kept the newest 20.")

    async def test_purge_starts_above_the_message_replied_to(self):
        gone, text = await self.purged(5, reply=990)
        self.assertEqual(gone, [11, 12, 13, 14, 15])
        self.assertIn("Kept the one you replied to.", text)
        gone, _ = await self.purged(2, "keep 3", reply=990)
        self.assertEqual(gone, [14, 15])

    async def test_purge_can_delete_only_one_kind_of_message(self):
        self.assertEqual((await self.purged(3, "bots"))[0], [0, 3, 6])
        self.assertEqual((await self.purged(2, "link skip 1"))[0], [4, 8])
        gone, text = await self.purged(100, "<@123456789012345678> links")
        self.assertEqual(gone, [4, 8, 16, 20, 28, 32, 40, 44])
        self.assertIn("from <@123456789012345678> with links", text)
        self.assertIn("all I found in 50 messages", text)
        for wrong in ("skip", "skip -1", "everything", "bots links extra", "skip 5000"):
            with self.assertRaises(UsageError, msg=wrong):
                await self.purged(5, wrong)

    async def test_slowmode_is_set_cleared_and_checked_in_the_other_channel(self):
        ctx, allowed = context(), NS(view_channel=True, manage_channels=True)
        ctx.clean_prefix, rights = ".", {}
        place = NS(mention="<#5>", guild=ctx.guild, slowmode_delay=0, edit=AsyncMock(),
                   permissions_for=lambda who: rights.get(who.id, allowed))
        for typed, seconds in (("10s", 10), ("30", 30), ("6h", 21600), ("off", 0), ("0", 0)):
            await botmod.slowmode.callback(ctx, typed, place)
            self.assertEqual(place.edit.await_args.kwargs["slowmode_delay"], seconds)
        place.edit.reset_mock()
        for typed in ("7h", "soon", "-5"):
            with self.assertRaises(UsageError):
                await botmod.slowmode.callback(ctx, typed, place)
        rights[1] = NS(view_channel=True, manage_channels=False)
        with self.assertRaises(commands.MissingPermissions):
            await botmod.slowmode.callback(ctx, "10s", place)
        place.edit.assert_not_awaited()

    async def deletion(self, press=0, *, change=None, **channel):
        ctx, rights = context(), {}
        can = NS(view_channel=True, manage_channels=True)
        place = NS(**{"id": 300, "name": "old", "delete": AsyncMock(),
                      "permissions_for": lambda who: rights.get(who.id, can), **channel})
        ctx.guild.get_channel = lambda number: place if number == 300 else ctx.channel
        ctx.guild.get_member = lambda number: ctx.author
        ctx.guild.owner_id = 999
        ctx.clean_prefix = "."
        guard = NS(config=lambda _: {"antinuke": "quarantine"}, exempt=lambda *_: False,
                   attribute=AsyncMock(), recovery=NS(always_restore=lambda *_: False))
        click = NS(user=ctx.author, response=NS(defer=AsyncMock(), edit_message=AsyncMock()), edit_original_response=AsyncMock())

        async def answer(**kwargs):
            self.assertIn("Anti-nuke counts this", kwargs["embed"].description)
            if change:
                change(rights, guard, ctx)
            await kwargs["view"].children[press].callback(click)
            return NS(edit=AsyncMock())

        ctx.send = AsyncMock(side_effect=answer)
        with patch.object(ctx.bot, "protection", guard):
            await botmod.delete.callback(ctx, channel=place)
        edits = click.edit_original_response.await_args or click.response.edit_message.await_args
        return place, guard, edits.kwargs["embed"].description

    async def test_delete_counts_as_the_members_own_deletion(self):
        place, guard, said = await self.deletion()
        place.delete.assert_awaited_once()
        self.assertEqual(guard.attribute.await_args.args[1:], (1, "channel/category deletion", 300, "old", "delete-300"))
        self.assertIn("Deleted **old**", said)

    async def test_delete_does_nothing_when_cancelled_or_refused(self):
        refusal = AsyncMock(side_effect=discord.HTTPException(NS(status=400, reason="no"), "Community channel"))
        for options in ({"press": 1}, {"delete": refusal}):
            place, guard, said = await self.deletion(**options)
            guard.attribute.assert_not_awaited()
            self.assertIn("othing", said)

    async def test_delete_checks_permission_again_after_the_button(self):
        def demoted(rights, guard, ctx):
            rights[ctx.author.id] = NS(view_channel=True, manage_channels=False)

        def protected(rights, guard, ctx):
            guard.recovery.always_restore = lambda *_: True

        for change in (demoted, protected):
            place, guard, _ = await self.deletion(change=change)
            place.delete.assert_not_awaited()
            guard.attribute.assert_not_awaited()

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
