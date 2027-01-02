import asyncio
import json
import unittest
from itertools import count
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from cryptography.fernet import Fernet

from community import server_backup as sb
from community import server_backup_store as store
from community import server_load as sl
from core.command_ui import UsageError
from database.storage import _connection
from tests.fixtures import TempFolderCase

OWNER = 99
NEWER = 9 * 10 ** 18


def refused(status=400):
    return discord.HTTPException(NS(status=status, reason="no"), "no")


class Guild:
    def __init__(self, features=("COMMUNITY",)):
        self.id, self.name, self.owner_id, self.features = 2, "New place", OWNER, list(features)
        self.icon = None
        self.me = Mock(spec=discord.Member, id=7, guild_permissions=discord.Permissions(administrator=True), top_role=10 ** 6)
        self.default_role = Mock(spec=discord.Role, id=2, edit=AsyncMock())
        self.roles, self.channels, self.emojis, self.stickers = [self.default_role], [], [], []
        self.emoji_limit, self.sticker_limit, self.bitrate_limit = 50, 5, 96000
        self.verification_level, self.explicit_content_filter = discord.VerificationLevel.high, discord.ContentFilter.disabled
        self.edit, self.fetch_roles, self.edit_role_positions = AsyncMock(), AsyncMock(return_value=[]), AsyncMock()
        self.ids, self.asked = count(NEWER), []
        self.fail = {}

    @property
    def categories(self):
        return [channel for channel in self.channels if isinstance(channel, discord.CategoryChannel)]

    def get_role(self, wanted):
        return next((role for role in self.roles if role.id == wanted), None)

    def get_channel(self, wanted):
        return next((channel for channel in self.channels if channel.id == wanted), None)

    def add(self, call, kind, held, options):
        self.asked.append((call, options))
        failure = self.fail.pop((call, options["name"]), None)
        if failure:
            raise failure
        obj = Mock(spec=kind, id=next(self.ids))
        obj.name = options["name"]
        held.append(obj)
        return obj

    async def create_role(self, **options):
        return self.add("role", discord.Role, self.roles, options)

    async def create_category(self, name, **options):
        return self.add("category", discord.CategoryChannel, self.channels, dict(options, name=name))

    async def create_text_channel(self, name, **options):
        channel = self.add("text", discord.TextChannel, self.channels, dict(options, name=name))
        channel.mention, channel.send = f"<#{channel.id}>", AsyncMock(return_value=NS(id=5, edit=AsyncMock()))
        return channel

    async def create_voice_channel(self, name, **options):
        return self.add("voice", discord.VoiceChannel, self.channels, dict(options, name=name))

    async def create_forum(self, name, **options):
        return self.add("forum", discord.ForumChannel, self.channels, dict(options, name=name))

    async def create_custom_emoji(self, **options):
        return self.add("emoji", discord.Emoji, self.emojis, options)

    async def create_sticker(self, **options):
        return self.add("sticker", discord.GuildSticker, self.stickers, options)

    def made(self, call):
        return [options["name"] for asked, options in self.asked if asked == call]

    def options(self, name):
        return next(options for _, options in reversed(self.asked) if options["name"] == name)


def role(number, name, permissions=0, **changes):
    return {"id": number, "name": name, "permissions": permissions, "colour": 5, "hoist": True, "mentionable": False,
            "secondary": None, "tertiary": None, "emoji": None, "icon": False, **changes}


def channel(number, name, kind="text", parent=None, overwrites=(), **changes):
    base = {"id": number, "name": name, "kind": kind, "parent": parent, "overwrites": list(overwrites), "nsfw": False, "people": 0}
    if kind in ("voice", "stage_voice"):
        base.update(bitrate=384000, user_limit=5, rtc_region=None, video=1)
    elif kind != "category":
        base.update(topic="Hello", slowmode_delay=5, default_auto_archive_duration=1440, default_thread_slowmode_delay=0)
    if kind == "forum":
        base.update(tags=[], sort=None, layout=0, reaction=None)
    return {**base, **changes}


