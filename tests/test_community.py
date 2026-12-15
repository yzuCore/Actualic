import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

from community import levels, panels, events, starboard
from community.settings import Community, validate, render
from community.music import identifier, search_player_type, Voice
from community.roles import safe_role
from core.command_ui import UsageError
from database.storage import _connection
from tests.support import Guild


class CommunityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent.parent)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.svc = Community(self.root)
        self.guild = Guild()
        self.bot = commands.Bot(command_prefix="?", intents=discord.Intents.all())
        self.bot.community = self.svc
        self.svc.bot = self.bot
        self.addAsyncCleanup(self.bot.close)

    def test_settings_restart_and_guild_isolation(self):
        self.svc.change(100, prefix="!", modules={"welcome": True})
        other = Community(self.root)
        bot = NS(user=NS(id=55))
        msg = lambda id: NS(guild=NS(id=id))
        self.assertEqual(other.prefixes(bot, msg(100)), ["<@55> ", "<@!55> ", "!"])
        self.assertEqual(other.prefixes(bot, msg(101))[-1], "?")
        self.assertFalse(other.enabled(101, "welcome"))

    def test_template_substitution_is_literal(self):
        member = NS(display_name="{level}", guild=NS(name="Here", member_count=12))
        self.assertEqual(
            render(validate("{user} in {server}"), member), "{level} in Here"
        )
        with self.assertRaises(UsageError):
            validate("{user.__class__}")

    async def test_xp_cooldown_and_scope(self):
        levels.install(self.bot, self.root)
        for guild in [100, 101]:
            self.svc.change(guild, modules={"levels": True})
            message = NS(
                guild=NS(id=guild), author=NS(id=7, bot=False), content="hello"
            )
            await self.bot.award_xp(message)
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(
                db.execute("SELECT guild,xp FROM activity ORDER BY guild").fetchall(),
                [(100, 10), (101, 10)],
            )

    def test_starboard_rejects_hidden_channels_and_private_overrides(self):
        channel = Mock(spec=discord.TextChannel)
        channel.guild = self.guild
        channel.is_nsfw.return_value = False
        channel.permissions_for.return_value = discord.Permissions(
            view_channel=True, read_message_history=True
        )
        channel.overwrites = {}
        self.assertTrue(starboard.public_source(channel))
        channel.overwrites = {
            123: discord.PermissionOverwrite(read_message_history=False)
        }
        self.assertFalse(starboard.public_source(channel))
        channel.overwrites = {}
        channel.permissions_for.return_value = discord.Permissions.none()
        self.assertFalse(starboard.public_source(channel))

    async def test_starboard_duplicate_events_send_once(self):
        events.install(self.bot)
        guild = self.guild
        source = guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda member: discord.Permissions.all()
        dest = guild.channel()
        dest.send = AsyncMock(return_value=NS(id=111))
        source.fetch_message = AsyncMock(
            return_value=NS(
                content="hello",
                author=NS(display_name="M"),
                attachments=[],
                jump_url="https://discord.com",
                reactions=[NS(emoji="⭐", count=3)],
            )
        )
        self.svc.change(
            guild.id,
            modules={"starboard": True},
            starboard=dict(channel=dest.id, count=3, emoji="⭐"),
        )
        self.bot.get_guild = lambda gid: guild
        callback = self.bot.extra_events["on_raw_reaction_add"][0]
        payload = NS(guild_id=guild.id, emoji="⭐", message_id=99, channel_id=source.id)
        await callback(payload)
        await callback(payload)
        dest.send.assert_awaited_once()
        self.assertEqual(
            Community(self.root).config(guild.id)["stars"]["99"]["post"], 111
        )

    async def test_cancelled_starboard_send_is_not_republished_when_history_is_empty(
        self,
    ):
        import asyncio

        events.install(self.bot)
        guild = self.guild
        source = guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        dest = guild.channel()
        self.bot._connection._guilds[guild.id] = guild
        self.bot._connection.user = NS(id=999)
        guild.unavailable = False
        self.svc.change(
            guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "count": 1, "emoji": "⭐"},
        )
        source.fetch_message = AsyncMock(
            return_value=NS(
                reactions=[NS(emoji="⭐", count=2)],
                content="fixture",
                attachments=[],
                jump_url="https://example.invalid",
                author=NS(display_name="fixture"),
            )
        )
        dest.send = AsyncMock(side_effect=asyncio.CancelledError)
        packet = NS(guild_id=guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        with patch("community.starboard.time", return_value=1000):
            with self.assertRaises(asyncio.CancelledError):
                await self.bot.extra_events["on_raw_reaction_add"][0](packet)
        self.assertTrue(self.svc.config(guild.id)["stars"]["42"]["dispatched"])

        async def history(**kwargs):
            self.assertEqual(kwargs["limit"], 100)
            if False:
                yield None

        dest.history = history
        with patch("community.starboard.time", return_value=2000):
            await self.bot.starboard_retries()
            await self.bot.extra_events["on_raw_reaction_add"][0](packet)
        self.assertTrue(self.svc.config(guild.id)["stars"]["42"]["needs_review"])
        dest.send.assert_awaited_once()

    async def test_starboard_rechecks_visibility_after_reservation(self):
        events.install(self.bot)
        source, dest = self.guild.channel(), self.guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        source.fetch_message.return_value = NS(
            content="hello",
            author=NS(display_name="member"),
            attachments=[],
            jump_url="https://discord.com",
            reactions=[NS(emoji="⭐", count=3)],
        )
        self.svc.change(
            self.guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "count": 3, "emoji": "⭐"},
        )
        self.bot.get_guild = lambda _: self.guild
        original = self.svc.change_entries

        async def reserve(*args, **kwargs):
            await original(*args, **kwargs)
            if kwargs.get("set_values"):
                source.permissions_for = lambda _: discord.Permissions.none()

        self.svc.change_entries = reserve
        await self.bot.extra_events["on_raw_reaction_add"][0](
            NS(guild_id=self.guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        )
        dest.send.assert_not_awaited()
        self.assertFalse(self.svc.config(self.guild.id).get("stars"))

    async def test_starboard_retraction_continues_and_retries_failed_posts(self):
        events.install(self.bot)
        source, dest = self.guild.channel(), self.guild.channel()
        forbidden = discord.Forbidden(NS(status=403, reason="Forbidden"), "Denied")
        first, second = AsyncMock(side_effect=forbidden), AsyncMock()
        dest.get_partial_message.side_effect = lambda mid: NS(
            delete={90: first, 91: second}[mid]
        )
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.none()
        self.svc.change(
            self.guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": 90},
                "43": {"source": source.id, "dest": dest.id, "post": 91},
            },
        )
        first_event = self.bot.extra_events["on_guild_channel_update"][0]
        await first_event(None, source)
        second.assert_awaited_once()
        remaining = self.svc.config(self.guild.id)["stars"]
        self.assertEqual(set(remaining), {"42"})
        self.assertTrue(remaining["42"]["retract"])
        first.side_effect = None
        self.guild.unavailable = False
        self.bot._connection._guilds[self.guild.id] = self.guild
        await self.bot.starboard_retries()
        self.assertFalse(self.svc.config(self.guild.id)["stars"])

    async def test_starboard_resumes_bounded_retraction_after_reconnect(self):
        events.install(self.bot)
        guild = self.guild
        source, dest = guild.channel(), guild.channel()
        source.permissions_for = lambda _: discord.Permissions.none()
        self.bot._connection.user = NS(id=999)
        self.svc.change(
            guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40},
            },
        )
        delete = AsyncMock()
        horizons = []

        async def history(*, limit, after, before, oldest_first):
            self.assertEqual(limit, 100)
            self.assertTrue(oldest_first)
            horizons.append(before.id)
            if after.id == 40:
                for mid in range(41, 141):
                    yield NS(id=mid, author=NS(id=111), embeds=[])
            else:
                self.assertEqual(after.id, 140)
                yield NS(
                    id=141,
                    author=NS(id=999),
                    delete=delete,
                    embeds=[
                        discord.Embed().set_footer(text="Actualic star · 42"),
                    ],
                )

        dest.history = history
        await self.bot.extra_events["on_guild_channel_update"][0](None, source)
        stored = Community(self.root).config(guild.id)["stars"]["42"]
        self.assertEqual(stored["scan_after"], 140)
        self.assertTrue(stored["retract"])
        guild.unavailable = False
        self.bot._connection._guilds[guild.id] = guild
        await self.bot.starboard_retries()
        delete.assert_awaited_once()
        self.assertFalse(self.svc.config(guild.id)["stars"])
        self.assertEqual(horizons, [horizons[0]] * 2)

    async def test_publication_worker_recovers_without_another_reaction(self):
        events.install(self.bot)
        guild = self.guild
        source, dest = guild.channel(), guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        self.bot._connection.user = NS(id=999)
        guild.unavailable = False
        self.bot._connection._guilds[guild.id] = guild
        self.svc.change(
            guild.id,
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40},
            },
        )

        async def history(**kwargs):
            self.assertEqual(kwargs["limit"], 100)
            yield NS(
                id=91,
                author=NS(id=999),
                embeds=[
                    discord.Embed().set_footer(text="Actualic star · 42"),
                ],
            )

        dest.history = history
        await self.bot.starboard_retries()
        self.assertEqual(self.svc.config(guild.id)["stars"]["42"]["post"], 91)
        dest.send.assert_not_awaited()

    async def test_persistent_panel_wrong_message_and_guild(self):
        self.svc.change(100, panels={"10": {"kind": "ticket", "staff": 5}})
        view = panels.Panel(self.svc, "ticket")
        self.assertTrue(view.is_persistent())
        for gid, mid in [(101, 10), (100, 11)]:
            interaction = NS(guild=NS(id=gid), message=NS(id=mid), response=AsyncMock())
            await view.open_ticket(interaction)
            interaction.response.send_message.assert_awaited_once()

    def test_protection_exempt_role_not_assignable(self):
        self.bot.protection = NS(
            config=lambda g: dict(exempt_roles=[10], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: {10},
            quarantine=NS(state=NS(data={})),
        )
        self.assertFalse(safe_role(self.guild, self.guild.mod, self.svc))

    def test_artist_matching_and_choices(self):
        from community.music import rank_tracks

        a = NS(source_name="soundcloud", title="Stay", author="Rihanna")
        b = NS(source_name="soundcloud", title="Stay", author="Other")
        self.assertIs(rank_tracks("Stay by Rihanna", [b, a]), a)
        self.assertEqual(rank_tracks("Stay", [b, a]), [b, a])
        with self.assertRaises(UsageError):
            rank_tracks("Stay by Rihanna", [b])

    def test_music_search_distinguishes_title_by_from_artist_separator(self):
        from community import music

        title = NS(
            source_name="soundcloud",
            title="Stand by Me",
            author="Ben E. King",
            uri="original",
        )
        cover = NS(
            source_name="soundcloud",
            title="Stand by Me",
            author="Other Artist",
            uri="cover",
        )
        self.assertIs(music.rank_tracks("Stand by Me", [title]), title)
        self.assertIs(
            music.rank_tracks("Stand by Me by Ben E King", [cover, title]), title
        )

    def test_playlist_cannot_overwrite_a_saved_queue(self):
        from community.music_library import save_queue, playlist_name
        from database.storage import get_record

        path = self.root / "music_library.json"
        save_queue(path, 1, "mix", [["track", "Title"]])
        with self.assertRaisesRegex(UsageError, "already exists"):
            save_queue(path, 1, "mix", [["new", "Replacement"]])
        self.assertEqual(get_record(path, 1)["queues"]["mix"], [["track", "Title"]])
        with self.assertRaisesRegex(UsageError, "reserved"):
            playlist_name("Favourites")

    def test_music_equivalent_source_fallback(self):
        from community.music import rank_tracks

        yt = NS(
            title="Stay (Official Video)",
            author="RihannaVEVO",
            source_name="youtube",
            uri="yt",
            extra={},
        )
        sc = NS(
            title="Stay", author="Rihanna", source_name="soundcloud", uri="sc", extra={}
        )
        best = rank_tracks("Stay", [yt, sc])
        self.assertIs(best, sc)
        self.assertFalse(best.extra.get("alternatives"))
        with self.assertRaises(UsageError):
            rank_tracks("Stay", [yt])

    async def test_music_search_handles_filtered_empty_and_failed_results(self):
        # Phase 5: the SoundCloud plugin now drops unsupported (encrypted-only)
        # results, so searches can return fewer tracks or none at all.
        from community.music import select_track
        from core.command_input import ServiceError

        def client(*results):
            return NS(get_tracks=AsyncMock(side_effect=list(results)))

        def result(*tracks, error=None):
            return NS(tracks=list(tracks), error=error)

        def track(title, author):
            return NS(source_name="soundcloud", title=title, author=author, uri=title, extra={})

        survivor = track("Ocean Eyes", "Billie Eilish")
        mixed = client(result(survivor))
        self.assertIs(await select_track(mixed, "Ocean Eyes by Billie Eilish"), survivor)
        mixed.get_tracks.assert_awaited_once_with("scsearch:Ocean Eyes by Billie Eilish")

        for query in ("Anti-Hero by Taylor Swift", "Anti-Hero"):
            with self.subTest(query=query), self.assertRaisesRegex(UsageError, "No close match"):
                await select_track(client(result(), result()), query)

        fallback = client(result(), result(track("Anti-Hero", "Taylor Swift")))
        self.assertEqual((await select_track(fallback, "Anti-Hero by Taylor Swift")).title, "Anti-Hero")
        self.assertEqual(fallback.get_tracks.await_args.args, ("scsearch:Anti-Hero",))

        failed = NS(message="Something went wrong", cause="Did not detect any supported formats")
        with self.assertRaisesRegex(ServiceError, "no audio format this player supports"):
            await select_track(client(result(error=failed)), "Ocean Eyes")

    def test_music_limits_identifiers(self):
        self.assertEqual(identifier("song by artist"), "scsearch:song by artist")
        with self.assertRaises(UsageError):
            identifier("https://youtu.be/xyz")
        for url in (
            "file:///C:/secret",
            "http://localhost/test",
            "https://youtu.be@example.org/t",
        ):
            with self.assertRaises(UsageError):
                identifier(url)

    async def test_voice_join_requests_deaf_only(self):
        guild = NS(change_voice_state=AsyncMock())
        voice = Voice(NS(), NS(guild=guild))
        voice.connected.set()
        await voice.connect(timeout=1, reconnect=True)
        guild.change_voice_state.assert_awaited_once_with(
            channel=voice.channel, self_deaf=True, self_mute=False
        )

    async def test_greeting_delivery_uses_local_channel_and_module_flag(self):
        channel = Mock(spec=discord.TextChannel)
        channel.send = AsyncMock()
        self.guild.get_channel = lambda cid: channel if cid == 123 else None
        self.guild.member_count = 3
        member = NS(guild=self.guild, display_name="Visitor")
        self.svc.change(
            self.guild.id, welcome=dict(channel=123, style="embed", text="Hello {user}")
        )
        await self.svc.greeting(member, "welcome")
        channel.send.assert_not_awaited()
        self.svc.change(self.guild.id, modules={"welcome": True})
        await self.svc.greeting(member, "welcome")
        self.assertEqual(
            channel.send.await_args.kwargs["embed"].description, "Hello Visitor"
        )

    async def test_format_changes_success_and_keeps_error(self):
        from core.command_ui import ActualicContext
        from unittest.mock import patch

        ctx = object.__new__(ActualicContext)
        self.guild.member_count = 3
        ctx.bot = self.bot
        ctx.message = NS(
            author=self.guild.members[1], guild=self.guild, channel=self.guild.channel()
        )
        ctx.command = NS(name="roll", qualified_name="roll", extras={})
        self.svc.change(
            self.guild.id,
            modules={"responses": True},
            responses={
                "roll": {"text": "Rolled {result}", "style": "text", "reaction": "⭐"}
            },
        )
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await ctx.send(embed=discord.Embed(title="Dice roll", description="2d6"))
            self.assertEqual(send.await_args.args[0], "Rolled 2d6")
            send.return_value.add_reaction.assert_awaited_once_with("⭐")
            await ctx.send(embed=discord.Embed(title="Invalid dice"))
            self.assertEqual(send.await_args.kwargs["embed"].title, "Invalid dice")

    async def test_ticket_lifecycle_and_restart(self):
        panels.install(self.bot)
        guild = self.guild
        category = guild.channel(category=True)
        member = guild.members[5]
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        self.svc.change(
            guild.id,
            modules={"tickets": True},
            panels={
                "15": {
                    "kind": "ticket",
                    "category": category.id,
                    "staff": guild.admin.id,
                }
            },
        )
        interaction = NS(
            guild=guild,
            user=member,
            message=NS(id=15),
            response=AsyncMock(),
            followup=AsyncMock(),
        )
        panel = panels.Panel(self.svc, "ticket")
        await panel.open_ticket(interaction)
        room = guild.channels[-1]
        self.assertFalse(room.overwrites_for(guild.default_role).view_channel)
        self.assertTrue(room.overwrites_for(member).view_channel)
        await panel.open_ticket(interaction)
        guild.create_text_channel.assert_awaited_once()
        # Construct a new service from disk, then register the published message.
        fresh = Community(self.root)
        restarted = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        restarted.community = fresh
        self.addAsyncCleanup(restarted.close)
        panels.install(restarted)
        restarted.add_view = Mock()
        await restarted.extra_events["on_guild_available"][0](guild)
        self.assertEqual(restarted.add_view.call_args.kwargs["message_id"], 15)
        command = restarted.get_command("ticket").callback
        ctx = NS(guild=guild, channel=room, author=member, send=AsyncMock())
        with self.assertRaises(commands.CheckFailure):
            await command(ctx, "transcript")
        ctx.author = guild.members[1]
        await command(ctx, "claim")
        self.assertEqual(fresh.config(guild.id)["tickets"][str(room.id)]["claimed"], 1)

        async def history(**kwargs):
            from datetime import datetime, timezone

            yield NS(
                created_at=datetime.now(timezone.utc),
                author=member,
                clean_content="ticket fixture",
            )

        room.history = history
        await command(ctx, "transcript")
        transcript = ctx.author.send.await_args.kwargs["file"]
        self.assertIn(b"ticket fixture", transcript.fp.read())
        transcript.close()
        await command(ctx, "close")
        self.assertIs(room.overwrites_for(member).view_channel, False)
        self.assertTrue(
            Community(self.root).config(guild.id)["tickets"][str(room.id)]["closed"]
        )

    async def test_ticket_bulk_access_requires_admin_and_persists_reviewed_grants(self):
        panels.install(self.bot)
        guild = self.guild
        guest, opener = guild.members[4], guild.members[5]
        room = guild.channel(
            overwrites={
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.mod: discord.PermissionOverwrite(view_channel=True),
                guest: discord.PermissionOverwrite(
                    view_channel=True, attach_files=False
                ),
                opener: discord.PermissionOverwrite(view_channel=True),
            }
        )
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        record = {
            "user": opener.id,
            "staff": guild.mod.id,
            "closed": False,
            "claimed": None,
        }
        self.svc.change(
            guild.id, modules={"tickets": True}, tickets={str(room.id): record}
        )
        callback = self.bot.get_command("ticket").callback
        ctx = NS(guild=guild, channel=room, author=guild.members[1], send=AsyncMock())
        await callback(ctx, "close")
        await callback(ctx, "reopen")
        self.assertFalse(room.overwrites[opener].view_channel)
        self.assertFalse(room.overwrites[guest].view_channel)
        ctx.author = guest
        with self.assertRaises(commands.MissingPermissions):
            await callback(ctx, "access", opener, guest)
        ctx.author = guild.members[1]
        ctx.clean_prefix = "."
        await callback(ctx, "access")
        review = ctx.author.send.await_args.kwargs["embed"]
        self.assertIn(opener.display_name, review.description)
        self.assertIn(".ticket access", review.fields[0].value)
        await callback(ctx, "access", opener, guest)
        self.assertTrue(room.overwrites[opener].view_channel)
        self.assertTrue(room.overwrites[guest].view_channel)
        self.assertFalse(room.overwrites[guest].attach_files)
        self.assertEqual(
            self.svc.config(guild.id)["tickets"][str(room.id)]["suspended_view"], []
        )

    async def test_cosmetic_roles_from_all_three_panel_types(self):
        panels.install(self.bot)
        guild = self.guild
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        self.bot.protection = NS(
            config=lambda _: {"exempt_roles": [], "staff_roles": []},
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.bot.get_guild = lambda gid: guild if gid == guild.id else None
        member = guild.members[5]
        member.roles = [guild.default_role]
        member.add_roles = AsyncMock()
        member.remove_roles = AsyncMock()
        self.svc.change(
            guild.id,
            modules={"reactionroles": True},
            panels={
                str(mid): dict(kind=kind, roles=[role.id], emoji="⭐")
                for mid, kind in enumerate(("button", "dropdown", "reaction"), 1)
            },
        )
        for mid, kind in enumerate(("button", "dropdown"), 1):
            panel = panels.Panel(self.svc, kind, [role])
            self.assertTrue(panel.is_persistent())
            interaction = NS(
                guild=guild,
                user=member,
                message=NS(id=mid),
                response=AsyncMock(),
                followup=AsyncMock(),
            )
            control = panel.children[0]
            if kind == "dropdown":
                control._values = [str(role.id)]
            await control.callback(interaction)
        payload = NS(guild_id=guild.id, user_id=member.id, message_id=3, emoji="⭐")
        await self.bot.extra_events["on_raw_reaction_add"][0](payload)
        await self.bot.extra_events["on_raw_reaction_remove"][0](payload)
        self.assertEqual(member.add_roles.await_count, 3)
        member.remove_roles.assert_awaited_once()
        role.permissions.manage_roles = True
        await self.bot.extra_events["on_raw_reaction_add"][0](payload)
        self.assertEqual(member.add_roles.await_count, 3)

    async def test_log_toggle_and_destination_visibility(self):
        events.install(self.bot)
        guild = self.guild
        dest = guild.channel()
        dest.permissions_for = lambda role: discord.Permissions.none()
        self.svc.change(
            guild.id,
            modules={"logging": True},
            eventlog={"channel": dest.id, "events": ["edit"]},
        )
        await self.bot.community_log(guild, "ban", "not selected")
        dest.send.assert_not_awaited()
        await self.bot.community_log(guild, "edit", "metadata")
        self.assertEqual(dest.send.await_args.kwargs["embed"].description, "metadata")
        dest.permissions_for = lambda role: discord.Permissions.all()
        await self.bot.community_log(guild, "edit", "public destination")
        dest.send.assert_awaited_once()

    def test_music_module_imports_safe_helper(self):
        # Regression: mixtape suggest/show/recap raised NameError on safe().
        from community import music
        from core.command_ui import safe

        self.assertIs(music.safe, safe)

    async def test_music_idle_sweep_continues_after_one_session_fails(self):
        # Regression: one broken voice session stopped the sweep for every server.
        from community import music

        music.install(self.bot)
        self.bot.audio = Mock()
        self.bot.audio.player_manager.get.return_value = None
        broken = Mock(spec=Voice)
        type(broken).channel = property(Mock(side_effect=RuntimeError("stale")))
        healthy = Mock(spec=Voice)
        healthy.channel = Mock(spec=discord.VoiceChannel)
        healthy.channel.guild = self.guild
        healthy.channel.members = []
        healthy.inactive = None
        healthy.disconnect = AsyncMock()
        with (
            patch.object(type(self.bot), "voice_clients", new=[broken, healthy]),
            self.assertLogs("community.music", "ERROR"),
        ):
            await self.bot.music_sweep()
        # Music is disabled for this guild, so the healthy session is released.
        healthy.disconnect.assert_awaited_once_with(force=True)

    async def test_music_commands_and_idle_disconnect(self):
        from community import music
        from unittest.mock import patch

        music.install(self.bot)
        self.svc.change(self.guild.id, modules={"music": True})
        channel = Mock(spec=discord.VoiceChannel)
        channel.guild = self.guild
        channel.members = []
        vc = Mock(spec=Voice)
        vc.channel = channel
        vc.inactive = None
        vc.disconnect = AsyncMock()
        self.guild.voice_client = vc
        player = Mock()
        player.queue = []
        player.current = None
        player._next = None
        player.is_playing = False
        player.loop = 1
        player.play = AsyncMock()
        player.skip = AsyncMock()
        player.set_pause = AsyncMock()
        audio = self.bot.audio = Mock()
        audio.node_manager.available_nodes = [object()]
        audio.get_tracks = AsyncMock(
            return_value=NS(
                tracks=[NS(source_name="soundcloud", title="Song", author="Artist")]
            )
        )
        audio.player_manager.create.return_value = player
        audio.player_manager.get.return_value = player
        command = self.bot.get_command("music").callback
        ctx = NS(
            guild=self.guild,
            author=NS(voice=NS(channel=channel), id=10),
            send=AsyncMock(),
        )
        self.guild.get_member = lambda uid: ctx.author if uid == ctx.author.id else None
        await command(ctx, "play", query="artist song")
        self.assertEqual(
            [c.args[0] for c in audio.get_tracks.await_args_list],
            ["scsearch:artist song"],
        )
        player.play.assert_awaited_once()
        player._next = object()
        await command(ctx, "play", query="song by artist")
        player.play.assert_awaited_once()
        player._next = None
        for action in ("queue", "pause", "resume", "skip"):
            await command(ctx, action)
        player.skip.assert_awaited_once()
        self.assertEqual(player.set_pause.await_count, 2)
        await command(ctx, "loop", query="queue")
        player.set_loop.assert_called_with(2)
        with (
            patch.object(type(self.bot), "voice_clients", new=[vc]),
            patch("community.music.time.monotonic", return_value=500),
        ):
            vc.inactive = 100
            await self.bot.music_sweep()
        vc.disconnect.assert_awaited_once()
        tracks = [
            NS(source_name="soundcloud", title="Song", author="Artist", uri="first"),
            NS(source_name="soundcloud", title="Song", author="Cover", uri="second"),
        ]
        audio.get_tracks.return_value = NS(tracks=tracks)
        async def disable_while_choosing(*args, **kwargs):
            self.svc.change(self.guild.id, modules={"music": False})
            picker = kwargs["view"]
            picker.track = tracks[0]
            picker.stop()
            return NS(edit=AsyncMock())

        ctx.send = disable_while_choosing
        with self.assertRaisesRegex(UsageError, "Music must be enabled"):
            await command(ctx, "play", query="song")
        player.play.assert_awaited_once()
        ctx.author.voice.channel = Mock(spec=discord.VoiceChannel)
        with self.assertRaises(UsageError):
            await command(ctx, "disconnect")

    async def test_starboard_cleans_up_when_source_becomes_private(self):
        events.install(self.bot)
        guild = self.guild
        src = guild.channel()
        src.is_nsfw.return_value = False
        src.permissions_for = lambda role: discord.Permissions.none()
        src.overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False)
        }
        dest = guild.channel()
        post = NS(delete=AsyncMock())
        dest.get_partial_message.return_value = post
        self.svc.change(
            guild.id, stars={"42": dict(source=src.id, dest=dest.id, post=99)}
        )
        await self.bot.extra_events["on_guild_channel_update"][0](None, src)
        post.delete.assert_awaited_once()
        self.assertFalse(self.svc.config(guild.id)["stars"])

    async def test_real_lavalink_client_voice_handoff(self):
        # Optional backend dependency. No sockets, Discord credentials or media sources.
        try:
            import lavalink
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        channel = guild.channel()
        node = Mock()
        node.update_player = AsyncMock()
        player = search_player_type(lavalink)(guild.id, node)
        audio = object.__new__(lavalink.Client)
        audio._user_id = guild.me.id
        audio.player_manager = Mock()
        audio.player_manager.get.return_value = player
        vc = Voice(NS(audio=audio), channel)
        await vc.on_voice_state_update(
            dict(
                guild_id=str(guild.id),
                user_id=str(guild.me.id),
                session_id="fixture",
                channel_id=str(channel.id),
            )
        )
        await vc.on_voice_server_update(
            dict(guild_id=str(guild.id), endpoint=None, token="fixture")
        )
        self.assertFalse(vc.connected.is_set())
        await vc.on_voice_server_update(
            dict(guild_id=str(guild.id), endpoint="voice.invalid", token="fixture")
        )
        self.assertTrue(vc.connected.is_set())
        node.update_player.assert_awaited_once()
        self.assertEqual(
            node.update_player.await_args.kwargs["voice_state"]["channelId"],
            str(channel.id),
        )
        other = guild.channel()
        state = dict(guild_id=str(guild.id), user_id=str(guild.me.id), session_id="fixture",
                     channel_id=str(other.id))
        await vc.on_voice_state_update(state)
        self.assertEqual(node.update_player.await_count, 2)
        self.assertEqual(node.update_player.await_args.kwargs["voice_state"]["channelId"], str(other.id))
        await vc.on_voice_state_update(state)
        self.assertEqual(node.update_player.await_count, 2)

    async def test_voice_release_keeps_local_disconnect_when_lavalink_is_unavailable(self):
        try:
            from lavalink.errors import ClientError
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        destroy = AsyncMock(side_effect=ClientError("node unavailable"))
        vc = Voice(NS(audio=NS(player_manager=NS(destroy=destroy))), guild.channel())
        guild.voice_client = vc
        vc.cleanup = Mock()
        with self.assertLogs("community.music", level="WARNING"):
            await vc.release()
        vc.cleanup.assert_called_once_with()
        destroy.assert_awaited_once_with(guild.id)

    async def test_discord_voice_leave_releases_the_protocol_after_forwarding_fails(self):
        try:
            from lavalink.errors import ClientError
        except ImportError:
            self.skipTest("Optional Lavalink client not installed")
        guild = self.guild
        audio = NS(voice_update_handler=AsyncMock(side_effect=ClientError("node unavailable")),
                   player_manager=NS(destroy=AsyncMock()))
        vc = Voice(NS(audio=audio), guild.channel())
        guild.voice_client = vc
        vc.cleanup = Mock()
        vc.connected.set()
        with self.assertLogs("community.music", level="WARNING"):
            await vc.on_voice_state_update({"channel_id": None})
        self.assertFalse(vc.connected.is_set())
        vc.cleanup.assert_called_once_with()
        audio.player_manager.destroy.assert_awaited_once_with(guild.id)

    async def test_level_reward_and_configured_cooldown(self):
        from unittest.mock import patch

        levels.install(self.bot, self.root)
        guild = self.guild
        guild.member_count = 7
        user = guild.members[5]
        user.add_roles = AsyncMock(
            side_effect=[
                discord.HTTPException(NS(status=503, reason="Unavailable"), ""),
                None,
            ]
        )
        user.roles = [guild.default_role]
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        guild.me.guild_permissions.manage_roles = True
        self.bot.protection = NS(
            config=lambda gid: dict(exempt_roles=[], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.svc.change(
            guild.id,
            modules={"levels": True},
            rewards={"1": role.id},
            xp_cooldown=20,
            level_message="{user}: level {level}",
        )
        message = NS(
            guild=guild, author=user, content="activity", channel=NS(send=AsyncMock())
        )
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES (?,?,90,100)", (guild.id, user.id))
        with patch("community.levels.time.time", return_value=119):
            await self.bot.award_xp(message)
        message.channel.send.assert_not_awaited()
        with patch("community.levels.time.time", return_value=120):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertIn("level 1", message.channel.send.await_args.args[0])
        with _connection(self.root) as db:
            self.assertEqual(
                db.execute("SELECT level FROM pending_level_rewards").fetchall(),
                [(1,)],
            )
        restarted = commands.Bot(command_prefix="?", intents=discord.Intents.none())
        restarted.community = self.svc
        restarted.protection = self.bot.protection
        levels.install(restarted, self.root)
        with patch("community.levels.time.time", return_value=140):
            await restarted.award_xp(message)
        await restarted.close()
        self.assertEqual(user.add_roles.await_count, 2)
        message.channel.send.assert_awaited_once()

    def level_fixture(self, *, xp=90):
        levels.install(self.bot, self.root)
        guild, user = self.guild, self.guild.members[5]
        guild.member_count = 7
        user.roles = [guild.default_role]
        user.add_roles = AsyncMock()
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        guild.me.guild_permissions.manage_roles = True
        self.bot.protection = NS(
            config=lambda gid: dict(exempt_roles=[], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.svc.change(guild.id, modules={"levels": True}, rewards={"1": role.id}, xp_cooldown=20)
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES (?,?,?,100)", (guild.id, user.id, xp))
        message = NS(guild=guild, author=user, content="activity", channel=NS(send=AsyncMock()))
        return guild, user, role, message

    def pending_rewards(self):
        with _connection(self.root) as db:
            return db.execute(
                """SELECT reward.level, attempt.attempted FROM pending_level_rewards AS reward
                   LEFT JOIN level_reward_attempts AS attempt USING(guild,member,level)"""
            ).fetchall()

    async def test_xp_cooldown_does_not_wait_for_the_write_lock(self):
        # Regression: every message inside the cooldown took SQLite's write lock
        # and waited behind other writers for up to the busy timeout.
        import sqlite3
        from contextlib import closing
        from time import perf_counter
        from database.storage import DATABASE

        _, _, _, message = self.level_fixture(xp=10)
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        with closing(sqlite3.connect(self.root / DATABASE)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            started = perf_counter()
            with patch("community.levels.time.time", return_value=210):
                await self.bot.award_xp(message)
            self.assertLess(perf_counter() - started, 1)
            writer.rollback()
        with patch("community.levels.time.time", return_value=220):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT xp FROM activity").fetchone(), (30,))

    async def test_xp_reset_takes_effect_inside_the_old_cooldown(self):
        # Regression (review): an in-memory cooldown outlived a cleared XP record.
        _, _, _, message = self.level_fixture(xp=10)
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            db.execute("DELETE FROM activity")
        with patch("community.levels.time.time", return_value=205):
            await self.bot.award_xp(message)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT xp,last FROM activity").fetchone(), (10, 205))

    async def test_unsafe_level_reward_waits_until_the_role_is_safe(self):
        # Regression (review): an unsafe role was dropped, so the member never
        # received the reward after its permissions were corrected.
        _, user, role, message = self.level_fixture()
        role.permissions = discord.Permissions(administrator=True)
        with patch("community.levels.time.time", return_value=200), self.assertLogs(
            "community.levels", "WARNING"
        ):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])
        role.permissions = discord.Permissions.none()
        with patch("community.levels.time.time", return_value=200 + levels.REWARD_BACKOFF_SECONDS + 15):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertEqual(self.pending_rewards(), [])

    async def test_unassignable_level_reward_backs_off_then_retries(self):
        # Regression: a reward the bot could not assign was retried every message.
        guild, user, role, message = self.level_fixture()
        position = role.position
        role.position = guild.me.top_role.position + 1
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])
        role.position = position
        with patch("community.levels.time.time", return_value=300):
            await self.bot.award_xp(message)
        user.add_roles.assert_not_awaited()
        with patch("community.levels.time.time", return_value=200 + levels.REWARD_BACKOFF_SECONDS + 15):
            await self.bot.award_xp(message)
        user.add_roles.assert_awaited_once()
        self.assertEqual(self.pending_rewards(), [])

    async def test_forbidden_level_reward_backs_off(self):
        _, user, _, message = self.level_fixture()
        user.add_roles.side_effect = discord.Forbidden(NS(status=403, reason="Forbidden"), "")
        with patch("community.levels.time.time", return_value=200):
            await self.bot.award_xp(message)
        self.assertEqual(self.pending_rewards(), [(1, 200 + levels.REWARD_BACKOFF_SECONDS)])

    async def test_plain_moderation_receipt_preserves_case_and_reset(self):
        from unittest.mock import patch
        from core.command_ui import ActualicContext
        from community import settings

        settings.install(self.bot, self.root)
        ctx = object.__new__(ActualicContext)
        guild = self.guild
        guild.member_count = 10
        ctx.bot = self.bot
        ctx.message = NS(author=guild.members[1], guild=guild, channel=guild.channel())
        ctx.command = NS(name="ban", qualified_name="ban", extras={})
        self.bot.community.change(guild.id, modules={"responses": True})
        cfg = self.bot.get_command("response")
        with patch.object(commands.Context, "send", new_callable=AsyncMock) as send:
            await cfg.callback(ctx, "ban", "text", value="Completed: {target}")
            receipt = discord.Embed(title="Banned")
            for k, v in (
                ("Member ID", "123"),
                ("Case", "#9"),
                ("Member notification", "Delivered"),
            ):
                receipt.add_field(name=k, value=v)
            await ctx.send(embed=receipt)
            self.assertNotIn("embed", send.await_args.kwargs)
            self.assertIn("#9", send.await_args.args[0])
            self.assertIn("Completed: 123", send.await_args.args[0])
            await cfg.callback(ctx, "ban", "embed", value="Done")
            await cfg.callback(ctx, "ban", "fields", value="case, reason, member ID")
            await ctx.send(embed=receipt)
            self.assertEqual(
                [f.name for f in send.await_args.kwargs["embed"].fields],
                ["Case", "Member ID"],
            )
            await cfg.callback(ctx, "ban", "fields", value="none")
            await ctx.send(embed=receipt)
            self.assertFalse(send.await_args.kwargs["embed"].fields)
            with self.assertRaises(UsageError):
                await cfg.callback(ctx, "ban", "emoji", value="@everyone")
            await cfg.callback(ctx, "ban", "emoji", value="✅")
            await ctx.send(embed=receipt)
            self.assertEqual(send.await_args.args, ("✅",))
            self.assertNotIn("embed", send.await_args.kwargs)
            await cfg.callback(ctx, "ban", "reset")
            await ctx.send(embed=receipt)
            self.assertEqual(send.await_args.kwargs["embed"].title, "🚫 Banned")
            compact = send.await_args.kwargs["embed"]
            self.assertEqual([f.name for f in compact.fields], [])
            self.assertIsNone(compact.footer.text)
            self.assertEqual(len(receipt.fields), 3)
            await ctx.send("Saved settings for @everyone.")
            self.assertNotIn("embed", send.await_args.kwargs)
            self.assertEqual(send.await_args.args[0], "Saved settings for @everyone.")
            self.assertFalse(send.await_args.kwargs["allowed_mentions"].everyone)

    async def test_starboard_recovers_interrupted_send_without_reposting(self):
        events.install(self.bot)
        source = self.guild.channel()
        source.is_nsfw.return_value = False
        source.permissions_for = lambda _: discord.Permissions.all()
        dest = self.guild.channel()
        mark = discord.Embed().set_footer(text="Actualic star · 42")
        self.bot._connection.user = NS(id=999)

        async def history(**kwargs):
            yield NS(id=81, author=NS(id=999), embeds=[mark])

        dest.history = history
        self.svc.change(
            self.guild.id,
            modules={"starboard": True},
            starboard={"channel": dest.id, "emoji": "⭐", "count": 2},
            stars={
                "42": {"source": source.id, "dest": dest.id, "post": None, "since": 40}
            },
        )
        self.bot.get_guild = lambda _: self.guild
        await self.bot.extra_events["on_raw_reaction_add"][0](
            NS(guild_id=self.guild.id, channel_id=source.id, message_id=42, emoji="⭐")
        )
        dest.send.assert_not_awaited()
        self.assertEqual(self.svc.config(self.guild.id)["stars"]["42"]["post"], 81)

    async def test_edit_log_feedback_and_bursts(self):
        from unittest.mock import patch

        events.install(self.bot)
        dest = self.guild.channel()
        dest.permissions_for = lambda _: discord.Permissions.none()
        self.bot.get_guild = lambda _: self.guild
        self.svc.change(
            self.guild.id,
            modules={"logging": True},
            eventlog={"channel": dest.id, "events": ["edit"]},
        )
        handle = self.bot.extra_events["on_raw_message_edit"][0]
        data = {"author": {"id": "7"}, "content": "after", "edited_timestamp": "now"}
        event = NS(
            guild_id=self.guild.id,
            channel_id=dest.id,
            message_id=1,
            cached_message=None,
            data=data,
        )
        await handle(event)
        event.channel_id = dest.id + 1
        data["author"]["bot"] = True
        await handle(event)
        data["author"]["bot"] = False
        event.cached_message = NS(
            author=NS(bot=False), webhook_id=None, content="after"
        )
        await handle(event)
        dest.send.assert_not_awaited()
        event.cached_message.content = "before"
        with patch("community.events.monotonic", return_value=100):
            await handle(event)
            await handle(event)
            dest.send.assert_awaited_once()
            for mid in range(2, 15):
                event.message_id = mid
                await handle(event)
        self.assertEqual(dest.send.await_count, 5)
        with patch("community.events.monotonic", return_value=111):
            await handle(event)
        self.assertEqual(dest.send.await_count, 6)

    async def test_ticket_creation_removes_private_room_when_storage_fails(self):
        panels.install(self.bot)
        guild = self.guild
        category = guild.channel(category=True)
        room = guild.channel(parent=category)
        guild.create_text_channel.side_effect = None
        guild.create_text_channel.return_value = room
        self.bot.protection = NS(quarantine=NS(active=lambda *args: False))
        self.svc.change(
            guild.id,
            modules={"tickets": True},
            panels={
                "15": {
                    "kind": "ticket",
                    "category": category.id,
                    "staff": guild.admin.id,
                }
            },
        )
        interaction = NS(
            guild=guild,
            user=guild.members[5],
            message=NS(id=15),
            response=AsyncMock(),
            followup=AsyncMock(),
        )
        with patch.object(self.svc, "change_entries", side_effect=OSError):
            await panels.Panel(self.svc, "ticket").open_ticket(interaction)
        room.delete.assert_awaited_once()
        room.send.assert_not_awaited()
        self.assertFalse(self.svc.config(guild.id).get("tickets"))

    def test_ticket_visibility_restores_preexisting_specific_permissions(self):
        guild = self.guild
        owner = guild.members[5]
        guest = guild.members[4]
        staff = guild.admin
        record = {"user": owner.id, "staff": staff.id}
        existing = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            owner: discord.PermissionOverwrite(view_channel=True, send_messages=False),
            guest: discord.PermissionOverwrite(view_channel=True, attach_files=False),
            staff: discord.PermissionOverwrite(view_channel=True, manage_messages=True),
        }
        closed = panels.ticket_visibility(
            guild, existing, record, "close", lambda _: False
        )
        self.assertFalse(closed[owner].view_channel)
        self.assertFalse(closed[guest].view_channel)
        self.assertFalse(closed[owner].send_messages)
        self.assertTrue(closed[staff].manage_messages)
        record["suspended_view"] = [str(owner.id), str(guest.id)]
        reopened = panels.ticket_visibility(
            guild, closed, record, "reopen", lambda target: target == guest
        )
        self.assertFalse(reopened[owner].view_channel)
        owner.guild = guild
        approved = panels.ticket_visibility(
            guild, closed, record, "reopen", lambda _: False, restore_member=owner
        )
        self.assertTrue(approved[owner].view_channel)
        self.assertFalse(approved[guest].view_channel)
        self.assertFalse(reopened[guest].view_channel)
        self.assertFalse(reopened[owner].send_messages)
        self.assertFalse(reopened[guild.default_role].view_channel)

    def test_bulk_access_validates_revoked_grants_before_restoring_anything(self):
        guild = self.guild
        one, two = guild.members[4], guild.members[5]
        one.guild = two.guild = guild
        one.bot = two.bot = False
        record = {
            "user": one.id,
            "staff": guild.admin.id,
            "suspended_view": [str(one.id), str(two.id)],
        }
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            one: discord.PermissionOverwrite(view_channel=False, attach_files=False),
            two: discord.PermissionOverwrite(view_channel=False, send_messages=False),
        }
        for revoked in (True, False):
            self.assertFalse(overwrites[one].view_channel)
            if revoked:
                previous = overwrites.pop(two)
                with self.assertRaisesRegex(panels.UsageError, "no suspended access"):
                    panels.restore_ticket_access(
                        guild, overwrites, record, (one, two), lambda _: False
                    )
                overwrites[two] = previous
            else:
                restored, pending = panels.restore_ticket_access(
                    guild, overwrites, record, (one, two), lambda _: False
                )
                self.assertEqual(pending, [])
                self.assertTrue(restored[one].view_channel)
                self.assertFalse(restored[one].attach_files)
                self.assertTrue(restored[two].view_channel)
                self.assertFalse(restored[two].send_messages)
        self.assertFalse(overwrites[one].view_channel)

    def test_queue_move_validates_before_mutating(self):
        from community.music import move_queued_track
        from core.command_ui import UsageError

        queue = ["one", "two", "three"]
        with self.assertRaises(UsageError):
            move_queued_track(queue, "3 0")
        self.assertEqual(queue, ["one", "two", "three"])
        self.assertEqual(move_queued_track(queue, "3 1"), ("three", 1))
        self.assertEqual(queue, ["three", "one", "two"])
