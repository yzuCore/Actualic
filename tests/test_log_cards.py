import asyncio
import unittest
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import events, log_cards
from community.log_cards import LogDesk, audit_card, member_card
from core.command_ui import Report
from security.protection_rules import alert_embed
from tests.fixtures import CommunityCase
from tests.support import Guild


def entry(guild, action, number, *, user=3, reason="Loading a server backup for the owner", permissions=0):
    name = f"thing-{number}"
    return NS(guild=guild, user=guild.members[user], user_id=user, target=discord.Object(1000 + number), reason=reason,
              created_at=discord.utils.utcnow(), action=NS(name=action), before=NS(),
              after=NS(name=name, permissions=discord.Permissions(permissions)))


def quick(case, **changes):
    for name, value in {"HOLD": 0.02, "LONGEST_HOLD": 0.05, "UPDATE_EVERY": 0.02, "QUIET": 0.6, **changes}.items():
        patcher = patch.object(log_cards, name, value)
        patcher.start()
        case.addCleanup(patcher.stop)


class BusyLogTests(CommunityCase):
    def setUp(self):
        super().setUp()
        quick(self)
        events.install(self.bot)
        self.dest = self.guild.channel("staff-log")
        self.dest.permissions_for = lambda _: discord.Permissions.none()
        self.posted = NS(channel=self.dest, edit=AsyncMock())
        self.posted.edit.return_value = self.posted
        self.dest.send = AsyncMock(return_value=self.posted)
        self.choose("role", "channel", "delete", "join", "leave", "protection")
        self.audit = self.bot.extra_events["on_audit_log_entry_create"][0]

    def choose(self, *chosen):
        self.svc.change(self.guild.id, modules={"logging": True}, eventlog={"channel": self.dest.id, "events": list(chosen)})

    def last(self):
        call = self.posted.edit.await_args or self.dest.send.await_args
        return call.kwargs["view"].embed

    async def test_a_bot_making_lots_of_things_gets_one_message(self):
        for number in range(25):
            await self.audit(entry(self.guild, "role_create", number, permissions=8 if number == 2 else 0))
        await asyncio.sleep(0.2)
        for number in range(42):
            await self.audit(entry(self.guild, "channel_create", number))
        await asyncio.sleep(0.2)
        self.dest.send.assert_awaited_once()
        shown = self.last()
        self.assertEqual(shown.title, "Lots of changes at once")
        sections = "\n".join(f"{part.name}\n{part.value}" for part in shown.fields)
        for text in ("Roles created × 25", "Channels created × 42", "and 15 more", "Done by\n<@3>",
                     "Reason\nLoading a server backup for the owner", "Strong permissions went to\n<@&1002>"):
            self.assertIn(text, sections)

    async def test_a_few_changes_by_a_bot_keep_their_own_cards(self):
        for number in range(3):
            await self.audit(entry(self.guild, "role_create", number))
        self.dest.send.assert_not_awaited()
        await asyncio.sleep(0.2)
        self.assertEqual([call.kwargs["view"].embed.title for call in self.dest.send.await_args_list], ["Role created"] * 3)
        await self.audit(entry(self.guild, "role_create", 4))
        await asyncio.sleep(0.2)
        self.assertIn("Roles created × 1", [part.name for part in self.last().fields])

    async def test_a_persons_changes_are_shown_straight_away(self):
        for number in range(log_cards.PERSON_LIMIT):
            await self.audit(entry(self.guild, "channel_create", number, user=1, reason=None))
        self.assertEqual(self.dest.send.await_count, log_cards.PERSON_LIMIT)
        for number in range(5):
            await self.audit(entry(self.guild, "channel_create", number, user=1, reason=None))
        await asyncio.sleep(0.01)
        self.assertEqual(self.dest.send.await_count, log_cards.PERSON_LIMIT + 1)

    async def test_logs_go_to_their_own_channels(self):
        roles = self.guild.channel("role-log")
        roles.permissions_for, roles.send = self.dest.permissions_for, AsyncMock()
        self.svc.change(self.guild.id, eventlog={"channel": self.dest.id, "events": ["role", "channel", "server", "delete"],
                                                 "channels": {"role": roles.id}})
        await self.audit(entry(self.guild, "role_create", 1, user=1))
        await self.audit(entry(self.guild, "channel_create", 2, user=1))
        self.assertEqual((roles.send.await_count, self.dest.send.await_count), (1, 1))
        self.bot.get_guild = lambda _: self.guild
        deleted = self.bot.extra_events["on_raw_message_delete"][0]
        await deleted(NS(guild_id=self.guild.id, channel_id=roles.id, message_id=1, cached_message=None))
        self.assertEqual(self.dest.send.await_count, 1)
        self.guild.channels.remove(roles)
        await self.audit(entry(self.guild, "role_create", 3, user=1))
        self.assertEqual(self.dest.send.await_count, 2)

    async def test_a_split_log_that_opens_up_goes_nowhere_else(self):
        roles = self.guild.channel("role-log")
        roles.permissions_for, roles.send = (lambda _: discord.Permissions.all()), AsyncMock()
        self.svc.change(self.guild.id, eventlog={"channel": self.dest.id, "events": ["role"], "channels": {"role": roles.id}})
        await self.audit(entry(self.guild, "role_create", 1, user=1))
        self.assertEqual((roles.send.await_count, self.dest.send.await_count), (0, 0))

    async def test_server_changes_say_what_changed(self):
        change = entry(self.guild, "guild_update", 1, user=1, reason=None)
        change.target = self.guild
        change.before, change.after = NS(name="Old", icon=object()), NS(name="New", icon=None)
        report = audit_card(change)
        self.assertEqual((report.event, report.embed.title.endswith("Server updated")), ("server", True))
        self.assertIn("**Name** Old → New", report.embed.fields[1].value)
        self.assertIn("**Icon** removed", report.embed.fields[1].value)

    async def test_a_new_webhook_is_named_with_its_channel(self):
        made = entry(self.guild, "webhook_create", 1, user=1, reason=None)
        made.after = NS(name="Updates", channel=NS(id=55))
        self.assertIn("**Updates**\nIn <#55>", audit_card(made).embed.description)

    async def test_a_new_busy_moment_gets_a_new_message(self):
        for wave in (1, 2):
            for number in range(8):
                await self.audit(entry(self.guild, "role_create", number))
            await asyncio.sleep(1)
            self.assertEqual(self.dest.send.await_count, wave)

    async def test_events_the_owner_left_out_are_never_counted(self):
        self.choose("channel")
        for number in range(8):
            await self.audit(entry(self.guild, "role_create", number))
        await asyncio.sleep(0.2)
        self.dest.send.assert_not_awaited()

    async def test_a_summary_stops_when_the_channel_opens_up(self):
        for number in range(8):
            await self.audit(entry(self.guild, "role_create", number))
        await asyncio.sleep(0.2)
        self.dest.send.assert_awaited_once()
        self.dest.permissions_for = lambda _: discord.Permissions.all()
        self.posted.edit.reset_mock()
        desk_entry = entry(self.guild, "role_create", 9)
        await self.audit(desk_entry)
        await asyncio.sleep(0.2)
        self.posted.edit.assert_not_awaited()

    async def test_deleted_messages_and_leavers_are_counted_too(self):
        self.bot.get_guild = lambda _: self.guild
        deleted = self.bot.extra_events["on_raw_message_delete"][0]
        for number in range(20):
            await deleted(NS(guild_id=self.guild.id, channel_id=self.dest.id + 1, message_id=number, cached_message=None))
        await asyncio.sleep(0.01)
        self.assertEqual(self.dest.send.await_count, log_cards.MESSAGE_LIMIT + 1)
        self.assertEqual(self.dest.send.await_args.kwargs["view"].embed.title, "Lots of messages deleted")

    async def test_a_new_bots_card_waits_for_who_added_it(self):
        join = self.bot.extra_events["on_member_join"][0]
        self.guild.member_count, robot = 12, self.guild.members[3]
        robot.bot, robot.created_at = True, discord.utils.utcnow() - timedelta(days=400)
        added = entry(self.guild, "bot_add", 1, user=1, reason=None)
        added.target = robot
        with patch.object(events, "ADDED_WAIT", 0.01):
            joining = asyncio.create_task(join(robot))
            await asyncio.sleep(0.02)
            await self.audit(added)
            await joining
        await asyncio.sleep(0.1)
        self.assertIn(("Added by", "<@1>"), [(part.name, part.value) for part in self.last().fields])

    async def test_clearing_messages_says_how_many_and_where(self):
        cleared = entry(self.guild, "message_bulk_delete", 1, user=1, reason=None)
        cleared.target, cleared.extra = self.dest, NS(count=37)
        await self.audit(cleared)
        shown = self.last()
        self.assertEqual(shown.title, "Messages cleared")
        self.assertIn(f"**37** messages in <#{self.dest.id}>", shown.description)


