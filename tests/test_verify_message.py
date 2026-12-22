"""The verify message: the website as the usual way in, changing the words, posting it and keeping it up to date."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from core.command_ui import UsageError
from security import verify_message as words
from security import web_verification as wv
from security.ops_cog import StaffOperations
from security.ops_policy import normalize
from tests.test_web_verification import ENV, member

PICTURE = "https://cdn.discordapp.com/attachments/1/2/welcome.png"


class WordsTests(unittest.TestCase):
    def test_only_the_parts_a_server_changed_are_saved(self):
        saved = words.clean({**words.DEFAULTS, "title": "  Say hello  ", "colour": "ff00aa"})
        self.assertEqual(saved, {"title": "Say hello", "colour": "#FF00AA"})
        self.assertIsNone(words.clean(dict(words.DEFAULTS)))
        self.assertIsNone(words.clean({"title": "", "text": " "}))

    def test_bad_colours_pictures_and_long_text_are_refused(self):
        for bad in ({"colour": "red"}, {"image": "https://example.com/a.png"}, {"image": "http://cdn.discordapp.com/a.png"},
                    {"image": "https://me@cdn.discordapp.com/a.png"}, {"image": "https://["}, {"text": "x" * 1501},
                    {"button": "x" * 41}, {"title": 5}, {"footer": "hi"}, "hello"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                normalize("verification", {"panel": bad})

    def test_the_message_shows_the_servers_own_words(self):
        guild = NS(name="Mine", icon=None)
        embed, view = words.message(guild, {"panel": {"text": "Welcome to {server}", "image": PICTURE,
                                                      "colour": "#FF00AA", "button": "Let me in"}})
        self.assertEqual((embed.title, embed.description), ("Verify to join in", "Welcome to Mine"))
        self.assertEqual((embed.image.url, embed.colour.value), (PICTURE, 0xFF00AA))
        button = view.children[0]
        self.assertEqual((button.label, button.custom_id, view.timeout), ("Let me in", words.VERIFY_BUTTON, None))

    def test_the_original_message_fits_discords_limits(self):
        embed, _ = words.message(NS(name="M" * 100, icon=None), {})
        self.assertLess(len(embed), 6000)
        self.assertNotIn("{server}", embed.description)


class WebsiteFirstTests(unittest.TestCase):
    def test_the_website_is_used_unless_a_server_chose_the_command(self):
        with patch.dict(os.environ, ENV):
            self.assertTrue(wv.uses_website({}))
            self.assertTrue(wv.uses_website({"method": "web"}))
            self.assertFalse(wv.uses_website({"method": "command"}))

    def test_a_copy_without_the_website_keeps_using_the_command(self):
        with patch.dict(os.environ, {**ENV, "ACTUALIC_VERIFY_ORIGIN": ""}):
            self.assertFalse(wv.uses_website({}))


class ServerWithVerification(unittest.IsolatedAsyncioTestCase):
    """A server with verification on, and a channel to post in."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg = {"enabled": True, "role": "50", "min_days": 7, "gates": ["60"]}
        self.sent = NS(id=700, delete=AsyncMock())
        self.posted = NS(edit=AsyncMock())
        self.channel = NS(id=70, mention="<#70>", send=AsyncMock(return_value=self.sent),
                          permissions_for=lambda who: discord.Permissions.all(),
                          get_partial_message=Mock(return_value=self.posted))
        self.guild = NS(id=1, name="Mine", icon=None, me=NS(), owner_id=9, get_channel=lambda cid: self.channel)
        self.owner, self.staff = NS(id=9), NS(id=8)

        async def configure(guild, actor, section, patch):
            self.cfg.update(normalize(section, patch))

        self.ops = NS(config=lambda g: {"verification": self.cfg}, allowed=Mock(return_value=True),
                      configure=AsyncMock(side_effect=configure))
        self.cog = wv.WebVerification(NS(get_cog=lambda name: NS(ops=self.ops)), Path(folder.name))


