from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import server_settings as ss
from community.panels import Panel
from community.server_backup import ServerBackup
from community.settings import Community
from security.honeypot_features import Honeypot
from tests.test_server_backup import manifest
from tests.test_unverified_role import GATE, GENERAL, LOGS, MODS, OPEN, OWNER, STAFF, VERIFIED, WAITING, LockedServerCase

OLD = 10 ** 17
GONE = OLD + 999
MADE = (GATE, GENERAL, LOGS, MODS, OPEN, STAFF, VERIFIED, WAITING)


class SettingsCase(LockedServerCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.services = Community(self.root)
        self.services.bot = self.bot
        self.bot.community = self.services
        self.bot.staff_ops = self.ops
        self.bot.honeypot = Honeypot(self.bot, self.root)
        self.bot.protection.change = AsyncMock()
        self.sent.side_effect = lambda *args, **options: NS(id=700 + self.sent.await_count, delete=AsyncMock(), add_reaction=AsyncMock())
        for patcher in (patch.object(discord.TextChannel, "edit", AsyncMock()),
                        patch.object(discord.Guild, "create_text_channel", AsyncMock(side_effect=AssertionError("made a channel")))):
            patcher.start()
            self.addCleanup(patcher.stop)

    async def put_back(self, **saved):
        told = []
        load = NS(bot=self.bot, guild=self.guild, job={"owner": OWNER}, manifest={"guild": OLD, "actualic": saved},
                  note=lambda text, name: told.append(name),
                  have=lambda kind, old: int(old) - OLD in MADE and (
                      self.guild.get_role(int(old) - OLD) if kind == "roles" else self.guild.get_channel(int(old) - OLD)))
        restore = ss.Restore(load)
        for _, title, work in restore.pieces:
            await restore.piece(title, work)
        return told


class RestoreTests(SettingsCase):
    async def test_verification_comes_back_on_in_the_copied_channel(self):
        told = await self.put_back(staff={"verification": {
            "enabled": True, "method": "web", "role": str(OLD + VERIFIED), "unverified": str(OLD + WAITING),
            "panel": {"title": "Say hello"}, "posted": {"channel": str(OLD + GATE)}}})
        now = self.ops.config(self.guild)["verification"]
        self.assertEqual(told, [])
        self.assertEqual((now["enabled"], now["role"], now["unverified"]), (True, str(VERIFIED), str(WAITING)))
        self.assertEqual(now["posted"]["channel"], str(GATE))
        self.sent.assert_awaited_once()
        self.assertEqual(self.sent.await_args.kwargs["embed"].title, "Say hello")

    async def test_verification_stays_off_without_its_role(self):
        told = await self.put_back(staff={"verification": {"enabled": True, "role": str(GONE), "posted": {"channel": str(OLD + GATE)}}})
        self.assertEqual(told, ["Verification"])
        self.assertNotIn("verification", self.ops.config(self.guild))
        self.sent.assert_not_awaited()

    async def test_the_honeypot_is_armed_with_its_warning_in_the_copied_channel(self):
        with patch.object(discord.Permissions, "administrator", True, create=True):
            told = await self.put_back(honeypot={"channel": OLD + OPEN, "action": "kick"})
        record = self.bot.honeypot.settings.data["1"]
        self.assertEqual((told, record["armed"], record["channel"], record["action"]), ([], True, OPEN, "kick"))
        self.assertIsInstance(self.sent.await_args.kwargs["view"], discord.ui.LayoutView)

    async def test_features_point_at_the_copies_and_lost_ones_are_listed(self):
        told = await self.put_back(community={
            "modules": {"welcome": True}, "welcome": {"channel": OLD + GENERAL, "text": f"See <#{OLD + OPEN}>"},
            "starboard": {"channel": GONE, "count": 3}, "rewards": {"5": OLD + VERIFIED, "9": GONE},
            "eventlog": {"channel": OLD + LOGS, "channels": {"ban": OLD + LOGS, "join": GONE}}})
        cfg = self.services.config(1)
        self.assertEqual(told, ["starboard"])
        self.assertEqual(cfg["welcome"], {"channel": GENERAL, "text": f"See <#{OPEN}>"})
        self.assertEqual((cfg["rewards"], cfg["eventlog"]["channels"]), ({"5": VERIFIED}, {"ban": LOGS}))
        self.assertNotIn("starboard", cfg)

    async def test_a_limited_command_never_opens_to_everyone(self):
        await self.put_back(community={"access": {"command play": {"roles": [GONE], "channels": []}}})
        self.assertEqual(self.services.config(1)["access"]["command play"]["roles"], [GONE])

    async def test_moderation_limits_come_back_without_any_access_given(self):
        access = NS(set_limit=AsyncMock(), set_grant=AsyncMock())
        self.bot.get_cog = lambda name: access
        self.assertEqual(await self.put_back(limits={"ban": [2, 60, 5]}), [])
        access.set_limit.assert_awaited_once_with(1, "ban", (2, 60, 5))
        access.set_grant.assert_not_awaited()

    async def test_ticket_and_role_panels_are_posted_and_work(self):
        told = await self.put_back(panels=[
            {"kind": "ticket", "message": "1", "channel": OLD + OPEN, "category": OLD + STAFF, "staff": OLD + MODS,
             "title": "Open a support ticket", "text": "Ask away", "colour": 5},
            {"kind": "button", "message": "2", "channel": OLD + OPEN, "roles": [OLD + VERIFIED], "emoji": None,
             "title": "Choose", "text": f"<@&{OLD + VERIFIED}>", "colour": None},
            {"kind": "button", "message": "3", "channel": GONE, "roles": [], "title": "x", "text": "y", "colour": None}])
        panels = self.services.config(1)["panels"]
        self.assertEqual(told, ["A role panel"])
        self.assertEqual(sorted(panels), ["701", "702"])
        self.assertEqual((panels["701"]["category"], panels["701"]["staff"]), (STAFF, MODS))
        self.assertEqual(panels["702"]["roles"], [VERIFIED])
        sent = self.sent.await_args.kwargs
        self.assertIsInstance(sent["view"], Panel)
        self.assertEqual(sent["embed"].description, f"<@&{VERIFIED}>")

    async def test_protection_is_last_and_needs_its_alert_channel(self):
        saved = {"antinuke": "quarantine", "alert_channel": OLD + LOGS, "staff_roles": [OLD + MODS, GONE]}
        self.assertEqual(await self.put_back(protection=saved), [])
        self.bot.protection.change.assert_awaited_once_with(1, {"antinuke": "quarantine", "alert_channel": LOGS, "staff_roles": [MODS]})
        self.assertEqual(await self.put_back(protection={**saved, "alert_channel": GONE}), ["Protection"])
        self.bot.protection.change.assert_awaited_once()


class SaveTests(SettingsCase):
    async def test_settings_are_saved_without_anyones_id(self):
        stranger = 5 * 10 ** 17
        self.services.change(1, modules={"tickets": True}, tickets={"70": {"owner": stranger}}, persona={"by": stranger},
                             invitelinks={"channels": [GENERAL, stranger]},
                             panels={"600": {"kind": "ticket", "category": STAFF, "staff": MODS, "channel": OPEN},
                                     "601": {"kind": "ticket", "category": STAFF, "staff": MODS, "channel": GATE}})
        self.bot.protection.config.return_value = {"antinuke": "alerts", "exempt_users": [stranger], "protected_members": [stranger]}
        self.bot.honeypot.settings.patch(1, {"armed": True, "channel": OPEN, "warning": 9, "caught": 4})
        self.bot.get_cog = lambda name: None
        found = NS(embeds=[discord.Embed(title="Help", description="Press it")])

        async def fetch(channel, message_id):
            if channel.id == OPEN:
                return found
            raise discord.NotFound(NS(status=404, reason="no"), "no")

        kept = {"roles": [], "emojis": [], "categories": [{"id": STAFF}], "channels": [{"id": c} for c in (GENERAL, OPEN, GATE)]}
        with patch.object(discord.TextChannel, "fetch_message", fetch):
            saved = await ss.save(self.bot, self.guild, kept)
        self.assertNotIn(str(stranger), str(saved))
        self.assertEqual(saved["honeypot"], {"channel": OPEN})
        self.assertEqual([(panel["message"], panel["title"]) for panel in saved["panels"]], [("600", "Help")])
        self.assertEqual(saved["missed"], 1)
        self.assertEqual(saved["community"]["invitelinks"], {"channels": [GENERAL]})

    def test_an_older_panel_is_looked_for_in_likely_channels_first(self):
        rooms = [NS(id=number, name=name, last_message_id=last, position=number, permissions_for=lambda who: discord.Permissions.all())
                 for number, name, last in ((1, "chat", 90), (2, "get-support", 60), (3, "quiet", 10), (80, "newer", 99))]
        guild = NS(get_channel=lambda wanted: None, text_channels=rooms, me=None, default_role=None)
        self.assertEqual([room.name for room in ss.place_of(guild, 50, {})], ["get-support", "chat"])

    def test_the_question_says_what_is_replaced_and_what_acts(self):
        cog = ServerBackup(NS(), self.root)
        saved = {"protection": {"antinuke": "quarantine"}, "staff": {"verification": {"enabled": True}}}
        fields = {field.name: field.value for field in cog.preview(self.guild, manifest(actualic=saved), 5, {}).fields}
        text = next(value for name, value in fields.items() if "Replaces" in name)
        self.assertIn("Verification", text)
        self.assertIn("can act on people", text)
        fields = {field.name: field.value for field in cog.preview(self.guild, manifest(), 5, {}).fields}
        self.assertIn("serverbackup create", fields["Actualic's settings"])
