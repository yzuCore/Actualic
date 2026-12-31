from datetime import timedelta
from types import SimpleNamespace as NS
from unittest.mock import patch

import discord

from community import events
from community.events import moderation_source
from database.data_manager import prepare_intent
from tests.fixtures import CommunityCase, TempFolderCase
from tests.support import Guild


class ServerLogTests(CommunityCase):
    async def test_log_toggle_and_destination_visibility(self):
        events.install(self.bot)
        guild = self.guild
        dest = guild.channel()
        dest.permissions_for = lambda role: discord.Permissions.none()
        self.svc.change(
            guild.id,
            modules={"logging": True},
            eventlog={"channel": dest.id, "events": ["edit"]},
        )
        await self.bot.community_log(guild, "ban", "not selected")
        dest.send.assert_not_awaited()
        await self.bot.community_log(guild, "edit", "metadata")
        self.assertEqual(dest.send.await_args.kwargs["embed"].description, "metadata")
        dest.permissions_for = lambda role: discord.Permissions.all()
        await self.bot.community_log(guild, "edit", "public destination")
        dest.send.assert_awaited_once()

    async def test_moved_sticky_messages_stay_out_of_the_log(self):
        events.install(self.bot)
        dest = self.guild.channel()
        dest.permissions_for = lambda _: discord.Permissions.none()
        self.bot.get_guild = lambda _: self.guild
        self.svc.change(
            self.guild.id,
            modules={"logging": True},
            eventlog={"channel": dest.id, "events": ["delete"]},
        )
        self.bot.sticky_service = NS(removed=[10])
        handle = self.bot.extra_events["on_raw_message_delete"][0]
        event = NS(guild_id=self.guild.id, channel_id=dest.id + 1, message_id=10, cached_message=None)
        await handle(event)
        dest.send.assert_not_awaited()
        event.message_id = 11
        await handle(event)
        dest.send.assert_awaited_once()

    async def test_edit_log_feedback_and_bursts(self):
        from unittest.mock import patch

        events.install(self.bot)
        dest = self.guild.channel()
        dest.permissions_for = lambda _: discord.Permissions.none()
        self.bot.get_guild = lambda _: self.guild
        self.svc.change(
            self.guild.id,
            modules={"logging": True},
            eventlog={"channel": dest.id, "events": ["edit"]},
        )
        handle = self.bot.extra_events["on_raw_message_edit"][0]
        data = {"author": {"id": "7"}, "content": "after", "edited_timestamp": "now"}
        event = NS(
            guild_id=self.guild.id,
            channel_id=dest.id,
            message_id=1,
            cached_message=None,
            data=data,
        )
        await handle(event)
        event.channel_id = dest.id + 1
        data["author"]["bot"] = True
        await handle(event)
        data["author"]["bot"] = False
        event.cached_message = NS(
            author=NS(bot=False), webhook_id=None, content="after"
        )
        await handle(event)
        dest.send.assert_not_awaited()
        event.cached_message.content = "before"
        with patch("community.events.monotonic", return_value=100):
            await handle(event)
            await handle(event)
            dest.send.assert_awaited_once()
            for mid in range(2, 15):
                event.message_id = mid
                await handle(event)
        self.assertEqual(dest.send.await_count, 5)
        with patch("community.events.monotonic", return_value=111):
            await handle(event)
        self.assertEqual(dest.send.await_count, 6)


class AuditLogCardTests(TempFolderCase):
    def test_audit_cards_use_names_and_actual_changes(self):
        from community.events import audit_card

        guild = Guild()
        actor = guild.members[1]
        now = discord.utils.utcnow()
        entry = NS(
            guild=guild,
            user=actor,
            user_id=actor.id,
            target=guild.members[4],
            reason="Review complete",
            created_at=now,
            action=NS(name="member_role_update"),
            before=NS(roles=[guild.mod]),
            after=NS(roles=[guild.admin]),
        )
        item = audit_card(entry)
        self.assertEqual((item.event, item.embed.title), ("role", "Member roles changed"))
        fields = {f.name: f.value for f in item.embed.fields}
        self.assertIn(f"By {actor.mention}", item.embed.description)
        self.assertNotIn(actor.name, item.embed.description)
        self.assertIn("<@4>", item.embed.description)
        self.assertEqual(fields["Roles added"], f"<@&{guild.admin.id}>")
        self.assertEqual(fields["Roles removed"], f"<@&{guild.mod.id}>")
        self.assertEqual(fields["Reason"], "Review complete")
        entry.action.name = "member_update"
        entry.before, entry.after = NS(timed_out_until=None), NS(
            timed_out_until=now + timedelta(minutes=10)
        )
        embed = audit_card(entry).embed
        self.assertIn("0:10:00", [f.value for f in embed.fields])
        entry.after = NS(nick="new")
        self.assertIsNone(audit_card(entry))

    def test_role_change_has_before_and_after(self):
        from community.events import audit_card

        guild = Guild()
        entry = NS(
            guild=guild,
            user=None,
            user_id=None,
            target=guild.mod,
            reason=None,
            created_at=discord.utils.utcnow(),
            action=NS(name="role_update"),
            before=NS(name="Helper", permissions=discord.Permissions.none()),
            after=NS(
                name="Moderator", permissions=discord.Permissions(manage_messages=True)
            ),
        )
        embed = audit_card(entry).embed
        fields = {f.name: f.value for f in embed.fields}
        self.assertIn("Helper", fields["Changes"])
        self.assertIn("Moderator", fields["Changes"])
        self.assertIn("manage messages", fields["Permissions granted"])

    def test_audit_attribution_is_guild_scoped(self):
        intent = prepare_intent(self.root, guild_id=1, member=2, moderator=3,
                                severity="high", action="ban", reason="Example", counters=[])
        entry = NS(reason=f"Example [Actualic:{intent.stem}]", user_id=4,
                   guild=NS(id=1, me=NS(id=4)), target=NS(id=2))
        record, reason = moderation_source(entry, self.root)
        self.assertEqual((record["moderator_id"], reason), (3, "Example"))
        entry.guild.id = 99
        self.assertEqual(moderation_source(entry, self.root), (None, "Example"))
        entry.user_id = 5
        self.assertEqual(moderation_source(entry, self.root), (None, entry.reason))
