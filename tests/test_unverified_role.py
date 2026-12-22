"""The Unverified role: locking a whole server, swapping roles on verify, holding new members and undoing it all.

These use real discord.py servers, roles and channels, with a pretend Discord behind them.
"""

import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from discord.state import ConnectionState

from core.command_ui import UsageError
from security import verification_access, web_verification as wv
from security.operations import Operations
from security.staff_panel import ServerVerification
from tests.test_web_verification import ENV

OWNER, BOT, MEMBER = 9, 5, 20
EVERYONE, WAITING, VERIFIED, MODS, ACTUALIC = 1, 50, 51, 52, 53
PUBLIC, STAFF = 100, 200  # Categories.
GENERAL, VOICE, LOGS, GATE, OPEN, HIDDEN = 101, 102, 201, 301, 302, 303
VIEW = discord.Permissions(view_channel=True).value
USUAL = discord.Permissions(view_channel=True, send_messages=True, read_message_history=True, connect=True).value


def role(rid, name, position, permissions=0):
    return {"id": str(rid), "name": name, "position": position, "permissions": str(permissions), "color": 0,
            "colors": {"primary_color": 0}, "hoist": False, "managed": False, "mentionable": False}


def access(target, allow=0, deny=0):
    return {"id": str(target), "type": 0, "allow": str(allow), "deny": str(deny)}


def channel(cid, name, kind=0, parent=None, overwrites=()):
    return {"id": str(cid), "name": name, "type": kind, "position": cid, "parent_id": str(parent) if parent else None,
            "permission_overwrites": list(overwrites), "nsfw": False, "bitrate": 64000, "user_limit": 0}


def person(uid, *roles, joined=1_700_000_000, created_days=400):
    return {"user": {"id": str(uid), "username": f"user{uid}", "discriminator": "0", "avatar": None},
            "roles": [str(r) for r in roles], "joined_at": datetime.fromtimestamp(joined, timezone.utc).isoformat(),
            "deaf": False, "mute": False, "flags": 0}


class PretendDiscord:
    """Applies permission and role changes to the server, the way the gateway would."""

    def __init__(self):
        self.guild, self.writes, self.refuse = None, [], set()

    def target(self, channel_id, target):
        found = self.guild.get_channel(channel_id)
        if channel_id in self.refuse:
            raise discord.Forbidden(NS(status=403, reason="no"), "Missing Permissions")
        self.writes.append((channel_id, target))
        same = [c for c in getattr(found, "channels", ()) if c.permissions_synced]
        return [found, *same]

    async def edit_channel_permissions(self, channel_id, target, allow, deny, kind, *, reason=None):
        for item in self.target(channel_id, target):
            item._overwrites = [o for o in item._overwrites if o.id != target]
            item._overwrites.append(discord.abc._Overwrites(access(target, allow, deny)))

    async def delete_channel_permissions(self, channel_id, target, *, reason=None):
        for item in self.target(channel_id, target):
            item._overwrites = [o for o in item._overwrites if o.id != target]


class LockedServerCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for patcher in (patch.dict(os.environ, ENV), patch.object(verification_access, "SETTLE_SECONDS", 0)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.discord = PretendDiscord()
        state = ConnectionState(dispatch=lambda *args: None, handlers={}, hooks={}, http=self.discord,
                                intents=discord.Intents.all())
        state.user = NS(id=BOT)
        self.guild = self.discord.guild = discord.Guild(state=state, data={
            "id": "1", "name": "Mine", "owner_id": str(OWNER), "features": [], "member_count": 3,
            "roles": [role(EVERYONE, "@everyone", 0, USUAL), role(WAITING, "Unverified", 1, USUAL),
                      role(VERIFIED, "Verified", 2, USUAL), role(MODS, "Mods", 3, discord.Permissions(ban_members=True).value),
                      role(ACTUALIC, "Actualic", 9, discord.Permissions.all().value & ~8)],
            "channels": [
                channel(PUBLIC, "Public", 4), channel(GENERAL, "general", 0, PUBLIC), channel(VOICE, "Voice", 2, PUBLIC),
                channel(STAFF, "Staff", 4, None, [access(EVERYONE, 0, VIEW), access(MODS, VIEW), access(ACTUALIC, VIEW)]),
                channel(LOGS, "logs", 0, STAFF, [access(EVERYONE, 0, VIEW), access(MODS, VIEW), access(ACTUALIC, VIEW)]),
                channel(GATE, "gate", 0, None, [access(EVERYONE, 0, VIEW), access(ACTUALIC, VIEW)]),
                channel(OPEN, "showcase", 0, None, [access(MODS, VIEW)])],
            "members": [person(OWNER), person(BOT, ACTUALIC), person(MEMBER, WAITING)]})
        self.bot = MagicMock()
        self.bot.protection.config.return_value = {"staff_roles": [MODS]}
        self.bot.protection.exemption_ids.return_value = set()
        self.bot.protection.quarantine.state.data = {}
        self.bot.protection.quarantine.active.return_value = False
        self.bot.community.config.side_effect = lambda gid: self.community
        self.bot.fake_permissions.role_ids.return_value = set()
        self.bot.panic_service.record.return_value = {}
        self.bot.join_monitor.burst_recent.return_value = False
        self.bot.guilds = [self.guild]
        self.community = {}
        self.ops = Operations(self.bot, self.root)
        await self.ops.store.start()
        staff = NS(ops=self.ops, verification_log=AsyncMock())
        self.cog = wv.WebVerification(self.bot, self.root)
        self.bot.get_cog = lambda name: staff if name == "StaffOperations" else self.cog
        self.bot.get_guild = lambda gid: self.guild
        self.owner, self.member = self.guild.get_member(OWNER), self.guild.get_member(MEMBER)
        self.sent = AsyncMock(return_value=NS(id=700, delete=AsyncMock()))
        for patcher in (patch.object(discord.Guild, "fetch_member", AsyncMock(side_effect=self.guild.get_member)),
                        patch.object(discord.TextChannel, "send", self.sent),
                        patch.object(discord.PartialMessage, "edit", AsyncMock()),
                        patch.object(discord.Member, "add_roles", self.adding(1)),
                        patch.object(discord.Member, "remove_roles", self.adding(-1))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def adding(self, sign):
        self.role_changes = []

        async def change(member, *roles, reason=None):
            self.role_changes.append((sign, member.id, [r.id for r in roles]))
            for item in roles:
                if sign > 0:
                    member._roles.add(item.id)
                else:
                    member._roles.remove(item.id)
        return change

    def sees(self, rid, *channels):
        return [self.guild.get_channel(c).permissions_for(self.guild.get_role(rid)).view_channel for c in channels]

    def part(self, rid):
        return self.guild.get_role(rid)

    async def lock(self, **changes):
        options = dict(waiting=self.part(WAITING), verified=self.part(VERIFIED), channel=self.guild.get_channel(GATE))
        return await self.cog.set_up_server(self.guild, self.owner, **{**options, **changes})

    def settings(self):
        return self.ops.config(self.guild)["verification"]

    def snapshot(self):
        return {c.id: sorted((o.id, o.allow, o.deny) for o in c._overwrites) for c in self.guild.channels}


class LockingTests(LockedServerCase):
    async def test_unverified_sees_only_the_verify_channel(self):
        result = await self.lock()
        self.assertEqual(self.sees(WAITING, GENERAL, VOICE, LOGS, OPEN, PUBLIC, STAFF), [False] * 6)
        gate = self.guild.get_channel(GATE).permissions_for(self.part(WAITING))
        self.assertTrue(gate.view_channel and gate.send_messages and gate.read_message_history)
        self.assertEqual(result["failed"], [])

    async def test_verified_opens_public_channels_but_never_staff_ones(self):
        await self.lock()
        self.assertEqual(self.sees(VERIFIED, GENERAL, VOICE, OPEN), [True] * 3)
        self.assertEqual(self.sees(VERIFIED, LOGS, STAFF, GATE), [False] * 3)
        for cid in (LOGS, STAFF):
            self.assertIsNone(self.guild.get_channel(cid).overwrites_for(self.part(VERIFIED)).view_channel)

    async def test_members_who_were_already_here_keep_their_access(self):
        before = self.sees(EVERYONE, GENERAL, VOICE, OPEN)
        await self.lock()
        self.assertEqual(self.sees(EVERYONE, GENERAL, VOICE, OPEN), before)
        self.assertEqual(self.role_changes, [])

    async def test_the_verify_button_is_posted_and_everything_is_on(self):
        await self.lock(days=14)
        saved = self.settings()
        self.assertEqual((saved["enabled"], saved["server"], saved["min_days"], saved["lobby"]), (True, True, 14, str(GATE)))
        self.assertEqual(self.sent.await_args.kwargs["view"].children[0].custom_id, "actualic:verify")
        self.assertEqual(saved["posted"], {"channel": str(GATE), "message": "700"})

    async def test_running_it_again_changes_nothing_more(self):
        await self.lock()
        self.discord.writes.clear()
        await self.lock()
        self.assertEqual(self.discord.writes, [])
        self.assertEqual(self.sent.await_count, 1)  # The posted message is updated, not sent twice.

    async def test_a_channel_discord_refuses_is_reported_and_the_rest_carry_on(self):
        self.discord.refuse = {OPEN}
        result = await self.lock()
        self.assertEqual([c.id for c in result["failed"]], [OPEN])
        self.assertEqual(self.sees(WAITING, GENERAL, VOICE), [False, False])

    async def test_only_the_owner_can_lock_the_server(self):
        with self.assertRaisesRegex(UsageError, "server owner"):
            await self.cog.set_up_server(self.guild, self.member, waiting=self.part(WAITING))
        self.assertEqual(self.discord.writes, [])

    async def test_unsafe_choices_are_refused_before_any_channel_changes(self):
        self.community = {"autorole": {"roles": [VERIFIED]}}
        with self.assertRaisesRegex(UsageError, "everyone who joins"):
            await self.lock()
        self.community = {"eventlog": {"channel": GATE}}
        with self.assertRaisesRegex(UsageError, "staff, log or ticket"):
            await self.lock()
        self.community = {}
        for choice in ({"waiting": self.part(MODS)}, {"verified": self.part(MODS)}, {"waiting": self.part(VERIFIED)}):
            with self.subTest(choice), self.assertRaises(UsageError):
                await self.lock(**choice)
        self.assertEqual(self.discord.writes, [])
        self.assertNotIn("verification", self.ops.config(self.guild))

    async def test_roles_made_for_a_failed_setup_are_removed_again(self):
        made = NS(id=99, name="Unverified", delete=AsyncMock())
        with patch.object(discord.Guild, "create_role", AsyncMock(return_value=made)), self.assertRaises(UsageError):
            await self.lock(waiting=None)  # Discord never shows the new role, so saving it is refused.
        made.delete.assert_awaited_once()

    async def test_a_public_log_channel_isnt_opened_to_verified(self):
        self.community = {"eventlog": {"channel": OPEN}}
        await self.lock()
        self.assertIsNone(self.guild.get_channel(OPEN).overwrites_for(self.part(VERIFIED)).view_channel)
        self.assertEqual(self.sees(WAITING, OPEN), [False])
        await self.cog.checked_role(self.guild, self.member)

    async def test_a_verified_role_that_opens_staff_channels_is_refused(self):
        self.guild.get_channel(LOGS)._overwrites.append(discord.abc._Overwrites(access(VERIFIED, VIEW)))
        self.bot.protection.config.return_value = {"staff_roles": [MODS], "alert_channel": LOGS}
        with self.assertRaisesRegex(UsageError, "staff, log"):
            await self.lock()


class UndoTests(LockedServerCase):
    async def test_undo_puts_every_channel_back(self):
        before = self.snapshot()
        await self.lock()
        self.assertNotEqual(self.snapshot(), before)
        _, failed = await self.cog.undo_server(self.guild, self.owner)
        self.assertEqual((self.snapshot(), failed), (before, 0))
        self.assertEqual((self.settings()["enabled"], self.settings()["server"]), (False, False))
        self.assertEqual(wv.access_rows(self.root, 1), {})

    async def test_undo_after_two_setups_still_restores_the_first_state(self):
        before = self.snapshot()
        await self.lock()
        await self.lock(channel=self.guild.get_channel(OPEN))
        self.assertEqual(self.sees(WAITING, OPEN, GATE), [True, False])
        await self.cog.undo_server(self.guild, self.owner)
        self.assertEqual(self.snapshot(), before)

    async def test_undo_leaves_later_changes_by_staff_alone(self):
        await self.lock()
        await self.guild.get_channel(OPEN).set_permissions(self.part(WAITING), view_channel=True)
        await self.cog.undo_server(self.guild, self.owner)
        self.assertIs(self.guild.get_channel(OPEN).overwrites_for(self.part(WAITING)).view_channel, True)

    async def test_undo_works_after_a_role_was_deleted(self):
        await self.lock()
        del self.guild._roles[VERIFIED]
        await self.cog.undo_server(self.guild, self.owner)
        self.assertEqual(wv.access_rows(self.root, 1), {})
        self.assertFalse(self.settings()["enabled"])

    async def test_a_refused_channel_stays_on_record_for_next_time(self):
        await self.lock()
        self.discord.refuse = {OPEN}
        self.assertEqual((await self.cog.undo_server(self.guild, self.owner))[1], 1)
        self.discord.refuse = set()
        self.assertEqual((await self.cog.undo_server(self.guild, self.owner))[1], 0)
        self.assertIsNone(self.guild.get_channel(OPEN).overwrites_for(self.part(WAITING)).view_channel)


class SwapTests(LockedServerCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.lock()

    def click(self):
        return NS(guild=self.guild, user=self.member, response=NS(send_message=AsyncMock(), defer=AsyncMock()),
                  followup=NS(send=AsyncMock()))

    async def test_finishing_on_the_website_swaps_the_roles(self):
        self.assertEqual((await self.cog.finish(1, MEMBER))[0], "verified")
        self.assertEqual(self.role_changes, [(1, MEMBER, [VERIFIED]), (-1, MEMBER, [WAITING])])

    async def test_staff_approval_swaps_the_roles(self):
        wv.save_review(self.root, 1, MEMBER, ["young"])
        self.assertIn("Approved", await self.cog.decide(self.guild, OWNER, MEMBER, True))
        self.assertEqual({r.id for r in self.member.roles}, {EVERYONE, VERIFIED})

    async def test_a_leftover_unverified_role_is_cleared_for_verified_members(self):
        self.member._roles.add(VERIFIED)
        await self.cog.finish(1, MEMBER)
        self.assertEqual(self.role_changes, [(-1, MEMBER, [WAITING])])

    async def test_a_young_account_is_refused_before_it_gets_a_link(self):
        await self.ops.configure(self.guild, self.owner, "verification", {"review": [], "min_days": 3650})
        click = self.click()
        with patch.object(discord.Member, "created_at", discord.utils.utcnow() - timedelta(days=2)):
            await self.cog.button(click)
        self.assertIn("at least 3,650 days old", click.response.send_message.await_args.kwargs["embed"].description)
        self.assertEqual(len(self.cog.tickets.items), 0)

    async def test_the_button_works_by_age_where_there_is_no_website(self):
        click = self.click()
        with patch.dict(os.environ, {"ACTUALIC_VERIFY_ORIGIN": ""}):
            await self.cog.button(click)
        self.assertIn("You're verified", click.followup.send.await_args.kwargs["embed"].description)
        self.assertEqual({r.id for r in self.member.roles}, {EVERYONE, VERIFIED})


class NewMemberTests(LockedServerCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.lock()
        await self.cog.on_ready()

    def join(self, uid, joined, *roles, pending=False):
        member = discord.Member(data={**person(uid, *roles, joined=joined), "pending": pending}, guild=self.guild,
                                state=self.guild._state)
        self.guild._add_member(member)
        return member

    async def test_new_members_are_given_the_unverified_role(self):
        await self.cog.on_member_join(self.join(30, 4_000_000_000))
        self.assertEqual(self.role_changes, [(1, 30, [WAITING])])

    async def test_members_wait_for_the_rules_screen_first(self):
        member = self.join(30, 4_000_000_000, pending=True)
        await self.cog.on_member_join(member)
        self.assertEqual(self.role_changes, [])
        agreed = self.join(30, 4_000_000_000)
        await self.cog.on_member_update(member, agreed)
        self.assertEqual(self.role_changes, [(1, 30, [WAITING])])

    async def test_people_who_joined_while_it_was_offline_are_caught_up(self):
        await self.cog.on_disconnect()
        self.join(30, 4_000_000_000)
        self.join(31, 4_000_000_001, VERIFIED)
        # Someone joining before the catch-up mustn't hide the one who was missed.
        await self.cog.on_member_join(self.join(32, 4_000_000_005))
        await self.cog.on_ready()
        self.assertEqual(self.role_changes, [(1, 32, [WAITING]), (1, 30, [WAITING])])

    async def test_staff_can_let_someone_in_by_removing_the_role(self):
        member = self.join(30, 4_000_000_000)
        await self.cog.on_member_join(member)
        member._roles.remove(WAITING)
        self.role_changes.clear()
        await self.cog.on_ready()
        self.assertEqual(self.role_changes, [])

    async def test_turning_it_on_again_leaves_earlier_members_alone(self):
        await self.ops.configure(self.guild, self.owner, "verification", {"enabled": False})
        with patch("security.operations.time.time", return_value=4_000_000_100):
            self.join(30, 4_000_000_000)
            await self.ops.configure(self.guild, self.owner, "verification", {"enabled": True})
        await self.cog.on_ready()
        self.assertEqual(self.role_changes, [])

    async def test_a_new_public_channel_is_hidden_until_verified(self):
        new = discord.TextChannel(state=self.guild._state, guild=self.guild, data=channel(HIDDEN, "new"))
        self.guild._add_channel(new)
        await self.cog.on_guild_channel_create(new)
        self.assertEqual(self.sees(WAITING, HIDDEN) + self.sees(VERIFIED, HIDDEN), [False, True])
        await self.cog.undo_server(self.guild, self.owner)
        self.assertEqual(new._overwrites, [])


class ScreenTests(LockedServerCase):
    def view(self, panel=None):
        ctx = NS(guild=self.guild, author=self.owner, bot=self.bot, clean_prefix=".", command=None)
        view = ServerVerification(ctx, self.cog, panel)
        self.addCleanup(view.stop)
        return view

    def text(self, embed):
        return str(embed.to_dict())

    async def test_the_screen_finds_the_roles_and_says_what_will_change(self):
        view = self.view()
        self.assertEqual((view.waiting.id, view.verified.id, view.channel.id), (WAITING, VERIFIED, GATE))
        shown = self.text(view.embed())
        self.assertIn("Hidden from Unverified: **4** channels", shown)
        self.assertIn("Opened to Verified: **3** public channels", shown)
        self.assertIn("verify.actualic.net", shown)
        self.assertEqual(self.discord.writes, [])

    async def test_the_screen_says_when_only_account_age_is_checked(self):
        with patch.dict(os.environ, {"ACTUALIC_TURNSTILE_SECRET": ""}):
            self.assertIn("isn't connected to verify.actualic.net", self.text(self.view().embed()))

    async def test_an_auto_role_that_opens_channels_is_pointed_out(self):
        self.community = {"autorole": {"roles": [MODS]}}
        self.assertIn("beats Unverified", self.text(self.view().embed()))

    async def test_pressing_set_it_up_locks_the_server_and_reports(self):
        view = self.view()
        click = NS(user=self.owner, response=NS(edit_message=AsyncMock()), edit_original_response=AsyncMock())
        await view.apply.callback(click)
        shown = click.edit_original_response.await_args.kwargs["embed"]
        self.assertEqual(shown.title, "Verification is on")
        self.assertTrue(self.settings()["server"])

    async def test_a_problem_is_explained_and_the_choices_stay_open(self):
        view = self.view()
        view.waiting = self.part(MODS)
        click = NS(user=self.owner, response=NS(edit_message=AsyncMock()), edit_original_response=AsyncMock())
        await view.apply.callback(click)
        sent = click.edit_original_response.await_args.kwargs
        self.assertEqual((sent["embed"].fields[0].name, sent["view"]), ("Nothing was changed", view))


if __name__ == "__main__":
    unittest.main()
