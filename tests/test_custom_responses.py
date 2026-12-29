from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import UsageError
from tests.fixtures import CommunityCase


class CustomResponseTests(CommunityCase):
    async def test_format_changes_success_and_keeps_error(self):
        from core.command_ui import ActualicContext
        from unittest.mock import patch

        ctx = object.__new__(ActualicContext)
        self.guild.member_count = 3
        ctx.bot = self.bot
        ctx.message = NS(
            author=self.guild.members[1], guild=self.guild, channel=self.guild.channel()
        )
        ctx.command = NS(name="roll", qualified_name="roll", extras={})
        self.svc.change(
            self.guild.id,
            modules={"responses": True},
            responses={
                "roll": {"text": "Rolled {result}", "style": "text", "reaction": "⭐"}
            },
        )
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=discord.Embed(title="Dice roll", description="2d6"))
            self.assertEqual(send.await_args.args[0], "Rolled 2d6")
            send.return_value.add_reaction.assert_awaited_once_with("⭐")
            await ctx.send(embed=discord.Embed(title="Invalid dice"))
            self.assertEqual(send.await_args.kwargs["embed"].title, "Invalid dice")

    async def test_plain_moderation_receipt_preserves_case_and_reset(self):
        from unittest.mock import patch
        from core.command_ui import ActualicContext
        from community import settings

        settings.install(self.bot, self.root)
        ctx = object.__new__(ActualicContext)
        guild = self.guild
        guild.member_count = 10
        ctx.bot = self.bot
        ctx.message = NS(author=guild.members[1], guild=guild, channel=guild.channel())
        ctx.command = NS(name="ban", qualified_name="ban", extras={})
        self.bot.community.change(guild.id, modules={"responses": True})
        cfg = self.bot.get_command("response")
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await cfg.callback(ctx, "ban", "text", value="Completed: {target}")
            receipt = discord.Embed(title="Banned")
            for k, v in (
                ("Member ID", "123"),
                ("Case", "#9"),
                ("Member notification", "Delivered"),
            ):
                receipt.add_field(name=k, value=v)
            await ctx.send(embed=receipt)
            self.assertNotIn("embed", send.await_args.kwargs)
            self.assertIn("#9", send.await_args.args[0])
            self.assertIn("Completed: 123", send.await_args.args[0])
            await cfg.callback(ctx, "ban", "embed", value="Done")
            await cfg.callback(ctx, "ban", "fields", value="case, reason, member ID")
            await ctx.send(embed=receipt)
            self.assertEqual(
                [f.name for f in send.await_args.kwargs["embed"].fields],
                ["Case", "Member ID"],
            )
            await cfg.callback(ctx, "ban", "fields", value="none")
            await ctx.send(embed=receipt)
            self.assertFalse(send.await_args.kwargs["embed"].fields)
            with self.assertRaises(UsageError):
                await cfg.callback(ctx, "ban", "emoji", value="@everyone")
            await cfg.callback(ctx, "ban", "emoji", value="✅")
            await ctx.send(embed=receipt)
            self.assertEqual(send.await_args.args, ("✅",))
            self.assertNotIn("embed", send.await_args.kwargs)
            await cfg.callback(ctx, "ban", "reset")
            await ctx.send(embed=receipt)
            self.assertEqual(send.await_args.kwargs["embed"].title, "🚫 Banned")
            compact = send.await_args.kwargs["embed"]
            self.assertEqual([f.name for f in compact.fields], [])
            self.assertIsNone(compact.footer.text)
            self.assertEqual(len(receipt.fields), 3)
            await ctx.send("Saved settings for @everyone.")
            self.assertIn("Saved settings for @everyone.", send.await_args.kwargs["embed"].description)
            await ctx.send("Saved settings for @everyone.", as_written=True)
            self.assertNotIn("embed", send.await_args.kwargs)
            self.assertEqual(send.await_args.args[0], "Saved settings for @everyone.")
            self.assertFalse(send.await_args.kwargs["allowed_mentions"].everyone)
