import io
import random
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from community import nonsense as ns
from core.command_ui import UsageError
from security.protection_common import StateFile

CHAT = ["the cat sat on the old mat", "my old cat ate the last pizza", "who ate the mat last night",
        "last night the pizza was on fire", "fire the cat into the sun"] * 5


class NonsenseCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.on, self.blocked = True, None
        state = StateFile(self.root / "community_settings.json")
        community = NS(state=state, config=lambda guild: state.data.get(str(guild), {}),
                       enabled=lambda guild, module: self.on and module == "nonsense")
        words = NS(config=lambda guild: {})
        self.bot = NS(community=community, get_prefix=AsyncMock(return_value=["."]), get_cog=lambda name: words)
        filters = patch("security.badwords.find_match", lambda config, text, *rest: (
            "strict" if self.blocked and self.blocked in text else None))
        filters.start()
        self.addCleanup(filters.stop)
        self.cog = ns.Nonsense(self.bot, self.root, random.Random(4))
        self.cog.filter_wait = 0
        self.channel = self.make_channel(5)
        self.count = 0

    def make_channel(self, channel_id, nsfw=False):
        channel = Mock(spec=discord.TextChannel, id=channel_id, mention=f"<#{channel_id}>",
                       guild=NS(id=1, me=NS(id=7), get_channel=lambda wanted: self.channel))
        channel.is_nsfw.return_value = nsfw
        channel.permissions_for.return_value = NS(view_channel=True, send_messages=True, manage_webhooks=True)
        channel.send, channel.webhooks, channel.create_webhook = AsyncMock(), AsyncMock(return_value=[]), AsyncMock()
        return channel

    async def listen(self, channel=None, **settings):
        channel = channel or self.channel
        await self.cog.change(1, lambda current: current.update(channels={str(channel.id): 0}, **settings))

    async def say(self, text, author=11, channel=None, **values):
        self.count += 1
        channel = channel or self.channel
        await self.cog.on_message(NS(**{**dict(
            id=self.count, guild=channel.guild, channel=channel, content=text, webhook_id=None,
            author=NS(id=author, bot=False), type=discord.MessageType.default), **values}))

    def learned(self):
        return [" ".join(row[3]) for row in self.cog.heard.get(5, ())]


class LearningTests(NonsenseCase):
    async def test_it_only_listens_where_staff_asked_it_to(self):
        await self.say("nobody asked for this")
        self.assertEqual(self.learned(), [])
        await self.listen()
        await self.say("now it can listen")
        self.on = False
        await self.say("the module was turned off")
        self.assertEqual(self.learned(), ["now it can listen"])

    async def test_age_restricted_channels_are_never_used(self):
        channel = self.make_channel(5, nsfw=True)
        await self.listen(channel)
        await self.say("not from in here", channel=channel)
        self.assertEqual(self.learned(), [])
        with self.assertRaises(UsageError):
            self.cog.check_channel(channel, False)

    async def test_links_pings_numbers_bots_and_commands_are_left_out(self):
        await self.listen()
        self.blocked = "forbidden"
        for text in ("look at https://example.com now", "join discord.gg/abc today", ".play a song", "a forbidden word"):
            await self.say(text)
        await self.say("beep boop beep", webhook_id=3)
        await self.say("hey <@123456789012345678> mail me@home.example or call 07700 900123 or 0770-090-0123 soon")
        self.assertEqual(self.learned(), ["hey mail or call or soon"])

    async def test_opting_out_forgets_and_lasts_after_a_restart(self):
        await self.listen()
        await self.say("mine to take back", author=11)
        await self.say("somebody else said this", author=12)
        ctx = NS(author=NS(id=11), send=AsyncMock())
        await self.cog.choose(ctx, True)
        await self.say("this is not learned", author=11)
        self.assertEqual(self.learned(), ["somebody else said this"])
        self.assertEqual(ns.load(self.root), {11})
        await self.cog.choose(ctx, False)
        self.assertEqual(ns.load(self.root), set())

    async def test_deleted_and_edited_messages_are_forgotten(self):
        await self.listen()
        for text in ("first of the three", "second of the three", "third of the three"):
            await self.say(text)
        await self.cog.on_raw_message_delete(NS(channel_id=5, message_id=1))
        await self.cog.on_raw_message_edit(NS(channel_id=5, message_id=2, data={"content": "changed"}))
        self.assertEqual(self.learned(), ["third of the three"])
        self.cog.forget_message(5, {4})
        await self.say("a filter deleted this first")
        self.assertEqual(self.learned(), ["third of the three"])

    async def test_nothing_anyone_wrote_reaches_the_disk(self):
        await self.listen()
        await self.say("zebras juggle marmalade")
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"marmalade", path.read_bytes())


