import itertools
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import mock

import core.paths

FOLDER = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
core.paths.RUNTIME = Path(FOLDER.name)

import discord  # noqa: E402

import bot as app  # noqa: E402

BASE = 700000000000000000
OWNER, BOT, HELPER, MEMBER = (BASE + n for n in (1, 2, 3, 4))
EVERYONE = GUILD = BASE + 10
ACTUALIC, MODS, ARTISTS, GAMERS, REGULARS = (BASE + n for n in range(11, 16))
INFO, STAFF_AREA, VOICE_AREA, GENERAL, ALERTS, SHOWCASE, LOUNGE = (BASE + n for n in range(20, 27))
VIEW = discord.Permissions(view_channel=True, send_messages=True).value
USUAL = discord.Permissions(view_channel=True, send_messages=True, read_message_history=True, connect=True).value


def role(number, name, position, permissions=0):
    return {"id": str(number), "name": name, "position": position, "permissions": str(permissions), "color": 0,
            "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None}, "hoist": False,
            "managed": False, "mentionable": False, "flags": 0}


def channel(number, name, kind=0, parent=None, private=False):
    hidden = [{"id": str(EVERYONE), "type": 0, "allow": "0", "deny": str(VIEW)},
              {"id": str(ACTUALIC), "type": 0, "allow": str(VIEW), "deny": "0"}] if private else []
    return {"id": str(number), "name": name, "type": kind, "position": number - BASE, "permission_overwrites": hidden,
            "parent_id": str(parent) if parent else None, "nsfw": False, "bitrate": 64000, "user_limit": 0}


def person(number, name, *roles):
    return {"user": {"id": str(number), "username": name, "discriminator": "0", "avatar": None, "global_name": name.title()},
            "roles": [str(r) for r in roles], "joined_at": datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat(),
            "deaf": False, "mute": False, "flags": 0}


class PretendDiscord:
    numbers = itertools.count(BASE + 1000)

    async def create_channel(self, guild_id, kind, *, reason=None, **options):
        return {**channel(next(self.numbers), options["name"], kind), "parent_id": options.get("parent_id"),
                "permission_overwrites": options.get("permission_overwrites", [])}

    async def edit_channel(self, number, *, reason=None, **options):
        found = app.bot.get_channel(number)
        return {**channel(number, found.name, found.type.value), **options}

    async def delete_channel(self, number, *, reason=None):
        app.bot.get_guild(GUILD)._channels.pop(number, None)

    async def delete_message(self, *_, **__):
        pass

    async def edit_channel_permissions(self, *_, **__):
        pass


class Posted:
    def __init__(self, place, content, options):
        self.id, self.channel, self.content, self.options = next(PretendDiscord.numbers), place, content, options
        self.guild, self.embeds = getattr(place, "guild", None), [options["embed"]] if options.get("embed") else []

    async def edit(self, **_):
        return self

    async def delete(self, **_):
        pass

    async def add_reaction(self, _):
        pass


async def open_sample():
    await app.bot.setup_features(core.paths.RUNTIME, offline=True)
    staff = app.bot.get_cog("StaffOperations").ops
    await staff.store.start()
    app.bot.staff_ops = staff
    state = app.bot._connection
    state.http = PretendDiscord()
    state.user = NS(id=BOT, name="Actualic", display_name="Actualic", mention=f"<@{BOT}>", bot=True)
    guild = state._add_guild_from_data({
        "id": str(GUILD), "name": "Willow Lounge", "owner_id": str(OWNER), "features": [], "member_count": 1284,
        "roles": [role(EVERYONE, "@everyone", 0, USUAL), role(REGULARS, "Regulars", 1), role(GAMERS, "Gamers", 2), role(ARTISTS, "Artists", 3),
                  role(MODS, "Moderators", 4, discord.Permissions(ban_members=True, manage_messages=True).value),
                  role(ACTUALIC, "Actualic", 9, discord.Permissions.all().value)],
        "channels": [channel(INFO, "Community", 4), channel(STAFF_AREA, "Staff", 4, private=True), channel(VOICE_AREA, "Voice", 4),
                     channel(GENERAL, "general", 0, INFO), channel(SHOWCASE, "showcase", 0, INFO),
                     channel(ALERTS, "staff-alerts", 0, STAFF_AREA, private=True), channel(LOUNGE, "Lounge", 2, VOICE_AREA)],
        "members": [person(OWNER, "robin"), person(BOT, "actualic", ACTUALIC), person(HELPER, "sam", MODS), person(MEMBER, "alex", GAMERS)]})
    posted, messages = [], {}

    async def send(place, content=None, **options):
        place = await place._get_channel()
        posted.append(Posted(place, content, options))
        messages[posted[-1].id] = posted[-1]
        return posted[-1]

    async def fetch_message(place, number):
        return messages[number]

    async def fetch_member(server, number):
        if found := server.get_member(number):
            return found
        raise discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Member")

    for patcher in (mock.patch.object(discord.abc.Messageable, "send", send),
                    mock.patch.object(discord.abc.Messageable, "fetch_message", fetch_message),
                    mock.patch.object(discord.Guild, "fetch_member", fetch_member),
                    mock.patch.object(app.bot, "is_ready", lambda: True),
                    mock.patch.object(type(app.bot), "latency", property(lambda _: 0.041))):
        patcher.start()
    return app.bot, guild, posted