class LogCardTests(unittest.TestCase):
    def test_new_channels_only_show_unusual_details(self):
        made = entry(Guild(), "channel_create", 1)
        made.after = NS(name="general", slowmode_delay=0, nsfw=False, bitrate=64000)
        shown = audit_card(made).embed
        self.assertNotIn("Details", [field.name for field in shown.fields])
        self.assertIn("<#1001>", shown.description)
        self.assertIsNone(shown.footer.text)
        made.after = NS(name="general", slowmode_delay=5, nsfw=True)
        details = next(field.value for field in audit_card(made).embed.fields if field.name == "Details")
        self.assertEqual(details, "**Slowmode** 5 seconds\n**Age restricted** Yes")

    def test_deleted_things_are_named_without_a_dead_link(self):
        gone = entry(Guild(), "role_delete", 1)
        gone.before, gone.after = NS(name="Helper"), NS()
        shown = audit_card(gone).embed
        self.assertIn("**Helper**", shown.description)
        self.assertNotIn("<@&", shown.description)

    def test_a_moderator_is_named_behind_actualics_action(self):
        kicked = entry(Guild(), "kick", 1)
        shown = audit_card(kicked, {"moderator_id": 1}, "Spam").embed
        self.assertEqual((shown.fields[0].name, shown.fields[0].value), ("Done by", "<@1> using Actualic"))

    def test_new_accounts_stand_out_when_they_join(self):
        guild = Guild()
        guild.member_count = 12
        member = guild.members[5]
        member.created_at = discord.utils.utcnow() - timedelta(days=1)
        self.assertIn("This account is new", member_card(member, True).embed.description)
        member.created_at -= timedelta(days=400)
        self.assertNotIn("This account is new", member_card(member, True).embed.description)
        member.joined_at = None
        left = member_card(member, False).embed
        self.assertEqual((left.title, left.fields[0].value), ("Member left", "<@&10>"))

    def test_new_channels_say_what_and_where_they_are(self):
        made = entry(Guild(), "channel_create", 1)
        made.after = NS(name="general", type=discord.ChannelType.voice)
        made.target = NS(id=1001, category_id=50)
        self.assertIn("Voice channel in <#50>", audit_card(made).embed.description)

    def test_people_who_were_removed_keep_a_readable_name(self):
        guild = Guild()
        kicked = entry(guild, "kick", 1)
        kicked.target = guild.members[5]
        self.assertIn(f"<@5> · **{guild.members[5].name}**", audit_card(kicked).embed.description)

    def test_a_new_bot_shows_who_added_it_and_its_strong_permissions(self):
        guild = Guild()
        guild.member_count = 12
        robot = guild.members[3]
        robot.bot, robot.created_at = True, discord.utils.utcnow() - timedelta(days=400)
        robot.roles = [guild.default_role, guild.admin]
        shown = member_card(robot, True, 1).embed
        self.assertEqual((shown.fields[0].name, shown.fields[0].value), ("Added by", "<@1>"))
        self.assertIn("administrator", str(shown.to_dict()["fields"]))
        self.assertIsNone(shown.footer.text)

    def test_alerts_name_each_person_once(self):
        shown = alert_embed("Unapproved webhook removed", "<@5> added a webhook.", {"actor": 5, "target": 77})
        self.assertEqual(len(shown.fields), 0)
        shown = alert_embed("Channel permissions granted", "Text", {"actor": 5, "action": "overwrite_update", "audit_entry": "9"})
        self.assertEqual([field.value for field in shown.fields], ["<@5>", "Overwrite update"])
        self.assertIsNone(shown.footer.text)


