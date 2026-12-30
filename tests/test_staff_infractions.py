import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import discord

from core import theme
from core.command_ui import UsageError
from security import staff_infractions as si
from security.operations import Operations
from security.staff_panel import StaffSetup
from tests.test_staff_operations import fixtures


def channel(guild, *, public=False, sends=True):
    room = Mock(spec=discord.TextChannel, id=500, guild=guild, mention="<#500>", overwrites={})
    allowed = discord.Permissions(view_channel=True, send_messages=sends, embed_links=True)
    room.permissions_for.side_effect = lambda who: allowed if who is guild.me else discord.Permissions(view_channel=public)
    room.send = AsyncMock()
    return room


class InfractionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.bot = Mock(feature_state=NS(data={}))
        self.bot.get_command.return_value = None
        self.guild, self.owner, self.staff = fixtures()
        self.guild.me = NS(id=9)
        self.room = channel(self.guild)
        self.guild.get_channel = lambda _: self.room
        self.staff.top_role = 1
        self.staff.name, self.staff.display_avatar = "sam", NS(url="https://cdn.discordapp.com/a.png")
        people = {self.owner.id: self.owner, self.staff.id: self.staff}
        self.guild.fetch_member = AsyncMock(side_effect=people.get)
        self.ops = self.bot.staff_ops = Operations(self.bot, Path(folder.name))
        await self.ops.store.start()
        await self.ops.configure(self.guild, self.owner, "staff", {"enabled": True})
        self.ctx = NS(guild=self.guild, author=self.owner, bot=self.bot, clean_prefix=".")

    def press(self):
        return NS(user=self.owner, response=NS(defer=AsyncMock(), send_modal=AsyncMock(),
                                                 edit_message=AsyncMock(), send_message=AsyncMock()), followup=NS(send=AsyncMock()),
                  edit_original_response=AsyncMock())

    async def test_the_card_shows_the_punishment_and_reason_until_completed(self):
        await self.ops.configure(self.guild, self.owner, "staff", {"channel": "500"})
        view = si.InfractionCard(self.ctx, self.ops, self.staff)
        embed = view.embed()
        self.assertEqual(embed.colour.value, theme.BRAND)
        self.assertIn(f"Infracting <@{self.staff.id}>", embed.description.splitlines()[0])
        self.assertIn("**Punishment**\nWarning\n\n**Reason**\nNo reason provided.", embed.description)
        self.assertIn("<#500>", embed.description)
        self.assertEqual([item.label for item in view.children], ["Complete", "Change Punishment", "Add Reason"])
        press = self.press()
        await view.change.callback(press)
        menu = view.children[3]
        self.assertEqual([option.label for option in menu.options], ["Warning", "Strike", "Demotion", "Suspension", "Termination"])
        menu._values = ["termination"]
        await menu.callback(press)
        self.assertEqual(len(view.children), 3)
        await view.explain.callback(press)
        form = press.response.send_modal.await_args.args[0]
        form.reason._value = "Missed a *review*"
        await form.on_submit(press)
        shown = press.response.edit_message.await_args.kwargs["embed"].description
        self.assertIn("**Punishment**\nTermination\n\n**Reason**\nMissed a \\*review\\*", shown)
        self.assertEqual(view.explain.label, "Edit Reason")
        self.room.send.assert_not_awaited()
        self.assertFalse(await self.ops.store.records(self.guild.id, ("infraction",)))

    async def test_completing_twice_logs_it_once_and_ends_the_card(self):
        await self.ops.configure(self.guild, self.owner, "staff", {"channel": "500"})
        view, press = si.InfractionCard(self.ctx, self.ops, self.staff, "Missed a *review*"), self.press()
        view.kind = "strike"
        await view.complete.callback(press)
        await view.complete.callback(press)
        await view.show(press)
        press.response.send_message.assert_awaited_once()
        press.response.edit_message.assert_not_awaited()
        log = self.room.send.await_args.kwargs["embed"]
        self.room.send.assert_awaited_once()
        self.assertNotIn("delete_after", self.room.send.await_args.kwargs)
        self.assertIn("Strike", log.title)
        self.assertIn("Missed a \\*review\\*", log.description)
        self.assertIn(f"<@{self.owner.id}>", log.fields[0].value)
        self.assertIn("Logged in <#500>", press.edit_original_response.await_args.kwargs["embed"].description)
        rows = await self.ops.store.records(self.guild.id, ("infraction",))
        self.assertEqual([row["details"]["outcome"] for row in rows], ["strike"])

    async def test_the_log_counts_earlier_ones_of_the_same_kind(self):
        await self.ops.configure(self.guild, self.owner, "staff", {"channel": "500"})
        for kind in ("strike", "demotion", "strike"):
            await si.record_infraction(self.ops, self.guild, self.owner, self.staff, kind, "Reason")
        footers = [call.kwargs["embed"].footer.text for call in self.room.send.await_args_list]
        numbers = [row["id"] for row in await self.ops.store.records(self.guild.id, ("infraction",))][::-1]
        self.assertEqual(footers, [f"Case {numbers[0]}", f"Case {numbers[1]}", f"Case {numbers[2]} · 2nd strike"])

    async def test_without_a_channel_it_is_saved_and_says_how_to_choose_one(self):
        view = si.InfractionCard(self.ctx, self.ops, self.staff)
        self.assertIn(".staff channel", view.embed().description)
        number, note = await si.record_infraction(self.ops, self.guild, self.owner, self.staff, "termination", "Left")
        self.assertIsNone(note)
        self.assertTrue(await self.ops.store.records(self.guild.id, ("infraction",), record_id=number))
        self.room.send.assert_not_awaited()

    async def test_a_public_or_closed_channel_is_refused(self):
        for room, words in ((channel(self.guild, public=True), "Everyone can see"), (channel(self.guild, sends=False), "Send Messages")):
            self.room = room
            with self.assertRaisesRegex(UsageError, words):
                await self.ops.configure(self.guild, self.owner, "staff", {"channel": "500"})

    async def test_a_log_that_cannot_be_posted_still_saves_and_says_so(self):
        await self.ops.configure(self.guild, self.owner, "staff", {"channel": "500"})
        self.room = channel(self.guild, public=True)
        number, note = await si.record_infraction(self.ops, self.guild, self.owner, self.staff, "strike", "Reason")
        self.assertIn("couldn't post", note)
        self.room.send.assert_not_awaited()
        self.assertEqual(len(await self.ops.store.records(self.guild.id, ("infraction",), record_id=number)), 1)

    async def test_authority_is_checked_again_when_the_form_is_sent(self):
        view, press = si.InfractionCard(self.ctx, self.ops, self.staff), self.press()
        self.guild.owner_id = 1
        self.owner.guild_permissions = discord.Permissions.none()
        self.owner.roles = []
        await view.finish(press, "termination", "Reason")
        press.followup.send.assert_awaited_once()
        self.assertFalse(await self.ops.store.records(self.guild.id, ("infraction",)))

    def test_the_setup_panel_shows_where_infractions_are_logged(self):
        ops = NS(config=lambda _: {"staff": {"enabled": True, "channel": "500"}}, allowed=lambda *_: True)
        panel = StaffSetup(NS(guild=self.guild, author=self.owner, clean_prefix=".", bot=self.bot), ops, "staff")
        self.assertIn("<#500>", str(panel.embed().to_dict()))


if __name__ == "__main__":
    unittest.main()
