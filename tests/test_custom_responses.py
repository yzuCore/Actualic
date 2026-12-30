from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from community import responses
from community.settings import fill
from core.command_ui import UsageError
from moderation import moderation_notices as notices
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
        responses.install(self.bot, self.root)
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


class OwnWordingTests(CommunityCase):
    def setUp(self):
        super().setUp()
        responses.install(self.bot, self.root)
        self.guild.member_count = 1200
        self.channel = self.guild.channel("staff")
        self.member = self.guild.members[5]
        self.ctx = NS(guild=self.guild, author=self.guild.members[99], channel=self.channel, clean_prefix="?", send=AsyncMock(),
                      bot=self.bot, command=NS(name="ban"))
        self.svc.change(self.guild.id, modules={"responses": True})

    async def change(self, *words, value=""):
        await self.bot.get_command("response").callback(self.ctx, *words, value=value)
        return self.ctx.send.await_args.kwargs

    async def test_every_placeholder_is_filled_in_and_unknown_ones_are_refused(self):
        await self.change("ban", "embed", value="{member} left {server} from {channel} by {moderator}: {reason}. {member_count} remain, {date}.")
        text = responses.preview(self.svc, "ban", self.member, self.channel)["embed"].description
        self.assertIn(f"<@5> left Fixture from {self.channel.mention} by <@5>: An example reason.. 1,200 remain, ", text)
        self.assertNotIn("{", text)
        await self.change("ban", "title", value="{member} in {channel}")
        self.assertEqual(responses.preview(self.svc, "ban", self.member, self.channel)["embed"].title, "Member 5 in #staff")
        with self.assertRaisesRegex(UsageError, "member_count"):
            await self.change("ban", "text", value="{nonsense}")

    async def test_a_members_dm_can_be_reworded_or_turned_off_but_always_names_the_server(self):
        self.member.send = AsyncMock(return_value=NS(edit=AsyncMock()))
        await self.change("ban", "dm", value="Bye {user}. {reason} Appeal at example.com")
        self.assertEqual(await notices.notify(self.ctx, self.member, "Banned", "Spam."), "Delivered")
        embed = self.member.send.await_args.kwargs["embed"]
        self.assertEqual(embed.description, "Bye Member 5. Spam. Appeal at example.com")
        self.assertEqual([(item.name, item.value) for item in embed.fields], [("Server", "Fixture")])
        await self.change("ban", "dm", value="OFF")
        self.member.send.reset_mock()
        self.assertEqual(await notices.notify(self.ctx, self.member, "Banned", "Spam."), notices.NO_DM)
        done = AsyncMock()
        self.assertEqual(await notices.perform(self.ctx, self.member, "Banned", "Spam.", done, removal=True), notices.NO_DM)
        done.assert_awaited_once()
        self.member.send.assert_not_awaited()

    async def test_other_servers_and_the_module_switch_keep_the_usual_dm(self):
        await self.change("ban", "dm", value="Bye")
        self.svc.change(self.guild.id, modules={"responses": False})
        self.assertIsNone(notices.message_for(self.ctx, self.member, "Banned", "Spam.").description)
        shown = await self.change("ban", "title", value="Gone")
        self.assertIn("modules responses on", shown["embed"].description)

    async def test_only_finished_actions_are_reworded(self):
        from core.command_ui import ActualicContext

        ctx = object.__new__(ActualicContext)
        ctx.bot, ctx.command = self.bot, NS(name="purge", qualified_name="purge", extras={})
        ctx.message = NS(author=self.member, guild=self.guild, channel=self.channel)
        await self.change("purge", "embed", value="Swept {channel}. {result}")
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=discord.Embed(description="Deleted 3 messages."), finished=True)
            self.assertEqual(send.await_args.kwargs["embed"].description, f"Swept {self.channel.mention}. Deleted 3 messages.")
            await ctx.send(embed=discord.Embed(description="There was nothing to delete."))
            self.assertIn("nothing to delete", send.await_args.kwargs["embed"].description)

    async def test_preview_buttons_show_only_the_owner_and_never_ping(self):
        shown = await self.change("mute", "text", value="{member} is quiet for {duration}")
        view = shown["view"]
        self.assertEqual([button.label for button in view.children], ["Preview", "Preview the DM"])
        for button in view.children:
            press = NS(user=self.guild.members[99], channel=self.channel, response=NS(send_message=AsyncMock()))
            await button.callback(press)
            sent = press.response.send_message.await_args.kwargs
            self.assertTrue(sent["ephemeral"])
            self.assertFalse(sent["allowed_mentions"].users)
        self.assertEqual([button.label for button in (await self.change("roll", "title", value="Dice"))["view"].children], ["Preview"])

    async def test_every_reply_that_can_be_changed_has_a_preview(self):
        for name in responses.EDITABLE:
            with self.subTest(name=name):
                self.assertTrue(responses.preview(self.svc, name, self.member, self.channel)["embed"])
                await self.change(name, "title", value="{user} · {date}")
                self.assertIn("Member 5 · ", responses.preview(self.svc, name, self.member, self.channel)["embed"].title)

    def test_a_servers_own_command_fills_in_only_what_it_knows(self):
        text = fill("Hi {user}, {member_count} in {server}. {this} stays, so does {reason}.", self.member, self.channel)
        self.assertEqual(text, "Hi <@5>, 1,200 in Fixture. {this} stays, so does {reason}.")
