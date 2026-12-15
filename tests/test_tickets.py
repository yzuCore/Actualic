"""Ticket rooms, who can see them, and recovery after failures."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from community import panels
from community.settings import Community
from tests.fixtures import CommunityCase


class TicketTests(CommunityCase):
    async def open_ticket_room(self):
        """Opens a ticket as member 5 and returns the panel, the click and the new room."""
        panels.install(self.bot)
        guild = self.guild
        category = guild.channel(category=True)
        member = guild.members[5]
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        self.svc.change(
            guild.id,
            modules={"tickets": True},
            panels={
                "15": {
                    "kind": "ticket",
                    "category": category.id,
                    "staff": guild.admin.id,
                }
            },
        )
        interaction = NS(
            guild=guild,
            user=member,
            message=NS(id=15),
            response=AsyncMock(),
            followup=AsyncMock(),
        )
        panel = panels.Panel(self.svc, "ticket")
        await panel.open_ticket(interaction)
        room = guild.channels[-1]
        return panel, interaction, room

    def restarted_bot(self):
        """A second bot that reads the same saved settings, as after a restart."""
        fresh = Community(self.root)
        restarted = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        restarted.community = fresh
        self.addAsyncCleanup(restarted.close)
        panels.install(restarted)
        restarted.add_view = Mock()
        return fresh, restarted

    async def test_ticket_room_is_private_and_opens_only_once(self):
        panel, interaction, room = await self.open_ticket_room()
        guild, member = self.guild, self.guild.members[5]
        self.assertFalse(room.overwrites_for(guild.default_role).view_channel)
        self.assertTrue(room.overwrites_for(member).view_channel)
        await panel.open_ticket(interaction)
        guild.create_text_channel.assert_awaited_once()

    async def test_ticket_panel_works_again_after_a_restart(self):
        await self.open_ticket_room()
        _, restarted = self.restarted_bot()
        await restarted.extra_events["on_guild_available"][0](self.guild)
        self.assertEqual(restarted.add_view.call_args.kwargs["message_id"], 15)

    async def test_only_staff_can_claim_transcribe_and_close_a_ticket(self):
        _, _, room = await self.open_ticket_room()
        fresh, restarted = self.restarted_bot()
        guild, member = self.guild, self.guild.members[5]
        await restarted.extra_events["on_guild_available"][0](guild)
        command = restarted.get_command("ticket").callback
        ctx = NS(guild=guild, channel=room, author=member, send=AsyncMock())
        with self.assertRaises(commands.CheckFailure):
            await command(ctx, "transcript")
        ctx.author = guild.members[1]
        await command(ctx, "claim")
        self.assertEqual(fresh.config(guild.id)["tickets"][str(room.id)]["claimed"], 1)

        async def history(**kwargs):
            from datetime import datetime, timezone

            yield NS(
                created_at=datetime.now(timezone.utc),
                author=member,
                clean_content="ticket fixture",
            )

        room.history = history
        await command(ctx, "transcript")
        transcript = ctx.author.send.await_args.kwargs["file"]
        self.assertIn(b"ticket fixture", transcript.fp.read())
        transcript.close()
        await command(ctx, "close")
        self.assertIs(room.overwrites_for(member).view_channel, False)
        self.assertTrue(
            Community(self.root).config(guild.id)["tickets"][str(room.id)]["closed"]
        )

    async def test_ticket_bulk_access_requires_admin_and_persists_reviewed_grants(self):
        panels.install(self.bot)
        guild = self.guild
        guest, opener = guild.members[4], guild.members[5]
        room = guild.channel(
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.mod: discord.PermissionOverwrite(view_channel=True),
                guest: discord.PermissionOverwrite(
                    view_channel=True, attach_files=False
                ),
                opener: discord.PermissionOverwrite(view_channel=True),
            }
        )
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        record = {
            "user": opener.id,
            "staff": guild.mod.id,
            "closed": False,
            "claimed": None,
        }
        self.svc.change(
            guild.id, modules={"tickets": True}, tickets={str(room.id): record}
        )
        callback = self.bot.get_command("ticket").callback
        ctx = NS(guild=guild, channel=room, author=guild.members[1], send=AsyncMock())
        await callback(ctx, "close")
        await callback(ctx, "reopen")
        self.assertFalse(room.overwrites[opener].view_channel)
        self.assertFalse(room.overwrites[guest].view_channel)
        ctx.author = guest
        with self.assertRaises(commands.MissingPermissions):
            await callback(ctx, "access", opener, guest)
        ctx.author = guild.members[1]
        ctx.clean_prefix = "."
        await callback(ctx, "access")
        review = ctx.author.send.await_args.kwargs["embed"]
        self.assertIn(opener.display_name, review.description)
        self.assertIn(".ticket access", review.fields[0].value)
        await callback(ctx, "access", opener, guest)
        self.assertTrue(room.overwrites[opener].view_channel)
        self.assertTrue(room.overwrites[guest].view_channel)
        self.assertFalse(room.overwrites[guest].attach_files)
        self.assertEqual(
            self.svc.config(guild.id)["tickets"][str(room.id)]["suspended_view"], []
        )

    async def test_ticket_creation_removes_private_room_when_storage_fails(self):
        panels.install(self.bot)
        guild = self.guild
        category = guild.channel(category=True)
        room = guild.channel(parent=category)
        guild.create_text_channel.side_effect = None
        guild.create_text_channel.return_value = room
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        self.svc.change(
            guild.id,
            modules={"tickets": True},
            panels={
                "15": {
                    "kind": "ticket",
                    "category": category.id,
                    "staff": guild.admin.id,
                }
            },
        )
        interaction = NS(
            guild=guild,
            user=guild.members[5],
            message=NS(id=15),
            response=AsyncMock(),
            followup=AsyncMock(),
        )
        with patch.object(self.svc, "change_entries", side_effect=OSError):
            await panels.Panel(self.svc, "ticket").open_ticket(interaction)
        room.delete.assert_awaited_once()
        room.send.assert_not_awaited()
        self.assertFalse(self.svc.config(guild.id).get("tickets"))

    def test_ticket_visibility_restores_preexisting_specific_permissions(self):
        guild = self.guild
        owner = guild.members[5]
        guest = guild.members[4]
        staff = guild.admin
        record = {"user": owner.id, "staff": staff.id}
        existing = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            owner: discord.PermissionOverwrite(view_channel=True, send_messages=False),
            guest: discord.PermissionOverwrite(view_channel=True, attach_files=False),
            staff: discord.PermissionOverwrite(view_channel=True, manage_messages=True),
        }
        closed = panels.ticket_visibility(
            guild, existing, record, "close", lambda _: False
        )
        self.assertFalse(closed[owner].view_channel)
        self.assertFalse(closed[guest].view_channel)
        self.assertFalse(closed[owner].send_messages)
        self.assertTrue(closed[staff].manage_messages)
        record["suspended_view"] = [str(owner.id), str(guest.id)]
        reopened = panels.ticket_visibility(
            guild, closed, record, "reopen", lambda target: target == guest
        )
        self.assertFalse(reopened[owner].view_channel)
        owner.guild = guild
        approved = panels.ticket_visibility(
            guild, closed, record, "reopen", lambda _: False, restore_member=owner
        )
        self.assertTrue(approved[owner].view_channel)
        self.assertFalse(approved[guest].view_channel)
        self.assertFalse(reopened[guest].view_channel)
        self.assertFalse(reopened[owner].send_messages)
        self.assertFalse(reopened[guild.default_role].view_channel)

    def test_bulk_access_validates_revoked_grants_before_restoring_anything(self):
        guild = self.guild
        one, two = guild.members[4], guild.members[5]
        one.guild = two.guild = guild
        one.bot = two.bot = False
        record = {
            "user": one.id,
            "staff": guild.admin.id,
            "suspended_view": [str(one.id), str(two.id)],
        }
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            one: discord.PermissionOverwrite(view_channel=False, attach_files=False),
            two: discord.PermissionOverwrite(view_channel=False, send_messages=False),
        }
        for revoked in (True, False):
            self.assertFalse(overwrites[one].view_channel)
            if revoked:
                previous = overwrites.pop(two)
                with self.assertRaisesRegex(panels.UsageError, "didn't have access"):
                    panels.restore_ticket_access(
                        guild, overwrites, record, (one, two), lambda _: False
                    )
                overwrites[two] = previous
            else:
                restored, pending = panels.restore_ticket_access(
                    guild, overwrites, record, (one, two), lambda _: False
                )
                self.assertEqual(pending, [])
                self.assertTrue(restored[one].view_channel)
                self.assertFalse(restored[one].attach_files)
                self.assertTrue(restored[two].view_channel)
                self.assertFalse(restored[two].send_messages)
        self.assertFalse(overwrites[one].view_channel)
