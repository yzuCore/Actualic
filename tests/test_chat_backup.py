import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from core import at_rest
from core.command_input import OwnerSettingsRequired
from core.command_ui import UsageError
from database.storage import _connection
from security import chat_backup as cb, chat_backup_store
from tests.fixtures import use_private_key


def setUpModule():
    use_private_key()


def cipher():
    return at_rest.cipher(cb.PURPOSE)


def author(uid, name="Sam", bot=False):
    return NS(id=uid, display_name=name, bot=bot, display_avatar=NS(url=f"https://cdn.discordapp.com/avatars/{uid}/a.png"))


class StorageTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.c = cipher()

    def row(self, message, uid=1, text="hello", created=1_000_000):
        return (10, 20, message, uid, "Sam", "https://cdn.discordapp.com/a.png", text, created)

    def texts(self, channel=20):
        return [r[4] for r in cb.history(self.root, 10, channel, self.c)[1]]

    def test_nothing_is_kept_until_the_owner_opts_a_channel_in(self):
        self.assertFalse(cb.store(self.root, self.row(1), self.c))
        cb.enable(self.root, 10, 20, "gen", 0)
        self.assertTrue(cb.store(self.root, self.row(1), self.c))
        self.assertEqual(self.texts(), ["hello"])

    def test_copies_are_encrypted_at_rest(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        cb.store(self.root, self.row(1, text="my secret plans"), self.c)
        with _connection(self.root) as db:
            raw = db.execute("SELECT sealed FROM chat_backup_items").fetchone()[0]
            self.assertFalse(db.execute("SELECT count(*) FROM chat_backup_messages").fetchone()[0])
        self.assertNotIn("secret", raw)
        self.assertNotIn("Sam", raw)
        self.assertEqual(self.texts(), ["my secret plans"])

    def test_plain_copies_from_earlier_releases_are_encrypted_and_removed(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        with _connection(self.root) as db:
            db.execute("INSERT INTO chat_backup_messages VALUES (10,20,1,1,'Sam',NULL,'old text',5)")
        self.assertEqual(cb.migrate_plain(self.root, self.c), 1)
        with _connection(self.root) as db:
            self.assertFalse(db.execute("SELECT count(*) FROM chat_backup_messages").fetchone()[0])
        self.assertEqual(self.texts(), ["old text"])

    def test_newest_messages_kept_within_the_limit(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        with patch.object(chat_backup_store, "MESSAGE_LIMIT", 3):
            for n in range(1, 6):
                cb.store(self.root, self.row(n, text=str(n)), self.c)
        self.assertEqual(self.texts(), ["3", "4", "5"])

    def test_edits_update_deletes_remove_and_opt_out_erases(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        cb.store(self.root, self.row(1), self.c)
        cb.store(self.root, self.row(2, uid=2), self.c)
        cb.edit(self.root, 10, 20, 1, "edited", self.c)
        cb.discard(self.root, 10, 20, (2,))
        self.assertEqual(self.texts(), ["edited"])
        cb.store(self.root, self.row(5, uid=3), self.c)
        cb.edit(self.root, 10, 20, 5, "  ", self.c)
        self.assertEqual(len(self.texts()), 1)
        self.assertEqual(len(cb.posts([(1, 1, "Sam", None, "", 1), (2, 1, "Sam", None, "ok", 2)])), 1)
        self.assertEqual(cb.opt_out(self.root, 10, 1, True), 1)
        self.assertFalse(cb.store(self.root, self.row(3), self.c))
        cb.opt_out(self.root, 10, 1, False)
        self.assertTrue(cb.store(self.root, self.row(4), self.c))

    def test_retention_channel_limit_and_lost_channels(self):
        for n in range(cb.CHANNEL_LIMIT):
            cb.enable(self.root, 10, 100 + n, f"c{n}", 0)
        with self.assertRaises(UsageError):
            cb.enable(self.root, 10, 999, "extra", 0)
        cb.store(self.root, (10, 100, 1, 1, "Sam", None, "old", 0), self.c)
        cb.store(self.root, (10, 100, 2, 1, "Sam", None, "new", 40 * cb.DAY), self.c)
        cb.channel_lost(self.root, 10, 101, 40 * cb.DAY - 8 * cb.DAY)
        cb.expire(self.root, 40 * cb.DAY)
        self.assertEqual(self.texts(100), ["new"])
        self.assertIsNone(cb.history(self.root, 10, 101, self.c)[0])

    def test_profile_deletion_and_export_cover_backups(self):
        from community.privacy import erase_profile, export_profile

        with _connection(self.root) as db:
            db.execute("CREATE TABLE activity (guild INTEGER, member INTEGER, xp INTEGER, last INTEGER)")
        cb.enable(self.root, 10, 20, "gen", 0)
        cb.store(self.root, self.row(1), self.c)
        exported = export_profile(self.root, 1)
        self.assertEqual(exported["chat_backup_count"], 1)
        self.assertEqual(exported["chat_backup"][0]["text"], "hello")
        erase_profile(self.root, 1)
        self.assertEqual(cb.history(self.root, 10, 20, self.c)[1], [])

    def test_posts_group_one_author_and_show_the_original_time(self):
        rows = [(1, 1, "Sam", None, "a", 100), (2, 1, "Sam", None, "b", 160), (3, 2, "Ali", None, "c", 170),
                (4, 1, "Sam", None, "d", 100 + cb.GROUP_SECONDS + 200)]
        grouped = cb.posts(rows)
        self.assertEqual(len(grouped), 3)
        self.assertEqual(grouped[0]["content"], "-# <t:100:f>\na\nb")
        self.assertEqual(grouped[0]["ids"], [1, 2])
        self.assertEqual(cb.webhook_name("Discord Clyde"), "Member")


class Role(NS):
    pass


class Member(NS):
    __hash__ = object.__hash__


class Channel(NS):
    def permissions_for(self, target):
        if getattr(target, "is_me", False):
            return discord.Permissions(view_channel=True, send_messages=True, read_message_history=True, manage_webhooks=self.can_webhook)
        return discord.Permissions(view_channel=target.id in self.visible)


class CogTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.alert = AsyncMock()
        self.recovery = NS(replacement=lambda guild, old: 21 if old == 20 else old)
        self.bot = NS(protection=NS(alert=self.alert, recovery=self.recovery))
        self.cog = cb.ChatBackup(self.bot, self.root)
        self.cog.cipher = cipher()
        self.cog.post_delay = 0
        self.webhook = NS(id=2 << 22, send=AsyncMock(return_value=NS(id=3 << 22)), delete=AsyncMock())
        self.admin = NS(id=1, guild_permissions=discord.Permissions(administrator=True))
        self.everyone, self.staff = Role(id=10), Role(id=11)
        self.guild = NS(id=10, owner_id=1, me=NS(is_me=True), roles=[self.everyone, self.staff],
                        get_member=lambda uid: self.admin, chunked=True,
                        members=[NS(id=99, bot=False)])
        self.target = self.make_channel(21, "gen", {11})
        self.channel = self.make_channel(20, "gen", {11})
        self.guild.get_channel = lambda cid: self.target if cid == 21 else None
        text_channel = patch.object(cb.discord, "TextChannel", Channel)
        text_channel.start()
        self.addCleanup(text_channel.stop)

    def make_channel(self, cid, name, visible, **extra):
        async def history(**_kwargs):
            for msg in self.history_messages:
                yield msg
        self.history_messages = []
        values = dict(id=cid, name=name, mention=f"<#{cid}>", guild=self.guild, visible=set(visible), can_webhook=True,
                      webhooks=AsyncMock(return_value=[]), history=history, overwrites={}, nsfw=False, send=AsyncMock(), create_webhook=AsyncMock(return_value=self.webhook),
                      created_at=datetime.now(timezone.utc))
        values.update(extra)
        return Channel(**values)

    def ctx(self, user=None):
        return NS(guild=self.guild, author=user or self.admin, send=AsyncMock(), clean_prefix=".", channel=self.channel)

    def message(self, mid, uid=2, text="hi", **extra):
        values = dict(guild=self.guild, channel=self.channel, id=mid, author=author(uid), content=text,
                      attachments=[], webhook_id=None, type=discord.MessageType.default,
                      created_at=datetime.fromtimestamp(1_000_000 + mid, timezone.utc))
        values.update(extra)
        return NS(**values)

    def texts(self):
        return [r[4] for r in cb.history(self.root, 10, 20, self.cog.cipher)[1]]

    async def test_only_the_owner_turns_it_on_and_nothing_is_posted(self):
        with self.assertRaises(OwnerSettingsRequired):
            await self.cog.turn_on.callback(self.cog, self.ctx(NS(id=5)), self.channel)
        ctx = self.ctx()
        await self.cog.turn_on.callback(self.cog, ctx, self.channel)
        self.assertIn((10, 20), self.cog.enabled)
        self.channel.send.assert_not_awaited()
        self.assertIn("Members aren't told", ctx.send.await_args.kwargs["embed"].description)

    async def test_status_hides_channels_a_member_cannot_see(self):
        rows = [(21, "staff-room", None, None, 40, 0), (30, "secret-plans", 1_000, None, 12, 0)]
        member = NS(id=5, guild_permissions=discord.Permissions())
        with patch.object(cb, "status", return_value=(rows, False, 3)):
            ctx = self.ctx(member)
            await self.cog.chatbackup.callback(self.cog, ctx)
            shown = str(ctx.send.await_args.kwargs["embed"].to_dict())
            self.assertNotIn("<#21>", shown)
            self.assertNotIn("secret-plans", shown)
            self.assertNotIn("restore 30", shown)
            self.assertNotIn("<#30>", shown)
            self.assertIn("3 of your messages kept", shown)
            self.assertNotIn("view", ctx.send.await_args.kwargs)
            ctx = self.ctx()
            await self.cog.chatbackup.callback(self.cog, ctx)
            shown = str(ctx.send.await_args.kwargs["embed"].to_dict())
            self.assertIn("<#21>", shown)
            self.assertIn("secret-plans", shown)
            self.assertNotIn("`30`", shown)
            menu = ctx.send.await_args.kwargs["view"].pick
            self.assertEqual([(o.label, o.value) for o in menu.options], [("#secret-plans", "30")])

    async def test_the_restore_menu_checks_for_administrator_again(self):
        view = cb.LostChannels(self.ctx(), self.cog, [(30, "plans", 1_000, None, 12, 0)])
        view.pick._values = ["30"]
        click = NS(user=self.admin, response=NS(send_message=AsyncMock(), defer=AsyncMock()), followup=NS(send=AsyncMock()))
        for member, restored in ((NS(id=1, guild_permissions=discord.Permissions()), 0), (self.admin, 1)):
            click.guild = NS(get_member=lambda _, member=member: member, owner_id=0)
            with patch.object(self.cog, "restore", NS(callback=AsyncMock())) as command, \
                    patch.object(cb, "has_permission", lambda who, _: who is self.admin):
                await view.pick.callback(click)
            self.assertEqual(command.callback.await_count, restored)
        click.response.send_message.assert_awaited_once()

    async def test_a_channel_actualic_cannot_see_is_refused(self):
        hidden = NS(id=20, name="gen", mention="<#20>", permissions_for=lambda _: discord.Permissions())
        with self.assertRaisesRegex(UsageError, "View Channel"):
            await self.cog.change_channel(self.guild, self.admin, hidden, True)
        self.assertEqual(cb.enabled_channels(self.root), set())

    async def test_without_an_encryption_key_backup_stays_off(self):
        self.cog.cipher = None
        with self.assertRaisesRegex(UsageError, "isn't set up"):
            await self.cog.turn_on.callback(self.cog, self.ctx(), self.channel)
        self.channel.send.assert_not_awaited()

    async def test_autorestore_is_owner_only_and_covers_deleted_backed_up_channels(self):
        with self.assertRaises(OwnerSettingsRequired):
            await self.cog.change_autorestore(self.guild, NS(id=5), True)
        await self.cog.change_autorestore(self.guild, self.admin, True)
        self.assertEqual(cb.autorestore_guilds(self.root), {10})
        cb.enable(self.root, 10, 20, "gen", 0)
        self.cog.enabled.add((10, 20))
        self.assertTrue(self.cog.always_restore(10, 20))
        await self.cog.on_guild_channel_delete(self.channel)
        self.assertTrue(self.cog.always_restore(10, 20))
        self.assertFalse(self.cog.always_restore(10, 99))
        await self.cog.change_autorestore(self.guild, self.admin, False)
        self.assertFalse(self.cog.always_restore(10, 20))

    async def test_capture_skips_bots_webhooks_and_empty_messages(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        self.cog.enabled.add((10, 20))
        await self.cog.on_message(self.message(1))
        await self.cog.on_message(self.message(2, author=author(3, bot=True)))
        await self.cog.on_message(self.message(3, webhook_id=9))
        await self.cog.on_message(self.message(4, text=""))
        await self.cog.on_message(self.message(5, text="", attachments=[object()]))
        self.assertEqual(self.texts(), ["hi", "*(1 attachment not kept)*"])

    async def backed_up(self, count=3, authors=None):
        cb.enable(self.root, 10, 20, "gen", 0)
        self.cog.enabled.add((10, 20))
        for n in range(count):
            uid = authors[n % len(authors)] if authors else 2 + n
            await self.cog.on_message(self.message(n + 1, uid=uid, text=f"@everyone {n}"))
        await self.cog.on_guild_channel_delete(self.channel)

    async def test_restoring_the_channel_reposts_automatically_once_without_pings(self):
        await self.backed_up()
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        await asyncio.gather(*self.cog.auto_tasks)
        self.assertEqual(self.webhook.send.await_count, 3)
        for call in self.webhook.send.await_args_list:
            self.assertFalse(call.kwargs["allowed_mentions"].everyone)
        self.webhook.delete.assert_awaited_once()
        self.assertIn("Reposted 3 backed-up messages", self.alert.await_args.args[2])
        self.assertIn((10, 21), self.cog.enabled)
        with self.assertRaisesRegex(UsageError, "already reposted"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20)

    async def test_a_more_visible_destination_is_refused(self):
        await self.backed_up()
        self.target.visible = {10, 11}
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        self.assertFalse(self.cog.auto_tasks)
        self.assertIn("couldn't see the original", self.alert.await_args.args[2])
        with self.assertRaisesRegex(UsageError, "couldn't see the original"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.webhook.send.assert_not_awaited()

    async def test_age_restriction_must_carry_over(self):
        self.channel.nsfw = True
        await self.backed_up()
        with self.assertRaisesRegex(UsageError, "age-restricted"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)

    async def test_destination_cannot_expose_history_to_a_new_member(self):
        await self.backed_up()
        self.target.visible.add(99)
        with self.assertRaisesRegex(UsageError, "visible to roles or members"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.webhook.send.assert_not_awaited()

    async def test_people_who_joined_after_the_deletion_dont_block_a_restore(self):
        await self.backed_up()
        later = datetime.fromtimestamp(time.time() + 60, timezone.utc)
        self.guild.members.append(NS(id=98, bot=False, joined_at=later))
        self.guild.get_member = lambda uid: NS(id=98, joined_at=later) if uid == 98 else self.admin
        self.target.visible.add(98)
        await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.assertEqual(self.webhook.send.await_count, 3)

    async def test_a_newcomer_granted_access_by_name_still_blocks_it(self):
        await self.backed_up()
        later = datetime.fromtimestamp(time.time() + 60, timezone.utc)
        newcomer = Member(id=98, bot=False, joined_at=later)
        self.guild.members.append(newcomer)
        self.guild.get_member = lambda uid: newcomer if uid == 98 else self.admin
        self.target.visible.add(98)
        self.target.overwrites = {newcomer: discord.PermissionOverwrite(view_channel=True)}
        with self.assertRaisesRegex(UsageError, "visible to roles or members"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)

    async def test_a_member_hidden_by_name_stays_hidden_after_rejoining(self):
        hidden = Member(id=97, bot=False, joined_at=datetime.fromtimestamp(0, timezone.utc))
        self.channel.overwrites = {hidden: discord.PermissionOverwrite(view_channel=False)}
        await self.backed_up()
        rejoined = NS(id=97, bot=False, joined_at=datetime.fromtimestamp(time.time() + 60, timezone.utc))
        self.guild.members.append(rejoined)
        self.guild.get_member = lambda uid: rejoined if uid == 97 else self.admin
        self.target.visible.add(97)
        with self.assertRaisesRegex(UsageError, "visible to roles or members"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)

    async def test_restore_waits_for_complete_member_cache(self):
        await self.backed_up()
        self.guild.chunked = False
        with self.assertRaisesRegex(UsageError, "full member list"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.webhook.send.assert_not_awaited()

    async def test_backups_without_a_recorded_audience_are_not_reposted(self):
        await self.backed_up()
        with _connection(self.root) as db:
            db.execute("UPDATE chat_backup_channels SET audience=NULL WHERE channel=20")
        with self.assertRaisesRegex(UsageError, "who could see"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)

    async def test_without_webhook_permission_staff_are_told_what_to_do(self):
        await self.backed_up()
        self.target.can_webhook = False
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        self.assertFalse(self.cog.auto_tasks)
        self.assertIn("Manage Webhooks", self.alert.await_args.args[2])
        self.webhook.send.assert_not_awaited()

    async def test_manual_restore_finds_a_channel_recreated_with_the_same_name(self):
        await self.backed_up()
        self.recovery.replacement = lambda guild, old: old
        recreated = self.make_channel(30, "gen", {11})
        self.guild.text_channels = [recreated]
        self.guild.get_channel = lambda cid: recreated if cid == 30 else None
        ctx = self.ctx()
        await self.cog.restore.callback(self.cog, ctx, 20)
        self.assertEqual(self.webhook.send.await_count, 3)
        self.assertIn("Reposted 3 messages in <#30>", ctx.send.await_args.args[0])

    async def test_opting_out_during_a_repost_keeps_queued_messages_out(self):
        await self.backed_up(count=4, authors=[2, 3])
        sends = []

        async def send(content, **kwargs):
            sends.append(content)
            if len(sends) == 1:
                await asyncio.to_thread(cb.opt_out, self.root, 10, 3, True)
            return NS(id=3 << 22)

        self.webhook.send.side_effect = send
        await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.assertEqual(len(sends), 2)
        self.assertTrue(all("@everyone 1" not in s and "@everyone 3" not in s for s in sends))

    async def test_restore_stops_when_the_admin_loses_permission_and_can_continue(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        self.cog.enabled.add((10, 20))
        for n in range(15):
            await self.cog.on_message(self.message(n + 1, uid=2 + n % 2, text=str(n)))
        await self.cog.on_guild_channel_delete(self.channel)
        sends = 0

        async def send(*args, **kwargs):
            nonlocal sends
            sends += 1
            if sends == 5:
                self.admin.guild_permissions = discord.Permissions.none()
            return NS(id=3 << 22)

        self.webhook.send.side_effect = send
        ctx = self.ctx()
        await self.cog.restore.callback(self.cog, ctx, 20, self.target)
        self.assertEqual(sends, 5)
        self.assertIn("stopped after 5", ctx.send.await_args.args[0])
        self.admin.guild_permissions = discord.Permissions(administrator=True)
        await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.assertEqual(sends, 15)

    async def test_a_failure_part_way_keeps_progress_for_a_resume(self):
        await self.backed_up(count=4)
        calls = 0

        async def send(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise discord.HTTPException(NS(status=500, reason="boom"), "boom")
            return NS(id=3 << 22)

        self.webhook.send.side_effect = send
        with self.assertRaises(discord.HTTPException):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        other = self.make_channel(40, "other", {11})
        with self.assertRaisesRegex(UsageError, "partly reposted"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, other)
        self.webhook.send.side_effect = None
        self.webhook.send.reset_mock()
        with self.assertRaisesRegex(UsageError, "may still finish"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.webhook.send.assert_not_awaited()
        with patch.object(cb, "time", return_value=cb.time() + cb.RECONCILE_GRACE + 1):
            await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.assertEqual(self.webhook.send.await_count, 2)

    async def test_interrupted_after_send_is_reconciled_on_resume(self):
        await self.backed_up(count=2)
        self.guild.me.id = 50
        leftover = NS(name=cb.RESTORE_WEBHOOK, user=NS(id=50), delete=AsyncMock())
        unrelated = NS(name=cb.RESTORE_WEBHOOK, user=NS(id=51), delete=AsyncMock())
        with patch.object(cb, "advance", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.history_messages.append(NS(webhook_id=self.webhook.id))
        self.target.webhooks.return_value = [leftover, unrelated]
        await self.cog.restore.callback(self.cog, self.ctx(), 20, self.target)
        self.assertEqual(self.webhook.send.await_count, 2)
        leftover.delete.assert_awaited_once()
        unrelated.delete.assert_not_awaited()
        state, _ = cb.history(self.root, 10, 20, self.cog.cipher)
        self.assertTrue(state["done"])
        self.assertIsNone(state["pending_post"])

    async def test_restore_preview_is_private_and_never_reposts(self):
        await self.backed_up(count=2)
        ctx = self.ctx()
        ctx.clean_prefix = "!"
        ctx.author.send = AsyncMock()
        await self.cog.preview_restore.callback(self.cog, ctx, 20, self.target)
        preview = ctx.author.send.await_args.kwargs["embed"]
        self.assertEqual(preview.title, "Chat restore preview")
        self.assertIn("!chatbackup restore 20", preview.fields[-1].value)
        self.assertEqual(ctx.send.await_args.kwargs["embed"].description, "📬 Check your direct messages.")
        self.target.create_webhook.assert_not_awaited()
        self.target.send.reset_mock()
        self.target.visible.add(10)
        await self.cog.preview_restore.callback(self.cog, ctx, 20, self.target)
        self.assertIn("visible", ctx.author.send.await_args.kwargs["embed"].description)
        self.target.send.assert_not_awaited()

    async def test_failed_restore_can_be_retried(self):
        cb.enable(self.root, 10, 20, "gen", 0)
        self.cog.enabled.add((10, 20))
        await self.cog.on_message(self.message(1))
        await self.cog.on_guild_channel_delete(self.channel)
        self.target.create_webhook.side_effect = discord.HTTPException(NS(status=403, reason="no"), "no")
        with self.assertRaisesRegex(UsageError, "webhook"):
            await self.cog.restore.callback(self.cog, self.ctx(), 20)
        self.target.create_webhook.side_effect = None
        await self.cog.restore.callback(self.cog, self.ctx(), 20)
        self.webhook.send.assert_awaited_once()


class ServerWideTests(CogTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.channel.category_id = None
        self.guild.text_channels = []
        self.tickets = {}
        self.bot.community = NS(config=lambda gid: {"tickets": self.tickets}, guild_prefix=lambda gid: ".")
        self.lobby = NS(send=AsyncMock())
        welcome = patch("community.server_setup.welcome_channel", lambda guild: self.lobby)
        welcome.start()
        self.addCleanup(welcome.stop)

    async def test_owner_turns_it_on_quietly_and_off_deletes_everything(self):
        with self.assertRaises(OwnerSettingsRequired):
            await self.cog.change_server(self.guild, NS(id=5), True)
        await self.cog.on_message(self.message(1))
        self.assertEqual(self.texts(), [])
        await self.cog.change_server(self.guild, self.admin, True)
        self.lobby.send.assert_not_awaited()
        self.channel.send.assert_not_awaited()
        await self.cog.on_message(self.message(2, text="kept"))
        self.assertEqual(self.texts(), ["kept"])
        await self.cog.change_server(self.guild, self.admin, False)
        await self.cog.on_message(self.message(3))
        self.assertEqual(self.texts(), [])
        self.assertEqual(cb.server_settings(self.root)[0], {10: 0})

    async def test_private_rooms_age_restricted_and_exempt_channels_are_never_kept(self):
        await self.cog.change_server(self.guild, self.admin, True)
        self.tickets["20"] = {}
        await self.cog.on_message(self.message(1, text="ticket"))
        self.tickets.clear()
        self.channel.nsfw = True
        await self.cog.on_message(self.message(2, text="adult"))
        self.channel.nsfw = False
        self.bot.protection.quarantine = NS(state=NS(data={"10": {"room_ids": [20]}}))
        await self.cog.on_message(self.message(3, text="quarantine"))
        del self.bot.protection.quarantine
        self.assertEqual(self.texts(), [])
        await self.cog.on_message(self.message(4, text="normal"))
        await self.cog.change_channel(self.guild, self.admin, self.channel, False)
        await self.cog.on_message(self.message(5, text="left out"))
        self.assertEqual(self.texts(), [])
        await self.cog.change_channel(self.guild, self.admin, self.channel, True)
        await self.cog.on_message(self.message(6, text="back"))
        self.assertEqual(self.texts(), ["back"])

    async def test_edits_deletions_and_opt_outs_win_over_a_waiting_save(self):
        await self.cog.change_server(self.guild, self.admin, True)
        async with self.cog.writing:
            saves = [asyncio.create_task(self.cog.on_message(self.message(n, uid=n, text=f"m{n}"))) for n in (1, 2, 3)]
            await asyncio.sleep(0)
            changes = [
                asyncio.create_task(self.cog.on_raw_message_delete(NS(guild_id=10, channel_id=20, message_id=1))),
                asyncio.create_task(self.cog.on_raw_message_edit(
                    NS(guild_id=10, channel_id=20, message_id=2, data={"content": "edited"}))),
                asyncio.create_task(self.cog.opt_out(10, 3, True))]
            await asyncio.sleep(0)
        await asyncio.gather(*saves, *changes)
        self.assertEqual(self.texts(), ["edited"])

    async def test_deleted_channel_is_reposted_from_server_wide_copies(self):
        await self.cog.change_server(self.guild, self.admin, True)
        await self.cog.on_message(self.message(1, text="hello"))
        await self.cog.on_guild_channel_delete(self.channel)
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        await asyncio.gather(*self.cog.auto_tasks)
        self.assertIn("hello", self.webhook.send.await_args.args[0])

    async def test_nothing_is_kept_until_the_owner_turns_it_on(self):
        self.bot.is_ready, self.bot.guilds = lambda: True, [self.guild]
        await self.cog.sweep.coro(self.cog)
        await self.cog.on_message(self.message(1))
        self.lobby.send.assert_not_awaited()
        self.assertFalse(self.cog.server_on(10))
        self.assertEqual(self.texts(), [])
        await self.cog.change_server(self.guild, self.admin, True)
        self.lobby.send.assert_not_awaited()
        await self.cog.on_message(self.message(2, text="after"))
        self.assertEqual(self.texts(), ["after"])

    async def test_start_dates_nobody_chose_are_cancelled_but_an_owners_choice_stays(self):
        now = int(time.time())
        cb.set_server(self.root, 10, now - 60)
        cb.set_server(self.root, 11, now + 7 * 86400)
        cb.set_server(self.root, 12, None)
        cb.set_autorestore(self.root, 11, True)
        self.assertEqual(cb.cancel_unstarted(self.root, now), 1)
        self.assertEqual(cb.cancel_unstarted(self.root, now), 0)
        self.assertEqual(cb.server_settings(self.root)[0], {10: now - 60, 12: 0})
        self.assertEqual(set(cb.autorestore_guilds(self.root)), {11})

    async def test_oldest_copies_go_first_at_the_server_limit(self):
        await self.cog.change_server(self.guild, self.admin, True)
        for n in range(1, 5):
            await self.cog.on_message(self.message(n, text=str(n)))
        with patch.object(chat_backup_store, "SERVER_LIMIT", 2):
            cb.expire(self.root, 1_000_000)
        self.assertEqual(self.texts(), ["3", "4"])

    async def keep_bots(self):
        from security.operations import Operations

        self.settings = {"tickets": {}}
        self.bot.community = NS(config=lambda gid: self.settings, guild_prefix=lambda gid: ".")
        self.bot.protection.config = lambda gid: {"alert_channel": 77}
        self.bot.protection.quarantine = NS(state=NS(data={}))
        ops = Operations(self.bot, self.root)
        ops.config = lambda guild: {}
        self.bot.get_cog = lambda name: NS(ops=ops) if name == "StaffOperations" else None
        await self.cog.change_server(self.guild, self.admin, True)
        await self.cog.change_bots(self.guild, self.admin, True)

    def bot_message(self, mid, *embeds, text="", **extra):
        return self.message(mid, text=text, author=author(9, "Helper", bot=True), embeds=embeds,
                            flags=discord.MessageFlags(**extra), type=discord.MessageType.chat_input_command)

    async def test_a_bots_embed_comes_back_and_says_a_bot_sent_it(self):
        await self.keep_bots()
        rules = discord.Embed(title="Rules", description="Be kind", colour=0x9D3FFD).add_field(name="One", value="No spam")
        rules.set_image(url="https://cdn.discordapp.com/attachments/1/2/gone.png").set_footer(text="Staff")
        preview = discord.Embed.from_dict({"type": "link", "title": "A page"})
        await self.cog.on_message(self.bot_message(1, rules, preview))
        await self.cog.on_message(self.bot_message(2, text="Welcome!"))
        await self.cog.on_guild_channel_delete(self.channel)
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        await asyncio.gather(*self.cog.auto_tasks)
        first, second = self.webhook.send.await_args_list
        self.assertEqual(first.args[0], "-# <t:1000001:f> · Sent by a bot")
        embed, = first.kwargs["embeds"]
        self.assertEqual((embed.title, embed.description, embed.colour.value, embed.footer.text, embed.fields[0].value),
                         ("Rules", "Be kind", 0x9D3FFD, "Staff", "No spam"))
        self.assertIsNone(embed.image.url)
        self.assertEqual(second.args[0], "-# <t:1000002:f> · Sent by a bot\nWelcome!")

    async def test_bot_messages_in_private_places_are_never_kept(self):
        await self.keep_bots()
        embed = discord.Embed(description="deleted: a secret")
        for settings in ({"eventlog": {"channel": 20}}, {"calls": {"channel": 20}}, {"tickets": {"20": {}}}):
            self.settings = {"tickets": {}, **settings}
            with self.subTest(settings=settings):
                await self.cog.on_message(self.bot_message(1, embed))
                self.assertEqual(self.texts(), [])
        self.settings = {"tickets": {}}
        self.bot.protection.config = lambda gid: {"alert_channel": 20}
        await self.cog.on_message(self.bot_message(2, embed))
        self.bot.protection.config = lambda gid: {"alert_channel": 77}
        await self.cog.on_message(self.bot_message(3, embed, ephemeral=True))
        self.assertEqual(self.texts(), [])
        await self.cog.on_message(self.bot_message(4, embed))
        self.assertEqual(len(self.texts()), 1)

    async def test_only_the_owner_keeps_bot_messages_and_off_deletes_them(self):
        with self.assertRaises(OwnerSettingsRequired):
            await self.cog.change_bots(self.guild, NS(id=5), True)
        await self.keep_bots()
        self.assertEqual(cb.bot_guilds(self.root), {10})
        await self.cog.on_message(self.message(1, text="a person"))
        await self.cog.on_message(self.bot_message(2, text="a bot"))
        await self.cog.change_bots(self.guild, self.admin, False)
        self.assertEqual(self.texts(), ["a person"])
        await self.cog.on_message(self.bot_message(3, text="later"))
        self.assertEqual((self.texts(), cb.bot_guilds(self.root)), (["a person"], set()))

    async def test_an_edited_bot_message_keeps_its_newest_embed(self):
        await self.keep_bots()
        await self.cog.on_message(self.bot_message(1, discord.Embed(title="Old")))

        async def edited(embeds):
            await self.cog.on_raw_message_edit(NS(guild_id=10, channel_id=20, message_id=1,
                                                  data={"content": "", "embeds": embeds}))
            return [row[6] for row in cb.history(self.root, 10, 20, self.cog.cipher)[1]]

        self.assertEqual(await edited([{"type": "rich", "title": "New"}]), [[{"title": "New"}]])
        self.assertEqual(await edited([]), [])

    async def test_an_embed_discord_refuses_does_not_stop_the_restore(self):
        await self.keep_bots()
        await self.cog.on_message(self.bot_message(1, discord.Embed(title="Odd")))
        await self.cog.on_message(self.message(2, text="after"))
        refused = discord.HTTPException(NS(status=400, reason="Bad Request"), "no")
        self.webhook.send.side_effect = [refused, NS(id=3 << 22)]
        await self.cog.on_guild_channel_delete(self.channel)
        await self.cog.on_actualic_channel_restored(self.guild, 20, 21)
        await asyncio.gather(*self.cog.auto_tasks)
        self.assertIn("after", self.webhook.send.await_args.args[0])
        self.assertTrue(cb.history(self.root, 10, 20, self.cog.cipher)[0]["done"])

    async def test_the_owner_is_offered_every_channel_with_automatic_restore(self):
        ctx = self.ctx()
        await self.cog.chatbackup.callback(self.cog, ctx)
        view = ctx.send.await_args.kwargs["view"]
        self.assertEqual([item.label for item in view.children], ["Every channel + auto restore", "Keep bot messages and embeds"])
        click = NS(guild=self.guild, user=NS(id=5), response=NS(send_message=AsyncMock(), edit_message=AsyncMock()),
                   followup=NS(send=AsyncMock()))
        await view.cover_everything.callback(click)
        self.assertFalse(self.cog.server_on(10) or self.cog.autorestore)
        click.user = self.admin
        await view.cover_everything.callback(click)
        self.assertTrue(self.cog.server_on(10) and 10 in self.cog.autorestore)
        self.assertIn("chatbackup optout", click.followup.send.await_args.kwargs["embed"].description)
        await self.cog.change_bots(self.guild, self.admin, True)
        ctx = self.ctx()
        await self.cog.chatbackup.callback(self.cog, ctx)
        self.assertNotIn("view", ctx.send.await_args.kwargs)

    async def test_every_deleted_channel_can_be_restored_from_the_menu(self):
        rows = [(20, "gen", 1, None, 2, 0), (30, "plans", 1, None, 5, 0)]
        view = cb.LostChannels(self.ctx(), self.cog, rows)
        self.assertEqual([(o.label, o.value, o.description) for o in view.pick.options][:2],
                         [("Every deleted channel", "all", "7 messages"), ("#gen", "20", "2 messages")])
        await self.backed_up(2)
        ctx = self.ctx()
        await self.cog.restore_all(ctx, rows)
        self.assertEqual(self.webhook.send.await_count, 2)
        said = ctx.send.await_args.kwargs["embed"].description
        self.assertIn("Reposted messages in 1 of 2 channels.", said)
        self.assertIn("**#plans** · That deleted channel has no backup.", said)


class PersonalCopyTests(unittest.TestCase):
    def test_personal_copies_are_encrypted_including_older_ones(self):
        from security import recovery_store as store

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with patch.object(store, "seal", lambda text: text):
                store.remember(root, 1, 2, 3, 4, "old secret", 10, "now")
            store.remember(root, 1, 2, 5, 4, "new secret", 11, "now")
            self.assertEqual(store.seal_saved(root), 1)
            self.assertEqual(store.seal_saved(root), 0)
            with _connection(root) as db:
                self.assertNotIn("secret", str(db.execute("SELECT content FROM recovery_messages").fetchall()))
            store.confirm_channel_loss(root, 1, 2, "now", 12)
            self.assertEqual(store.read_saved(root, 1, 2, 4, 12), [("new secret",), ("old secret",)])


class DashboardTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.gen = NS(id=20, name="gen", mention="<#20>", send=AsyncMock(),
                      permissions_for=lambda _: discord.Permissions(view_channel=True, send_messages=True,
                                                                    manage_webhooks=True))
        self.guild = NS(id=10, owner_id=1, me=NS(), unavailable=False, text_channels=[self.gen],
                        get_channel=lambda cid: self.gen if cid == 20 else None)
        self.bot = NS(is_ready=lambda: True, feature_state=NS(data={}), community=NS(guild_prefix=lambda gid: "."))
        self.cog = cb.ChatBackup(self.bot, self.root)
        self.cog.cipher = cipher()
        self.bot.get_cog = lambda name: self.cog if name == "ChatBackup" else None
        text_channel = patch.object(cb.discord, "TextChannel", NS)
        text_channel.start()
        self.addCleanup(text_channel.stop)

    async def call(self, method, body=None, uid=1):
        import json
        from dashboard.tools import dashboard_tools

        async def read():
            return body
        response = await dashboard_tools(self.bot, NS(method=method, query={"page": "chatbackup"}, json=read),
                                         self.guild, uid, None)
        return json.loads(response.text)

    async def test_owner_turns_channels_and_autorestore_on_from_the_dashboard(self):
        data = await self.call("GET")
        self.assertEqual(data["channels"], [{"id": "20", "name": "gen", "on": False, "count": 0}])
        self.assertFalse(data["autorestore"])
        reply = await self.call("POST", {"op": "channel", "channel": "20", "on": True})
        self.assertIn("on for #gen.", reply["message"])
        self.gen.send.assert_not_awaited()
        await self.call("POST", {"op": "autorestore", "on": True})
        data = await self.call("GET")
        self.assertTrue(data["channels"][0]["on"])
        self.assertTrue(data["autorestore"])
        self.assertTrue(self.cog.always_restore(10, 20))
        self.assertFalse(data["bots"])
        await self.call("POST", {"op": "embeds", "on": True})
        self.assertTrue((await self.call("GET"))["bots"])

    async def test_non_owners_and_bad_requests_are_refused(self):
        from aiohttp import web

        with self.assertRaises(web.HTTPForbidden):
            await self.call("POST", {"op": "autorestore", "on": True}, uid=2)
        for body in ({"op": "channel", "channel": "x", "on": True}, {"op": "autorestore", "on": "yes"},
                     {"op": "restore", "channel": "20"}, {"op": "explode"}):
            with self.subTest(body=body), self.assertRaises(web.HTTPBadRequest):
                await self.call("POST", body)
        self.assertEqual(cb.autorestore_guilds(self.root), set())


if __name__ == "__main__":
    unittest.main()
