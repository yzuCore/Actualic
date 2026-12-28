from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import panels
from community.roles import safe_role
from community.settings import Community
from tests.fixtures import CommunityCase, TempFolderCase


class RolePanelTests(CommunityCase):
    async def test_persistent_panel_wrong_message_and_guild(self):
        self.svc.change(100, panels={"10": {"kind": "ticket", "staff": 5}})
        view = panels.Panel(self.svc, "ticket")
        self.assertTrue(view.is_persistent())
        for gid, mid in [(101, 10), (100, 11)]:
            interaction = NS(guild=NS(id=gid), message=NS(id=mid), response=AsyncMock())
            await view.open_ticket(interaction)
            interaction.response.send_message.assert_awaited_once()

    async def test_reaction_panel_with_an_unusable_emoji_is_taken_down(self):
        panels.install(self.bot)
        self.bot.protection = NS(config=lambda _: {"exempt_roles": [], "staff_roles": []}, legacy=lambda: {},
                                 exemption_ids=lambda *_: set(), quarantine=NS(state=NS(data={})))
        role = self.guild.mod
        role.guild, role.permissions = self.guild, discord.Permissions.none()
        sent = NS(id=9, delete=AsyncMock(), add_reaction=AsyncMock(
            side_effect=discord.HTTPException(NS(status=400, reason="bad"), "Unknown Emoji")))
        ctx = NS(guild=self.guild, bot=self.bot, author=self.guild.members[1], send=AsyncMock(return_value=sent))
        with (patch.object(panels.RoleReference, "convert", AsyncMock(return_value=role)),
              self.assertRaisesRegex(panels.UsageError, "Choose an emoji")):
            await self.bot.get_command("rolepanel").callback(ctx, "reaction", "nope", "@Mod")
        sent.delete.assert_awaited_once()
        self.assertFalse(self.svc.config(self.guild.id).get("panels"))

    def test_protection_exempt_role_not_assignable(self):
        self.bot.protection = NS(
            config=lambda g: dict(exempt_roles=[10], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: {10},
            quarantine=NS(state=NS(data={})),
        )
        self.assertFalse(safe_role(self.guild, self.guild.mod, self.svc))

    async def test_cosmetic_roles_from_all_three_panel_types(self):
        panels.install(self.bot)
        guild = self.guild
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        self.bot.protection = NS(
            config=lambda _: {"exempt_roles": [], "staff_roles": []},
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.bot.get_guild = lambda gid: guild if gid == guild.id else None
        member = guild.members[5]
        member.roles = [guild.default_role]
        member.add_roles = AsyncMock()
        member.remove_roles = AsyncMock()
        self.svc.change(
            guild.id,
            modules={"reactionroles": True},
            panels={
                str(mid): dict(kind=kind, roles=[role.id], emoji="⭐")
                for mid, kind in enumerate(("button", "dropdown", "reaction"), 1)
            },
        )
        for mid, kind in enumerate(("button", "dropdown"), 1):
            panel = panels.Panel(self.svc, kind, [role])
            self.assertTrue(panel.is_persistent())
            interaction = NS(
                guild=guild,
                user=member,
                message=NS(id=mid),
                response=AsyncMock(),
                followup=AsyncMock(),
            )
            control = panel.children[0]
            if kind == "dropdown":
                control._values = [str(role.id)]
            await control.callback(interaction)
        payload = NS(guild_id=guild.id, user_id=member.id, message_id=3, emoji="⭐")
        await self.bot.extra_events["on_raw_reaction_add"][0](payload)
        await self.bot.extra_events["on_raw_reaction_remove"][0](payload)
        self.assertEqual(member.add_roles.await_count, 3)
        member.remove_roles.assert_awaited_once()
        role.permissions.manage_roles = True
        await self.bot.extra_events["on_raw_reaction_add"][0](payload)
        self.assertEqual(member.add_roles.await_count, 3)


class PanelCleanupTests(TempFolderCase):
    async def test_deleted_panel_cleanup_scoped_to_guild(self):
        from community import panels
        from discord.ext import commands

        client = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        self.addAsyncCleanup(client.close)
        client.community = svc = Community(self.root)
        for guild_id in (1, 2):
            svc.change(guild_id, panels={"33": {"kind": "ticket"}})
        panels.install(client)
        await client.extra_events["on_raw_message_delete"][0](
            NS(guild_id=1, message_id=33)
        )
        self.assertFalse(svc.config(1)["panels"])
        self.assertIn("33", svc.config(2)["panels"])
