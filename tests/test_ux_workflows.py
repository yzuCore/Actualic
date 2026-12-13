"""Checks for command compatibility, shared policy and interactive UX."""

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from discord.ext import commands
from core.command_ui import CATEGORIES, HelpView, UsageError, command_detail
from community.music_ui import music_card
from security.staff_commands import StaffCommands, StaffSetup, VerificationSetup
from security.ops_cog import StaffOperations
from tests.test_staff_operations import fixtures


class UXTests(unittest.IsolatedAsyncioTestCase):
    async def test_shortcuts_share_cooldown_and_legacy_music_still_exists(self):
        from bot import bot

        old = bot.get_command("music")
        for name in (
            "play",
            "skip",
            "queue",
            "np",
            "pause",
            "resume",
            "loop",
            "join",
            "disconnect",
        ):
            shortcut = bot.get_command(name)
            self.assertIs(shortcut._buckets, old._buckets)
            with self.assertRaises(commands.NoPrivateMessage):
                await shortcut.checks[0](NS(guild=None))
        with patch.object(old, "_callback", new_callable=AsyncMock) as callback:
            ctx = NS()
            await bot.get_command("play").callback(ctx, query="Stay by Rihanna")
            callback.assert_awaited_once_with(ctx, "play", query="Stay by Rihanna")

    async def test_shortcuts_and_groups_are_discoverable_with_custom_prefix(self):
        from bot import bot

        cog = StaffCommands(NS(ops=Mock()))
        self.assertEqual(
            {"staff", "appeals", "scam", "verification", "automation"},
            {cmd.name for cmd in cog.get_commands()},
        )
        self.assertTrue(
            {cmd.name for cmd in cog.get_commands()} <= CATEGORIES["Staff & safety"]
        )
        ctx = NS(clean_prefix="!", author=NS(id=4))
        detail = command_detail(ctx, bot.get_command("np"))
        self.assertEqual(detail.title, "!nowplaying")
        self.assertTrue(any("!np" in f.value for f in detail.fields))
        self.assertIn("!play", HelpView(ctx, bot).embed().fields[0].value)

    async def test_queue_and_now_playing_have_bounded_fields(self):
        track = NS(
            source_name="soundcloud",
            title="A" * 400,
            author="B" * 200,
            duration=200000,
            stream=False,
            artwork_url="https://example.com/art",
        )
        player = NS(
            current=track,
            _next=None,
            queue=[track] * 100,
            paused=False,
            position=42000,
            fetch=lambda _: "Provider issue",
        )
        embed = music_card(player, "queue")
        self.assertLessEqual(len(embed.fields[0].value), 1024)
        self.assertIn("100 queued", embed.footer.text)
        self.assertIn("Showing 8 of 100", embed.fields[0].name)
        self.assertIn("`01`", embed.fields[0].value)
        current = music_card(player, "nowplaying")
        self.assertTrue(any("0:42 / 3:20" in f.value for f in current.fields))

    async def test_staff_editor_rechecks_permission_and_merges_rule_edits(self):
        guild, owner, staff = fixtures()
        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            bot = Mock()
            bot.get_command.return_value = None
            bot.feature_state = NS(data={})
            impl = StaffOperations(bot, Path(tmp))
            bot.staff_ops = impl.ops
            await impl.ops.store.start()
            cog = StaffCommands(impl)
            ctx = NS(
                guild=guild, author=owner, clean_prefix="!", bot=bot, send=AsyncMock()
            )
            await asyncio.gather(
                cog.append_rule(
                    ctx,
                    {
                        "trigger": "command",
                        "match": "welcome",
                        "action": "reply",
                        "text": "Welcome",
                    },
                ),
                cog.append_rule(
                    ctx,
                    {
                        "trigger": "command",
                        "match": "links",
                        "action": "reply",
                        "text": "Links",
                    },
                ),
            )
            self.assertEqual(len(impl.ops.config(guild)["automation"]["rules"]), 2)
            panel = StaffSetup(ctx, impl.ops, "verification")
            modal = VerificationSetup(panel)
            self.assertEqual(len(modal.children), 3)
            guild.fetch_member = AsyncMock(return_value=staff)
            with self.assertRaises(UsageError):
                await panel.current_member(NS(guild=guild, user=owner), "verification")

    async def test_help_legend_and_partial_or_keyword_search(self):
        from bot import bot
        from core.command_ui import search_help

        ctx = NS(clean_prefix="!", author=NS(id=4))
        legend = HelpView(ctx, bot).embed().fields[-1].value
        for text in ("is required", "is optional", "type the brackets", "!roll 2d6"):
            self.assertIn(text, legend)
        self.assertEqual(search_help(ctx, bot, "!nowplay").title, "!nowplaying")
        self.assertEqual(search_help(ctx, bot, "timeout").title, "!mute")  # exact alias
        self.assertIn("`!timeout`", search_help(ctx, bot, "timeout").fields[1].value)
        self.assertEqual(search_help(ctx, bot, "panel").title, "Matching commands")

    async def test_record_pages_keep_original_branding_and_count(self):
        import discord
        from core.command_ui import PagesView, record_pages

        original = discord.Embed(title="Moderation history", colour=0xD4613C)
        original.set_thumbnail(url="https://example.com/avatar")
        original.set_footer(text="6 recorded cases")
        for i in range(6):
            original.add_field(name=f"Case {i}", value="Example")
        view = PagesView(NS(author=NS(id=4)), record_pages(None, original))
        view.page = 1
        page = view.embed()
        self.assertEqual(page.colour, original.colour)
        self.assertEqual(page.thumbnail.url, original.thumbnail.url)
        self.assertEqual(page.footer.text, "6 recorded cases · Page 2/2")
        self.assertEqual(len(original.fields), 6)

    async def test_failed_recording_offers_picker_without_retrying_on_normal_completion(self):
        import lavalink
        from community.music import search_player_type

        player = search_player_type(lavalink)(100, NS(manager=NS(client=NS())))
        callback = Mock()
        player.store("offer_recording_retry", callback)
        track = NS(extra={})
        with patch.object(lavalink.DefaultPlayer, "handle_event", new_callable=AsyncMock):
            await player.handle_event(lavalink.events.TrackEndEvent(player, track, NS(value="finished")))
            callback.assert_not_called()
            await player.handle_event(lavalink.events.TrackEndEvent(player, track, NS(value="loadFailed")))
            callback.assert_called_once_with(player, track)

    async def test_lavalink_clock_reanchors_on_pause_resume_and_track_start(self):
        import lavalink
        from community.music import search_player_type

        node = NS(
            manager=NS(client=NS()),
            update_player=AsyncMock(
                side_effect=[
                    {"paused": True, "state": {"position": 17500, "time": 200}},
                    {"paused": False, "state": {"position": 17500, "time": 300}},
                ]
            ),
        )
        player = search_player_type(lavalink)(100, node)
        player.channel_id = 10
        player.current = NS(title="Song", duration=125500, is_stream=False)
        with patch("lavalink.player.monotonic", return_value=50), patch(
            "community.music.time.monotonic", return_value=50
        ):
            await player.set_pause(True)
            self.assertEqual(player.position, 17500)
            await player.set_pause(False)
            self.assertEqual(player.position, 17500)
        with patch("lavalink.player.monotonic", return_value=52):
            self.assertEqual(player.position, 19500)
        for loop in (0, 1, 2):
            player.loop = loop
            player._last_position = (
                0  # DefaultPlayer.play resets this before TrackStartEvent.
            )
            with patch("lavalink.player.monotonic", return_value=90), patch(
                "community.music.time.monotonic", return_value=90
            ):
                await player.handle_event(
                    lavalink.events.TrackStartEvent(player, player.current)
                )
                self.assertEqual(player.position, 0)

    async def test_track_transition_stream_and_unknown_duration_cards(self):
        from community.music_ui import clock

        self.assertEqual(clock(125999), "2:05")
        live = NS(
            source_name="soundcloud", title="Live", duration=2**63 - 1, is_stream=True
        )
        player = NS(
            current=live, _next=None, queue=[], paused=False, fetch=lambda _: None
        )
        self.assertEqual(
            music_card(player, "nowplaying").fields[0].value, "Live stream"
        )
        upcoming = NS(
            source_name="soundcloud", title="Next", duration=61000, is_stream=False
        )
        player._next = upcoming
        card = music_card(player, "nowplaying")
        self.assertIn("Next", card.description)
        self.assertEqual(card.fields[0].value, "1:01")
        player._next = None
        player.current = NS(source_name="soundcloud", title="Unknown", duration=None)
        self.assertEqual(
            music_card(player, "nowplaying").fields[0].value, "Unavailable"
        )

    async def test_live_card_refreshes_start_pause_resume_and_end(self):
        from community.music_ui import refresh_playback_card

        track = NS(
            source_name="soundcloud",
            title="Song",
            author="Artist",
            duration=80000,
            is_stream=False,
        )
        player = NS(
            current=None,
            _next=track,
            queue=[],
            paused=False,
            position=0,
            fetch=lambda _: None,
        )
        initial = music_card(player, "nowplaying")
        initial.colour = 0x123456
        self.assertEqual(initial.title, "Starting track")
        message = NS(embeds=[initial], edit=AsyncMock())
        steps = iter(
            [
                (track, None, False, 10000),
                (track, None, True, 20000),
                (track, None, False, 20000),
                (track, None, False, 30000),
                (None, None, False, 0),
            ]
        )

        async def advance(_):
            player.current, player._next, player.paused, player.position = next(steps)

        with patch("community.music_ui.asyncio.sleep", side_effect=advance):
            await refresh_playback_card(message, player, track, lambda: True)

        edits = [call.kwargs["embed"] for call in message.edit.await_args_list]
        self.assertTrue(all(embed.colour.value == 0x123456 for embed in edits))
        self.assertEqual(
            [embed.title for embed in edits],
            ["Now playing", "Paused", "Now playing", "Now playing", "Playback ended"],
        )
        self.assertIn("▰▱▱▱▱▱▱▱", edits[0].fields[0].value)
        self.assertIn("0:10 / 1:20", edits[0].fields[0].value)
        self.assertNotIn("`", edits[0].fields[0].value)
        self.assertTrue(edits[0].fields[0].inline)
        self.assertIn("0:20 / 1:20", edits[1].fields[0].value)
        self.assertIn("0:20 / 1:20", edits[2].fields[0].value)
        self.assertIn("0:30 / 1:20", edits[3].fields[0].value)
        self.assertTrue(
            all("view" not in call.kwargs for call in message.edit.await_args_list)
        )

    async def test_playback_refresh_does_not_edit_fallback_plain_text(self):
        from community.music_ui import refresh_playback_card

        message = NS(embeds=[], edit=AsyncMock())
        await refresh_playback_card(message, None, None, lambda: False)
        message.edit.assert_not_awaited()


class ReceiptLayoutTests(unittest.TestCase):
    def test_moderation_receipts_have_no_avatar_thumbnail(self):
        from types import SimpleNamespace
        from moderation.moderation_notices import receipt

        target = SimpleNamespace(id=5, mention="<@5>", display_avatar=SimpleNamespace(url="https://cdn.example/a.png"))
        ctx = SimpleNamespace(author=SimpleNamespace(mention="<@1>"), guild=None, bot=None)
        embed = receipt(ctx, target, "Timeout removed", "No reason provided.", "Not sent")
        self.assertIsNone(embed.thumbnail.url)
