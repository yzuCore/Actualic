"""What people can export, what they can choose, and what stays private."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import privacy
from community.levels import LevelStore
from core.command_ui import UsageError
from database.storage import update_record
from security import chat_backup, recovery_store
from security.message_recovery import MessageRecovery
from tests.fixtures import TempFolderCase


class PersonalDataTests(TempFolderCase):
    def test_personal_export_allows_profile_fields_and_never_loads_sessions(self):
        from community.privacy import export_profile
        from database.storage import update_record

        update_record(self.root / "user_data.json", 1, lambda _: {
            "lastfm_username": "test", "verified": True, "secret": "secret-fixture",
        })
        update_record(self.root / ".lastfm_sessions.json", 1, lambda _: {"token": "session-fixture"})
        update_record(self.root / "passport.json", 1, lambda _: {"bio": "Hello", "private": True})
        data = export_profile(self.root, 1)
        self.assertEqual(data["lastfm_account"], {
            "lastfm_username": "test", "verified": True, "allow_linked_comparison": False,
        })
        self.assertEqual(data["passport"]["bio"], "Hello")
        self.assertIsNone(data["birthday"])
        self.assertNotIn("fixture", str(data))
        update_record(self.root / "birthdays.json", 1, lambda _: {"month": 3, "day": 14})
        self.assertEqual(export_profile(self.root, 1)["birthday"], {"day": 14, "month": 3})

    async def test_private_passport_does_not_query_linked_lastfm(self):
        import json
        from dashboard.tools import passport_response
        from database.storage import update_record

        avatar = NS(with_size=lambda _: NS(url="https://cdn.discordapp.com/avatars/example"))
        member = NS(id=2, display_name="Member", display_avatar=avatar, joined_at=None)
        guild = NS(id=10, unavailable=False, owner_id=1, get_member=lambda _: member)
        bot = NS(user=NS(id=500), get_guild=lambda _: guild, is_owner=AsyncMock(return_value=False),
                 community=NS(enabled=lambda *_: False), lastfm_features=NS(request=AsyncMock()))
        update_record(self.root / "passport.json", 2, lambda _: dict(
            private=True, bio="Personal", artist="Private artist", lastfm=True))
        with patch("dashboard.tools.RUNTIME", self.root):
            result = json.loads((await passport_response(bot, guild, 1, "2")).text)
        self.assertEqual(result["profile"], {})
        self.assertIsNone(result["scrobbles"])
        bot.lastfm_features.request.assert_not_awaited()


class PrivacyPanelTests(TempFolderCase):
    """?mydata, also ?privacy: one place to see and change every choice."""

    def setUp(self):
        super().setUp()
        self.backup = chat_backup.ChatBackup(None, self.root)
        self.index = NS(participation=AsyncMock())
        self.bot = NS(intents=NS(message_content=True), lastfm_service=NS(index=self.index),
                      get_cog=lambda name: {"ChatBackup": self.backup, "MessageRecovery": self.saved}[name])
        with patch.object(discord.app_commands, "ContextMenu"):
            self.saved = MessageRecovery(self.bot, self.root)
        self.guild = NS(id=10, name="Test server", get_member=lambda uid: object())
        self.ctx = NS(author=NS(id=4), guild=self.guild, clean_prefix="?")
        self.cog = privacy.Privacy(self.bot)
        runtime = patch.object(privacy, "RUNTIME", self.root)
        runtime.start()
        self.addCleanup(runtime.stop)

    async def panel(self):
        view = privacy.DataView(self.ctx, self.cog)
        return view, str((await view.embed()).to_dict())

    def offered(self, view):
        return {option.value for option in view.change.options}

    async def test_panel_shows_both_kinds_of_copies_and_their_switches(self):
        self.backup.servers[10] = 1
        view, text = await self.panel()
        self.assertIn("**Chat backup** · On", text)
        self.assertIn("**Saved messages** · Off", text)
        self.assertEqual(self.offered(view), {"opt_out", "start_saving"})

    async def test_keeping_messages_out_erases_both_kinds_of_copies(self):
        recovery_store.remember(self.root, 10, 2, 5, 4, "secret", 10, "now")
        await self.cog.change_choice(self.guild, 4, "opt_out")
        view, text = await self.panel()
        self.assertIn("**Chat backup** · Opted out", text)
        self.assertEqual(privacy.profile_summary(self.root, 4)[2:], (0, 0))
        self.assertIn("allow_backup", self.offered(view))

    async def test_saving_your_own_messages_never_undoes_an_opt_out(self):
        await self.backup.opt_out(10, 4, True)
        await self.saved.set_auto(10, 4, True)
        choices = privacy.member_choices(self.root, 10, 4)
        self.assertEqual((choices["opted_out"], choices["auto_save"]), (True, True))
        await self.cog.change_choice(self.guild, 4, "stop_saving")
        self.assertTrue(privacy.member_choices(self.root, 10, 4)["opted_out"])

    async def test_turning_saved_messages_off_also_opts_out_of_chat_backup(self):
        await self.saved.set_auto(10, 4, False)
        self.assertTrue(privacy.member_choices(self.root, 10, 4)["opted_out"])

    async def test_someone_who_left_can_opt_out_but_not_in(self):
        self.guild.get_member = lambda uid: None
        with self.assertRaises(UsageError):
            await self.cog.change_choice(self.guild, 4, "start_saving")
        await self.cog.change_choice(self.guild, 4, "opt_out")
        self.assertTrue(privacy.member_choices(self.root, 10, 4)["opted_out"])

    async def test_choosing_from_the_menu_updates_the_panel(self):
        view, _ = await self.panel()
        view.change._values = ["opt_out"]
        interaction = NS(user=NS(id=4), response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()),
                         edit_original_response=AsyncMock())
        with patch.object(type(view.change), "values", ["opt_out"]):
            await view.change.callback(interaction)
        self.assertIn("Opted out", str(interaction.edit_original_response.await_args.kwargs["embed"].to_dict()))
        self.assertTrue(interaction.followup.send.await_args.kwargs["ephemeral"])

    async def test_panel_in_direct_messages_points_to_the_server(self):
        self.ctx.guild = None
        view, text = await self.panel()
        self.assertIn("Use `?mydata` in the server", text)
        self.assertTrue(view.change.disabled)

    async def test_erasing_a_profile_keeps_the_opt_out_and_exports_it(self):
        LevelStore(self.root).create()
        await self.backup.opt_out(10, 4, True)
        privacy.erase_profile(self.root, 4)
        self.assertEqual(privacy.export_profile(self.root, 4)["chat_backup_opted_out"], [10])
