import asyncio
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import aiohttp
import discord

import bot as botmod
from moderation import commands as mod_commands, moderation_notices as notices
from tests.fixtures import context, member


class ModerationNoticeTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_dm_does_not_block_kick(self):
        ctx, target = context(), member()
        target.send.side_effect = discord.Forbidden(
            NS(status=403, reason="Forbidden"),
            {"code": 50007, "message": "Cannot send"},
        )
        ctx.guild.kick = AsyncMock()
        target.guild_permissions = NS(administrator=False)
        ctx.guild.fetch_member = AsyncMock(
            side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
        )
        with (
            patch.object(mod_commands, "confirm_intent", return_value=(7, None)),
            patch.object(mod_commands, "prepare_intent", return_value=None),
        ):
            await botmod.kick.callback(ctx, target, reason="Spam")
        ctx.guild.kick.assert_awaited_once_with(target, reason="Spam")
        embed = ctx.send.call_args.kwargs["embed"]
        self.assertEqual(embed.title, "Kicked")
        self.assertIn("Not delivered", embed.fields[-1].value)
        self.assertIn("Spam", str(embed.to_dict()))

    async def test_removal_notice_order_and_outcome(self):
        events = []

        async def send(**kwargs):
            events.append(kwargs["embed"].title)
            return NS(edit=AsyncMock(side_effect=edit))

        async def edit(**kwargs):
            events.append(kwargs["embed"].title)
            return object()

        async def action():
            events.append("API action")

        result = await notices.perform(
            context(), NS(send=send), "Banned", "Spam", action, removal=True
        )
        self.assertEqual(
            events, ["Banned • Requested", "API action", "You were banned"]
        )
        self.assertEqual(result, "Delivered")

    async def test_failed_action_never_confirms_success(self):
        target = member()
        action = AsyncMock(side_effect=RuntimeError("failed"))
        with self.assertRaises(RuntimeError):
            await notices.perform(
                context(), target, "Banned", "Spam", action, removal=True
            )
        embed = target.send.return_value.edit.call_args.kwargs["embed"]
        self.assertIn("Unconfirmed", embed.title)

    async def test_timeout_and_connection_failure_do_not_block_action(self):
        for error in (asyncio.TimeoutError(), aiohttp.ClientConnectionError()):
            target = member()
            target.send.side_effect = error
            action = AsyncMock()
            result = await notices.perform(
                context(), target, "Banned", "Spam", action, removal=True
            )
            action.assert_awaited_once()
            self.assertIn("Not delivered", result)

    async def test_non_removal_failure_does_not_send_dm(self):
        target = member()
        with self.assertRaises(RuntimeError):
            await notices.perform(
                context(),
                target,
                "Timed out",
                "Spam",
                AsyncMock(side_effect=RuntimeError()),
            )
        target.send.assert_not_awaited()

    async def test_failed_final_dm_edit_is_reported(self):
        target = member()
        target.send.return_value.edit.side_effect = OSError()
        status = await notices.perform(
            context(), target, "Kicked", "Spam", AsyncMock(), removal=True
        )
        self.assertIn("final update unavailable", status)

    async def test_blocked_target_receives_no_dm(self):
        for command in (botmod.warn, botmod.kick, botmod.mute, botmod.unmute):
            ctx, target = context(), member()
            target.id = ctx.author.id
            await command.callback(ctx, target)
            target.send.assert_not_awaited()

    async def test_warn_records_then_notifies(self):
        ctx, target = context(), member()
        with (patch.object(mod_commands, "record_action", return_value=(12, None)) as case,):
            await botmod.warn.callback(ctx, target, reason="Keep it civil")
        case.assert_called_once()
        target.send.assert_awaited_once()
        self.assertEqual(
            target.send.call_args.kwargs["embed"].title, "You were warned"
        )
        self.assertEqual(
            target.send.call_args.kwargs["allowed_mentions"].to_dict()["parse"], []
        )

    async def test_mute_unmute_and_severity_notifications(self):
        for command, args, title in [
            (botmod.mute, ("10m",), "Timed out"),
            (botmod.unmute, (), "Timeout removed"),
            (botmod.mw, ("low",), "Warned and timed out"),
            (botmod.mw, ("severe",), "Warned and banned"),
        ]:
            ctx, target = context(), member()
            target.guild_permissions = NS(administrator=False)
            ctx.guild.fetch_member = AsyncMock(
                side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
            )
            with (
                patch.object(mod_commands, "confirm_intent", return_value=(13, None)),
                patch.object(mod_commands, "prepare_intent", return_value=None),
            ):
                await command.callback(ctx, target, *args)
            self.assertTrue(target.send.await_count)
            self.assertEqual(ctx.send.call_args.kwargs["embed"].title, title)
            if command == botmod.mute:
                self.assertIn(
                    "10m", str(target.send.call_args.kwargs["embed"].to_dict())
                )

    async def test_ban_and_unban_notify_correct_user(self):
        ctx, target = context(), member()
        ctx.guild.ban = AsyncMock()
        ctx.guild.unban = AsyncMock()
        target.guild_permissions = NS(administrator=False)
        ctx.guild.fetch_member = AsyncMock(
            side_effect=lambda uid: ctx.author if uid == ctx.author.id else target
        )
        ctx.guild.fetch_ban = AsyncMock(return_value=NS(user=target))
        with (
            patch.object(botmod.bot, "fetch_user", AsyncMock(return_value=target)),
            patch.object(mod_commands, "confirm_intent", return_value=(14, None)),
            patch.object(mod_commands, "prepare_intent", return_value=None),
        ):
            await botmod.ban.callback(ctx, str(target.id), reason="Spam")
        self.assertEqual(ctx.send.call_args.kwargs["embed"].title, "Banned")
        await botmod.unban.callback(ctx, target.id)
        self.assertEqual(target.send.await_count, 2)
        self.assertEqual(
            target.send.call_args.kwargs["embed"].title, "You were unbanned"
        )

    def test_a_dm_shows_its_server_and_matches_what_happened(self):
        from core import application_emojis, theme

        ctx = NS(guild=NS(id=1, name="backup 2", icon=NS(url="https://cdn.example/icon.png")), author=NS(display_name="Mod"))
        with patch.object(application_emojis, "icon", lambda name: discord.PartialEmoji(name=name, id=1)):
            warned, banned = (notices.dm_embed(ctx, action, "noob") for action in ("Warned", "Banned"))
        self.assertEqual((warned.author.name, warned.author.icon_url), ("backup 2", "https://cdn.example/icon.png"))
        self.assertTrue(warned.title.endswith("You were warned"))
        self.assertEqual(warned.fields[0].value, "noob")
        self.assertEqual((warned.colour.value, banned.colour.value), (theme.WARNING, theme.ERROR))
        self.assertNotIn("Mod", str(warned.to_dict()))

    def test_long_reason_stays_within_embed_limits(self):
        embed = notices.dm_embed(context(), "Warned", "*long* " * 1000)
        self.assertLessEqual(len(embed), 6000)
        self.assertTrue(all(len(f.value) <= 1024 for f in embed.fields))


class ReceiptLayoutTests(unittest.TestCase):
    def test_moderation_receipts_have_no_avatar_thumbnail(self):
        from types import SimpleNamespace
        from moderation.moderation_notices import receipt

        target = SimpleNamespace(id=5, mention="<@5>", display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))
        ctx = SimpleNamespace(author=SimpleNamespace(mention="<@1>"), guild=None, bot=None)
        embed = receipt(ctx, target, "Timeout removed", "No reason provided.", "Not sent")
        self.assertIsNone(embed.thumbnail.url)
