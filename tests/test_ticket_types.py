"""Tickets with more than one type."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands

from community import panels
from community.settings import Community
from core.command_ui import UsageError
from tests.support import Guild


class TicketTypeHelperTests(unittest.TestCase):
    def test_ticket_type_lists_are_parsed_and_bad_lists_refused(self):
        self.assertEqual(panels.ticket_slug("Bug report!"), "bug-report")
        self.assertEqual(panels.ticket_slug("💬"), "ticket")
        self.assertEqual(panels.ticket_slug(None), "ticket")
        self.assertEqual(panels.parse_ticket_types("Support, Bug report, Support"), ["Support", "Bug report"])
        for bad in ("Only one", ",".join(f"T{i}" for i in range(11)), "Bug report, bug-report"):
            with self.assertRaises(UsageError):
                panels.parse_ticket_types(bad)


class TicketTypeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.svc = Community(Path(tmp.name))
        self.guild = Guild()
        self.bot = commands.Bot(command_prefix="?", intents=discord.Intents.all())
        self.bot.community = self.svc
        self.svc.bot = self.bot
        self.addAsyncCleanup(self.bot.close)
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        panels.install(self.bot)
        self.category = self.guild.channel(category=True)
        self.member = self.guild.members[5]
        self.svc.change(self.guild.id, modules={"tickets": True}, prefix="!", panels={
            "15": {"kind": "ticket", "category": self.category.id, "staff": self.guild.admin.id,
                   "types": ["Support", "Bug report"]},
        })

    def interaction(self):
        return NS(guild=self.guild, user=self.member, message=NS(id=15), response=AsyncMock(), followup=AsyncMock())

    async def test_menu_opens_a_typed_ticket_with_a_welcome_card(self):
        view = panels.Panel(self.svc, "ticket", types=["Support", "Bug report"])
        menu = view.children[0]
        self.assertEqual([o.label for o in menu.options], ["Support", "Bug report"])
        await view.open_ticket(self.interaction(), "Bug report")
        name = self.guild.create_text_channel.await_args.args[0]
        self.assertEqual(name, f"bug-report-{self.member.id}")
        room = self.guild.channels[-1]
        record = self.svc.config(self.guild.id)["tickets"][str(room.id)]
        self.assertEqual(record["type"], "Bug report")
        welcome = room.send.await_args.kwargs["embed"]
        self.assertIn("Bug report ticket", welcome.title)
        self.assertIn("!ticket claim", str(welcome.to_dict()))
        self.assertEqual([item.name for item in welcome.fields], ["Staff controls"])

    async def test_ticket_creation_refusal_replaces_the_private_thinking_reply(self):
        view = panels.Panel(self.svc, "ticket", types=["Support", "Bug report"])
        for error, status, expected in (
            (discord.Forbidden, 403, "Manage Channels"),
            (discord.HTTPException, 500, "Try again in a moment"),
        ):
            with self.subTest(status=status):
                self.guild.create_text_channel.side_effect = error(NS(status=status, reason=""), "refused")
                click = self.interaction()
                click.edit_original_response = AsyncMock()
                await view.open_ticket(click, "Support")
                click.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
                click.edit_original_response.assert_awaited_once()
                reply = click.edit_original_response.await_args.kwargs["content"]
                self.assertNotIn("ACT-", reply)
                self.assertIn(expected, reply)
                click.followup.send.assert_not_awaited()
                self.assertFalse(self.svc.config(self.guild.id).get("tickets"))

    async def test_ticket_creation_refusal_replaces_the_private_thinking_reply(self):
        view = panels.Panel(self.svc, "ticket", types=["Support", "Bug report"])
        for error, status, expected in (
            (discord.Forbidden, 403, "Manage Channels"),
            (discord.HTTPException, 500, "Try again in a moment"),
        ):
            with self.subTest(status=status):
                self.guild.create_text_channel.side_effect = error(NS(status=status, reason=""), "refused")
                click = self.interaction()
                click.edit_original_response = AsyncMock()
                await view.open_ticket(click, "Support")
                click.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
                click.edit_original_response.assert_awaited_once()
                reply = click.edit_original_response.await_args.kwargs["content"]
                self.assertNotIn("ACT-", reply)
                self.assertIn(expected, reply)
                click.followup.send.assert_not_awaited()
                self.assertFalse(self.svc.config(self.guild.id).get("tickets"))

    async def test_stale_or_mismatched_choices_open_nothing(self):
        view = panels.Panel(self.svc, "ticket", types=["Support", "Partnership"])
        for choice in ("Partnership", None):
            click = self.interaction()
            await view.open_ticket(click, choice)
            self.assertIn("panel changed", click.followup.send.await_args.args[0])
        self.guild.create_text_channel.assert_not_awaited()

    async def test_untyped_panels_keep_the_single_button(self):
        self.svc.change(self.guild.id, panels={"15": {"kind": "ticket", "category": self.category.id,
                                                      "staff": self.guild.admin.id}})
        view = panels.Panel(self.svc, "ticket")
        self.assertEqual(view.children[0].label, "Open ticket")
        await view.open_ticket(self.interaction())
        self.assertEqual(self.guild.create_text_channel.await_args.args[0], f"ticket-{self.member.id}")
        record = next(iter(self.svc.config(self.guild.id)["tickets"].values()))
        self.assertNotIn("type", record)

    async def test_command_updates_the_panel_and_restores_after_restart(self):
        message = NS(edit=AsyncMock())
        ctx = NS(guild=self.guild, author=NS(id=self.guild.owner_id), clean_prefix="!", send=AsyncMock(),
                 channel=NS(fetch_message=AsyncMock(return_value=message)))
        self.bot.add_view = Mock()
        command = self.bot.get_command("tickettypes").callback
        await command(ctx, 15, types="Support, Partnership, Appeals")
        self.assertEqual(self.svc.config(self.guild.id)["panels"]["15"]["types"], ["Support", "Partnership", "Appeals"])
        self.assertEqual(len(message.edit.await_args.kwargs["view"].children[0].options), 3)
        await command(ctx, 15, types="off")
        self.assertNotIn("types", self.svc.config(self.guild.id)["panels"]["15"])
        with self.assertRaises(UsageError):
            await command(ctx, 99, types="A, B")
        self.svc.change(self.guild.id, panels={"15": {"kind": "ticket", "category": self.category.id,
                                                      "staff": self.guild.admin.id, "types": ["A", "B"]}})
        await self.bot.extra_events["on_guild_available"][0](self.guild)
        restored = self.bot.add_view.call_args.args[0]
        self.assertEqual([o.label for o in restored.children[0].options], ["A", "B"])

    def test_only_the_owner_can_set_types(self):
        self.assertIn(panels.owner, self.bot.get_command("tickettypes").checks)
        self.assertFalse(panels.owner(NS(guild=self.guild, author=NS(id=self.member.id))))


if __name__ == "__main__":
    unittest.main()
