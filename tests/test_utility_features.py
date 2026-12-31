import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch
import discord
from discord.ext import commands
import bot as botmod
from core.command_ui import ProfileView
from core import theme
from utilities.service_commands import recognition_result
from utilities.utility_features import FeatureState
from utilities.polls import PollView
from utilities.channel_rename import ChannelRenamePreview, without_channel_emojis
from tests.fixtures import context


class FeatureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.root = Path(self.tmp.name)
        self.state = FeatureState(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def lock_context(self, previous=None):
        ctx = context()
        role = object()
        ctx.guild.default_role = role
        ctx.guild.me.roles = [role]
        channel = Mock(spec=discord.TextChannel)
        channel.id = 200
        channel.guild = ctx.guild
        channel.permissions_for.return_value = NS(
            view_channel=True,
            manage_channels=True,
            manage_roles=True,
            administrator=True,
        )
        current = discord.PermissionOverwrite(send_messages=previous, attach_files=True)
        channel.overwrites = {role: current}
        channel.overwrites_for.side_effect = lambda target: (
            discord.PermissionOverwrite.from_pair(*current.pair())
            if target is role
            else discord.PermissionOverwrite()
        )

        async def apply(target, *, overwrite, reason):
            nonlocal current
            current = overwrite or discord.PermissionOverwrite()

        channel.set_permissions = AsyncMock(side_effect=apply)
        return ctx, channel

    async def test_lock_unlock_restores_tristate_and_unrelated_permissions(self):
        for previous in (None, True):
            ctx, channel = self.lock_context(previous)
            await self.state.channel_lock(ctx, channel)
            locked = channel.set_permissions.call_args.kwargs["overwrite"]
            self.assertIs(locked.send_messages, False)
            self.assertTrue(locked.attach_files)
            restored_state = FeatureState(self.root)
            await restored_state.channel_lock(ctx, channel, unlock=True)
            restored = channel.set_permissions.call_args.kwargs["overwrite"]
            self.assertIs(restored.send_messages, previous)
            self.assertTrue(restored.attach_files)
            self.assertEqual(restored_state.data["locks"], {})
            self.state = restored_state

    async def test_lock_requires_permissions_and_server(self):
        ctx, channel = self.lock_context()
        channel.permissions_for.return_value.manage_roles = False
        with self.assertRaises(commands.MissingPermissions):
            await self.state.channel_lock(ctx, channel)
        channel.set_permissions.assert_not_awaited()
        channel.guild = NS(id=999)
        with self.assertRaises(commands.BadArgument):
            await self.state.channel_lock(ctx, channel)

    async def test_lock_does_not_clobber_saved_snapshot_or_preexisting_deny(self):
        ctx, channel = self.lock_context(True)
        await self.state.channel_lock(ctx, channel)
        await self.state.channel_lock(ctx, channel)
        self.assertEqual(channel.set_permissions.await_count, 1)
        self.assertIs(self.state.data["locks"]["100:200"]["send_messages"], True)
        ctx, channel = self.lock_context(False)
        other = FeatureState(self.root / "missing")
        result = await other.channel_lock(ctx, channel)
        self.assertIn("already denied", result)
        channel.set_permissions.assert_not_awaited()

    async def test_definitive_lock_failure_discards_new_intent(self):
        ctx, channel = self.lock_context(True)
        channel.set_permissions.side_effect = discord.Forbidden(
            NS(status=403, reason="Denied"), "denied"
        )
        with self.assertRaises(discord.Forbidden):
            await self.state.channel_lock(ctx, channel)
        self.assertEqual(FeatureState(self.root).data["locks"], {})

    async def test_failed_api_preserves_recovery_snapshot(self):
        ctx, channel = self.lock_context(True)
        apply = channel.set_permissions.side_effect
        channel.set_permissions.side_effect = discord.HTTPException(
            NS(status=503, reason="Denied"), "denied"
        )
        with self.assertRaises(discord.HTTPException):
            await self.state.channel_lock(ctx, channel)
        self.assertIs(
            FeatureState(self.root).data["locks"]["100:200"]["send_messages"], True
        )

        channel.set_permissions.side_effect = apply
        restarted = FeatureState(self.root)
        await restarted.channel_lock(ctx, channel)
        self.assertIs(
            channel.set_permissions.call_args.kwargs["overwrite"].send_messages, False
        )
        await restarted.channel_lock(ctx, channel, unlock=True)
        self.assertIs(
            channel.set_permissions.call_args.kwargs["overwrite"].send_messages, True
        )

    async def test_concurrent_maintenance_toggles_commit_both_changes(self):
        import asyncio

        results = await asyncio.gather(
            self.state.set_maintenance(), self.state.set_maintenance()
        )
        self.assertEqual(results, [True, False])
        self.assertFalse(FeatureState(self.root).data["maintenance"])

    async def test_snapshot_failure_prevents_discord_mutation(self):
        ctx, channel = self.lock_context()
        with patch("utilities.utility_features.save_json", side_effect=OSError()):
            with self.assertRaises(OSError):
                await self.state.channel_lock(ctx, channel)
        channel.set_permissions.assert_not_awaited()
        self.assertNotIn("locks", self.state.data)

    async def test_unlock_refuses_conflicting_permission_change(self):
        ctx, channel = self.lock_context(True)
        await self.state.channel_lock(ctx, channel)
        channel.overwrites_for.return_value = discord.PermissionOverwrite(
            send_messages=None
        )
        channel.overwrites_for.side_effect = None
        result = await self.state.channel_lock(ctx, channel, unlock=True)
        self.assertIn("Nothing was overwritten", result)
        self.assertEqual(channel.set_permissions.await_count, 1)

    async def test_maintenance_persists_and_owner_can_recover(self):
        ctx = context()
        ctx.command = NS(name="ping")
        ctx.bot = NS(is_owner=AsyncMock(return_value=False))
        await self.state.set_maintenance(True)
        restored = FeatureState(self.root)
        self.assertFalse(await restored.maintenance_check(ctx))
        self.assertEqual(ctx.send.await_args.kwargs["embed"].color.value, theme.WARNING)
        ctx.command.name = "maintenance"
        ctx.bot.is_owner.return_value = True
        self.assertTrue(await restored.maintenance_check(ctx))
        await restored.set_maintenance(False)
        self.assertFalse(FeatureState(self.root).data["maintenance"])

    async def test_poll_votes_replace_previous_and_creator_closes(self):
        ctx = context()
        view = PollView(ctx, "Pick one", ["A", "B"])
        interaction = NS(
            user=NS(id=7, bot=False),
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
        )
        await view.children[0].callback(interaction)
        await view.children[1].callback(interaction)
        self.assertEqual(view.votes, {7: 1})
        await view.close_poll(interaction)
        self.assertFalse(view.closed)
        interaction.user.id = ctx.author.id
        await view.close_poll(interaction)
        self.assertTrue(view.closed)
        self.assertTrue(all(c.disabled for c in view.children))
        await view.children[0].callback(interaction)
        self.assertEqual(view.votes, {7: 1})

    async def test_poll_deadline_cannot_be_extended_by_votes(self):
        view = PollView(context(), "Pick one", ["A", "B"])
        view.deadline = 0
        interaction = NS(
            user=NS(id=7, bot=False),
            response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
        )
        await view.children[0].callback(interaction)
        self.assertEqual(view.votes, {})
        view.message = NS(edit=AsyncMock())
        await view.on_timeout()
        self.assertTrue(view.closed)
        self.assertTrue(view.is_finished())

    async def test_poll_input_limits_and_duplicate_choices(self):
        from unittest.mock import patch
        from database.configuration import Configuration
        command = botmod.bot.get_command("poll")
        for text in ["Q|A", "Q|A|a", "Q|A|B|C|D|E", "Q||B", "Q|" + ("A" * 81) + "|B"]:
            ctx = context()
            ctx.clean_prefix = "."
            await command.callback(ctx, text=text)
            self.assertNotIn("view", ctx.send.call_args.kwargs)
        ctx = context()
        ctx.guild, ctx.channel = NS(id=991), NS(id=992)
        message = NS(id=993, edit=AsyncMock())
        ctx.send.return_value = message
        with patch.object(Configuration, "put") as save:
            await command.callback(ctx, text="30m|Q|A|B")
        view = message.edit.call_args.kwargs["view"]
        self.assertIsInstance(view, PollView)
        save.assert_called_once()
        self.assertEqual(view.record["message"], 993)
        view.stop()

    async def test_timestamp_requires_timezone_and_formats_same_instant(self):
        command = botmod.bot.get_command("timestamp")
        for value in ["2026-12-25T18:00", "invalid", "1900-01-01T00:00Z"]:
            ctx = context()
            await command.callback(ctx, when=value)
            self.assertIn("time zone", ctx.send.call_args.args[0])
        first, second = context(), context()
        await command.callback(first, when="2026-12-25T18:00+01:00")
        await command.callback(second, when="2026-12-25T17:00Z")
        self.assertEqual(
            first.send.call_args.kwargs["embed"].description,
            second.send.call_args.kwargs["embed"].description,
        )

    async def test_choose_returns_one_of_supplied_options(self):
        ctx = context()
        await botmod.bot.get_command("choose").callback(ctx, options="pizza | pasta")
        self.assertIn(
            ctx.send.call_args.kwargs["embed"].description, ("## 👉 pizza", "## 👉 pasta")
        )

    def test_channel_emoji_removal_preserves_names(self):
        examples = {"🎵・general": "general", "👩🏽‍🔧 Staff 🇬🇧": "Staff",
                    "1️⃣-Events": "Events", "<:star:12345> news": "news",
                    "🌙": "", "Café #2": "Café #2", "news-": "news-"}
        for old, new in examples.items():
            with self.subTest(old=old):
                self.assertEqual(without_channel_emojis(old), new)

    async def test_rename_confirmation_skips_stale_names_and_changed_permissions(self):
        ctx = context()
        ctx.bot = NS(feature_state=NS(maintenance_reason=None))
        ctx.guild.fetch_member = AsyncMock(return_value=ctx.author)
        channel = NS(name="staff-updated", type=discord.ChannelType.text, edit=AsyncMock(),
                     permissions_for=lambda member: discord.Permissions(view_channel=True, manage_channels=True))
        ctx.guild.fetch_channel = AsyncMock(return_value=channel)
        interaction = NS(guild=ctx.guild, user=ctx.author, response=NS(defer=AsyncMock()),
                         edit_original_response=AsyncMock())
        view = ChannelRenamePreview(ctx, [(123, "old", "clean")])
        await view.confirm.callback(interaction)
        channel.edit.assert_not_awaited()
        channel.name = "old"
        channel.permissions_for = lambda member: discord.Permissions(view_channel=True, manage_channels=False)
        view = ChannelRenamePreview(ctx, [(123, "old", "clean")])
        await view.confirm.callback(interaction)
        channel.edit.assert_not_awaited()
        channel.permissions_for = lambda member: discord.Permissions(view_channel=True, manage_channels=True)
        view = ChannelRenamePreview(ctx, [(123, "old", "clean")])
        await view.confirm.callback(interaction)
        self.assertEqual(channel.edit.await_args.kwargs["name"], "clean")

    async def test_recognition_card_checks_service_urls_and_preserves_art_colour(self):
        from tests.test_artwork import png

        with patch("utilities.service_commands.download_artwork",
                   AsyncMock(return_value=png((30, 60, 90, 255), (32, 32)))) as fetch:
            embed, view = await recognition_result({
                "title": "A track", "artist": "An artist", "album": "An album", "release_date": "2024-08-16",
                "spotify": {"album": {"images": [{"url": "https://unsupported.invalid/a"},
                                                 {"url": "https://i.scdn.co/image/cover"}]},
                            "external_urls": {"spotify": "https://open.spotify.com/track/abc"}},
                "apple_music": {"url": "https://unsupported.invalid/not-apple"},
            })
        self.assertEqual(embed.colour.value, 0x1E3C5A)
        self.assertEqual(embed.thumbnail.url, "https://i.scdn.co/image/cover")
        self.assertEqual([item.label for item in view.children], ["Spotify"])
        self.assertIn("Released <t:", embed.description)
        self.assertEqual(fetch.await_args.args[0], embed.thumbnail.url)

    async def test_profile_status_and_invisible_are_truthful(self):
        ctx = context()
        ctx.guild.default_role = object()
        target = NS(
            name="Member",
            discriminator="0",
            id=4,
            created_at=discord.utils.utcnow(),
            joined_at=None,
            roles=[],
            top_role=NS(mention="role"),
            activity=None,
        )
        for status, label in [
            ("online", "🟢 Online"),
            ("idle", "🌙 Idle"),
            ("dnd", "🔴 Do not disturb"),
            ("offline", "⚫ Offline / Invisible"),
        ]:
            target.status = status
            view = ProfileView(ctx, target, presences=True)
            self.assertIn(
                label,
                next(f.value for f in view.overview().fields if f.name == "Status"),
            )
            view.stop()
        self.assertTrue(botmod.bot.intents.presences)

    async def test_new_commands_are_registered_and_documented(self):
        for name in [
            "serverinfo",
            "channelinfo",
            "roleinfo",
            "poll",
            "choose",
            "timestamp",
            "uptime",
            "lock",
            "unlock",
            "maintenance",
        ]:
            self.assertIsNotNone(botmod.bot.get_command(name))
            self.assertTrue(botmod.bot.get_command(name).help)
        from utilities.community_commands import CommunityCommands

        await botmod.bot.add_cog(CommunityCommands())
        self.addAsyncCleanup(botmod.bot.remove_cog, "Community")
        for name in (
            "search",
            "randomwiki",
            "joke",
            "trivia",
            "roll",
            "eightball",
            "cat",
            "avatar",
            "banner",
            "serverbanner",
            "servericon",
        ):
            self.assertEqual(botmod.bot.get_command(name).cog_name, "Community")
        self.assertGreaterEqual(len(botmod.bot.commands), 83)