class PostingTests(ServerWithVerification):
    async def test_posting_remembers_the_message_and_hides_the_channel(self):
        note = await self.cog.publish(self.guild, self.owner, self.channel)
        self.assertEqual(self.cfg["posted"], {"channel": "70", "message": "700"})
        self.assertEqual(self.cfg["lobby"], "70")
        self.assertIn("won't see that channel", note)

    async def test_staff_can_post_but_only_the_owner_hides_the_channel(self):
        note = await self.cog.publish(self.guild, self.staff, self.channel)
        self.assertNotIn("lobby", self.cfg)
        self.assertIn("server owner can hide it", note)

    async def test_a_message_that_cant_work_is_taken_down_again(self):
        self.ops.configure.side_effect = UsageError("The role is unsafe.")
        with self.assertRaises(UsageError):
            await self.cog.post_panel(self.guild, self.owner, self.channel)
        self.sent.delete.assert_awaited_once()

    async def test_posting_needs_staff_access_and_verification_on(self):
        self.ops.allowed.return_value = False
        with self.assertRaisesRegex(UsageError, "isn't allowed"):
            await self.cog.post_panel(self.guild, self.staff, self.channel)
        self.ops.allowed.return_value, self.cfg["enabled"] = True, False
        with self.assertRaisesRegex(UsageError, "Turn verification on first"):
            await self.cog.post_panel(self.guild, self.owner, self.channel)
        self.channel.send.assert_not_awaited()

    async def test_changing_the_words_updates_the_posted_message(self):
        self.assertIn("isn't posted", await self.cog.refresh_message(self.guild))
        self.cfg.update(posted={"channel": "70", "message": "700"}, panel={"title": "New title"})
        self.assertIn("updated in <#70>", await self.cog.refresh_message(self.guild))
        self.assertEqual(self.posted.edit.await_args.kwargs["embed"].title, "New title")
        self.posted.edit.side_effect = discord.NotFound(NS(status=404, reason="gone"), "gone")
        self.assertIn("was deleted", await self.cog.refresh_message(self.guild))


class EditorTests(ServerWithVerification):
    def setUp(self):
        super().setUp()
        self.guild.fetch_member = AsyncMock(return_value=self.owner)
        self.editor = words.MessageEditor(NS(guild=self.guild, author=self.owner, bot=NS()), self.cog)
        self.interaction = NS(user=self.owner, response=NS(defer=AsyncMock(), send_modal=AsyncMock()),
                              followup=NS(send=AsyncMock()), edit_original_response=AsyncMock())

    async def test_the_form_starts_with_the_current_words_and_saves_changes(self):
        self.cfg["panel"] = {"title": "Old title"}
        form = words.EditMessage(self.editor)
        self.assertEqual(form.inputs["title"].default, "Old title")
        await self.editor.save(self.interaction, {"title": "Better title"})
        self.assertEqual(self.cfg["panel"], {"title": "Better title"})
        self.assertEqual(self.interaction.edit_original_response.await_args.kwargs["embed"].title, "Better title")

    async def test_a_mistake_is_explained_and_nothing_changes(self):
        await self.editor.save(self.interaction, {"colour": "red"})
        self.assertIn("colour code", self.interaction.followup.send.await_args.args[0])
        self.assertNotIn("panel", self.cfg)

    async def test_someone_who_lost_staff_access_cant_save(self):
        self.ops.allowed.return_value = False
        await self.editor.save(self.interaction, {"title": "Mine now"})
        self.assertNotIn("panel", self.cfg)

    async def test_the_original_wording_can_be_put_back(self):
        self.cfg["panel"] = {"title": "Old title"}
        await self.editor.save(self.interaction, None)
        self.assertIsNone(self.cfg["panel"])
        self.assertEqual(self.editor.preview().title, words.DEFAULTS["title"])
        self.assertTrue(self.editor.original.disabled)


class VerifyCommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        patcher = patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.author = member()
        self.role = NS(id=50)
        self.cfg = {"enabled": True, "role": "50", "min_days": 7}
        self.website = NS(checked_role=AsyncMock(return_value=self.role), settings=lambda g: self.cfg)
        guild = NS(id=1, name="Mine", icon=None, owner=NS(id=9), me=NS(guild_permissions=discord.Permissions.all()))
        self.cog = NS(ops=NS(config=lambda g: {"verification": self.cfg}, role=MagicMock(return_value=self.role),
                             verification_roles=lambda g, role, cfg: [role]),
                      bot=NS(get_cog=lambda name: self.website,
                             protection=NS(quarantine=NS(active=lambda g, m: False))),
                      verifying=set(), verification_log=AsyncMock())
        self.cog.web_verify = lambda ctx: StaffOperations.web_verify(self.cog, ctx)
        self.ctx = NS(guild=guild, author=self.author, send=AsyncMock())

    async def verify(self):
        await StaffOperations.verify.callback(self.cog, self.ctx)

    async def test_verify_shows_the_button_and_never_a_private_link(self):
        await self.verify()
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual(sent["view"].children[0].custom_id, words.VERIFY_BUTTON)
        self.assertNotIn("/v/", str(sent["embed"].to_dict()))
        self.author.add_roles.assert_not_awaited()

    async def test_verify_says_so_when_someone_is_already_verified(self):
        self.author.roles = [self.role]
        await self.verify()
        self.assertEqual(self.ctx.send.await_args.kwargs["embed"].description, "You're already verified here.")

    async def test_the_command_method_still_gives_the_role_by_account_age(self):
        self.cfg["method"] = "command"
        await self.verify()
        self.author.add_roles.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