class ReportTests(unittest.TestCase):
    def texts(self, embed):
        view = Report(embed)
        self.assertLessEqual(view.content_length(), 4000)
        self.assertLessEqual(len(list(view.walk_children())), 40)
        self.assertFalse(view.is_dispatchable())
        return [item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay)]

    def test_each_part_gets_its_own_labelled_section(self):
        gone = entry(Guild(), "channel_delete", 1, reason="Tidying\nup")
        gone.before, gone.after = NS(name="old-chat"), NS()
        heading, who, why, when = self.texts(audit_card(gone).embed)
        self.assertEqual(heading, "### Channel deleted\n**\\#old-chat**")
        self.assertEqual((who, why), ("**Done by**\n> <@3>", "**Reason**\n> Tidying\n> up"))
        self.assertTrue(when.startswith("-# <t:"))

    def test_a_persons_picture_sits_beside_the_heading(self):
        embed = discord.Embed(title="Member joined", description="<@5>").set_thumbnail(url="https://example.com/face.png")
        sections = [item for item in Report(embed).walk_children() if isinstance(item, discord.ui.Section)]
        self.assertEqual(sections[0].accessory.media.url, "https://example.com/face.png")

    def test_the_longest_reports_still_fit_in_one_message(self):
        embed = discord.Embed(title="Lots", description="word " * 50)
        for number in range(25):
            embed.add_field(name=f"Part {number}", value="short")
        self.assertIn("**Part 24**", "\n".join(self.texts(embed)))
        for number in range(25):
            embed.set_field_at(number, name=f"Part {number}", value="long words " * 90)
        self.assertIn("Some details didn't fit", self.texts(embed)[-1])


class LogDeskTests(unittest.IsolatedAsyncioTestCase):
    async def test_quiet_servers_are_forgotten_so_memory_stays_small(self):
        desk = LogDesk(AsyncMock(return_value=None))
        item = audit_card(entry(Guild(), "role_create", 1))
        with patch.object(log_cards, "RUNS", 4), patch.object(log_cards, "MINUTE", -1):
            for number in range(20):
                await desk.add(NS(id=number), ("audit", 1), item)
            self.assertLessEqual(len(desk.runs), 4)
        self.assertEqual(desk.post.await_count, 20)


if __name__ == "__main__":
    unittest.main()
