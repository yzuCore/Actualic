import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

import bot as actualic
from security.honeypot_features import HONEYPOT_ACTIONS, Honeypot, WARNING, card_text, shows_warning, warning_card
from tests.fixtures import context
from tests.support import off_loop_database


def shown(view):
    return [discord.components._component_factory(part) for part in view.to_components()]


def words(view):
    return "\n".join(part.content for part in view.walk_children() if isinstance(part, discord.ui.TextDisplay))


class HoneypotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bot = Mock()
        self.bot.protection.exempt.return_value = False
        self.bot.protection.alert = AsyncMock()
        self.trap = Honeypot(self.bot, self.root)
        self.ctx = context()
        self.member = NS(
            id=11,
            bot=False,
            top_role=1,
            joined_at=None,
            guild_permissions=NS(administrator=False),
        )
        self.guild = self.ctx.guild
        self.guild.me.guild_permissions.manage_channels = True
        self.warning = NS(
            author=self.guild.me, content="", components=[], id=21, edit=AsyncMock(side_effect=self.show)
        )
        self.channel = Mock(id=12)
        self.channel.edit = AsyncMock()
        self.channel.topic = WARNING
        self.channel.name = "honeypot"
        self.channel.fetch_message = AsyncMock(return_value=self.warning)
        self.channel.send = AsyncMock(side_effect=self.show)
        self.guild.text_channels = []
        self.guild.create_text_channel = AsyncMock(return_value=self.channel)
        self.guild.get_channel = lambda channel_id: (
            self.channel if channel_id == 12 else None
        )
        self.guild.fetch_member = AsyncMock(return_value=self.member)
        self.guild.ban = AsyncMock()
        self.guild.unban = AsyncMock()
        self.guild.fetch_ban = AsyncMock(
            return_value=NS(reason="Actualic honeypot message 22")
        )
        self.msg = NS(
            guild=self.guild,
            author=self.member,
            channel=self.channel,
            webhook_id=None,
            is_system=lambda: False,
            id=22,
        )

    async def show(self, note=None, *, view=None, content=None, **options):
        if view is None:
            self.note = note
            return None
        self.warning.content, self.warning.components, self.view = content or "", shown(view), view
        return self.warning

    async def test_setup_idempotent_and_off(self):
        await self.trap.configure(self.ctx, "setup")
        await self.trap.configure(self.ctx, "setup")
        self.guild.create_text_channel.assert_awaited_once()
        self.channel.send.assert_awaited_once()
        self.assertIn("DO NOT SEND MESSAGES HERE", words(self.view))
        with patch("security.honeypot_features.icon", return_value="<:mod_warn:1>"):
            ours = warning_card(self.trap.settings.data[str(self.guild.id)])
        self.assertIn("<:mod_warn:1> DO NOT SEND", words(ours))
        self.warning.components = shown(ours)
        self.assertTrue(shows_warning(self.warning, self.trap.settings.data[str(self.guild.id)]))
        self.assertIn("result in a **softban**.", words(self.view))
        await self.trap.configure(self.ctx, "off")
        self.assertEqual(words(self.view), "Honeypot disabled by an administrator.")
        self.assertFalse(await self.trap.handle(self.msg))
        self.guild.ban.assert_not_awaited()

    async def test_existing_unrelated_channel_is_never_armed(self):
        self.guild.text_channels = [self.channel]
        await self.trap.configure(self.ctx, "setup")
        self.assertFalse(self.trap.settings.data)
        self.guild.create_text_channel.assert_not_awaited()

    async def test_honeypot_softban_bans_then_unbans(self):
        await self.trap.configure(self.ctx, "setup")
        self.assertTrue(await self.trap.handle(self.msg))
        self.guild.ban.assert_awaited_once_with(
            self.member,
            reason="Actualic honeypot message 22",
            delete_message_seconds=300,
        )
        self.guild.unban.assert_awaited_once()
        self.assertIn("**Honeypot** · softbanned", self.note)
        self.assertFalse(self.trap.pending.data)

    async def test_honeypot_never_uses_the_database_on_the_event_loop(self):
        with off_loop_database():
            await self.trap.configure(self.ctx, "setup")
            await self.trap.handle(self.msg)
            await self.trap.configure(self.ctx, "action", "kick")
            await self.trap.configure(self.ctx, "off")
        self.guild.ban.assert_awaited_once()
        self.assertFalse(self.trap.settings.data[str(self.guild.id)]["armed"])

    async def test_turning_the_honeypot_off_while_a_record_saves_stops_the_ban(self):
        await self.trap.configure(self.ctx, "setup")
        save = self.trap.pending.put

        def save_then_disarm(key, record):
            save(key, record)
            config = self.trap.settings.data[str(self.guild.id)]
            self.trap.settings.put(self.guild.id, {**config, "armed": False})

        self.trap.pending.put = save_then_disarm
        await self.trap.handle(self.msg)
        self.guild.ban.assert_not_awaited()
        self.assertFalse(self.trap.pending.data)

    async def test_exempt_member_missing_warning_and_other_channel(self):
        await self.trap.configure(self.ctx, "setup")
        self.bot.protection.exempt.return_value = True
        self.assertFalse(await self.trap.handle(self.msg))
        self.bot.protection.exempt.return_value = False
        self.warning.components = []
        await self.trap.handle(self.msg)
        self.warning.content = "changed"
        await self.trap.handle(self.msg)
        self.msg.channel = NS(id=999)
        self.assertFalse(await self.trap.handle(self.msg))
        self.guild.ban.assert_not_awaited()

    async def test_warnings_from_before_the_card_still_work_and_gain_it(self):
        await self.trap.configure(self.ctx, "setup")
        self.warning.content, self.warning.components = WARNING, []
        await self.trap.handle(self.msg)
        self.guild.ban.assert_awaited_once()
        self.assertEqual(self.warning.content, "")
        self.assertIn("Accounts caught: 1", words(self.view))

    async def test_running_setup_again_refreshes_an_old_warning(self):
        await self.trap.configure(self.ctx, "setup")
        self.warning.content, self.warning.components = WARNING, []
        await self.trap.configure(self.ctx, "setup")
        self.assertIn("Already set up in", self.ctx.send.await_args.args[0])
        self.assertIn("trap for compromised accounts", words(self.view))
        self.channel.fetch_message.side_effect = discord.NotFound(NS(status=404, reason="gone"), "gone")
        await self.trap.configure(self.ctx, "setup")
        self.assertIn("To replace its warning", self.ctx.send.await_args.args[0])

    async def test_a_warning_naming_another_action_catches_nobody(self):
        await self.trap.configure(self.ctx, "setup")
        self.warning.components = shown(warning_card({"action": "kick"}))
        await self.trap.handle(self.msg)
        self.guild.ban.assert_not_awaited()
        self.assertNotIn("caught", self.trap.settings.data[str(self.guild.id)])

    async def test_a_catch_elsewhere_does_not_let_someone_through(self):
        await self.trap.configure(self.ctx, "setup")
        fetch = self.channel.fetch_message

        async def counted_meanwhile(number):
            self.trap.settings.patch(self.guild.id, {"caught": 7})
            return self.warning

        fetch.side_effect = counted_meanwhile
        await self.trap.handle(self.msg)
        self.guild.ban.assert_awaited_once()

    async def test_the_count_survives_off_on_and_action_changes(self):
        await self.trap.configure(self.ctx, "setup")
        await self.trap.handle(self.msg)
        for step in (("action", "kick"), ("off",), ("setup",)):
            await self.trap.configure(self.ctx, *step)
        self.assertIn("Accounts caught: 1", words(self.view))
        self.assertIn("result in a **kick**.", words(self.view))

    async def test_a_failed_warning_edit_never_undoes_the_catch(self):
        await self.trap.configure(self.ctx, "setup")
        self.warning.edit.side_effect = discord.HTTPException(NS(status=500, reason="x"), "x")
        self.assertTrue(await self.trap.handle(self.msg))
        self.guild.unban.assert_awaited_once()
        self.assertEqual(self.trap.settings.data[str(self.guild.id)]["caught"], 1)

    async def test_leaving_the_server_is_not_undone_by_a_count(self):
        await self.trap.configure(self.ctx, "setup")
        self.trap.settings.remove(self.guild.id)
        await self.trap.count(self.guild)
        self.assertNotIn(str(self.guild.id), self.trap.settings.data)

    def test_every_action_has_its_own_short_warning(self):
        self.assertEqual(len({card_text({"action": name}) for name in HONEYPOT_ACTIONS}), len(HONEYPOT_ACTIONS))
        self.assertIn("1,234", words(warning_card({"caught": 1234})))
        self.assertNotIn("caught", words(warning_card({"action": "alert"})))

    async def test_partial_failure_recovered_after_restart(self):
        await self.trap.configure(self.ctx, "setup")
        self.guild.unban.side_effect = discord.Forbidden(
            NS(status=403, reason="Forbidden"), "Forbidden"
        )
        await self.trap.handle(self.msg)
        self.assertTrue(self.trap.pending.data)
        await self.trap.handle(self.msg)
        self.guild.ban.assert_awaited_once()
        self.guild.unban.side_effect = None
        self.bot.get_guild.return_value = self.guild
        restarted = Honeypot(self.bot, self.root)
        await restarted.recover()
        self.assertFalse(restarted.pending.data)
        self.assertEqual(self.guild.unban.await_count, 2)

    async def test_separate_moderator_ban_preserved(self):
        await self.trap.configure(self.ctx, "setup")
        self.guild.fetch_ban.return_value = NS(reason="Separate ban")
        await self.trap.handle(self.msg)
        self.guild.unban.assert_not_awaited()

    async def test_manual_ban_checks_uncached_member_hierarchy(self):
        role = type("Rank", (int,), {"mention": "<@&77>"})(self.ctx.author.top_role)
        self.member.top_role = self.ctx.author.top_role = role
        self.member.mention = "<@2>"
        with patch.object(
            actualic.bot, "fetch_user", AsyncMock(return_value=self.member)
        ):
            await actualic.ban.callback(self.ctx, str(self.member.id))
        self.guild.fetch_member.assert_awaited_once_with(self.member.id)
        self.guild.ban.assert_not_awaited()
        self.assertIn("<@&77>, is the same as yours", self.ctx.send.await_args.args[0])

    async def test_snipe_requires_history_for_both_spellings(self):
        for name in ("snipe", "s"):
            ctx = NS(permissions=discord.Permissions.none())
            with self.assertRaises(actualic.commands.MissingPermissions):
                actualic.bot.get_command(name).checks[-1](ctx)
