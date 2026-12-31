import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
import discord

from community.music_library import packed
from core import at_rest
from core.command_ui import UsageError
from database.storage import _connection
from security import message_recovery as recovery, recovery_store
from tests.fixtures import TempFolderCase, use_private_key


def setUpModule():
    use_private_key()


class MissingKeyTests(TempFolderCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = discord.utils.utcnow()
        recovery.consent(self.root, 1, 4, True, 1)
        self.channel = Mock(spec=discord.TextChannel, id=2, category_id=None)
        self.channel.is_nsfw.return_value = False
        self.channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        self.guild = SimpleNamespace(id=1, me=object())
        self.message = SimpleNamespace(id=9, guild=self.guild, channel=self.channel, webhook_id=None, content="Synthetic secret",
                                       author=SimpleNamespace(id=4, bot=False), created_at=self.now)
        self.channel.fetch_message = AsyncMock(return_value=self.message)
        review = SimpleNamespace(recovery=SimpleNamespace(mode=lambda _: "approval"))
        self.cog = recovery.MessageRecovery(SimpleNamespace(
            intents=discord.Intents.all(), get_prefix=AsyncMock(return_value=["."]), protection=review), self.root)

    def lose_key(self):
        patcher = patch.dict(os.environ, ACTUALIC_SESSION_KEY_FILE=str(self.root / "missing.key"))
        patcher.start()
        at_rest.cipher.cache_clear()
        self.addCleanup(at_rest.cipher.cache_clear)
        self.addCleanup(patcher.stop)

    def stored(self):
        with _connection(self.root) as db:
            return [text for (text,) in db.execute("SELECT content FROM recovery_messages")]

    async def test_a_missing_key_never_writes_a_message(self):
        await self.cog.on_message(self.message)
        self.assertEqual(len(self.stored()), 1)
        recovery.forget(self.root, 1, 2, (9,))
        self.lose_key()
        await self.cog.on_message(self.message)
        with self.assertRaisesRegex(UsageError, "encryption key"):
            await self.cog.save_personal(self.channel, self.guild, 4, 9)
        with self.assertRaises(at_rest.Unavailable):
            recovery.remember(self.root, 1, 2, 9, 4, "Synthetic secret", 5, "live")
        self.assertEqual(self.stored(), [])
        self.assertFalse(self.cog.automatic_pending)
        self.assertNotIn(b"Synthetic secret", b"".join(p.read_bytes() for p in self.root.iterdir() if p.is_file()))

    async def test_turning_saving_on_without_a_key_explains_why(self):
        self.lose_key()
        admin = SimpleNamespace(id=4, guild_permissions=discord.Permissions(administrator=True))
        with patch.object(recovery, "has_permission", return_value=True):
            for turn_on in (self.cog.set_auto(1, 5, True), self.cog.change_availability(self.guild, admin, True)):
                with self.assertRaisesRegex(UsageError, "encryption key"):
                    await turn_on
            await self.cog.change_availability(self.guild, admin, False)
        self.assertFalse(recovery.scope_status(self.root, 1, 5)[1])
        self.assertIn("encryption key", self.cog.recording_block(self.guild, self.channel, 3))

    async def test_starting_without_a_key_warns_once(self):
        self.lose_key()
        self.cog.bot.tree = Mock()
        with patch.object(self.cog.prune, "start"), self.assertLogs(recovery.log, "WARNING") as logs:
            await self.cog.cog_load()
            await self.cog.on_message(self.message)
        self.assertEqual(len(logs.output), 1)
        self.assertIn("no encryption key", logs.output[0])

    def test_older_plain_copies_stay_readable_until_a_key_seals_them(self):
        with patch.object(recovery_store, "seal", lambda text: text):
            recovery.remember(self.root, 1, 2, 3, 4, "older words", 10, "live")
        recovery.confirm_channel_loss(self.root, 1, 2, "live", 11)
        with patch.object(recovery_store, "has_key", return_value=False):
            self.assertEqual(recovery_store.seal_saved(self.root), 0)
        self.assertEqual(self.stored(), ["older words"])
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, 12), [("older words",)])
        self.assertEqual(recovery_store.seal_saved(self.root), 1)
        self.assertNotIn("older words", str(self.stored()))
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, 12), [("older words",)])