class SpeakingTests(NonsenseCase):
    async def test_it_speaks_every_three_to_six_messages_once_it_knows_enough(self):
        await self.listen()
        spoke = []
        for number, text in enumerate(CHAT * 4, 1):
            before = self.channel.send.await_count
            await self.say(text)
            if self.channel.send.await_count > before:
                spoke.append(number)
        self.assertGreaterEqual(spoke[0], ns.ENOUGH)
        self.assertTrue(all(3 <= later - earlier <= 6 for earlier, later in zip(spoke, spoke[1:])), spoke)
        self.assertFalse(self.channel.send.await_args.kwargs["allowed_mentions"].everyone)

    def test_it_never_repeats_what_someone_really_said(self):
        messages = [tuple(text.split()) for text in CHAT]
        rng = random.Random(1)
        for _ in range(200):
            said = ns.compose(messages, rng, lambda text: True)
            self.assertFalse(any(said in text for text in CHAT), said)
        self.assertIsNone(ns.compose([("only", "one", "message")], rng, lambda text: True))
        self.assertIsNone(ns.compose(messages, rng, lambda text: False))

    async def test_words_never_move_between_channels(self):
        await self.listen()
        await self.say("secret plans for the staff")
        self.assertEqual(list(self.cog.heard), [5])
        await self.cog.speak(self.make_channel(6))
        self.assertEqual(self.learned(), ["secret plans for the staff"])
        self.assertFalse(self.cog.heard[6])

    async def test_old_messages_are_dropped_before_it_speaks(self):
        await self.listen()
        for text in CHAT:
            await self.say(text)
        self.channel.send.reset_mock()
        with patch.object(ns.time, "monotonic", return_value=ns.time.monotonic() + ns.KEPT_FOR + 1):
            await self.cog.speak(self.channel)
        self.channel.send.assert_not_awaited()
        self.assertEqual(self.learned(), [])


class WebhookTests(NonsenseCase):
    async def fill(self):
        await self.listen(webhook=True)
        for number, text in enumerate(CHAT):
            self.cog.heard.setdefault(5, ns.deque()).append((number, 11, ns.time.monotonic(), tuple(text.split())))

    async def test_the_webhook_is_called_noob_and_is_found_again_by_its_id(self):
        await self.fill()
        made = NS(id=77, token="t", send=AsyncMock())
        self.channel.create_webhook.return_value = made
        await self.cog.speak(self.channel)
        options = self.channel.create_webhook.await_args.kwargs
        self.assertEqual(options["name"], "noob")
        self.assertEqual(Image.open(io.BytesIO(options["avatar"])).size, (256, 256))
        made.send.assert_awaited_once()
        self.assertNotIn("username", made.send.await_args.kwargs)
        self.channel.send.assert_not_awaited()
        self.cog.webhooks.clear()
        self.channel.webhooks.return_value = [NS(id=3, token="x"), made]
        await self.cog.speak(self.channel)
        self.channel.create_webhook.assert_awaited_once()

    async def test_the_webhook_is_made_as_soon_as_staff_ask_for_it(self):
        self.channel.create_webhook.return_value = NS(id=77, token="t", send=AsyncMock())
        ctx = NS(guild=self.channel.guild, author=NS(id=9), send=AsyncMock(), clean_prefix=".")
        await self.cog.webhook.callback(self.cog, ctx, "on")
        self.assertIn("once you pick a channel", ctx.send.await_args.kwargs["embed"].description)
        self.channel.create_webhook.assert_not_awaited()
        await self.cog.add.callback(self.cog, ctx, self.channel)
        self.channel.create_webhook.assert_awaited_once()
        self.assertEqual(self.cog.settings(1)["channels"], {"5": 77})
        await self.cog.webhook.callback(self.cog, ctx, "on")
        self.channel.create_webhook.assert_awaited_once()

    async def test_staff_are_told_when_discord_refuses_the_webhook(self):
        await self.listen()
        self.channel.create_webhook.side_effect = discord.HTTPException(NS(status=400, reason="no"), "no")
        ctx = NS(guild=self.channel.guild, send=AsyncMock(), clean_prefix=".")
        with self.assertRaisesRegex(UsageError, "wouldn't make a webhook"):
            await self.cog.webhook.callback(self.cog, ctx, "on")
        self.assertFalse(self.cog.settings(1).get("webhook"))

    async def test_only_its_own_webhook_is_removed(self):
        await self.listen(webhook=True)
        await self.cog.change(1, lambda current: current["channels"].update({"5": 77}))
        mine, other = NS(id=77, delete=AsyncMock()), NS(id=3, delete=AsyncMock())
        self.channel.webhooks.return_value = [other, mine]
        ctx = NS(guild=self.channel.guild, send=AsyncMock(), clean_prefix=".")
        await self.cog.webhook.callback(self.cog, ctx, "off")
        mine.delete.assert_awaited_once()
        other.delete.assert_not_awaited()
        self.assertFalse(self.cog.settings(1)["webhook"])

    async def test_off_stops_every_channel_and_removes_the_webhook(self):
        await self.fill()
        await self.cog.change(1, lambda current: current["channels"].update({"5": 77}))
        mine = NS(id=77, delete=AsyncMock())
        self.channel.webhooks.return_value = [mine]
        ctx = NS(guild=self.channel.guild, send=AsyncMock(), clean_prefix=".")
        await self.cog.off.callback(self.cog, ctx)
        mine.delete.assert_awaited_once()
        self.assertEqual((self.learned(), self.cog.settings(1)["channels"]), ([], {}))
        await self.say("this is not learned")
        self.assertEqual(self.learned(), [])

    async def test_an_unknown_choice_says_what_to_use_instead(self):
        ctx = NS(guild=self.channel.guild, send=AsyncMock(), clean_prefix=".")
        with self.assertRaisesRegex(UsageError, "nonsense off"):
            await self.cog.nonsense.callback(self.cog, ctx, choice="integraton off")
        self.assertEqual(self.cog.webhook.aliases, ["integration"])

    async def test_removing_a_channel_forgets_what_it_learned(self):
        await self.fill()
        ctx = NS(guild=self.channel.guild, send=AsyncMock(), clean_prefix=".")
        await self.cog.remove.callback(self.cog, ctx, self.channel)
        self.assertEqual((self.learned(), self.cog.settings(1)["channels"]), ([], {}))


if __name__ == "__main__":
    unittest.main()