def manifest(**changes):
    hidden = [{"id": 1, "role": True, "allow": 0, "deny": 1024}, {"id": 11, "role": True, "allow": 1024, "deny": 0}]
    return {
        "version": 1, "guild": 1, "name": "Old place", "description": None, "animated_icon": False, "everyone": 1024,
        "roles": [role(11, "Mod", 8), role(12, "Member")],
        "categories": [channel(20, "Staff", "category", overwrites=hidden)],
        "channels": [channel(21, "general"), channel(22, "staff-chat", parent=20, overwrites=hidden),
                     channel(23, "Lounge", "voice")],
        "emojis": [{"id": 31, "name": "wave", "animated": False, "roles": []}],
        "stickers": [{"id": 41, "name": "cat", "description": "", "emoji": "🐱", "extension": "png"}],
        "settings": {"system_channel": 21, "afk_channel": 23, "afk_timeout": 300, "verification_level": 1,
                     "explicit_content_filter": 2, "default_notifications": 1},
        **changes}


class BackupCase(TempFolderCase):
    def setUp(self):
        super().setUp()
        self.box = Fernet(Fernet.generate_key())
        self.guild = Guild()
        self.quarantined = {}
        self.bot = NS(get_guild=lambda wanted: self.guild if wanted == 2 else None, wait_until_ready=AsyncMock(),
                      protection=NS(quarantine=NS(records=lambda guild: self.quarantined, state=NS(data={}))),
                      community=NS(config=lambda guild: {"tickets": {"70": {}}}), add_view=Mock(), get_cog=lambda name: None)
        self.bot.protection.config = lambda guild: {"antinuke": "alerts", "exempt_users": [5]}
        self.cog = sb.ServerBackup(self.bot, self.root)
        self.cog.box = self.box
        for name, value in (("UPLOAD_DELAY", 0), ("PAINT_EVERY", 0), ("ANSWER_WAIT", 0)):
            patcher = patch.object(sl, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def keep(self, backup="abc", owner=OWNER, **changes):
        store.room(self.root)
        half = store.folder(self.root) / f"{backup}.part"
        store.add_pictures(half, self.box, {"emoji-31": b"wave", "sticker-41": b"cat", "icon-still": b"icon"})
        return store.save_backup(self.root, self.box, backup, owner, 1, manifest(**changes), half)

    async def fill(self):
        await self.cog.begin(2, OWNER, "abc")
        load = self.cog.loads[2]
        await asyncio.wait_for(asyncio.gather(*self.cog.tasks), 20)
        return load


class LoadTests(BackupCase):
    async def test_a_backup_fills_a_new_server_in_a_safe_order(self):
        self.keep()
        load = await self.fill()
        self.assertEqual(load.job["state"], "finished", load.reason)
        self.assertEqual([call for call, _ in self.guild.asked],
                         ["text", "role", "role", "category", "text", "text", "voice", "emoji", "sticker"])
        self.assertEqual(self.guild.made("role"), ["Mod", "Member"])
        self.assertEqual(self.guild.default_role.edit.await_args.kwargs["permissions"].value, 1024)
        self.assertIn("name", self.guild.edit.await_args_list[0].kwargs)
        shown = load.embed()
        self.assertIn("100%", shown.description)
        self.assertEqual(shown.title, "📦 Your server is ready")
        self.assertIn("✅ **Channels** · 3", shown.description)
        self.assertLess(len(shown), 6000)

    async def test_the_card_shows_what_is_being_made(self):
        self.keep()
        load = await self.fill()
        load.job["state"], load.current = "running", "general"
        load.steps["channels"].state, load.steps["channels"].done = "now", 2
        load.steps["emojis"].state = load.steps["stickers"].state = "waiting"
        shown = load.embed().description
        self.assertIn("⏳ **Channels** · 2/3\n> -# general", shown)
        self.assertIn("▫️ **Emojis and stickers** · 1 and 1", shown)
        load.job["state"] = "stopped"
        self.assertIn("⏸️ **Channels** · 2/3", load.embed().description)

    async def test_private_channels_are_private_from_the_moment_they_exist(self):
        self.keep()
        await self.fill()
        mod = next(role for role in self.guild.roles if role.name == "Mod")
        for name in ("Staff", "staff-chat"):
            allowed = self.guild.options(name)["overwrites"]
            self.assertIs(allowed[self.guild.default_role].view_channel, False)
            self.assertIs(allowed[mod].view_channel, True)
        progress = self.guild.options("server-backup")["overwrites"]
        self.assertIs(progress[self.guild.default_role].view_channel, False)

    async def test_actualic_gets_its_own_channel_permissions_back(self):
        self.guild.self_role = Mock(spec=discord.Role, id=70)
        through_role = [{"id": 8, "role": True, "allow": 1024, "deny": 0}]
        self.keep(bot_role=8, channels=[channel(21, "general", own=[1024, 2048], overwrites=through_role)])
        await self.fill()
        allowed = self.guild.options("general")["overwrites"]
        self.assertIs(allowed[self.guild.me].view_channel, True)
        self.assertIs(allowed[self.guild.me].send_messages, False)
        self.assertIs(allowed[self.guild.self_role].view_channel, True)

    def owner_here(self):
        booster = Mock(spec=discord.Role, id=60, managed=True)
        booster.is_default.return_value = False
        self.guild.default_role.is_default.return_value = True
        owner = NS(roles=[self.guild.default_role, booster], edit=AsyncMock())
        self.guild.fetch_member = AsyncMock(return_value=owner)
        return owner, booster

    async def test_the_owner_gets_their_old_roles_back_and_keeps_new_ones(self):
        self.keep(owner_roles=[11, 999])
        owner, booster = self.owner_here()
        load = await self.fill()
        mod = next(role for role in self.guild.roles if role.name == "Mod")
        owner.edit.assert_awaited_once_with(roles=[booster, mod], reason=sl.REASON)
        self.assertEqual(load.job["notes"], {})
        await self.fill()
        owner.edit.assert_awaited_once()

    async def test_an_older_backup_reads_the_roles_from_the_old_server(self):
        self.keep()
        owner, booster = self.owner_here()
        old = NS(id=12, is_default=lambda: False)
        source = NS(owner_id=OWNER, get_member=lambda uid: NS(roles=[old]))
        find = self.bot.get_guild
        self.bot.get_guild = lambda wanted: source if wanted == 1 else find(wanted)
        await self.fill()
        member = next(role for role in self.guild.roles if role.name == "Member")
        owner.edit.assert_awaited_once_with(roles=[booster, member], reason=sl.REASON)

    async def test_roles_discord_refuses_are_mentioned_and_the_load_goes_on(self):
        self.keep(owner_roles=[11])
        owner, _ = self.owner_here()
        owner.edit.side_effect = refused(403)
        load = await self.fill()
        self.assertEqual(load.job["state"], "finished")
        self.assertIn("Your own roles couldn't be given back", load.notes())

    async def test_channels_arent_made_when_everyone_cant_be_limited(self):
        self.keep()
        self.guild.default_role.edit.side_effect = refused(403)
        load = await self.fill()
        self.assertEqual(load.job["state"], "stopped")
        self.assertEqual(self.guild.made("text"), ["server-backup"])
        self.assertIn("@everyone", load.reason)

    async def test_loading_again_only_makes_what_is_missing(self):
        self.keep()
        await self.fill()
        before = len(self.guild.asked)
        await self.fill()
        self.assertEqual(len(self.guild.asked), before)
        self.guild.channels = [kept for kept in self.guild.channels if kept.name != "general"]
        await self.fill()
        self.assertEqual([options["name"] for _, options in self.guild.asked[before:]], ["general"])

    async def test_a_restart_carries_on_without_making_anything_twice(self):
        self.keep()
        store.start_job(self.root, {"guild": 2, "owner": OWNER, "backup": "abc", "channel": 6, "message": 5, "state": "running",
                                    "started": 1_700_000_000, "made": {}, "done": ["look", "everyone"], "notes": {}})
        await self.guild.create_role(name="Mod")
        await self.cog.carry_on()
        await asyncio.gather(*self.cog.tasks)
        self.assertEqual(self.guild.made("role"), ["Mod", "Member"])
        self.assertEqual(store.job(self.root, 2)["state"], "finished")
        self.assertEqual(store.running_jobs(self.root), [])
        self.guild.default_role.edit.assert_not_awaited()

    async def test_a_lost_answer_from_discord_doesnt_make_a_second_role(self):
        self.keep()
        create = self.guild.create_role

        async def lost(**options):
            made = await create(**options)
            if options["name"] == "Mod":
                raise refused(503)
            return made

        with patch.object(self.guild, "create_role", lost):
            load = await self.fill()
        self.assertEqual(self.guild.made("role"), ["Mod", "Member"])
        self.assertEqual(load.job["notes"], {})

    async def test_stopping_keeps_what_was_made_and_can_carry_on(self):
        self.keep()
        create = self.guild.create_category

        async def stop_here(name, **options):
            self.cog.stop(2)
            return await create(name, **options)

        with patch.object(self.guild, "create_category", stop_here):
            load = await self.fill()
        self.assertEqual((load.job["state"], self.guild.made("voice")), ("stopped", []))
        load = await self.fill()
        self.assertEqual(load.job["state"], "finished")
        self.assertEqual((self.guild.made("category"), self.guild.made("role")), (["Staff"], ["Mod", "Member"]))

    async def test_it_stops_when_things_change_partway(self):
        def new_owner():
            self.guild.owner_id = 5

        def lost_permission():
            self.guild.me.guild_permissions = discord.Permissions.none()

        def quarantine():
            self.quarantined["4"] = {}

        for change, text in ((new_owner, "new owner"), (lost_permission, "Administrator"), (quarantine, "quarantined")):
            self.guild = Guild()
            self.quarantined.clear()
            store.delete_backup(self.root, OWNER, "abc")
            self.keep()
            create = self.guild.create_category

            async def changed(name, create=create, change=change, **options):
                change()
                return await create(name, **options)

            with self.subTest(text=text), patch.object(self.guild, "create_category", changed):
                load = await self.fill()
                self.assertIn(text, load.reason)
                self.assertEqual(self.guild.made("text"), ["server-backup"])

    async def test_one_refused_item_is_listed_and_the_rest_carry_on(self):
        self.keep()
        self.guild.fail["emoji", "wave"] = refused()
        self.guild.fail["role", "Member"] = refused()
        load = await self.fill()
        self.assertEqual(load.job["state"], "finished")
        self.assertEqual(self.guild.made("sticker"), ["cat"])
        notes = load.embed().fields[0].value
        self.assertIn("Discord didn't accept an emoji: wave", notes)
        self.assertIn("Discord didn't accept a role: Member", notes)

    async def test_kinds_this_server_cant_have_become_normal_channels(self):
        self.guild.features = []
        self.guild.fail["forum", "ideas"] = refused()
        self.keep(channels=[channel(21, "news", "news"), channel(22, "ideas", "forum", nsfw=True),
                            channel(23, "Talks", "stage_voice", user_limit=5000)])
        load = await self.fill()
        self.assertEqual(self.guild.made("text"), ["server-backup", "news", "ideas"])
        self.assertEqual(self.guild.made("voice"), ["Talks"])
        self.assertIs(self.guild.options("news")["news"], False)
        self.assertIs(self.guild.options("ideas")["nsfw"], True)
        self.assertEqual((self.guild.options("Talks")["bitrate"], self.guild.options("Talks")["user_limit"]), (96000, 99))
        self.assertEqual(len(load.job["notes"]), 3)

    async def test_safety_settings_are_never_made_weaker(self):
        self.keep()
        await self.fill()
        settings = self.guild.edit.await_args_list[-1].kwargs
        self.assertNotIn("verification_level", settings)
        self.assertEqual(settings["explicit_content_filter"], discord.ContentFilter.all_members)
        self.assertEqual((settings["system_channel"].name, settings["afk_channel"].name), ("general", "Lounge"))

    async def test_roles_in_the_wrong_order_are_put_right(self):
        self.keep()

        class Placed(NS):
            def __lt__(self, other):
                return self.position < getattr(other, "position", other)

        async def roles():
            made = {role.name: role.id for role in self.guild.roles[1:]}
            return [Placed(id=made["Mod"], position=1, is_default=lambda: False),
                    Placed(id=made["Member"], position=2, is_default=lambda: False)]

        self.guild.fetch_roles = roles
        await self.fill()
        moved = {target.id: place for target, place in self.guild.edit_role_positions.await_args.args[0].items()}
        made = {role.name: role.id for role in self.guild.roles[1:]}
        self.assertGreater(moved[made["Mod"]], moved[made["Member"]])


class RealLibraryTests(BackupCase):
    def real_guild(self):
        ids, sent = count(NEWER), []
        http = Mock()

        def answers(name, reply):
            async def call(*args, **kwargs):
                sent.append((name, args, kwargs))
                return reply(*args, **kwargs)
            setattr(http, name, call)

        answers("create_role", lambda guild, *, reason=None, **fields: dict(role_data(next(ids), fields["name"])))
        answers("create_channel", lambda guild, kind, *, reason=None, **fields: {
            "id": str(next(ids)), "type": kind, "name": fields["name"], "position": 0, "permission_overwrites": [],
            "parent_id": fields.get("parent_id"), "bitrate": 64000, "user_limit": 0, "available_tags": []})
        answers("create_custom_emoji", lambda guild, name, image, *, roles=None, reason=None: {
            "id": str(next(ids)), "name": name, "animated": False, "require_colons": True, "managed": False})
        answers("create_guild_sticker", lambda guild, payload, file, reason: {
            "id": str(next(ids)), "name": payload["name"], "description": "", "tags": payload["tags"], "type": 2,
            "format_type": 1, "available": True, "guild_id": "2"})
        answers("edit_role", lambda guild, role, *, reason=None, **fields: role_data(role, "@everyone"))
        answers("edit_guild", lambda guild, *, reason=None, **fields: self.data)
        answers("get_roles", lambda guild: [])
        state = Mock(http=http, cache_guild_expressions=False, self_id=7, shard_count=None)
        self.data = {"id": "2", "name": "New place", "owner_id": str(OWNER), "roles": [role_data(2, "@everyone")],
                     "channels": [], "emojis": [], "stickers": [], "premium_tier": 3, "verification_level": 0,
                     "features": ["COMMUNITY", "BANNER", "ROLE_ICONS", "ENHANCED_ROLE_COLORS", "ANIMATED_ICON"]}
        return discord.Guild(data=self.data, state=state), sent

    async def test_discord_py_accepts_everything_a_load_sends(self):
        guild, sent = self.real_guild()
        kinds = [channel(21, "general"), channel(22, "news", "news"), channel(23, "Lounge", "voice"),
                 channel(24, "Talks", "stage_voice"), channel(25, "ideas", "forum", sort=0, reaction="👍",
                                                              tags=[{"name": "Bug", "moderated": False, "emoji": "🐛"}])]
        saved = manifest(channels=kinds, description="Hello", roles=[
            role(11, "Mod", 8, secondary=7, emoji="⭐"), role(12, "Member")])
        png = bytes.fromhex("89504e470d0a1a0a") + bytes(16)
        store.room(self.root)
        half = store.folder(self.root) / "abc.part"
        store.add_pictures(half, self.box, {key: png for key in ("icon-still", "banner", "emoji-31", "sticker-41")})
        store.save_backup(self.root, self.box, "abc", OWNER, 1, saved, half)
        self.bot.get_guild = lambda wanted: guild
        job = {"guild": 2, "owner": OWNER, "backup": "abc", "channel": 6, "message": 5, "state": "running",
               "started": 1, "made": {}, "done": [], "notes": {}}
        store.start_job(self.root, job)
        with patch.object(sl, "has_permission", return_value=True), patch.object(sl, "present", return_value=None), \
                patch.object(sl.ServerLoad, "check_order", AsyncMock()):
            load = sl.ServerLoad(self.bot, self.root, self.box, guild, saved, job)
            await asyncio.wait_for(load.run(), 20)
        self.assertEqual((job["state"], job["notes"]), ("finished", {}), load.reason)
        channels = {fields["name"]: (args[1], fields) for name, args, fields in sent if name == "create_channel"}
        self.assertEqual({name: kind for name, (kind, _) in channels.items()},
                         {"Staff": 4, "general": 0, "news": 5, "Lounge": 2, "Talks": 13, "ideas": 15})
        mod = str(next(iter(job["made"].values())))
        self.assertEqual({str(entry["id"]): (entry["type"], entry["allow"], entry["deny"])
                          for entry in channels["Staff"][1]["permission_overwrites"]},
                         {"2": (0, 0, 1024), mod: (0, 1024, 0)})
        edits = [fields for name, _, fields in sent if name == "edit_guild"]
        self.assertEqual([sorted(set(fields) - {"reason"}) for fields in edits[:4]],
                         [["name"], ["icon"], ["description"], ["banner"]])
        self.assertEqual((edits[-1]["verification_level"], edits[-1]["explicit_content_filter"]), (1, 2))


def role_data(number, name):
    return {"id": str(number), "name": name, "permissions": "0", "position": 0, "color": 0, "hoist": False,
            "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
            "mentionable": False, "managed": False}


class PlanTests(BackupCase):
    def test_what_doesnt_fit_is_counted_before_anything_happens(self):
        self.guild.emoji_limit = 1
        self.guild.stickers = [NS(id=1, name="cat")]
        self.guild.roles += [NS(id=number) for number in range(100, 348)]
        emojis = [{"id": number, "name": f"e{number}", "animated": number == 3, "roles": []} for number in (1, 2, 3)]
        items, left = sl.plan(manifest(emojis=emojis), self.guild)
        self.assertEqual([item["name"] for item in items["roles"]], ["Mod"])
        self.assertEqual((left["roles"], left["emojis"], left["channels"]), (1, 1, 0))
        self.assertEqual([item["id"] for item in items["emojis"]], [1, 3])
        self.assertEqual((items["stickers"], left["stickers"]), ([], 0))

    def test_the_question_lists_administrator_roles_and_changes(self):
        shown = self.cog.preview(self.guild, manifest(), 5, {})
        fields = {field.name: field.value for field in shown.fields}
        self.assertEqual(fields["⚠️ Roles with Administrator"], "Mod")
        self.assertEqual(fields["Adds"], "2 roles · 1 category · 3 channels · 1 emoji · 1 sticker")
        self.assertIn("Nothing already here is deleted", shown.description)


class WhoTests(BackupCase):
    async def refuses(self, text, owner=OWNER, backup="abc"):
        with self.assertRaisesRegex(UsageError, text):
            await self.cog.begin(2, owner, backup)
        self.assertEqual(self.guild.asked, [])

    async def test_only_the_person_who_saved_it_and_owns_both_servers_may_load(self):
        self.keep()
        self.keep("def", owner=5)
        await self.refuses("don't have a backup", owner=5)
        await self.refuses("Only the server owner", owner=5, backup="def")
        old = NS(id=1, owner_id=5)
        self.bot.get_guild = lambda wanted: {1: old, 2: self.guild}.get(wanted)
        await self.refuses("new owner")
        old.owner_id = OWNER
        self.guild.id = 1
        await self.refuses("is the server the backup came from")

    async def test_loading_needs_administrator_and_nobody_in_quarantine(self):
        self.keep()
        self.quarantined["4"] = {}
        await self.refuses("quarantined")
        self.quarantined.clear()
        self.guild.me.guild_permissions = discord.Permissions.none()
        await self.refuses("Administrator")

    async def test_the_stop_button_only_listens_to_the_server_owner(self):
        load = self.cog.loads[2] = NS(stopping=False)
        view = sb.StopView(self.cog)
        for user, stopped in ((5, False), (OWNER, True)):
            click = NS(guild=self.guild, guild_id=2, user=NS(id=user), response=NS(send_message=AsyncMock()))
            await view.stop_load.callback(click)
            self.assertIs(load.stopping, stopped)


class SaveTests(BackupCase):
    def source(self):
        def item(kind, number, name, **values):
            made = Mock(spec=kind, id=number, position=number, category_id=values.pop("parent", None), nsfw=False,
                        permissions_synced=False, type=values.pop("type"), overwrites=values.pop("overwrites", {}), **values)
            made.name = name
            return made

        text = dict(type=discord.ChannelType.text, topic="Hi", slowmode_delay=0, default_auto_archive_duration=60,
                    default_thread_slowmode_delay=0)
        person = discord.PermissionOverwrite(view_channel=True)
        category = item(discord.CategoryChannel, 20, "Chat", type=discord.ChannelType.category, channels=[])
        everyone = Mock(spec=discord.Role, id=1, permissions=discord.Permissions(1024), managed=False, icon=None)
        everyone.is_default.return_value = True
        emoji = NS(id=31, name="wave", animated=False, roles=[], managed=False, read=AsyncMock(return_value=b"wave"))
        lost = NS(id=32, name="gone", animated=False, roles=[], managed=False, read=AsyncMock(side_effect=refused(404)))
        return NS(
            id=1, name="Old place", me=NS(id=7), self_role=NS(id=8), owner_id=OWNER,
            get_member=lambda uid: None, description=None, icon=None, banner=None, default_role=everyone,
            roles=[everyone], stickers=[], emojis=[emoji, lost],
            channels=[item(discord.TextChannel, 21, "general", parent=20, overwrites={
                Mock(spec=discord.Member, id=4): person, Mock(spec=discord.Member, id=7): person}, **text),
                      item(discord.TextChannel, 70, "ticket-1", **text), category],
            system_channel=None, afk_channel=None, afk_timeout=300, verification_level=discord.VerificationLevel.low,
            explicit_content_filter=discord.ContentFilter.disabled, default_notifications=discord.NotificationLevel.only_mentions)

    async def test_saving_leaves_out_tickets_and_permissions_for_one_person(self):
        backup, saved, missed = await self.cog.save_server(self.source(), OWNER)
        self.assertEqual([item["name"] for item in saved["channels"]], ["general"])
        self.assertEqual((saved["channels"][0]["overwrites"], saved["channels"][0]["people"], missed), ([], 1, 1))
        self.assertEqual(saved["channels"][0]["own"], [1024, 0])
        self.assertEqual(saved["actualic"], {"protection": {"antinuke": "alerts"}})
        self.assertEqual(store.picture(self.root, self.box, backup, "emoji-31"), b"wave")
        self.assertIsNone(store.picture(self.root, self.box, backup, "emoji-32"))
        self.assertEqual(store.backups(self.root, self.box, OWNER)[0][3], json.loads(json.dumps(saved)))
        self.assertEqual([path.suffix for path in store.folder(self.root).iterdir()], [".zip"])

    async def test_names_and_pictures_are_encrypted_on_disk(self):
        backup, _, _ = await self.cog.save_server(self.source(), OWNER)
        with _connection(self.root) as db:
            data = db.execute("SELECT data FROM server_backups").fetchone()[0]
        self.assertNotIn(b"general", data)
        self.assertNotIn(b"wave", store.picture_file(self.root, backup).read_bytes().replace(b"emoji-31", b""))

    async def test_an_owner_can_keep_three_and_then_must_delete_one(self):
        for name in ("a1", "b2", "c3"):
            self.assertTrue(self.keep(name))
        self.assertFalse(self.keep("d4"))
        with self.assertRaisesRegex(UsageError, "already have 3"):
            await self.cog.save_server(self.source(), OWNER)
        self.assertEqual(self.cog.saving, set())
        self.assertEqual(store.delete_backup(self.root, 5, "a1"), "missing")
        self.assertEqual(store.delete_backup(self.root, OWNER, "a1"), "gone")
        self.assertFalse(store.picture_file(self.root, "a1").exists())


class ForgettingTests(BackupCase):
    def test_deleting_a_profile_deletes_its_backups_and_their_pictures(self):
        self.keep()
        self.keep("def", owner=5)
        with _connection(self.root) as db:
            self.assertEqual([entry["id"] for entry in store.owned(db, OWNER)], ["abc"])
            store.forget_member(db, OWNER)
        with patch.object(store, "time", return_value=store.time() + 7200):
            store.sweep(self.root)
        self.assertEqual([path.name for path in store.folder(self.root).iterdir()], ["def.zip"])

    def test_backups_outlive_their_server_but_not_ninety_days(self):
        self.keep()
        store.forget_guild(self.root, 1)
        self.assertEqual(len(store.backups(self.root, self.box, OWNER)), 1)
        with patch.object(store, "time", return_value=store.time() + 91 * 86400):
            store.sweep(self.root)
            self.assertEqual(store.backups(self.root, self.box, OWNER), [])
        self.assertEqual(list(store.folder(self.root).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
