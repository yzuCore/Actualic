import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from core.command_ui import BriefUsageError, UsageError
from moderation import member_roles
from moderation.member_roles import check_roles, install
from tests.fixtures import CommunityCase, shown
from tests.support import Guild, Role


class MemberRoleTests(unittest.IsolatedAsyncioTestCase):
    async def test_administrator_role_requires_owner_and_bot_hierarchy(self):
        guild = Guild()
        owner, moderator, target = (
            guild.members[guild.owner_id], guild.members[1], guild.members[4]
        )
        chosen = Role(73, 1, admin=True)
        chosen.is_default = lambda: False
        with self.assertRaisesRegex(BriefUsageError, "server owner"):
            check_roles(guild, moderator, target, guild.me, chosen)
        check_roles(guild, owner, target, guild.me, chosen)
        chosen.position = guild.me.top_role.position
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, target, guild.me, chosen)

    def test_owner_can_manage_own_role_below_actualic(self):
        guild = Guild()
        owner, moderator = guild.members[guild.owner_id], guild.members[1]
        chosen = Role(74, 1)
        chosen.is_default = lambda: False
        owner.top_role.position = guild.me.top_role.position + 1
        check_roles(guild, owner, owner, guild.me, chosen)
        with self.assertRaises(BriefUsageError):
            check_roles(guild, moderator, moderator, guild.me, chosen)
        chosen.position = guild.me.top_role.position + 1
        with self.assertRaisesRegex(BriefUsageError, "Actualic’s highest role"):
            check_roles(guild, owner, owner, guild.me, chosen)

    async def test_role_shorthand_confirms_then_rechecks_before_remove(self):
        guild = Guild()
        target = guild.members[4]
        target.remove_roles = AsyncMock()
        chosen = Role(72, 1, name="Events")
        chosen.is_default = lambda: False
        guild.roles.append(chosen)
        target.roles.append(chosen)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix=".", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                bot.feature_state = NS(data={})
                install(bot, Path(directory))
                command = bot.get_command("role")
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock(return_value=NS(edit=AsyncMock())),
                         command=command, clean_prefix=".")
                await command.callback(ctx, target, chosen)
                target.remove_roles.assert_not_awaited()
                view = ctx.send.call_args.kwargs["view"]
                interaction = NS(guild_id=guild.id, user=ctx.author, response=AsyncMock(), followup=AsyncMock())
                with patch("moderation.member_roles.require_moderation_scope", side_effect=UsageError("Revoked")):
                    await view.remove.callback(interaction)
                target.remove_roles.assert_not_awaited()
                self.assertIn("Revoked", shown(interaction.followup.send))

    async def test_role_rechecks_hierarchy_after_journal_before_discord_mutation(self):
        guild = Guild()
        target = guild.members[4]
        target.add_roles = AsyncMock()
        role = Role(72, 1, name="Events")
        role.is_default = lambda: False
        guild.roles.append(role)
        guild.fetch_roles = AsyncMock(return_value=guild.roles)
        with tempfile.TemporaryDirectory() as directory:
            async with commands.Bot(command_prefix=".", intents=discord.Intents.none()) as bot:
                bot._connection.user = guild.me
                install(bot, Path(directory))
                ctx = NS(guild=guild, author=guild.members[1], bot=bot, send=AsyncMock())
                with patch("moderation.member_roles.prepare_intent", return_value=Path(directory) / "x.intent"), \
                     patch("moderation.member_roles.require_moderation_scope", side_effect=[None, UsageError("Revoked")]), \
                     patch("moderation.member_roles.abandon_intent") as abandon:
                    with self.assertRaisesRegex(UsageError, "Revoked"):
                        await bot.get_command("role add").callback(ctx, target, role)
                    abandon.assert_called_once()
                    target.add_roles.assert_not_awaited()
                role.permissions.manage_roles = True
                with self.assertRaisesRegex(BriefUsageError, "powerful permissions"):
                    check_roles(guild, ctx.author, target, guild.me, role)


class ImageMuteTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = member_roles.TimedRoles(self.bot, self.root)
        self.member = self.guild.members[5]
        self.member.add_roles = AsyncMock(side_effect=lambda role, reason: self.member.roles.append(role))
        self.member.remove_roles = AsyncMock(side_effect=lambda role, reason: self.member.roles.remove(role))
        self.bot.get_guild = lambda number: self.guild if number == self.guild.id else None
        self.bot.is_ready = lambda: True

    async def role(self):
        return await self.cog.ensure_role(self.guild)

    def post(self, content="", *, files=(), embeds=(), allowed=False):
        return NS(guild=self.guild, author=self.member, content=content, attachments=list(files), embeds=list(embeds), id=1,
                  channel=NS(permissions_for=lambda _: NS(embed_links=allowed)), delete=AsyncMock())

    async def test_the_role_is_made_once_and_blocked_in_every_channel(self):
        folder = self.guild.channel("folder", category=True)
        synced, own = self.guild.channel("a", parent=folder), self.guild.channel("b")
        synced.permissions_synced, own.permissions_synced = True, False
        role = await self.role()
        self.assertIs(await self.role(), role)
        self.guild.create_role.assert_awaited_once()
        self.assertEqual((role.name, role.permissions.value), ("imute", 0))
        self.assertEqual(await self.cog.block_everywhere(self.guild, role), 0)
        for place in (folder, own):
            self.assertIs(place.overwrites[role].attach_files, False)
            self.assertIs(place.overwrites[role].embed_links, False)
            self.assertIsNone(place.overwrites[role].send_messages)
        synced.set_permissions.assert_not_awaited()
        await self.cog.block_everywhere(self.guild, role)
        own.set_permissions.assert_awaited_once()

    async def test_a_role_of_that_name_with_powers_is_never_reused(self):
        strong = Role(55, 5, name="imute")
        strong.permissions = discord.Permissions(kick_members=True)
        self.guild.roles.append(strong)
        self.assertIsNot(await self.role(), strong)

    async def test_images_are_deleted_where_another_role_allows_them(self):
        picture = NS(content_type="image/gif", filename="a.gif")
        plain = self.post(files=[picture])
        await self.cog.on_message(plain)
        plain.delete.assert_not_awaited()
        self.member.roles.append(await self.role())
        gif = "https://tenor.com/view/made-up-1"
        for post, gone in ((self.post(files=[picture]), True), (self.post("hello"), False),
                           (self.post(files=[NS(content_type="text/plain", filename="a.txt")]), False),
                           (self.post(gif, allowed=True), True), (self.post(gif), False),
                           (self.post("https://example.com/page", allowed=True), False),
                           (self.post("https://example.com/a.png?x=1", allowed=True), True)):
            await self.cog.on_message(post)
            self.assertEqual(post.delete.await_count, int(gone), post.content)

    async def test_a_flagged_member_is_muted_until_the_time_ends(self):
        self.assertIn("Not applied", await self.cog.mute_flagged(self.guild, self.member, "why", 60))
        role = await self.role()
        key = (self.guild.id, 5, role.id)

        async def straight(guild, member, action, reason, counters, perform, **_):
            await perform(reason)

        with patch("security.auto_actions.journaled", straight):
            self.assertEqual(await self.cog.mute_flagged(self.guild, self.member, "why", 60), "Image muted")
            self.assertEqual(await self.cog.mute_flagged(self.guild, self.member, "why", 60), "Already image muted")
            ends = self.cog.ends[key]
            self.assertEqual(member_roles.load(self.root), {key: ends})
            self.assertFalse(await self.cog.lift_flagged(self.guild, self.member, ends + 60, "why"))
            self.assertTrue(await self.cog.lift_flagged(self.guild, self.member, ends, "why"))
        self.assertNotIn(role, self.member.roles)
        self.assertEqual(member_roles.load(self.root), {})

    async def test_a_mute_that_fails_leaves_the_earlier_one_alone(self):
        async def refused():
            raise RuntimeError

        key = (self.guild.id, 5, 300)
        with self.assertRaises(RuntimeError):
            await self.cog.while_kept(key, 100, refused())
        self.assertEqual(self.cog.ends, {})
        await self.cog.keep(key, None)
        with self.assertRaises(RuntimeError):
            await self.cog.while_kept(key, 100, refused())
        self.assertEqual(self.cog.ends, {key: None})

    async def test_a_role_ends_on_time_and_is_tried_again_when_discord_fails(self):
        role = self.guild.mod
        key = (self.guild.id, 5, role.id)
        await self.cog.keep(key, 1)
        await self.cog.keep((self.guild.id, 4, role.id), None)
        with patch.object(member_roles, "time", return_value=50):
            self.member.remove_roles.side_effect = discord.HTTPException(NS(status=500, reason=""), "")
            await self.cog.expire.coro(self.cog)
            self.assertIn(key, self.cog.ends)
            await self.cog.expire.coro(self.cog)
            self.member.remove_roles.assert_awaited_once()
            self.cog.later.clear()
            self.member.remove_roles.side_effect = None
            await self.cog.expire.coro(self.cog)
        self.assertEqual(list(self.cog.ends), [(self.guild.id, 4, role.id)])

    async def test_rejoining_and_changes_by_hand_are_followed(self):
        role = await self.role()
        key = (self.guild.id, 5, role.id)
        without, with_role = NS(guild=self.guild, id=5, roles=[]), NS(guild=self.guild, id=5, roles=[role])
        await self.cog.on_member_update(without, with_role)
        self.assertIn(key, self.cog.ends)
        await self.cog.on_member_join(self.member)
        self.assertIn(role, self.member.roles)
        await self.cog.on_member_update(with_role, without)
        self.assertNotIn(key, self.cog.ends)


class StickyRoleTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = member_roles.TimedRoles(self.bot, self.root)
        self.bot.feature_state = NS(data={})
        self.checks = {}
        self.bot.staff_ops = NS(enabled=lambda guild, module: bool(self.checks), config=lambda guild: {"verification": self.checks})
        self.events, self.staff = Role(20, 5), Role(21, 6)
        self.staff.permissions = discord.Permissions(ban_members=True)
        self.verified, self.above = Role(22, 4), Role(23, 95)
        self.guild.roles += [self.events, self.staff, self.verified, self.above]
        self.svc.change(self.guild.id, sticky_roles=True)

    def person(self, *roles, number=5):
        person = NS(guild=self.guild, id=number, bot=False, pending=False, roles=[self.guild.default_role, *roles])
        person.add_roles = AsyncMock(side_effect=lambda *given, reason: person.roles.extend(given))
        return person

    async def returned(self, *roles):
        await self.cog.on_member_remove(self.person(*roles))
        back = self.person()
        await self.cog.on_member_join(back)
        return back.roles[1:]

    async def test_ordinary_roles_come_back_but_powerful_ones_do_not(self):
        self.assertEqual(await self.returned(self.events, self.staff, self.above), [self.events])
        again = self.person()
        await self.cog.on_member_join(again)
        self.assertEqual(again.roles[1:], [])

    async def test_a_role_that_became_powerful_is_not_given_back(self):
        await self.cog.on_member_remove(self.person(self.events))
        self.events.permissions = discord.Permissions(administrator=True)
        back = self.person()
        await self.cog.on_member_join(back)
        back.add_roles.assert_not_awaited()

    async def test_nothing_is_saved_or_given_while_it_is_off(self):
        self.svc.change(self.guild.id, sticky_roles=None)
        self.assertEqual(await self.returned(self.events), [])
        with member_roles._connection(self.root) as db:
            self.assertEqual(member_roles.saved_roles(db, 5), [])

    async def test_verification_has_to_be_passed_again_first(self):
        self.checks = {"role": str(self.verified.id), "extra": [], "unverified": None}
        await self.cog.on_member_remove(self.person(self.events, self.verified))
        back = self.person()
        await self.cog.on_member_join(back)
        self.assertEqual(back.roles[1:], [])
        await self.cog.on_member_remove(back)
        await self.cog.on_member_join(back)
        before = NS(guild=self.guild, id=5, pending=False, roles=list(back.roles))
        back.roles.append(self.verified)
        await self.cog.on_member_update(before, back)
        self.assertEqual(back.roles[1:], [self.verified, self.events])

    async def test_timed_roles_come_back_only_until_they_end(self):
        key = (self.guild.id, 5, self.events.id)
        await self.cog.keep(key, int(member_roles.time()) + 500)
        self.assertEqual(await self.returned(self.events), [self.events])
        await self.cog.on_member_remove(self.person(self.events))
        await self.cog.drop(key)
        back = self.person()
        await self.cog.on_member_join(back)
        self.assertEqual(back.roles[1:], [])

    async def test_saved_roles_are_exported_erased_and_forgotten(self):
        await self.cog.on_member_remove(self.person(self.events))
        with member_roles._connection(self.root) as db:
            self.assertEqual(member_roles.saved_roles(db, 5)[0]["role_ids"], [str(self.events.id)])
            member_roles.forget_member(db, 5)
            self.assertEqual(member_roles.saved_roles(db, 5), [])
        await self.cog.on_member_remove(self.person(self.events))
        later = member_roles.time() + 91 * 86_400
        with patch.object(member_roles, "time", return_value=later):
            self.assertEqual(member_roles.remembered_roles(self.root, self.guild.id, 5), [])
            member_roles.forget_old_roles(self.root)
        self.assertEqual(member_roles.remembered_roles(self.root, self.guild.id, 5), [])

    async def test_turning_it_off_deletes_what_was_saved(self):
        await self.cog.on_member_remove(self.person(self.events))
        ctx = NS(guild=self.guild, clean_prefix=".", send=AsyncMock())
        await self.cog.stickyroles.callback(self.cog, ctx, "off")
        self.assertFalse(self.cog.sticky(self.guild.id))
        self.assertEqual(member_roles.remembered_roles(self.root, self.guild.id, 5), [])
