"""Image moderation pilot. Fixtures are synthetic, benign images drawn with
Pillow; a fake classifier stands in for the model, so nothing here needs
onnxruntime or real content."""

import asyncio
import importlib.util
import io
import unittest
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from core.command_input import OwnerSettingsRequired
from core.command_ui import BriefUsageError
from security import image_safety as s


def picture(size=(320, 240), fmt="PNG", colour=(40, 120, 200)):
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, fmt)
    return out.getvalue()


class PrepareTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("numpy"), "numpy (config/requirements-image.txt) isn't installed here.")
    def test_common_image_formats_are_prepared_at_the_model_size(self):
        for fmt in ("PNG", "JPEG", "WEBP", "GIF"):
            self.assertEqual(s.prepare(picture(fmt=fmt)).shape, (1, 3, 224, 224))

    def test_refuses_oversized_and_unsupported_images(self):
        with self.assertRaisesRegex(ValueError, "too large"):
            s.prepare(b"x" * (s.MAX_BYTES + 1))
        bomb = io.BytesIO()
        Image.new("1", (20000, 20000)).save(bomb, "PNG")  # A few KB that would decode to 400 MP.
        with self.assertRaisesRegex(ValueError, "too many pixels"):
            s.prepare(bomb.getvalue())
        bmp = io.BytesIO()
        Image.new("RGB", (10, 10)).save(bmp, "BMP")
        with self.assertRaises((ValueError, OSError)):
            s.prepare(bmp.getvalue())

    def test_image_verdict_needs_a_high_enough_score(self):
        self.assertEqual(s.verdict({"NSFW": 0.9, "NSFL": 0.0, "SFW": 0.1}, 0.85), ("Possible NSFW", 0.9))
        self.assertIsNone(s.verdict({"NSFW": 0.8, "NSFL": 0.0, "SFW": 0.2}, 0.85))
        # The model's gore class has little training data, so it needs a higher score.
        self.assertIsNone(s.verdict({"NSFW": 0.0, "NSFL": 0.87, "SFW": 0.13}, 0.85))
        self.assertEqual(s.verdict({"NSFW": 0.0, "NSFL": 0.95, "SFW": 0.05}, 0.85)[0], "Possible graphic violence")

    def test_missing_model_is_unavailable(self):
        classifier = s.Classifier("does-not-exist.onnx")
        self.assertFalse(classifier.available())
        with self.assertRaises(s.ImageSafetyUnavailable):
            classifier.load()


class Channel:
    def __init__(self, cid, *, public=True, nsfw=False, manage=False):
        self.id, self.mention, self.public, self.nsfw, self.manage = cid, f"<#{cid}>", public, nsfw, manage
        self.send = AsyncMock()

    def is_nsfw(self):
        return self.nsfw

    def permissions_for(self, who):
        if getattr(who, "is_default", False):
            return discord.Permissions(view_channel=self.public)
        return discord.Permissions(view_channel=True, send_messages=True, embed_links=True,
                                   manage_messages=self.manage or getattr(who, "staff", False))


class PilotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = {}
        self.community = NS(config=lambda gid: self.settings.get(gid, {}),
                            change=lambda gid, **kw: self.settings.setdefault(gid, {}).update(kw))
        self.general = Channel(1)
        self.review = Channel(2, public=False)
        self.channels = {1: self.general, 2: self.review}
        self.guild = NS(id=10, owner_id=99, default_role=NS(is_default=True), me=NS(),
                        get_channel=self.channels.get, get_member=lambda uid: NS(id=uid, staff=uid == 50, mention=f"<@{uid}>"),
                        fetch_member=AsyncMock(side_effect=lambda uid: NS(id=uid)))
        self.scores = {"NSFL": 0.01, "NSFW": 0.02, "SFW": 0.97}
        classifier = NS(classify=lambda data: self.scores, available=lambda: True)
        self.bot = NS(community=self.community, add_view=Mock())
        self.cog = s.ImageSafety(self.bot, classifier)
        self.settings[10] = {s.CONFIG: {"enabled": True, "review": 2, "channels": [1]}}

    def message(self, channel=None, *, attachments=1, kind="image/png", size=1000, bot=False):
        channel = channel or self.general
        files = [NS(content_type=kind, size=size, width=320, height=240, read=AsyncMock(return_value=picture()))
                 for _ in range(attachments)]
        return NS(guild=self.guild, channel=channel, author=NS(id=5, bot=bot, mention="<@5>"), attachments=files,
                  jump_url="https://discord.com/channels/10/1/77", delete=AsyncMock())

    async def drain(self):
        while not self.cog.queue.empty():
            message, attachment = self.cog.queue.get_nowait()
            await self.cog.check(message, attachment)

    async def test_only_enabled_channels_and_eligible_images_are_queued(self):
        await self.cog.on_message(self.message(Channel(3)))
        await self.cog.on_message(self.message(kind="application/pdf"))
        await self.cog.on_message(self.message(size=s.MAX_BYTES + 1))
        await self.cog.on_message(self.message(bot=True))
        await self.cog.on_message(self.message(Channel(1, nsfw=True)))
        self.assertEqual(self.cog.queue.qsize(), 0)
        await self.cog.on_message(self.message(attachments=6))
        self.assertEqual(self.cog.queue.qsize(), s.PER_MESSAGE)
        self.settings[10][s.CONFIG]["enabled"] = False
        await self.cog.on_message(self.message())
        self.assertEqual(self.cog.queue.qsize(), s.PER_MESSAGE)

    async def test_whole_server_covers_new_channels_and_threads_but_not_exemptions(self):
        self.guild.system_channel = self.guild.rules_channel = None
        self.guild.text_channels = [self.review, self.general]
        self.channels[3] = Channel(3)
        await self.cog.set_scope(self.guild, 99, True, here=self.general)
        self.review.send.assert_not_awaited()
        self.general.send.assert_awaited_once()  # One notice for the whole server, where the owner is.
        await self.cog.set_exempt(self.guild, 99, [self.channels[3]])
        cfg = self.cog.config(10)
        thread, skipped = Channel(40), Channel(41)
        thread.parent_id, skipped.parent_id = 9, 3
        for channel, checked in ((Channel(9), True), (thread, True), (self.channels[3], False), (skipped, False),
                                 (self.review, False)):
            self.assertIs(s.covers(cfg, channel), checked, channel.id)
        self.assertIn("whole server, except 1 channel", self.cog.status(self.guild).description)
        await self.cog.set_scope(self.guild, 99, False)
        cfg = self.cog.config(10)
        self.assertEqual((s.covers(cfg, self.general), s.covers(cfg, Channel(9))), (True, False))
        self.assertFalse(s.covers(dict(cfg, scope="server", enabled=False), self.general))

    async def test_queue_depth_and_rate_are_bounded(self):
        with patch.object(s, "GUILD_RATE", (1000, 60.0)):
            for _ in range(s.QUEUE_DEPTH + 5):
                await self.cog.on_message(self.message())
        self.assertEqual(self.cog.queue.qsize(), s.QUEUE_DEPTH)
        self.assertEqual(self.cog.dropped, 5)  # One per overflowing message.
        self.cog.queue = asyncio.Queue(s.QUEUE_DEPTH)
        with patch.object(s, "GUILD_RATE", (2, 60.0)):
            self.cog.windows.clear()
            for _ in range(5):
                await self.cog.on_message(self.message())
        self.assertEqual(self.cog.queue.qsize(), 2)

    async def test_possible_match_goes_to_reviewers_without_the_image(self):
        self.scores = {"NSFL": 0.0, "NSFW": 0.93, "SFW": 0.07}
        message = self.message()
        await self.cog.on_message(message)
        await self.drain()
        sent = self.review.send.await_args.kwargs
        embed = sent["embed"]
        self.assertEqual(embed.title, "Possible NSFW")
        self.assertIn("https://discord.com/channels/10/1/77", embed.description)
        self.assertEqual(embed.fields[0].value, "93%")
        self.assertNotIn("file", sent)
        self.assertNotIn("files", sent)
        self.assertIsNone(embed.image.url)
        message.delete.assert_not_awaited()  # The pilot never removes anything.
        self.assertEqual(self.cog.stats[10], {"scanned": 1, "flagged": 1})

    async def test_benign_public_review_and_changed_settings_send_nothing(self):
        await self.cog.on_message(self.message())
        await self.drain()
        self.review.send.assert_not_awaited()
        self.scores = {"NSFL": 0.0, "NSFW": 0.95, "SFW": 0.05}
        self.review.public = True
        await self.cog.on_message(self.message())
        await self.drain()
        self.review.send.assert_not_awaited()
        self.review.public = False
        message = self.message()
        await self.cog.on_message(message)
        self.settings[10][s.CONFIG]["channels"] = []  # Removed while the image waited.
        await self.drain()
        self.review.send.assert_not_awaited()

    async def test_failures_skip_one_image_without_stopping(self):
        self.cog.classifier = NS(classify=Mock(side_effect=s.ImageSafetyUnavailable("missing")))
        await self.cog.on_message(self.message())
        await self.drain()
        self.assertEqual(self.cog.stats[10], {"skipped": 1})

    async def test_only_authorised_reviewers_record_outcomes(self):
        view = s.ReviewView(self.cog)
        embed = discord.Embed(title="Possible NSFW").set_footer(text="Pilot check · channel:1")
        def interaction(uid):
            return NS(guild=self.guild, user=NS(id=uid), message=NS(embeds=[embed.copy()]),
                      response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        outsider = interaction(5)
        await view.record(outsider, "dismissed")
        outsider.response.send_message.assert_awaited()
        self.assertNotIn(10, self.cog.stats)
        reviewer = interaction(50)
        await view.record(reviewer, "dismissed")
        self.assertEqual(self.cog.stats[10], {"dismissed": 1})
        self.assertIn("Not a problem", reviewer.response.edit_message.await_args.kwargs["embed"].fields[-1].value)

    async def test_owner_setup_checks_and_monitoring_notice(self):
        owner = NS(guild=self.guild, author=NS(id=99), clean_prefix="?", send=AsyncMock())
        self.settings[10] = {}
        with self.assertRaises(OwnerSettingsRequired):
            await s.ImageSafety.turn_on.callback(self.cog, NS(guild=self.guild, author=NS(id=5)), self.review)
        with self.assertRaisesRegex(BriefUsageError, "can't see"):
            await s.ImageSafety.turn_on.callback(self.cog, owner, Channel(4, public=True))
        with patch("security.image_safety.require_server_owner"):
            await s.ImageSafety.turn_on.callback(self.cog, owner, self.review)
            await s.ImageSafety.add_channel.callback(self.cog, owner, self.general)
        self.assertEqual(self.settings[10][s.CONFIG], {"enabled": True, "review": 2, "channels": [1]})
        notice = self.general.send.await_args.kwargs["embed"]
        self.assertIn("checked automatically", notice.description)
        with self.assertRaisesRegex(BriefUsageError, "70–99"):
            await s.ImageSafety.set_threshold.callback(self.cog, owner, 50)


class ReliabilityTests(unittest.IsolatedAsyncioTestCase):
    setUp, message = PilotTests.setUp, PilotTests.message

    def test_preview_url_asks_the_media_proxy_for_a_small_copy(self):
        big = NS(proxy_url="https://media.discordapp.net/attachments/1/2/a.png?ex=1&hm=abc", width=4000, height=2000)
        url = s.preview_url(big)
        self.assertIn("width=448", url)
        self.assertIn("height=224", url)
        self.assertIn("hm=abc", url)  # Discord's signature is kept.
        small = NS(proxy_url="https://media.discordapp.net/x.png", width=300, height=200)
        self.assertEqual(s.preview_url(small), small.proxy_url)
        self.assertIsNone(s.preview_url(NS(proxy_url="https://evil.example.test/x.png", width=900, height=900)))
        self.assertIsNone(s.preview_url(NS(proxy_url=None, width=900, height=900)))

    async def test_preview_is_used_and_falls_back_to_the_original(self):
        self.bot.http = NS(get_from_cdn=AsyncMock(return_value=b"small"))
        attachment = NS(proxy_url="https://media.discordapp.net/a.png", width=100, height=100, read=AsyncMock())
        self.assertEqual(await self.cog.fetch(attachment), b"small")
        attachment.read.assert_not_awaited()
        self.bot.http.get_from_cdn.side_effect = discord.HTTPException(Mock(status=404), "gone")
        attachment.read.return_value = b"original"
        self.assertEqual(await self.cog.fetch(attachment), b"original")

    async def test_nothing_is_downloaded_when_the_model_is_missing(self):
        self.cog.classifier = NS(available=lambda: False, classify=Mock())
        message = self.message()
        await self.cog.on_message(message)
        self.assertEqual(self.cog.queue.qsize(), 0)
        message.attachments[0].read.assert_not_awaited()

    async def test_a_just_booted_host_checks_images_straight_away(self):
        # time.monotonic() counts from boot on Linux: a new CI runner or VPS starts near 0.
        with patch.object(s.time, "monotonic", return_value=5.0):
            await self.cog.on_message(self.message())
        self.assertEqual(self.cog.queue.qsize(), 1)

    async def test_a_stopped_worker_is_restarted(self):
        async def broken():
            raise RuntimeError("boom")
        self.cog.worker = asyncio.create_task(broken())
        await asyncio.sleep(0)
        self.cog.ensure_worker()
        self.assertFalse(self.cog.worker.done())
        self.cog.worker.cancel()

    async def test_status_shows_setup_progress_and_timing(self):
        self.cog.timing[10] = (2, 0.2)
        self.cog.stats[10] = {"scanned": 2}
        embed = self.cog.status(self.guild)
        self.assertEqual((embed.fields[0].name, embed.fields[0].value), ("Staff channel", "<#2>"))
        self.assertIn("100 ms average", next(f.value for f in embed.fields if f.name == "Since restart"))
        self.settings[10][s.CONFIG]["enabled"] = False  # Something is left to do, so the steps are listed.
        setup = self.cog.status(self.guild).fields[0].value
        self.assertIn("✓ Private review channel · <#2>", setup)
        self.assertIn("✓ Checking <#1>", setup)
        self.assertIn("○ Turned on", setup)

    async def test_turning_on_needs_the_model_and_a_review_channel(self):
        with patch("security.image_safety.require_server_owner"):
            self.settings[10] = {}
            with self.assertRaisesRegex(BriefUsageError, "review channel"):
                await self.cog.set_enabled(self.guild, 99, True)
            self.cog.classifier = NS(available=lambda: False)
            with self.assertRaisesRegex(BriefUsageError, "aren't available"):
                await self.cog.set_enabled(self.guild, 99, True)

    async def test_panel_channel_changes_post_notices_only_in_new_channels(self):
        third = Channel(3)
        self.channels[3] = third
        with patch("security.image_safety.require_server_owner"):
            note = await self.cog.set_channels(self.guild, 99, [self.general, third])
        third.send.assert_awaited_once()
        self.general.send.assert_not_awaited()
        self.assertEqual(self.settings[10][s.CONFIG]["channels"], [1, 3])
        self.assertIn("1 new one", note)
        with self.assertRaisesRegex(BriefUsageError, "up to"):
            await self.cog.set_channels(self.guild, 99, [Channel(i) for i in range(11)])


@unittest.skipUnless(s.Classifier().available(), "The pinned image model isn't installed here.")
class InstalledModelTests(unittest.TestCase):
    def test_benign_synthetic_images_are_not_flagged(self):
        classifier = s.Classifier()
        for colour in ((240, 200, 170), (30, 30, 30), (90, 160, 90)):
            scores = classifier.classify(picture(colour=colour))
            self.assertIsNone(s.verdict(scores, s.DEFAULT_THRESHOLD), scores)


if __name__ == "__main__":
    unittest.main()


class TestChannelTests(unittest.IsolatedAsyncioTestCase):
    setUp, message = PilotTests.setUp, PilotTests.message

    async def drain(self):
        await PilotTests.drain(self)

    def beta(self):
        self.bot.application_id = s.DEVELOPMENT_APP
        self.settings[10][s.CONFIG] = {"enabled": False, "review": 2, "channels": [], "test_channel": 7}
        self.test = Channel(7)
        self.channels[7] = self.test

    async def test_every_image_in_the_beta_test_channel_gets_a_review_card(self):
        self.beta()
        message = self.message(self.test)
        message.reply = AsyncMock()
        await self.cog.on_message(message)  # A harmless image ("a potato").
        await self.drain()
        card = self.review.send.await_args.kwargs["embed"]
        self.assertTrue(card.title.startswith("Test check"))
        self.assertIn("Wouldn't be flagged", card.description)
        self.assertIn("SFW `97%`", message.reply.await_args.args[0])
        message.delete.assert_not_awaited()

    async def test_production_never_runs_test_channels(self):
        self.beta()
        self.bot.application_id = 1547018483940982844  # Production app.
        message = self.message(self.test)
        await self.cog.on_message(message)
        self.assertEqual(self.cog.queue.qsize(), 0)
        with self.assertRaisesRegex(BriefUsageError, "beta bot"):
            await self.cog.set_test_channel(self.guild, 99, self.test)

    async def test_reviewers_can_mark_test_cards_while_the_pilot_is_off(self):
        self.beta()
        view = s.ReviewView(self.cog)
        embed = discord.Embed(title="Test check").set_footer(text="Test check · channel:7")
        reviewer = NS(guild=self.guild, user=NS(id=50), message=NS(embeds=[embed]),
                      response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        await view.record(reviewer, "confirmed")
        reviewer.response.edit_message.assert_awaited()

    async def test_owner_sets_and_clears_the_test_channel(self):
        self.beta()
        with patch("security.image_safety.require_server_owner"):
            await self.cog.set_test_channel(self.guild, 99, None)
            self.assertNotIn("test_channel", self.settings[10][s.CONFIG])
            note = await self.cog.set_test_channel(self.guild, 99, self.test)
        self.assertEqual(self.settings[10][s.CONFIG]["test_channel"], 7)
        self.assertIn("whatever it shows", note)


class ReactionTests(unittest.IsolatedAsyncioTestCase):
    setUp, message = PilotTests.setUp, PilotTests.message

    async def drain(self):
        await PilotTests.drain(self)

    def flagged(self, action, seconds=600):
        self.scores = {"NSFL": 0.0, "NSFW": 0.95, "SFW": 0.05}
        self.settings[10][s.CONFIG].update(action=action, seconds=seconds)

    async def test_alert_is_the_default_and_touches_nobody(self):
        self.scores = {"NSFL": 0.0, "NSFW": 0.95, "SFW": 0.05}
        with patch("security.auto_actions.punish", AsyncMock()) as punish:
            await self.cog.on_message(self.message())
            await self.drain()
        punish.assert_not_awaited()
        card = self.review.send.await_args.kwargs["embed"]
        self.assertIn("nothing was done", next(f.value for f in card.fields if f.name == "Action"))

    async def test_mute_uses_the_chosen_duration(self):
        self.flagged("mute", 3600)
        with patch("security.auto_actions.punish", AsyncMock(return_value="Timed out")) as punish:
            await self.cog.on_message(self.message())
            await self.drain()
        args, kwargs = punish.await_args
        self.assertEqual(args[3], "timeout")
        self.assertEqual(kwargs["seconds"], 3600)
        self.assertEqual(kwargs["source"], "imagescan")
        card = self.review.send.await_args.kwargs["embed"]
        self.assertIn("user:5", card.footer.text.replace("<@5>", ""))  # The poster, for undo.

    async def test_mute_and_warn_records_an_image_scan_warn(self):
        self.flagged("mutewarn")
        self.guild.me = NS(id=8)
        with patch("security.auto_actions.punish", AsyncMock(return_value="Timed out")), \
             patch("database.data_manager.add_case") as add_case:
            await self.cog.on_message(self.message())
            await self.drain()
        self.assertEqual(add_case.call_args.kwargs["action"], s.WARN_ACTION)
        card = self.review.send.await_args.kwargs["embed"]
        self.assertIn("Image scan warn recorded", next(f.value for f in card.fields if f.name == "Action"))

    async def test_no_warn_when_the_member_is_protected(self):
        self.flagged("mutewarn")
        with patch("security.auto_actions.punish", AsyncMock(return_value="Not applied: the member owns the server")), \
             patch("database.data_manager.add_case") as add_case:
            await self.cog.on_message(self.message())
            await self.drain()
        add_case.assert_not_called()

    async def test_turning_scanning_off_mid_action_stops_it(self):
        self.flagged("mute")
        seen = {}

        async def punish(*args, still_authorized, **kwargs):
            self.settings[10][s.CONFIG]["enabled"] = False  # The owner switched it off during the wait.
            seen["allowed"] = still_authorized()
            return "Not applied: the setting changed"

        with patch("security.auto_actions.punish", punish):
            await self.cog.on_message(self.message())
            await self.drain()
        self.assertFalse(seen["allowed"])

    async def test_raising_the_threshold_mid_action_stops_it(self):
        self.flagged("mute")
        seen = {}

        async def punish(*args, still_authorized, **kwargs):
            self.settings[10][s.CONFIG]["threshold"] = 0.99
            seen["allowed"] = still_authorized()
            return "Not applied: the setting changed"

        with patch("security.auto_actions.punish", punish):
            await self.cog.on_message(self.message())
            await self.drain()
        self.assertFalse(seen["allowed"])

    async def test_an_existing_timeout_is_never_offered_for_lifting(self):
        self.flagged("mute")
        with patch("security.auto_actions.punish", AsyncMock(return_value="Already timed out")):
            await self.cog.on_message(self.message())
            await self.drain()
        card = self.review.send.await_args.kwargs["embed"]
        self.assertNotIn("until:", card.footer.text)

    async def test_flagged_image_can_quarantine_the_sender(self):
        self.flagged("quarantine")
        with patch("security.auto_actions.punish", AsyncMock(return_value="Quarantined")) as punish:
            await self.cog.on_message(self.message())
            await self.drain()
        self.assertEqual(punish.await_args.args[3], "quarantine")

    async def test_dismissing_a_flag_lifts_an_image_scan_timeout(self):
        import datetime as dt

        ends = int(time.time()) + 600
        target = NS(id=5, is_timed_out=lambda: True, timeout=AsyncMock(),
                    timed_out_until=dt.datetime.fromtimestamp(ends, dt.timezone.utc))
        self.guild.fetch_member = AsyncMock(return_value=target)
        self.guild.me = NS(guild_permissions=NS(moderate_members=True))
        view = s.ReviewView(self.cog)

        async def dismiss(until, moderator=True):
            embed = discord.Embed(title="Possible NSFW").set_footer(
                text=f"Pilot check · user:5 · until:{until} · channel:1")
            reviewer = NS(guild=self.guild, user=NS(id=50), message=NS(embeds=[embed]),
                          response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
            self.guild.get_member = lambda _id: NS(id=50, staff=True, mention="<@50>",
                                                   guild_permissions=NS(moderate_members=moderator))
            with patch("security.auto_actions.journaled", AsyncMock()) as journaled:
                await view.record(reviewer, "dismissed")
            return journaled, reviewer.response.edit_message.await_args.kwargs["embed"].fields[-1].value

        journaled, note = await dismiss(ends)
        self.assertEqual(journaled.await_args.args[2], "unmute")
        self.assertIn("timeout lifted", note)
        journaled, note = await dismiss(ends + 3600)  # A moderator set a different timeout since.
        journaled.assert_not_awaited()
        journaled, note = await dismiss(ends, moderator=False)  # Manage Messages alone can't lift it.
        journaled.assert_not_awaited()
        self.assertIn("ask a moderator", note)

    async def test_several_flagged_images_punish_once(self):
        self.flagged("mutewarn")
        with patch("security.auto_actions.punish", AsyncMock(return_value="Timed out")) as punish, \
             patch("database.data_manager.add_case") as add_case:
            self.guild.me = NS(id=8)
            for _ in range(3):
                await self.cog.on_message(self.message())
            await self.drain()
        self.assertEqual(punish.await_count, 1)
        self.assertEqual(add_case.call_count, 1)

    async def test_test_channel_reports_the_reaction_but_never_acts(self):
        self.bot.application_id = s.DEVELOPMENT_APP
        self.settings[10][s.CONFIG].update(action="mutewarn", seconds=600, test_channel=7)
        self.scores = {"NSFL": 0.0, "NSFW": 0.95, "SFW": 0.05}
        test = Channel(7)
        message = self.message(test)
        message.reply = AsyncMock()
        with patch("security.auto_actions.punish", AsyncMock()) as punish:
            await self.cog.on_message(message)
            await self.drain()
        punish.assert_not_awaited()
        self.assertIn("Time out and warn for 10m", message.reply.await_args.args[0])

    async def test_reaction_settings_are_validated(self):
        with patch("security.image_safety.require_server_owner"):
            with self.assertRaisesRegex(BriefUsageError, "Choose"):
                await self.cog.set_reaction(self.guild, 99, "explode")
            with self.assertRaisesRegex(BriefUsageError, "28 days"):
                await self.cog.set_reaction(self.guild, 99, "mute", 10)
            self.guild.me = NS(guild_permissions=NS(moderate_members=True, manage_roles=True))
            note = await self.cog.set_reaction(self.guild, 99, "mutewarn", 3600)
        self.assertIn("Time out and warn for 1h", note)
        panel = s.ImageScanPanel(NS(guild=self.guild, author=NS(id=99), clean_prefix="?", bot=self.bot), self.cog)
        self.assertLessEqual(len(panel.reaction_menu.options), 25)
        self.assertEqual([o.value for o in panel.reaction_menu.options if o.default], ["mutewarn:3600"])


class WarnsAliasTests(unittest.TestCase):
    def test_warns_is_an_alias_of_cases_and_labels_image_scan_warns(self):
        import bot as actualic

        self.assertIs(actualic.bot.get_command("warns"), actualic.bot.get_command("cases"))
        self.assertEqual(actualic.CASE_LABELS[s.WARN_ACTION], "Image scan warn")
