import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import auto_role as ar
from core.command_ui import UsageError
from utilities import emoji_tools as et

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


def perms(**flags):
    return discord.Permissions(**flags)


class SourceTests(unittest.TestCase):
    def test_custom_emojis_and_allowed_links(self):
        self.assertEqual(et.parse_source("<a:party_time:123456789012345678>"),
                         ("party_time", "https://cdn.discordapp.com/emojis/123456789012345678.gif", True))
        self.assertEqual(et.parse_source("https://cdn3.emoji.gg/emojis/4384_falco_stare.png"),
                         ("falco_stare", "https://cdn3.emoji.gg/emojis/4384_falco_stare.png", False))

    def test_other_hosts_and_tricks_are_refused(self):
        for url in ("http://cdn3.emoji.gg/x.png", "https://emoji.gg.evil.example/x.png", "https://169.254.169.254/x",
                    "https://user:pw@cdn.discordapp.com/x.png", "https://cdn.discordapp.com:8443/x.png", "file:///etc/passwd"):
            with self.subTest(url=url), self.assertRaises(UsageError):
                et.parse_source(url)

    def test_names_and_image_types(self):
        self.assertEqual(et.clean_name("my cool-emoji!"), "my_cool_emoji")
        self.assertEqual(et.clean_name("!"), "emoji")
        self.assertEqual(et.image_kind(PNG), "png")
        self.assertEqual(et.image_kind(b"RIFF0000WEBPxx"), "webp")
        self.assertIsNone(et.image_kind(b"<html>"))


