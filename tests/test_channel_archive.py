from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from moderation.archive_features import ArchiveManager, ArchiveView, install_archive_command
from security.protection_common import compatible_private_overwrites, private_overwrites
from tests.fixtures import ProtectionCase


class ChannelArchiveTests(ProtectionCase):
    async def test_archive_preserves_history_privacy_and_original_access_on_copy(self):
        self.channel.overwrites[self.guild.mod] = discord.PermissionOverwrite(
            view_channel=True, send_messages=True
        )
        original = dict(self.channel.overwrites)
        manager = ArchiveManager(self.root)
        replacement, old_id = await manager.run(self.ctx)
        self.assertEqual(old_id, self.channel.id)
        self.assertEqual(replacement.name, self.channel.name)
        self.assertEqual(replacement.overwrites, original)
        self.assertTrue(
            compatible_private_overwrites(self.channel, private_overwrites(self.guild))
        )
        self.channel.delete.assert_not_awaited()
        self.assertEqual(
            manager.state.data["100"]["channels"][str(old_id)]["status"], "complete"
        )
        with self.assertRaises(commands.BadArgument):
            await manager.run(self.ctx)
        self.channel.clone.assert_awaited_once()

    async def test_archive_does_not_repurpose_public_category(self):
        public = self.guild.channel(
            "Archives",
            category=True,
            overwrites={
                self.guild.default_role: discord.PermissionOverwrite(view_channel=True)
            },
        )
        await ArchiveManager(self.root).run(self.ctx)
        public.edit.assert_not_awaited()
        self.assertTrue(public.overwrites_for(self.guild.default_role).view_channel)
        self.assertNotEqual(self.channel.category_id, public.id)

    async def test_archive_failure_keeps_both_channels_and_snapshot(self):
        manager = ArchiveManager(self.root)
        self.channel.edit.side_effect = discord.Forbidden(
            NS(status=403, reason="denied"), "denied"
        )
        with self.assertRaises(discord.Forbidden):
            await manager.run(self.ctx)
        record = manager.state.data["100"]["channels"][str(self.channel.id)]
        self.assertIsNotNone(record["new_id"])
        self.channel.delete.assert_not_awaited()
        self.assertEqual(record["status"], "replacement_created")

    async def test_archive_that_stopped_halfway_can_be_finished(self):
        manager = ArchiveManager(self.root)
        working = self.channel.edit.side_effect
        self.channel.edit.side_effect = discord.Forbidden(NS(status=403, reason="denied"), "denied")
        with self.assertRaises(discord.Forbidden):
            await manager.run(self.ctx)
        copy = manager.state.data["100"]["channels"][str(self.channel.id)]["new_id"]
        self.channel.edit.side_effect = working
        replacement, _ = await manager.run(self.ctx)
        self.assertEqual(replacement.id, copy)
        self.channel.clone.assert_awaited_once()
        self.assertEqual(manager.state.data["100"]["channels"][str(self.channel.id)]["status"], "complete")

    async def test_archive_confirmation_cannot_be_replayed_or_used_by_someone_else(
        self,
    ):
        manager = NS(run=AsyncMock(return_value=(self.channel, 200)))
        view = ArchiveView(self.ctx, manager)
        i = NS(
            user=self.guild.members[5],
            response=NS(send_message=AsyncMock(), edit_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(i)
        manager.run.assert_not_awaited()
        i.user = self.ctx.author
        await view.confirm.callback(i)
        await view.confirm.callback(i)
        manager.run.assert_awaited_once()

    async def test_confirmation_is_short_and_says_nothing_is_deleted(self):
        bot = commands.Bot(command_prefix="?", intents=discord.Intents.none(), help_command=None)
        install_archive_command(bot, self.root)
        self.ctx.channel = self.channel
        self.ctx.send = AsyncMock()
        await bot.get_command("archivenuke").callback(self.ctx)
        embed = self.ctx.send.await_args.kwargs["embed"]
        self.assertLess(len(embed.description), 100)
        self.assertIn("Nothing is deleted", embed.description)

    async def test_cancelling_consumed_archive_does_not_report_false_cancellation(self):
        view = ArchiveView(
            self.ctx, NS(run=AsyncMock(return_value=(self.channel, 200)))
        )
        interaction = NS(
            user=self.ctx.author,
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
            followup=NS(send=AsyncMock()),
        )
        await view.confirm.callback(interaction)
        interaction.response.edit_message.reset_mock()
        await view.cancel.callback(interaction)
        interaction.response.edit_message.assert_not_awaited()
        self.assertIn(
            "already used", interaction.response.send_message.call_args.args[0]
        )
