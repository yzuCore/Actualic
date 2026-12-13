import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from community.events import moderation_source
from core.badges import badge_labels, change_badges
from database.data_manager import prepare_intent
from database.configuration import Configuration
from utilities.utility_features import PollView


class UpdateTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_audit_attribution_is_guild_scoped(self):
        intent = prepare_intent(self.root, guild_id=1, member=2, moderator=3,
                                severity="high", action="ban", reason="Example", counters=[])
        entry = NS(reason=f"Example [Actualic:{intent.stem}]", user_id=4,
                   guild=NS(id=1, me=NS(id=4)), target=NS(id=2))
        record, reason = moderation_source(entry, self.root)
        self.assertEqual((record["moderator_id"], reason), (3, "Example"))
        entry.guild.id = 99
        self.assertEqual(moderation_source(entry, self.root), (None, "Example"))
        entry.user_id = 5
        self.assertEqual(moderation_source(entry, self.root), (None, entry.reason))

    def test_badges_persist_and_official_badges_are_reserved(self):
        change_badges(self.root, 1, "add", "developer")
        self.assertEqual(change_badges(self.root, 1, "list"), ["developer"])
        self.assertEqual(change_badges(self.root, 2, "list"), [])
        with self.assertRaises(ValueError):
            change_badges(self.root, 1, "add", "official")
        self.assertIn("Actualic Official", badge_labels([], owner=True))
        self.assertIn("Official Bot", badge_labels([], official_bot=True))
        self.assertEqual(change_badges(self.root, 1, "remove", "developer"), [])

    async def test_persistent_poll_restores_votes_and_deadline(self):
        state = Configuration(self.root / "active_polls.json")
        record = {"message": 1, "deadline": 2_000_000_000, "votes": {"21": 0}}
        ctx = NS(author=NS(id=10), poll_state=state, poll_views={})
        view = PollView(ctx, "Pick", ["A", "B"], record=record)
        interaction = NS(user=NS(id=21, bot=False), response=NS(defer=AsyncMock()),
                         edit_original_response=AsyncMock())
        await view.children[1].callback(interaction)
        restored = PollView(ctx, "Pick", ["A", "B"], record=state.data["1"])
        self.assertTrue(restored.is_persistent())
        self.assertEqual(restored.votes, {"21": 1})
        self.assertEqual(restored.deadline, record["deadline"])
        view.stop()
        restored.stop()


    def test_embed_limits_keep_original_and_total_budget(self):
        import discord
        from core.command_ui import embed_limits

        embed = discord.Embed(title="Title", description="x" * 4500)
        for _ in range(28):
            embed.add_field(name="Field", value="y" * 1200)
        bounded = embed_limits(embed)
        self.assertLessEqual(len(bounded), 6000)
        self.assertLessEqual(len(bounded.fields), 25)
        self.assertEqual(len(embed.description), 4500)
        self.assertEqual(len(embed.fields), 28)

    def test_studio_builds_both_layouts_and_blocks_unsafe_media(self):
        from core.command_ui import UsageError
        from dashboard.studio import message_payload, template

        member = NS(display_name="@everyone", guild=NS(name="Fixture", member_count=5))
        settings = template({"text": "Welcome {user} to {server} ({count})", "colour": 0})
        embed = message_payload(settings, member)["embed"]
        self.assertIn("Fixture (5)", embed.description)
        self.assertNotIn("@everyone", embed.description)
        self.assertEqual(embed.colour.value, 0)
        view = message_payload(dict(settings, layout="components"), member)["view"]
        self.assertEqual(len(view.children), 1)
        with self.assertRaises(UsageError):
            template({"text": "Hello", "thumbnail": "https://example.com/a.jpg"})


    async def test_live_player_is_guild_scoped(self):
        from aiohttp import web
        from dashboard.tools import dashboard_tools
        req = NS(query={"page": "player"}, method="GET")
        guild = NS(id=10, owner_id=1, unavailable=False)
        track = NS(source_name="soundcloud", title="Track", author="Artist", is_stream=False, duration=20000)
        player = NS(current=track, is_connected=True, position=9000, paused=False, queue=[])
        audio = NS(player_manager=NS(get=lambda gid: player if gid == 10 else None))
        bot = NS(is_ready=lambda: True, community=NS(enabled=lambda *_: True), audio=audio)
        with self.assertRaises(web.HTTPForbidden):
            await dashboard_tools(bot, req, guild, 2, None)
        response = await dashboard_tools(bot, req, guild, 1, None)
        self.assertIn('"position": 9000', response.text)

    def test_monthly_summary_ignores_other_guilds(self):
        from datetime import datetime, timezone
        from community.levels import monthly_activity
        from database.storage import _connection
        now = datetime(2026, 12, 3, tzinfo=timezone.utc)
        day = int(now.timestamp()) // 86400
        with _connection(self.root) as db:
            db.execute("CREATE TABLE activity_daily (guild, member, day, xp)")
            db.executemany("INSERT INTO activity_daily VALUES(?,?,?,?)",
                           [(1, 2, day, 50), (1, 2, day-1, 20), (2, 3, day, 500)])
        summary = monthly_activity(self.root, 1, now=now)
        self.assertEqual(summary["awards"], 7)
        self.assertEqual(summary["members"], 1)
        self.assertEqual(summary["busiest"], [day, 5])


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

    async def test_dashboard_playback_rechecks_owner_after_discord_request(self):
        from aiohttp import web
        from dashboard.tools import dashboard_tools

        guild = NS(id=10, unavailable=False, owner_id=1)

        async def fetch(_):
            guild.owner_id = 2
            return NS(id=1)

        guild.fetch_member = fetch
        request = NS(method="POST", query={"page":"player"},
                     json=AsyncMock(return_value={"op":"skip","revision":"demo"}))
        bot = NS(is_ready=lambda: True, get_guild=lambda _: guild, dashboard_playback=AsyncMock(),
                 feature_state=NS(data={}))
        with self.assertRaises(web.HTTPForbidden):
            await dashboard_tools(bot, request, guild, 1, None)
        bot.dashboard_playback.assert_not_awaited()