class MessageRecoveryTests(IsolatedAsyncioTestCase):
    async def test_cancelled_capture_keeps_guard_through_worker_and_removes_copy(self):
        entered, resume = Event(), Event()
        guild = SimpleNamespace(id=1, me=object())
        channel = Mock(spec=discord.TextChannel)
        channel.id, channel.guild, channel.category_id = 2, guild, None
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        bot = SimpleNamespace(intents=discord.Intents.all(), get_prefix=AsyncMock(return_value=["."]),
                              protection=SimpleNamespace(recovery=SimpleNamespace(mode=lambda _: "approval")))
        cog = recovery.MessageRecovery(bot, self.root)
        now = discord.utils.utcnow()
        recovery.consent(self.root, 1, 4, True, int(now.timestamp()))
        message = SimpleNamespace(id=12, guild=guild, channel=channel, author=SimpleNamespace(id=4, bot=False),
                                  webhook_id=None, content="Synthetic message", created_at=now)
        real_remember = recovery.remember

        def delayed(*args, **kwargs):
            saved = real_remember(*args, **kwargs)
            entered.set()
            resume.wait(5)
            return saved

        with patch.object(recovery, "remember", side_effect=delayed):
            task = asyncio.create_task(cog.on_message(message))
            try:
                self.assertTrue(await asyncio.to_thread(entered.wait, 3))
                task.cancel()
                await asyncio.sleep(0)
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(cog.guild_guard(1).locked())
                self.assertTrue(cog.automatic_pending[(1, 2, 12)].is_set())
                self.assertFalse(task.done())
            finally:
                resume.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
        await cog.on_guild_channel_delete(channel)
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, int(now.timestamp())), [])
        self.assertFalse(cog.automatic_pending)

    async def test_personal_recovery_caps_menu_but_counts_every_accessible_source(self):
        permissions = discord.Permissions(view_channel=True, read_message_history=True)
        channels = {i: SimpleNamespace(id=i, name=f"room-{i}", permissions_for=Mock(return_value=permissions))
                    for i in range(1, 32)}
        channels[31].permissions_for.return_value = discord.Permissions.none()
        guild = SimpleNamespace(id=1, get_channel=channels.get)
        review = SimpleNamespace(mode=lambda _: "approval", replacement=lambda _, original: original)
        cog = recovery.MessageRecovery(SimpleNamespace(protection=SimpleNamespace(recovery=review)), self.root)
        ctx = SimpleNamespace(guild=guild, author=SimpleNamespace(id=4), channel=channels[1], clean_prefix="!")
        personal = SimpleNamespace(followup=SimpleNamespace(send=AsyncMock()))
        mine = [(i, 2) for i in channels]
        with patch.object(recovery, "recovery_status", return_value=([], 0, 0, mine)), \
             patch.object(recovery, "scope_status", return_value=([], True)), \
             patch.object(recovery, "recording_details", return_value=(3, 1, None)), \
             patch.object(cog, "recording_block", return_value=None):
            await cog.show_status(ctx, personal=personal)
        payload = personal.followup.send.await_args.kwargs
        view = payload["view"]
        selector = next(item for item in view.children if isinstance(item, discord.ui.Select))
        self.assertEqual(len(selector.options), 25)
        self.assertIn("60 saved messages", payload["embed"].description)
        self.assertIn("Showing 25 of 30 channels", payload["embed"].description)
        self.assertIn("`!recovermessages read`", payload["embed"].description)
        self.assertTrue(payload["ephemeral"])
        view.stop()

    async def test_delayed_capture_cannot_revive_edited_or_deleted_text(self):
        entered, resume = asyncio.Event(), asyncio.Event()
        async def prefix(_):
            entered.set()
            await resume.wait()
            return ["."]

        guild = SimpleNamespace(id=1, me=object())
        channel = Mock(spec=discord.TextChannel)
        channel.id, channel.guild, channel.category_id = 2, guild, None
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        bot = SimpleNamespace(intents=discord.Intents.all(), get_prefix=prefix,
                              protection=SimpleNamespace(recovery=SimpleNamespace(mode=lambda _: "approval")))
        cog = recovery.MessageRecovery(bot, self.root)
        now = discord.utils.utcnow()
        recovery.consent(self.root, 1, 4, True, int(now.timestamp()))
        for removed in (cog.on_raw_message_delete, cog.on_raw_message_edit):
            entered.clear()
            resume.clear()
            message = SimpleNamespace(id=9, guild=guild, channel=channel,
                                      author=SimpleNamespace(id=4, bot=False), webhook_id=None,
                                      content="Stale", created_at=now)
            task = asyncio.create_task(cog.on_message(message))
            await entered.wait()
            await removed(SimpleNamespace(guild_id=1, channel_id=2, message_id=9, data={"content": "Edited"}))
            resume.set()
            await task
        await cog.on_guild_channel_delete(channel)
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, int(now.timestamp())), [])

    def test_forever_capture_rotates_oldest_and_leaves_other_guild_alone(self):
        room = 2 * len(recovery_store.seal("older"))
        with patch.object(recovery_store, "GUILD_MESSAGE_LIMIT", 2), patch.object(recovery_store, "GUILD_BYTE_LIMIT", room):
            for guild in (1, 7):
                recovery.scope_policy(self.root, guild, 0, recovery_store.FOREVER)
                self.assertTrue(recovery.remember(self.root, guild, 2, 1, 4, "older", 1, "live"))
            self.assertTrue(recovery.remember(self.root, 1, 2, 2, 4, "first", 2, "live"))
            self.assertTrue(recovery.remember(self.root, 1, 2, 3, 4, "newer", 3, "live"))
            recovery.confirm_channel_loss(self.root, 1, 2, "live", 4)
            recovery.confirm_channel_loss(self.root, 7, 2, "live", 4)
            self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, 5), [("newer",), ("first",)])
            self.assertEqual(recovery.read_saved(self.root, 7, 2, 4, 5), [("older",)])

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_capture_and_delivery_require_guild_channel_and_author(self):
        self.assertFalse(
            recovery.remember(
                self.root, 1, 2, 3, 4, "text", 0, "online", automatic=True
            )
        )
        recovery.configure(self.root, 1, 2, 7)
        self.assertTrue(recovery.remember(self.root, 1, 2, 3, 4, "text", 0, "online"))
        for guild, channel, author in ((8, 2, 4), (1, 8, 4), (1, 2, 8)):
            self.assertFalse(recovery.read_saved(self.root, guild, channel, author, 1))
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 4, 1))
        recovery.confirm_channel_loss(self.root, 1, 2, "after-restart")
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 4, 1))
        recovery.confirm_channel_loss(self.root, 1, 2, "online")
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, 1), [("text",)])
        recovery.configure(self.root, 1, 2, 1)
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 4, recovery_store.DAY))

    async def test_intentional_delete_and_edit_remove_saved_copy(self):
        cog = recovery.MessageRecovery(None, self.root)
        recovery.configure(self.root, 1, 2, 7)
        for message in (3, 9, 10):
            recovery.remember(self.root, 1, 2, message, 4, "text", 0, "online")
        await cog.on_raw_message_delete(
            SimpleNamespace(guild_id=1, channel_id=2, message_id=3)
        )
        await cog.on_raw_message_edit(
            SimpleNamespace(
                guild_id=1, channel_id=2, message_id=9, data={"content": "new"}
            )
        )
        recovery.confirm_channel_loss(self.root, 1, 2, "online")
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, 1), [("text",)])
        recovery.configure(self.root, 1, 2, 0)
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 4, 1))

    async def test_playback_boundary_rejects_unsupported_recording(self):
        import lavalink
        from community.music import search_player_type

        blocked = SimpleNamespace(
            source_name="youtube", title="Legacy", track="fixture"
        )
        allowed = SimpleNamespace(
            source_name="soundcloud", title="New", track="fixture"
        )
        self.assertIsNone(packed(blocked))
        self.assertEqual(packed(allowed), ("fixture", "New"))
        player = object.__new__(search_player_type(lavalink))
        with self.assertRaises(UsageError):
            await player.play(blocked)
        with self.assertRaises(UsageError):
            await player.play_track(blocked)

    def test_tiny_or_broken_artwork_is_rejected(self):
        from io import BytesIO
        from PIL import Image
        from lastfm.artwork import valid_dimensions

        for size, expected in [((32, 32), True), ((1, 128), False)]:
            out = BytesIO()
            Image.new("RGB", size).save(out, format="PNG")
            self.assertEqual(valid_dimensions(out.getvalue()), expected)
        self.assertFalse(valid_dimensions(b"not an image"))

    async def test_automatic_capture_and_private_read_after_synthetic_restore(self):
        author = SimpleNamespace(id=4, bot=False, send=AsyncMock())
        guild = SimpleNamespace(id=1, me=object(), fetch_member=AsyncMock(return_value=author))
        channel = Mock(spec=discord.TextChannel)
        channel.id, channel.guild, channel.category_id = 2, guild, None
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = discord.Permissions(view_channel=True, read_message_history=True)
        replacement = Mock(spec=discord.TextChannel)
        replacement.id = 9
        replacement.is_nsfw.return_value = False
        replacement.permissions_for.return_value = channel.permissions_for.return_value
        guild.fetch_channel = AsyncMock(return_value=replacement)
        manager = SimpleNamespace(mode=lambda _: "approval", records=lambda _: {"2": {"state": "restored", "new_id": 8}},
                                  replacement=lambda _, old: 9 if old == 2 else None)
        bot = SimpleNamespace(intents=discord.Intents.all(), get_prefix=AsyncMock(return_value=["."]),
                              protection=SimpleNamespace(recovery=manager))
        cog = recovery.MessageRecovery(bot, self.root)
        recovery.scope_policy(self.root, 1, 0, recovery_store.FOREVER)
        time = discord.utils.utcnow()

        def message(mid, content):
            return SimpleNamespace(id=mid, guild=guild, channel=channel, author=author,
                                   webhook_id=None, content=content, created_at=time)

        await cog.on_message(message(5, "No consent"))
        recovery.consent(self.root, 1, 4, True, int(time.timestamp()))
        await cog.on_message(message(6, "Keep this"))
        await cog.on_message(message(7, "Delete intentionally"))
        await cog.on_message(message(8, ".command"))
        await cog.on_raw_message_delete(SimpleNamespace(guild_id=1, channel_id=2, message_id=7))
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 4, int(time.timestamp())))
        await cog.on_guild_channel_delete(channel)
        ctx = SimpleNamespace(guild=guild, channel=replacement, author=author, send=AsyncMock())
        await cog.read.callback(cog, ctx, "2")
        receipt = author.send.call_args.kwargs["file"]
        self.assertEqual(receipt.fp.read(), b"Keep this")
        receipt.close()
        self.assertFalse(recovery.read_saved(self.root, 1, 2, 99, int(time.timestamp())))

    def test_forever_preserves_privacy_and_limits(self):
        recovery.scope_policy(self.root, 1, 0, recovery_store.FOREVER)
        recovery.scope_policy(self.root, 1, 50, 0)
        self.assertFalse(recovery.remember(self.root, 1, 3, 1, 4, "Excluded", 1, "current", category=50))
        self.assertTrue(recovery.remember(self.root, 1, 2, 1, 4, "Confirmed", 1, "current"))
        self.assertTrue(recovery.remember(self.root, 1, 6, 1, 4, "Unconfirmed", 1, "old"))
        recovery.confirm_channel_loss(self.root, 1, 2, "current", 2)
        later = 30 * recovery_store.DAY
        recovery.expire(self.root, later, "current")
        self.assertEqual(recovery.read_saved(self.root, 1, 2, 4, later), [("Confirmed",)])
        _, count, _, _ = recovery.recovery_status(self.root, 1, 4, later)
        self.assertEqual(count, 1)
        self.assertTrue(recovery_store.test_roundtrip(recovery_store.FOREVER))

    async def test_admin_member_and_personal_controls_fit_discord_rows(self):
        ctx = SimpleNamespace(author=SimpleNamespace(id=1))
        choice = discord.SelectOption(label="restored", value="2:9")
        for admin, personal, expected in (
            (True, False, {"Enable", "Disable", "Default retention", "My saved messages", "Test recovery"}),
            (False, False, {"My saved messages", "Test recovery"}),
            (False, True, {"Enable auto-save", "Disable auto-save", "Erase my copies", "Test recovery"}),
        ):
            view = recovery.RecoveryStatusView(ctx, None, [choice], admin=admin, personal=personal)
            self.assertEqual({item.label for item in view.children if isinstance(item, discord.ui.Button)}, expected)
            view.stop()
