from datetime import datetime, timezone
from types import SimpleNamespace as NS
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from discord.ext import commands

from community.birthdays import notice
from core import theme

from core.command_ui import ActualicContext, card
from lastfm.lastfm_features import DEFAULT_SETTINGS, index_card
from lastfm.account_views import settings_card
from management.embed_preview import problems
from security.panic import lockdown_notice, panic_preview
from tests import test_utility_features
from utilities.community_commands import dice_card
from utilities.utility_features import FeatureState, lock_card, timestamp_card, uptime_card

NOW = 1_800_000_000


def lane(phase="downloading"):
    return {"total": 5000, "downloaded": 3000, "checked": 0, "phase": phase, "started": NOW - 600}


class EmbedRedesignTests(unittest.TestCase):
    def test_every_card_fits_discord_limits(self):
        cards = [
            panic_preview([{"kind": "lock"}] * 40 + [{"kind": "slow"}] * 40 + [{"kind": "raid"}, {"kind": "invites"}]),
            panic_preview([]),
            panic_preview([{"kind": "hide"}] * 500),
            lockdown_notice(42, "x" * 400),
            lockdown_notice(42, hidden=False),
            index_card("on", "?", 1),
            index_card("off", "?", 1),
            index_card("sync", "?", 1, synced=10**9, partial=True),
            index_card("status", "?", 1, state=None),
            index_card("status", "?", 1, now=NOW, retry=NOW + 60, state={
                "published_plays": 10**9, "refreshed": NOW, "retry_at": NOW + 60, "history_page": 2,
                "progress": {"history": lane(), "recent": lane(), "review": lane("verifying")}}),
            settings_card(DEFAULT_SETTINGS, 1),
            dice_card([1_000_000] * 100),
            timestamp_card(datetime(9999, 12, 31, tzinfo=timezone.utc)),
            uptime_card(10**9),
            notice("Birthday saved: **29 February**"),
        ]
        for embed in cards:
            with self.subTest(title=embed.title):
                self.assertEqual(problems(embed), [])
                self.assertLessEqual(len(embed.fields), 4)

    def test_dice_lead_with_the_total_and_cap_the_chips(self):
        self.assertEqual(dice_card([17]).description, "## 🎲 17")
        many = dice_card([1_000_000] * 100)
        self.assertTrue(many.description.startswith("## 🎲 100,000,000\n"))
        self.assertLessEqual(len(many.description), 1100)
        self.assertTrue(many.description.endswith("more"))
        self.assertEqual((many.fields, many.footer.text), ([], None))

    def test_index_status_drops_lifetime_disclaimer_and_shows_lanes(self):
        embed = index_card("status", "?", 7, now=NOW, state={
            "published_plays": 48213, "refreshed": NOW - 60, "retry_at": 0, "history_page": 0,
            "progress": {}})
        self.assertEqual(embed.description, "## 48,213\n-# scrobbles synced")
        self.assertEqual({f.name: f.value for f in embed.fields},
                         {"Older history": "Complete", "New listens": "Up to date"})
        self.assertEqual(embed.footer.text, "Last sync")
        self.assertNotIn("lifetime", str(embed.to_dict()).casefold())
        busy = index_card("status", "?", 7, now=NOW, retry=NOW + 90, state={
            "published_plays": 1, "refreshed": 0, "retry_at": 0, "history_page": 4, "progress": {}})
        self.assertIn(f"retrying <t:{NOW + 90}:R>", busy.description)
        self.assertEqual(busy.fields[0].value, "Importing")
        self.assertIn("first sync", busy.footer.text)

    def test_index_off_state_points_to_joining(self):
        embed = index_card("status", "!", 7, state=None)
        self.assertEqual(embed.colour.value, theme.BRAND)
        self.assertIn("`!fmindex on`", embed.description)

    def test_settings_card_is_grouped_and_readable(self):
        embed = settings_card(dict(DEFAULT_SETTINGS, color="#ff8800", reactions="heart", album=False), 0xFF8800)
        self.assertEqual([f.name for f in embed.fields], ["Look", "Shows"])
        self.assertIn("Colour · `#FF8800`", embed.fields[0].value)
        self.assertIn("Album · Off", embed.fields[1].value)
        self.assertIn("Reactions · **Heart**", embed.fields[1].value)
        self.assertNotIn("True", embed.fields[1].value)

    def test_panic_preview_counts_each_step(self):
        embed = panic_preview([{"kind": "lock"}] * 3 + [{"kind": "slow"}])
        self.assertEqual(embed.colour.value, theme.SECURITY)
        self.assertIn("Lock **3** public channels", embed.description)
        self.assertIn("Slow down **1** channel", embed.description)
        self.assertNotIn("invites", embed.description)
        self.assertIn("restored", embed.footer.text)
        self.assertEqual(panic_preview([]).colour.value, theme.BRAND)
        self.assertIn("staff roles can still see", panic_preview([{"kind": "hide"}]).description)

    def test_lockdown_notice_says_why_and_who(self):
        fields = {field.name: field.value for field in lockdown_notice(42, "raid").fields}
        self.assertEqual(fields, {"Reason": "raid", "Started by": "<@42>"})
        self.assertEqual(lockdown_notice(42).fields[0].value, "No reason given")

    def test_timestamp_lists_copyable_formats(self):
        embed = timestamp_card(datetime(2026, 12, 25, 18, tzinfo=timezone.utc))
        value = embed.fields[0].value
        for style in "FDtfR":
            self.assertIn(f"`<t:1798221600:{style}>`", value)

    def test_uptime_drops_seconds_once_it_has_hours(self):
        self.assertEqual(uptime_card(3 * 86400 + 4 * 3600 + 720).description, "🕒 Online for **3d 4h 12m**")
        self.assertEqual(uptime_card(75).description, "🕒 Online for **1m 15s**")


