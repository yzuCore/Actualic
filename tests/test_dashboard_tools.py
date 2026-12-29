import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from aiohttp import web
import discord

from dashboard.staff_api import staff_api
from security.ops_policy import config_revision
from tests.fixtures import TempFolderCase


class DashboardToolTests(TempFolderCase):
    def test_studio_builds_both_layouts_and_blocks_unsafe_media(self):
        from core.command_ui import UsageError
        from dashboard.studio import message_payload, template

        member = NS(display_name="@everyone", mention="<@7>", guild=NS(name="Fixture", member_count=5))
        settings = template({"text": "Welcome {user} to {server} ({count})", "colour": 0})
        embed = message_payload(settings, member)["embed"]
        self.assertIn("Fixture (5)", embed.description)
        self.assertNotIn("@everyone", embed.description)
        self.assertEqual(embed.colour.value, 0)
        settings.update(title="Hi {user}", text="{user} <@8>")
        embed = message_payload(settings, member, mention=True)["embed"]
        self.assertTrue(embed.description.startswith("<@7> "))
        self.assertNotIn("<@8>", embed.description)
        self.assertNotIn("<@7>", embed.title)
        view = message_payload(dict(settings, layout="components"), member)["view"]
        self.assertEqual(len(view.children), 1)
        with self.assertRaises(UsageError):
            template({"text": "Hello", "thumbnail": "https://example.com/a.jpg"})

    async def test_live_player_is_guild_scoped(self):
        from aiohttp import web
        from dashboard.tools import dashboard_tools
        req = NS(query={"page": "player"}, method="GET")
        stranger = discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Member")
        guild = NS(id=10, owner_id=1, unavailable=False, name="Fixture", get_member=lambda uid: NS(id=1) if uid == 1 else None,
                   fetch_member=AsyncMock(side_effect=stranger))
        track = NS(source_name="soundcloud", title="Track", author="Artist", is_stream=False, duration=20000)
        player = NS(current=track, is_connected=True, position=9000, paused=False, queue=[], loop=0, shuffle=False,
                    channel_id="20", fetch=lambda _: None)
        audio = NS(player_manager=NS(get=lambda gid: player if gid == 10 else None))
        bot = NS(is_ready=lambda: True, community=NS(enabled=lambda *_: True), audio=audio, get_guild=lambda _: guild)
        with self.assertRaises(web.HTTPForbidden):
            await dashboard_tools(bot, req, guild, 2, None)
        response = await dashboard_tools(bot, req, guild, 1, None)
        self.assertIn('"position": 9000', response.text)

    async def test_timeline_does_not_return_records_after_scope_revocation(self):
        from aiohttp import web
        from dashboard.tools import timeline_response

        actor = NS(id=2, allowed=True)
        guild = NS(id=10, owner_id=1, unavailable=False,
                   fetch_member=AsyncMock(return_value=NS(id=2, allowed=False)))
        ops = NS(allowed=lambda guild, member, scope: member.allowed and scope == "incidents",
                 store=NS(records=AsyncMock(return_value=[dict(kind="incident", created=1)])))
        with self.assertRaises(web.HTTPForbidden):
            await timeline_response(NS(get_guild=lambda _: guild), guild, actor, ops)
        ops.store.records.assert_awaited_once_with(10, ("incident",), limit=100)

    async def test_dashboard_playback_rechecks_owner_after_discord_request(self):
        from aiohttp import web
        from dashboard.tools import dashboard_tools

        hidden = NS(permissions_for=lambda _: NS(view_channel=False))
        guild = NS(id=10, unavailable=False, owner_id=1, get_channel=lambda _: hidden)

        async def fetch(_):
            guild.owner_id = 2
            return NS(id=1)

        guild.fetch_member = fetch
        request = NS(method="POST", query={"page":"player"},
                     json=AsyncMock(return_value={"op":"skip","revision":"demo"}))
        bot = NS(is_ready=lambda: True, get_guild=lambda _: guild, dashboard_playback=AsyncMock(),
                 feature_state=NS(data={}), audio=NS(player_manager=NS(get=lambda _: NS(is_connected=True, channel_id="20"))))
        with self.assertRaises(web.HTTPForbidden):
            await dashboard_tools(bot, request, guild, 1, None)
        bot.dashboard_playback.assert_not_awaited()


class StaffApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_stale_automation_edit_rejected(self):
        current = {"enabled": False, "rules": []}

        def apply(guild, actor, section, *, edit):
            return edit(current)

        configure = AsyncMock(side_effect=apply)
        service = NS(
            allowed=lambda *args: True,
            configure=configure,
            config=lambda *_: {"automation": current},
        )
        request = NS(
            method="POST",
            json=AsyncMock(
                return_value={
                    "action": "configure",
                    "section": "automation",
                    "value": {"enabled": True},
                    "revision": config_revision({"enabled": True, "rules": []}),
                }
            ),
        )
        with self.assertRaises(web.HTTPConflict):
            await staff_api(request, object(), object(), service)
        self.assertFalse(current["enabled"])
        request.json.return_value["revision"] = config_revision(current)
        response = await staff_api(request, object(), object(), service)
        self.assertEqual(response.status, 200)

    async def test_dashboard_rejects_malformed_json_and_unconfirmed_purge(self):
        service = NS(allowed=lambda *_: True, purge=AsyncMock())
        req = NS(method="POST", json=AsyncMock(side_effect=ValueError))
        with self.assertRaises(web.HTTPBadRequest):
            await staff_api(req, object(), object(), service)
        req.json = AsyncMock(return_value={"action": "purge", "subject": "12345"})
        with self.assertRaises(web.HTTPBadRequest):
            await staff_api(req, object(), object(), service)
        service.purge.assert_not_awaited()
