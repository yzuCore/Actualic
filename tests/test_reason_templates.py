"""Saved reasons for moderation commands."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
from discord.ext import commands

from community.settings import Community
from core.command_ui import UsageError
from moderation.reason_templates import LIMIT, ReasonTemplates, expand_reason

GUILD = NS(id=10)


class ReasonTemplateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.bot = NS(community=Community(Path(tmp.name)))
        self.cog = ReasonTemplates(self.bot)

    def ctx(self, **perms):
        author = NS(id=5, guild_permissions=discord.Permissions(**perms))
        return NS(guild=NS(id=10, owner_id=1), author=author, clean_prefix="?", send=AsyncMock())

    async def save(self, name, text):
        await self.cog.add.callback(self.cog, self.ctx(manage_guild=True), name, text=text)

    async def test_expansion_keeps_extra_detail_and_plain_reasons(self):
        await self.save("Spam", "Spam or flooding")
        self.assertEqual(expand_reason(self.bot, GUILD, "+spam"), "Spam or flooding")
        self.assertEqual(expand_reason(self.bot, GUILD, "+SPAM  posted 30 invites "),
                         "Spam or flooding · posted 30 invites")
        self.assertEqual(expand_reason(self.bot, GUILD, "Spamming in general"), "Spamming in general")
        self.assertEqual(expand_reason(self.bot, GUILD, "+1 for rudeness"), "+1 for rudeness")
        self.assertIsNone(expand_reason(self.bot, GUILD, None))
        self.assertEqual(expand_reason(self.bot, None, "+spam"), "+spam")
        self.assertEqual(expand_reason(self.bot, NS(id=11), "No reason provided"), "No reason provided")
        with self.assertRaisesRegex(UsageError, "no saved reason called `scam`"):
            expand_reason(self.bot, GUILD, "+scam")

    async def test_add_replace_remove_and_listing(self):
        await self.save("+spam", "Spam or flooding")
        await self.save("spam", "Spam,   flooding or   raids")
        ctx = self.ctx(moderate_members=True)
        await self.cog.reasons.callback(self.cog, ctx)
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertEqual([(f.name, f.value) for f in embed.fields][0], ("+spam", "Spam, flooding or raids"))
        self.assertIn("+spam posted 30 invites", embed.description)
        self.assertIn("reasons add", embed.footer.text)
        await self.cog.remove.callback(self.cog, self.ctx(manage_guild=True), "spam")
        with self.assertRaises(UsageError):
            expand_reason(self.bot, GUILD, "+spam")
        with self.assertRaises(UsageError):
            await self.cog.remove.callback(self.cog, self.ctx(manage_guild=True), "spam")

    async def test_saved_reasons_check_names_text_and_the_limit_of_25(self):
        for name, text in (("x", "Too short a name"), ("1abc", "Starts with a digit"), ("ok", "no")):
            with self.assertRaises(UsageError):
                await self.save(name, text)
        for n in range(LIMIT):
            await self.save(f"r{n}", "Saved reason")
        with self.assertRaisesRegex(UsageError, "already has 25"):
            await self.save("extra", "One too many")
        await self.save("r0", "Replacing is still allowed")

    async def test_a_full_list_fits_in_one_embed(self):
        from moderation.reason_templates import TEXT_LENGTH

        for n in range(LIMIT):
            await self.save(f"r{n:02d}" + "x" * 20, "w" * TEXT_LENGTH)  # longest names and texts allowed
        ctx = self.ctx(moderate_members=True)
        await self.cog.reasons.callback(self.cog, ctx)
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertLessEqual(len(embed.fields), 25)
        self.assertLessEqual(len(embed), 6000)
        self.assertIn("Use one", embed.description)

    async def test_saved_reasons_need_moderation_permissions(self):
        with self.assertRaises(commands.MissingPermissions):
            await self.cog.reasons.callback(self.cog, self.ctx())
        for command in (self.cog.add, self.cog.remove):
            self.assertTrue(any("has_guild_permissions" in repr(check) for check in command.checks))


class ModerationCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_warn_records_the_expanded_reason(self):
        import bot as app
        from moderation import commands as mod_commands

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        original = app.bot.community
        self.addCleanup(setattr, app.bot, "community", original)
        app.bot.community = Community(Path(tmp.name))
        await app.bot.community.change_entries(10, "reason_templates", set_values={"spam": "Spam or flooding"})
        member = NS(id=7)
        ctx = NS(bot=app.bot, guild=NS(id=10), author=NS(id=5), send=AsyncMock())
        recorded = {}

        def record_action(_root, **kwargs):
            recorded.update(kwargs)
            return 3, "Saved"

        from unittest.mock import patch
        with patch.object(mod_commands, "check_target", AsyncMock(return_value=True)), \
                patch.object(mod_commands, "record_action", record_action), \
                patch.object(mod_commands, "notify", AsyncMock(return_value="sent")), \
                patch.object(mod_commands, "receipt", lambda *args, **kwargs: discord.Embed()):
            await app.warn.callback(ctx, member, reason="+spam 30 invites")
        self.assertEqual(recorded["reason"], "Warned for Spam or flooding · 30 invites")


if __name__ == "__main__":
    unittest.main()