class CustomResponseTests(unittest.IsolatedAsyncioTestCase):
    async def send(self, name, config, embed, classic):
        ctx = object.__new__(ActualicContext)
        author = NS(display_name="Mocha", guild=NS(name="Server", member_count=3))
        guild = NS(id=1, me=None)
        ctx.message = NS(author=author, guild=guild, channel=NS())
        ctx.bot = NS(community=NS(enabled=lambda *_: True, config=lambda _: {"responses": {name: config}}))
        ctx.command = NS(name=name, qualified_name=name, extras={})
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as sent:
            await ctx.send(embed=embed, classic=classic)
        self.assertNotIn("classic", sent.await_args.kwargs)
        return sent.await_args

    async def test_custom_text_keeps_the_plain_result_and_fields(self):
        classic = card("Dice roll", "**2d6**")
        classic.add_field(name="Total", value="9")
        new = dice_card([4, 5])
        text = await self.send("roll", {"text": "Rolled {result}", "style": "text"}, new, classic)
        self.assertEqual(text.args[0], "Rolled **2d6**")
        styled = (await self.send("roll", {"text": "Nice, {user}", "style": "embed"}, new, classic)).kwargs["embed"]
        self.assertEqual(styled.description, "Nice, Mocha")
        self.assertEqual(styled.fields[0].value, "9")

    async def test_without_custom_text_the_new_layout_is_sent(self):
        new = dice_card([4, 5])
        for config in ({}, {"colour": 0x123456}):
            embed = (await self.send("roll", config, new, card("Dice roll", "old"))).kwargs["embed"]
            self.assertEqual(embed.description, new.description)


class LockCardTests(unittest.IsolatedAsyncioTestCase):
    lock_context = test_utility_features.FeatureTests.lock_context

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = FeatureState(self.root)

    async def test_lock_card_recognises_real_lock_results(self):
        ctx, channel = self.lock_context()
        channel.mention = "<#200>"
        locked = lock_card(channel, await self.state.channel_lock(ctx, channel))
        self.assertIn("<#200> is locked.", locked.description)
        self.assertEqual((locked.title, locked.footer.text), (None, None))
        again = lock_card(channel, await self.state.channel_lock(ctx, channel))
        self.assertNotIn("is locked.", again.description)
        self.assertEqual(again.colour.value, theme.WARNING)
        unlocked = lock_card(channel, await FeatureState(self.root).channel_lock(ctx, channel, unlock=True), unlock=True)
        self.assertIn("<#200> is unlocked.", unlocked.description)
        nothing = lock_card(channel, await FeatureState(self.root).channel_lock(ctx, channel, unlock=True), unlock=True)
        self.assertNotIn("is unlocked.", nothing.description)
        self.assertEqual(nothing.colour.value, theme.WARNING)

