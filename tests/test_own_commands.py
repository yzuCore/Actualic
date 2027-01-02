import asyncio
import base64
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands

from bot import ActualicBot, on_message
from core import own_commands
from core.command_input import is_server_owner
from core.command_ui import ActualicContext
from core.help_ui import run_from_help
from core.permissions import has_permission
from utilities import owner_panel

TOKEN, ME, OWNER = "example", 99, 50
NOW = datetime.fromtimestamp(1_800_000_000, timezone.utc)


def sign(content, channel=10, seconds=1_800_000_000, token=TOKEN):
    return base64.urlsafe_b64encode(seconds.to_bytes(4) + own_commands.proof(token, channel, content, seconds)).decode()


class OwnCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        own_commands.used.clear()
        self.bot = bot = ActualicBot(command_prefix=".", help_command=None, intents=discord.Intents.none())
        bot.http.token, bot._connection.user, bot.owner_id = TOKEN, NS(id=ME), OWNER
        bot.feature_state = NS(maintenance_check=AsyncMock(return_value=True))
        self.ran, self.later = [], []
        self.guild = NS(id=1, owner_id=OWNER, me=NS(id=ME))

        @bot.command()
        async def secret(ctx, *, words=""):
            self.ran.append((words, await bot.is_owner(ctx.author), is_server_owner(ctx.guild, ctx.author)))

            async def afterwards():
                await asyncio.sleep(0.02)
                self.later.append(await bot.is_owner(ctx.author))

            self.task = asyncio.create_task(afterwards())

        secret.add_check(commands.is_owner().predicate)

    def message(self, content, nonce, author=ME, **more):
        return NS(**{"author": NS(id=author, bot=True), "content": content, "nonce": nonce, "webhook_id": None, "created_at": NOW,
                     "channel": NS(id=10), "guild": self.guild, "attachments": [], "_state": self.bot._connection, **more})

    async def send(self, message):
        with patch("bot.bot", self.bot):
            await on_message(message)

    def test_signatures_match_the_ones_guise_makes(self):
        self.assertEqual(sign(".help café"), "a0nSAMGwBhy7JY39ua48vhmV")

    async def test_a_signed_command_runs_once_with_owner_access(self):
        message = self.message(".secret hello", sign(".secret hello"))
        await self.send(message)
        await self.send(message)
        self.assertEqual(self.ran, [("hello", True, True)])
        await self.task
        self.assertEqual(self.later, [False], "work left running must lose the owner's access")
        self.assertFalse(await self.bot.is_owner(NS(id=ME)))

    async def test_permission_checks_pass_only_while_the_command_runs(self):
        state = self.bot._connection
        guild = discord.Guild(data={"id": 1, "name": "x", "owner_id": OWNER, "roles": [
            {"id": 1, "name": "@everyone", "permissions": "0", "position": 0}]}, state=state)
        me = discord.Member(data={"user": {"id": ME, "username": "b", "discriminator": "0", "avatar": None, "bot": True},
                                  "roles": [], "flags": 0, "joined_at": None}, guild=guild, state=state)
        seen = []

        @self.bot.command()
        @commands.has_guild_permissions(administrator=True)
        @commands.has_permissions(manage_guild=True)
        async def settings(ctx):
            seen.extend((ctx.author, has_permission(ctx.author, "ban_members"), has_permission(me, "ban_members")))

        message = self.message(".settings", sign(".settings"), guild=guild)
        message.author = me
        await self.send(message)
        self.assertEqual(seen[1:], [True, True])
        self.assertFalse(has_permission(seen[0], "ban_members") or has_permission(me, "ban_members"))

    async def test_everyone_elses_permissions_are_still_asked_of_discord(self):
        for allowed in (False, True):
            channel = NS(type=discord.ChannelType.text, permissions_for=lambda _: discord.Permissions(manage_guild=allowed))
            ctx = ActualicContext(message=NS(channel=channel, author=NS(id=7), guild=self.guild, _state=None), bot=self.bot, view=None)
            self.assertEqual(ctx.permissions.manage_guild, allowed)
            self.assertFalse(ctx.permissions.administrator)

    async def test_nothing_else_the_bot_says_ever_runs(self):
        text = ".secret x"
        good = sign(text)
        for name, message in {
            "unsigned": self.message(text, None), "ordinary nonce": self.message(text, 123456789),
            "rubbish": self.message(text, "!" * 24), "another token": self.message(text, sign(text, token="other")),
            "another channel": self.message(text, sign(text, channel=11)), "changed words": self.message(".secret y", good),
            "another bot": self.message(text, good, author=77), "a webhook": self.message(text, good, webhook_id=5),
            "an old one": self.message(text, good, created_at=NOW + timedelta(hours=1)),
        }.items():
            with self.subTest(name):
                await self.send(message)
                self.assertEqual(self.ran, [])

    async def test_helps_run_button_and_the_panel_work_for_the_bot_itself(self):
        owner = NS(id=OWNER, name="owner", send=AsyncMock())
        self.bot.get_user = lambda number: owner if number == OWNER else None

        @self.bot.command()
        async def menu(ctx):
            await run_from_help(ctx, self.bot.get_command("secret"))
            ctx.message.delete = AsyncMock()
            await owner_panel.panel.callback(ctx)

        with patch.object(owner_panel.OwnerPanel, "prepare", AsyncMock(return_value=None)):
            await self.send(self.message(".menu", sign(".menu")))
        self.assertEqual(self.ran, [("", True, True)])
        view = owner.send.await_args.kwargs["view"]
        self.assertIs(view.owner, owner)
        view.stop()

    async def test_signed_words_that_are_no_command_do_nothing(self):
        await self.send(self.message("good morning", sign("good morning")))
        self.assertEqual(self.ran, [])

    async def test_people_and_the_bot_get_nothing_extra_otherwise(self):
        self.assertFalse(own_commands.as_owner(NS(id=ME)))
        self.assertFalse(is_server_owner(self.guild, NS(id=ME)))
        self.assertTrue(is_server_owner(self.guild, NS(id=OWNER)))


if __name__ == "__main__":
    unittest.main()