class Response:
    def __init__(self, status, body, length=None):
        self.status, self.body, self.content_length = status, body, length
        self.content = NS(iter_chunked=self.chunks)

    async def chunks(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class EmojiCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cog = et.EmojiTools(NS())
        self.calls = []

        def get(url, allow_redirects):
            self.calls.append((url, allow_redirects))
            return Response(200, PNG)
        self.cog.http = NS(closed=False, get=get)
        self.author = NS(id=1, guild_permissions=perms(manage_expressions=True))
        created = []

        async def create(name, image, reason):
            created.append(name)
            return NS(name=name, animated=False)
        self.created = created
        self.guild = NS(id=10, emoji_limit=50, emojis=[NS(name="taken", animated=False)],
                        me=NS(guild_permissions=perms(manage_expressions=True)),
                        create_custom_emoji=AsyncMock(side_effect=create), get_member=lambda uid: self.author)
        self.status = NS(edit=AsyncMock())
        self.ctx = NS(guild=self.guild, author=self.author, clean_prefix="?", message=NS(attachments=[]),
                      send=AsyncMock(return_value=self.status))

    async def test_bulk_adds_renames_clashes_and_reports_failures(self):
        with patch.object(et, "POST_DELAY", 0):
            await self.cog.bulk_add(self.ctx, ["<:taken:123456789012345678>", "https://evil.example/x.png",
                                               "https://cdn3.emoji.gg/emojis/1_wave.gif"])
        self.assertEqual(self.created, ["taken_2", "wave"])
        self.assertTrue(all(redirects is False for _, redirects in self.calls))
        embed = self.status.edit.await_args.kwargs["embed"]
        self.assertIn("2 added · 1 couldn't", embed.description)

    async def test_permissions_slots_and_limits(self):
        self.author.guild_permissions = perms()
        with self.assertRaises(UsageError):
            await self.cog.bulk_add(self.ctx, ["<:a:123456789012345678>"])
        self.author.guild_permissions = perms(manage_expressions=True)
        with self.assertRaises(UsageError):
            await self.cog.bulk_add(self.ctx, ["x"] * 21)
        self.guild.emoji_limit = 1
        with self.assertRaises(UsageError):
            await self.cog.create(self.guild, self.author, "a", "https://cdn.discordapp.com/emojis/1.png", False)

    async def test_bulk_stops_when_permission_is_lost(self):
        later = NS(id=1, guild_permissions=perms())
        members = iter([self.author, later])
        self.guild.get_member = lambda uid: next(members)
        with patch.object(et, "POST_DELAY", 0):
            await self.cog.bulk_add(self.ctx, ["<:aa:123456789012345678>", "<:bb:123456789012345679>"])
        self.assertEqual(self.created, ["aa"])

    async def test_oversized_and_non_images_are_refused(self):
        self.cog.http = NS(closed=False, get=lambda url, allow_redirects: Response(200, b"0" * (et.EMOJI_BYTES + 1)))
        with self.assertRaises(UsageError):
            await self.cog.download("https://cdn.discordapp.com/x.png")
        self.cog.http = NS(closed=False, get=lambda url, allow_redirects: Response(200, b"<html>"))
        with self.assertRaises(UsageError):
            await self.cog.download("https://cdn.discordapp.com/x.png")


def role(rid, name, position, **flags):
    return NS(id=rid, name=name, position=position, managed=False, permissions=perms(**flags), mention=f"<@&{rid}>")


class AutoRoleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = {}
        community = NS(config=lambda gid: self.store.get(gid, {}),
                       state=NS(mutate=lambda gid, fn: self.store.__setitem__(gid, fn(self.store.get(gid)))))
        self.bot = NS(community=community, feature_state=NS(data={}), panic_service=NS(record=lambda gid: {}))
        self.cog = ar.AutoRole(self.bot)
        self.everyone = role(10, "@everyone", 0)
        self.member_role = role(1, "Member", 5, send_messages=True)
        self.admin = role(2, "Admin", 6, administrator=True)
        self.high = role(3, "High", 60)
        roles = {r.id: r for r in (self.member_role, self.admin, self.high)}
        self.guild = NS(id=10, owner_id=99, default_role=self.everyone, get_role=roles.get,
                        me=NS(top_role=role(9, "Actualic", 50), guild_permissions=perms(manage_roles=True)))
        self.actor = NS(id=5, top_role=role(8, "Mod", 40), guild_permissions=perms(manage_guild=True, manage_roles=True))

    async def test_setup_refuses_unsafe_roles_and_needs_permissions(self):
        self.assertIn("New members will get", await self.cog.change(self.guild, self.actor, self.member_role, True))
        for bad in (self.admin, self.high, self.everyone):
            with self.subTest(role=bad.name), self.assertRaises(UsageError):
                await self.cog.change(self.guild, self.actor, bad, True)
        with self.assertRaises(UsageError):
            await self.cog.change(self.guild, NS(id=6, top_role=self.actor.top_role,
                                                 guild_permissions=perms(manage_roles=True)), self.member_role, True)
        self.assertIn("won't get", await self.cog.change(self.guild, self.actor, self.member_role, False))
        self.assertEqual(self.store[10], {})

    async def test_edits_apply_to_the_saved_list_not_a_stale_copy(self):
        other = role(4, "Fans", 4)
        self.guild.get_role = {1: self.member_role, 4: other}.get
        self.store[10] = {"autorole": {"roles": [1]}}
        real = self.bot.community.state.mutate

        def racing(gid, fn):
            self.store[10] = {"autorole": {"roles": [1, 7]}}  # Another edit saved first.
            real(gid, fn)
        self.bot.community.state.mutate = racing
        await self.cog.change(self.guild, self.actor, other, True)
        self.assertEqual(self.store[10]["autorole"]["roles"], [1, 7, 4])

    async def test_the_limit_is_checked_against_the_saved_list(self):
        self.store[10] = {"autorole": {"roles": list(range(100, 100 + ar.ROLE_LIMIT))}}
        with self.assertRaises(UsageError):
            await self.cog.change(self.guild, self.actor, self.member_role, True)

    async def test_join_gives_roles_after_screening_and_skips_bots_panic_and_unsafe_roles(self):
        self.store[10] = {"autorole": {"roles": [1, 2]}}
        member = NS(guild=self.guild, bot=False, pending=False, roles=[], add_roles=AsyncMock())
        await self.cog.on_member_join(member)
        self.assertEqual(member.add_roles.await_args.args, (self.member_role,))
        waiting = NS(guild=self.guild, bot=False, pending=True, roles=[], add_roles=AsyncMock())
        await self.cog.on_member_join(waiting)
        waiting.add_roles.assert_not_awaited()
        await self.cog.on_member_update(waiting, NS(guild=self.guild, bot=False, pending=False, roles=[],
                                                    add_roles=waiting.add_roles))
        waiting.add_roles.assert_awaited_once()
        bot_member = NS(guild=self.guild, bot=True, pending=False, roles=[], add_roles=AsyncMock())
        await self.cog.on_member_join(bot_member)
        bot_member.add_roles.assert_not_awaited()
        self.bot.panic_service = NS(record=lambda gid: {"active": {"jobs": []}})
        later = NS(guild=self.guild, bot=False, pending=False, roles=[], add_roles=AsyncMock())
        await self.cog.on_member_join(later)
        later.add_roles.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
