import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

import bot as botmod
from core import command_ui as ui
from core.badges import badge_labels, change_badges
from database.storage import _connection
from tests.fixtures import TempFolderCase, context
from utilities.community_commands import CommunityCommands, forget_member


class FunCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_joke_falls_back_on_timeout(self):
        ctx = context()
        with patch(
            "utilities.community_commands.aiohttp.ClientSession",
            side_effect=TimeoutError,
        ):
            await CommunityCommands.joke.callback(CommunityCommands(), ctx)
        sent = ctx.send.await_args.kwargs
        self.assertIsNone(sent["embed"].title)
        self.assertRegex(sent["embed"].description, r"^### 😄 .+\n\|\|.+\|\|$")
        self.assertEqual(sent["classic"].title, "Joke")

    async def test_roll_has_readable_results_and_total(self):
        ctx = context()
        with patch("utilities.community_commands.random.randint", return_value=6):
            from utilities.community_commands import CommunityCommands

            cog = CommunityCommands()
            await cog.roll.callback(cog, ctx, "2d6")
        embed = ctx.send.call_args.kwargs["embed"]
        self.assertEqual(embed.description, "## 🎲 12\n`6` `6`")

    async def test_wiki_success_and_direct_link_fallback(self):
        ctx = NS(send=AsyncMock(), command=None)
        cog = CommunityCommands()
        for data, suffix in [({"query": {"random": [{"id": 7, "title": "Example"}]}}, "?curid=7"),
                             ({"error":{"code":"ratelimited"}}, "/wiki/Special:Random")]:
            with patch("utilities.community_commands.public_json", AsyncMock(return_value=data)):
                await cog.randomwiki.callback(cog, ctx)
            link = ctx.send.call_args.kwargs["view"].children[0].url
            self.assertEqual(link, "https://en.wikipedia.org/" + suffix.lstrip("/"))


class FullPictureTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx, self.cog = context(), CommunityCommands()
        self.ctx.guild.name = "Server"
        self.art = NS(with_size=lambda size: NS(url=f"https://cdn.discordapp.com/{size}.png"))

    def shown(self):
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual(sent["embed"].image.url, sent["view"].children[0].url)
        return sent["embed"].image.url

    async def test_server_pictures_are_full_size_or_say_there_is_none(self):
        for command, part in ((self.cog.serverbanner, "banner"), (self.cog.servericon, "icon")):
            setattr(self.ctx.guild, part, self.art)
            await command.callback(self.cog, self.ctx)
            self.assertTrue(self.shown().endswith("4096.png"))
            setattr(self.ctx.guild, part, None)
            await command.callback(self.cog, self.ctx)
            self.assertIn("doesn't have", self.ctx.send.await_args.args[0])

    async def test_a_banner_is_looked_up_unless_it_is_the_servers_own(self):
        member = NS(id=4, display_name="Alex", mention="<@4>", guild_banner=None)
        patcher = patch.object(self.ctx.bot, "fetch_user", AsyncMock(return_value=NS(banner=self.art)))
        patcher.start()
        self.addCleanup(patcher.stop)
        await self.cog.banner.callback(self.cog, self.ctx, member)
        self.assertTrue(self.shown())
        self.ctx.bot.fetch_user.return_value = NS(banner=None)
        await self.cog.banner.callback(self.cog, self.ctx, member)
        self.assertIn("doesn't have a profile banner", self.ctx.send.await_args.args[0])
        self.ctx.bot.fetch_user.reset_mock()
        member.guild_banner = self.art
        await self.cog.banner.callback(self.cog, self.ctx, member)
        self.ctx.bot.fetch_user.assert_not_awaited()


class ProfileTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_tabs_show_roles_avatar_and_active_selection(self):
        ctx = context()
        ctx.guild.default_role = object()
        target = NS(
            name="Member",
            display_name="Member",
            discriminator="0",
            id=4,
            created_at=discord.utils.utcnow(),
            joined_at=None,
            roles=[NS(mention="<@&5>")],
            top_role=NS(mention="<@&5>"),
            display_avatar=NS(url="https://example.com/avatar.png"),
        )
        view = ui.ProfileView(ctx, target)
        interaction = NS(response=NS(edit_message=AsyncMock()))
        await view.roles_button.callback(interaction)
        self.assertEqual(view.roles_button.style, discord.ButtonStyle.primary)
        self.assertIn(
            "<@&5>",
            interaction.response.edit_message.call_args.kwargs["embed"].description,
        )
        await view.avatar_button.callback(interaction)
        self.assertEqual(
            interaction.response.edit_message.call_args.kwargs["embed"].image.url,
            target.display_avatar.url,
        )
        await view.overview_button.callback(interaction)
        overview = interaction.response.edit_message.call_args.kwargs["embed"]
        self.assertIsNone(overview.author.name)
        self.assertEqual(overview.title, target.name)
        self.assertEqual(view.overview_button.style, discord.ButtonStyle.primary)

    async def test_profile_title_stays_the_same_after_switching_tabs(self):
        from unittest.mock import patch

        from core import application_emojis as icons

        ctx = context()
        ctx.guild.default_role = object()
        target = NS(
            name="Member", display_name="Member", discriminator="0", id=4, joined_at=None,
            created_at=discord.utils.utcnow(), roles=[], top_role=NS(mention="<@&5>"),
        )
        view = ui.ProfileView(ctx, target, xp=1234)
        with patch.object(icons, "icon", return_value="<:diag_uptime:1>"):
            for command in ("ui", "userinfo"):
                sent = icons.decorate_embed(view.overview(), command)
                self.assertEqual(sent.title, view.overview().title)
        level = next(item.value for item in view.overview().fields if item.name == "Level")
        self.assertEqual(level, "12 · 1,234 XP")
        view.stop()

    async def test_user_info_handles_missing_join_date(self):
        ctx = context()
        ctx.message = NS(created_at=datetime.now(timezone.utc))
        member = NS(
            id=4,
            name="member",
            discriminator="0",
            roles=[],
            top_role=NS(mention="@role"),
            avatar=None,
            default_avatar=ctx.author.default_avatar,
            joined_at=None,
            created_at=ctx.message.created_at,
            activity=None,
            guild_permissions=[],
            status="offline",
        )
        ctx.guild.default_role = object()
        for command in (botmod.bot.get_command("ui"), botmod.bot.get_command("userinfo")):
            await command.callback(ctx, member)
            embed = ctx.send.call_args.kwargs["embed"]
            fields = {f.name: f.value for f in embed.fields}
            self.assertEqual(fields["Joined"], "Unknown")
            self.assertIn("**member**", embed.description)
            if botmod.bot.intents.presences:
                self.assertEqual(fields["Status"], "⚫ Offline / Invisible")
            else:
                self.assertNotIn("Status", fields)


class AwayTests(TempFolderCase):
    def context(self, guild=1, member=2):
        me = NS()
        channel = NS(permissions_for=lambda _: NS(embed_links=True))
        return NS(guild=NS(id=guild, me=me), author=NS(id=member),
                               channel=channel, send=AsyncMock())

    async def test_away_lasts_a_week_survives_a_restart_and_can_be_erased(self):
        cog = CommunityCommands(None, self.root)
        with patch("utilities.community_commands.time", return_value=1000):
            await cog.afk.callback(cog, self.context(), reason="Lunch")
            await cog.afk.callback(cog, self.context(member=3))
            again = CommunityCommands(None, self.root)
            await again.cog_load()
        self.assertEqual(again.away[1, 2], (1000 + 7 * 86400, 1000, "Lunch"))
        with _connection(self.root) as db:
            forget_member(db, 3)
        with patch("utilities.community_commands.time", return_value=1000 + 7 * 86400):
            late = CommunityCommands(None, self.root)
            await late.cog_load()
        self.assertFalse(late.away)

    async def test_a_regular_message_clears_the_saved_status(self):
        bot = NS(get_context=AsyncMock(return_value=NS(prefix=None)))
        cog = CommunityCommands(bot, self.root)
        await cog.afk.callback(cog, self.context(), reason="")
        await cog.on_message(NS(guild=NS(id=1), author=NS(id=2, bot=False), mentions=[]))
        again = CommunityCommands(None, self.root)
        await again.cog_load()
        self.assertFalse(again.away)


class BadgeTests(TempFolderCase):
    def test_badges_persist_and_official_badges_are_reserved(self):
        change_badges(self.root, 1, "add", "developer")
        self.assertEqual(change_badges(self.root, 1, "list"), ["developer"])
        self.assertEqual(change_badges(self.root, 2, "list"), [])
        with self.assertRaises(ValueError):
            change_badges(self.root, 1, "add", "official")
        self.assertIn("Actualic Official", badge_labels([], owner=True))
        self.assertIn("Official Bot", badge_labels([], official_bot=True))
        self.assertEqual(change_badges(self.root, 1, "remove", "developer"), [])
