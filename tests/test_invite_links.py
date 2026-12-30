import tempfile
import unittest
from collections import OrderedDict
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from core.command_ui import UsageError
from security import invite_links as il
from security.protection_common import StateFile
from security.security_features import Protection


class InviteLinkTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        state = StateFile(Path(folder.name) / "community_settings.json")
        self.on = True
        self.protection = Mock(bounded=Protection.bounded, deleted=OrderedDict(), alert=AsyncMock())
        self.protection.exempt.return_value = False
        self.bot = NS(protection=self.protection, community=NS(
            state=state, config=lambda guild: state.data.get(str(guild), {}),
            enabled=lambda guild, module: self.on and module == "invitelinks"))
        self.guild = NS(id=1, owner_id=99, vanity_url_code="OurPlace", me=NS(id=7),
                        invites=AsyncMock(return_value=[NS(code="ours1")]))
        self.channel = NS(id=5, category_id=50, mention="<#5>", send=AsyncMock(),
                          permissions_for=lambda me: discord.Permissions(manage_messages=True, send_messages=True))
        self.cog = il.InviteLinks(self.bot)
        cases = patch.object(il, "add_case")
        self.case = cases.start()
        self.addCleanup(cases.stop)

    def message(self, text, *, author=11, forwarded=None, **permissions):
        member = Mock(spec=discord.Member, id=author, bot=False, guild=self.guild, mention=f"<@{author}>",
                      guild_permissions=discord.Permissions(**permissions))
        return NS(id=300, guild=self.guild, author=member, channel=self.channel, content=text, webhook_id=None,
                  message_snapshots=[NS(content=forwarded)] if forwarded else [], delete=AsyncMock())

    async def removed(self, text, **options):
        message = self.message(text, **options)
        result = await self.cog.enforce(message)
        self.assertEqual(result, message.delete.await_count == 1)
        return result

    async def test_an_invite_elsewhere_is_removed_and_the_member_warned(self):
        self.assertTrue(await self.removed("join https://discord.gg/theirs"))
        self.assertEqual(self.case.call_args.kwargs, {"guild_id": 1, "action": "warn"})
        sent = self.channel.send.await_args
        self.assertIn("<@11> Invites to other servers aren't allowed here. A warning", sent.args[0])
        self.assertEqual(sent.kwargs["delete_after"], 10)
        self.assertIn(300, self.protection.deleted)
        self.protection.alert.assert_awaited_once()

    async def test_common_disguises_are_seen_through(self):
        for text in ("discord.com/invite/theirs", "DISCORDAPP.COM/INVITE/theirs", "discord . gg / theirs",
                     "dis\u200bcord.gg/theirs", "discord\\.gg/theirs", "[free](https://discord.gg/theirs)",
                     "ours: discord.gg/ours1 and discord.gg/theirs"):
            with self.subTest(text=text):
                self.assertTrue(await self.removed(text))
        self.assertTrue(await self.removed("", forwarded="discord.gg/theirs"))

    async def test_this_servers_own_invites_are_fine(self):
        self.assertFalse(await self.removed("discord.gg/ours1"))
        self.assertFalse(await self.removed("discord.gg/ourplace"))
        await self.cog.on_invite_create(NS(guild=NS(id=1), code="fresh"))
        self.assertFalse(await self.removed("discord.gg/fresh"))
        self.assertFalse(await self.removed("I love discord.com and discord"))
        self.guild.invites.assert_awaited_once()

    async def test_staff_exempt_members_and_chosen_channels_are_skipped(self):
        text = "discord.gg/theirs"
        self.assertFalse(await self.removed(text, manage_messages=True))
        self.assertFalse(await self.removed(text, administrator=True))
        self.protection.exempt.return_value = True
        self.assertFalse(await self.removed(text))
        self.protection.exempt.return_value = False
        ctx = NS(guild=self.guild, send=AsyncMock(), clean_prefix=".")
        await self.cog.allow.callback(self.cog, ctx, self.channel)
        self.assertFalse(await self.removed(text))
        await self.cog.remove.callback(self.cog, ctx, self.channel)
        self.assertTrue(await self.removed(text))

    async def test_nothing_is_removed_while_the_module_is_off(self):
        self.on = False
        self.assertFalse(await self.removed("discord.gg/theirs"))
        self.guild.invites.assert_not_awaited()

    async def test_nothing_is_removed_when_discord_wont_list_our_invites(self):
        self.guild.invites.side_effect = discord.HTTPException(NS(status=403, reason="no"), "no")
        for _ in range(3):
            self.assertFalse(await self.removed("discord.gg/theirs"))
        self.guild.invites.assert_awaited_once()

    async def test_a_flood_is_removed_with_one_warning_and_one_lookup(self):
        for number in range(6):
            self.assertTrue(await self.removed(f"discord.gg/theirs{number}"))
        self.case.assert_called_once()
        self.channel.send.assert_awaited_once()
        self.guild.invites.assert_awaited_once()

    async def test_delete_removes_it_without_a_warning_on_record(self):
        ctx = NS(guild=self.guild, send=AsyncMock(), clean_prefix=".")
        await self.cog.action.callback(self.cog, ctx, "delete")
        self.assertTrue(await self.removed("discord.gg/theirs"))
        self.case.assert_not_called()
        self.assertNotIn("recorded", self.channel.send.await_args.args[0])
        with self.assertRaises(UsageError):
            await self.cog.action.callback(self.cog, ctx, "ban")

    async def test_an_invite_edited_in_later_is_removed(self):
        after = self.message("discord.gg/theirs")
        await self.cog.on_message_edit(self.message("hello"), after)
        after.delete.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
