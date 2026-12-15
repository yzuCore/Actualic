import ast
from datetime import timedelta
import json
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bot as botmod
from database import data_manager as dm
from moderation import commands as mod_commands
from database.storage import load_json, save_json


def context():
    author = NS(
        id=1,
        mention="<@1>",
        avatar=None,
        default_avatar=NS(url="https://example.com/a.png"),
        top_role=10,
        guild_permissions=NS(
            administrator=True,
            ban_members=True,
            kick_members=True,
            moderate_members=True,
            manage_messages=True,
        ),
        display_avatar=NS(url="https://example.com/a.png"),
    )
    guild = NS(
        id=100,
        owner_id=99,
        me=NS(
            id=3,
            top_role=20,
            guild_permissions=NS(ban_members=True, moderate_members=True),
        ),
    )
    guild.get_member = lambda uid: author if uid == 1 else None
    return NS(
        author=author,
        bot=botmod.bot,
        guild=guild,
        channel=NS(id=200),
        send=AsyncMock(),
        clean_prefix="?",
    )


class StorageTests(unittest.TestCase):
    def test_roundtrip_and_corrupt_file_preserved(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            p = Path(tmp) / "state.json"
            save_json(p, {"test": "é"})
            self.assertEqual(load_json(p), {"test": "é"})
            p.write_text("{broken")
            with self.assertRaises(RuntimeError):
                save_json(p, {})
            self.assertEqual(p.read_text(), "{broken")

    def test_array_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            p = Path(tmp) / "state.json"
            p.write_text("[]")
            with self.assertRaises(RuntimeError):
                load_json(p)

    def test_cases_scoped_persisted_and_legacy_preserved(self):
        with (
            tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp,
            patch.object(dm, "DATA_FILE", Path(tmp) / "data.json"),
            patch.object(
                dm,
                "data",
                {
                    "user_warnings": {"8": [{"case_id": 1}]},
                    "moderator_stats": {},
                    "guild_cases": {},
                },
            ),
        ):
            dm.save_data(dm.data)  # Existing legacy record on disk.
            dm.add_case(8, "low", guild_id=100)
            dm.add_case(8, "high", guild_id=100)
            dm.add_case(8, "low", guild_id=101)
            self.assertEqual([r["case_id"] for r in dm.get_cases(100, 8)], [1, 2])
            self.assertEqual(len(dm.get_cases(101, 8)), 1)
            self.assertEqual(dm.get_cases(102, 8), [])
            dm.log_moderator_action(100, 1, "warns")
            saved = dm.load_data()
            self.assertEqual(saved["moderator_stats"]["100"]["1"]["warns"], 1)
            self.assertIn("8", saved["user_warnings"])

    def test_legacy_directory_fallback(self):
        with tempfile.TemporaryDirectory(dir=ROOT.parent) as tmp:
            root = Path(tmp)
            (root / "json").mkdir()
            (root / "json" / "data.json").write_text('{"user_warnings":{"8":[]}}')
            with patch.object(dm, "DATA_FILE", root / "data.json"):
                self.assertIn("8", dm.load_data()["user_warnings"])


class AsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_target_hierarchy(self):
        ctx = context()
        for uid, role in [(1, 1), (99, 1), (3, 1), (4, 10), (4, 30)]:
            self.assertFalse(await botmod.check_target(ctx, NS(id=uid, top_role=role)))
        self.assertTrue(await botmod.check_target(ctx, NS(id=4, top_role=2)))

    async def test_owner_may_moderate_lower_bot_role(self):
        ctx = context()
        ctx.author.id = 99
        self.assertTrue(await botmod.check_target(ctx, NS(id=4, top_role=15)))
        self.assertFalse(await botmod.check_target(ctx, NS(id=4, top_role=20)))

    async def test_admin_view_rechecks_identity_and_permissions(self):
        ctx = context()
        view = botmod.RestrictedView(ctx, permission="administrator")
        interaction = NS(user=NS(id=2), response=NS(send_message=AsyncMock()))
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user = ctx.author
        self.assertTrue(await view.interaction_check(interaction))
        ctx.author.guild_permissions.administrator = False
        self.assertFalse(await view.interaction_check(interaction))
        view.stop()

    async def test_owner_view_rechecks_owner(self):
        ctx = context()
        view = botmod.RestrictedView(ctx, owner_only=True)
        interaction = NS(user=ctx.author, response=NS(send_message=AsyncMock()))
        with patch.object(botmod.bot, "is_owner", AsyncMock(return_value=False)):
            self.assertFalse(await view.interaction_check(interaction))
        view.stop()

    async def test_dm_guard(self):
        ctx = NS(guild=None, command=NS(name="snipe", root_parent=None))
        with self.assertRaises(botmod.commands.NoPrivateMessage):
            await botmod.guild_context(ctx)
        ctx.command.name = "fm"
        self.assertTrue(await botmod.guild_context(ctx))

    async def test_empty_and_single_lastfm_tracks(self):
        with patch.object(
            botmod,
            "lastfm_request",
            AsyncMock(return_value={"recenttracks": {"track": []}}),
        ):
            self.assertIsNone(await botmod.currentfm("tester"))
        payload = {
            "recenttracks": {
                "track": {
                    "name": "song",
                    "artist": {"#text": "artist"},
                    "@attr": {"nowplaying": "true"},
                    "image": [{"#text": "https://lastfm.freetls.fastly.net/i/u/300x300/test.png", "size": "large"}],
                }
            }
        }
        with patch.object(botmod, "lastfm_request", AsyncMock(return_value=payload)):
            self.assertEqual((await botmod.currentfm("tester"))["cover"], "https://lastfm.freetls.fastly.net/i/u/300x300/test.png")

    async def test_scrobble_uses_username(self):
        request = AsyncMock(return_value={"track": {"userplaycount": "9"}})
        with patch.object(botmod, "lastfm_request", request):
            self.assertEqual(
                await botmod.get_scrobbles("tester", "artist", "song"), "9"
            )
        self.assertEqual(request.call_args.kwargs["username"], "tester")

    async def test_fm_footer_shows_artist_scrobbles(self):
        ctx = context()
        with (
            patch.dict(
                botmod.user_data,
                {"1": {"lastfm_username": "tester", "verified": True}},
                clear=True,
            ),
            patch.object(
                botmod,
                "currentfm",
                AsyncMock(
                    return_value={
                        "song": "song",
                        "artist": "artist",
                        "album": "album",
                        "url": None,
                        "cover": None,
                    }
                ),
            ),
            patch.object(
                botmod, "get_artist_scrobbles", AsyncMock(return_value=2)
            ) as scrobbles,
            patch.object(
                botmod.lastfm_features,
                "track_metadata",
                AsyncMock(return_value=(4, True)),
            ),
        ):
            await botmod.fm.callback(ctx)
            scrobbles.assert_awaited_once_with("tester", "artist")
            self.assertEqual(
                ctx.send.call_args.kwargs["embed"].footer.text,
                "2 artist scrobbles  ·  4 track scrobbles",
            )

    async def test_verifyfm_uses_authenticated_linking(self):
        ctx = context()
        with (
            patch.dict(
                botmod.user_data,
                {"1": {"lastfm_username": "tester", "verified": False}},
                clear=True,
            ),
            patch.object(
                botmod.lastfm_features, "login", new_callable=AsyncMock
            ) as login,
        ):
            await botmod.verifyfm.callback(ctx)
            login.assert_awaited_once_with(ctx, expected="tester")
            self.assertFalse(botmod.user_data["1"]["verified"])

    async def test_mute_invalid_durations_do_not_act(self):
        ctx = context()
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        for duration in [
            None,
            "0s",
            "29d",
            "1hgarbage",
            "99999999999999999999999999999999999999999999999999d",
        ]:
            await botmod.mute.callback(ctx, member, duration)
        member.timeout.assert_not_awaited()

    async def test_mute_valid_duration_and_logging(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>", timeout=AsyncMock())
        with (
            patch.object(mod_commands, "confirm_intent", return_value=(1, None)) as add,
            patch.object(mod_commands, "prepare_intent", return_value=None) as prepare,
        ):
            await botmod.mute.callback(ctx, member, "1h30m")
            member.timeout.assert_awaited_once()
            self.assertEqual(prepare.call_args.kwargs["guild_id"], 100)

    async def test_warn_logs_correct_server(self):
        ctx = context()
        member = NS(id=4, top_role=2, mention="<@4>")
        with patch.object(mod_commands, "record_action", return_value=(1, None)) as record:
            await botmod.warn.callback(ctx, member)
        self.assertEqual(record.call_args.kwargs["guild_id"], 100)
        self.assertEqual(record.call_args.kwargs["counters"], ("warns",))

    async def test_mw_requires_timeout_permission(self):
        ctx = context()
        ctx.author.guild_permissions.moderate_members = False
        member = NS(id=4, top_role=2, timeout=AsyncMock())
        await botmod.mw.callback(ctx, member, "low")
        member.timeout.assert_not_awaited()

    async def test_sticky_uses_id_and_ignores_identical_content(self):
        channel = NS(id=200, send=AsyncMock(return_value=NS(id=12)))
        msg = NS(id=10, channel=channel, author=NS(bot=True))
        sticky = {"message": "text", "message_id": 11, "guild_id": 100}
        with (
            patch.dict(botmod.sticky_service.records, {200: sticky}, clear=True),
            patch.object(botmod.sticky_service, "save", new_callable=AsyncMock) as save,
        ):
            await botmod.on_message_delete(msg)
            channel.send.assert_not_awaited()
            msg.id = 11
            await botmod.on_message_delete(msg)
            save.assert_awaited_once_with(
                100, 200, {"message": "text", "message_id": 12}
            )

    async def test_disabled_snipe_does_not_cache(self):
        ctx = context()
        msg = NS(
            id=2,
            channel=ctx.channel,
            author=NS(bot=False),
            guild=ctx.guild,
            content="private",
        )
        with (
            patch.dict(botmod.snipe_disabled, {"100": True}, clear=True),
            patch.dict(botmod.sniped_messages, {}, clear=True),
        ):
            await botmod.on_message_delete(msg)
            self.assertEqual(botmod.sniped_messages, {})

    async def test_expired_snipe_is_removed(self):
        ctx = context()
        with patch.dict(
            botmod.sniped_messages,
            {200: {"time": botmod.discord.utils.utcnow() - timedelta(hours=2)}},
            clear=True,
        ):
            await botmod.snipe.callback(ctx)
            self.assertNotIn(200, botmod.sniped_messages)

    async def test_purge_upper_bound(self):
        ctx = context()
        ctx.channel.purge = AsyncMock()
        with self.assertRaises(botmod.UsageError):
            await botmod.purge.callback(ctx, 1001)
        ctx.channel.purge.assert_not_awaited()

    async def test_purge_counts_only_messages_before_invocation(self):
        ctx = context()
        ctx.message = object()
        ctx.channel.purge = AsyncMock(return_value=[object(), object()])
        await botmod.purge.callback(ctx, 2)
        ctx.channel.purge.assert_awaited_once_with(limit=2, before=ctx.message)
        self.assertIn("Deleted 2", ctx.send.await_args.kwargs["embed"].description)

    async def test_embed_pagination_limits(self):
        ctx = context()
        embed = botmod.discord.Embed(title="Cases")
        for i in range(26):
            embed.add_field(name=str(i), value="x" * 900)
        await botmod.send_embed_pages(ctx, embed)
        self.assertEqual(
            sum(len(c.kwargs["embed"].fields) for c in ctx.send.call_args_list), 26
        )
        self.assertTrue(
            all(len(c.kwargs["embed"]) <= 6000 for c in ctx.send.call_args_list)
        )

    async def test_nuke_confirmation_consumed_before_action(self):
        ctx = context()
        ctx.author.display_name = "Owner"
        ctx.channel.mention = "<#200>"
        ctx.channel.clone = AsyncMock()
        ctx.channel.delete = AsyncMock()

        async def capture(**kwargs):
            view = kwargs.get("view")
            if view:
                self.assertIn("permanently delete its message history", kwargs["embed"].description)
                self.assertIn(ctx.channel.mention, kwargs["embed"].description)
                i = NS(
                    user=ctx.author,
                    response=NS(edit_message=AsyncMock(), send_message=AsyncMock()),
                    followup=NS(send=AsyncMock()),
                )
                with patch.object(botmod.discord, "TextChannel", type(ctx.channel)):
                    ctx.channel.permissions_for = lambda _: NS(manage_channels=True)
                    ctx.channel.position = 0
                    ctx.channel.name = "general"
                    clone = NS(edit=AsyncMock(), send=AsyncMock())
                    ctx.channel.clone.return_value = clone
                    await view.children[0].callback(i)
                    await view.children[0].callback(i)
            return NS(edit=AsyncMock())

        ctx.send = AsyncMock(side_effect=capture)
        await botmod.nuke.callback(ctx)
        ctx.channel.clone.assert_awaited_once()
        ctx.channel.delete.assert_awaited_once()


class StaticTests(unittest.IsolatedAsyncioTestCase):
    async def test_registered_commands_preserved_and_eval_hidden(self):
        original = Path(__file__).parent / "original_command_names.json"
        names = json.loads(original.read_text(encoding="utf-8"))
        had_cog = botmod.bot.get_cog("Community") is not None
        if not had_cog:
            await botmod.bot.add_cog(botmod.CommunityCommands())
        try:
            self.assertEqual(
                [name for name in names if botmod.bot.get_command(name) is None], []
            )
        finally:
            if not had_cog:
                await botmod.bot.remove_cog("Community")
        self.assertGreaterEqual(len(botmod.bot.commands), 39)
        self.assertTrue(botmod.bot.get_command("eval").hidden)
        self.assertEqual(
            {cmd.name for cmd in botmod.bot.tree.get_commands()},
            {"enable_snipe", "disable_snipe", "fm", "fmlogin", "fmartist", "fmalbum", "fmreport"},
        )

    def test_no_unsafe_execution_or_antinuke_handlers(self):
        tree = ast.parse((ROOT / "bot.py").read_text(encoding="utf-8"))
        self.assertFalse(
            any(
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id in {"eval", "exec", "compile", "__import__"}
                for n in ast.walk(tree)
            )
        )
        events = [
            n.name
            for n in tree.body
            if isinstance(n, ast.AsyncFunctionDef) and n.name.startswith("on_")
        ]
        self.assertEqual(
            set(events),
            {"on_ready", "on_message", "on_message_delete", "on_command_error"},
        )

    def test_all_case_calls_have_guild(self):
        for filename in ("bot.py", "moderation/commands.py"):
            tree = ast.parse((ROOT / filename).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id in {"add_case", "record_action"}
                ):
                    self.assertIn("guild_id", {kw.arg for kw in node.keywords})


if __name__ == "__main__":
    unittest.main(verbosity=2)
