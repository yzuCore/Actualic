import asyncio
import sqlite3
from datetime import datetime, timezone
from hashlib import sha256

from aiohttp import web
import discord

from community.levels import member_xp, RewardAccessError, MAX_REWARD_LEVEL
from community.activity_insights import monthly_activity, activity_insights
from community.music_library import playable_track
from community.music_ui import covers
from community import equalizer
from community.player_controls import player_revision
from community.youtube_music import from_youtube
from database.storage import get_record, update_record
from core.command_input import OwnerSettingsRequired
from core.command_ui import UsageError, with_names
from core.paths import RUNTIME
from dashboard.studio import message_payload, template
from lastfm.artwork import large_cover
from database import cases
from database.ops_store import event
from security.badwords import find_match
from security.ops_policy import snowflake


IMAGES = ((b"\xff\xd8\xff", "image/jpeg"), (b"\x89PNG", "image/png"), (b"RIFF", "image/webp"))


PLAYER_PAGES = frozenset({"player", "song", "cover"})
OWNER_ACTIONS = frozenset({"remove", "up"})
PLAYER_ACTIONS = OWNER_ACTIONS | {"toggle", "skip", "seek", "volume", "preset", "eq", "eqsave", "loop", "shuffle"}


def current_player(bot, guild):
    audio = vars(bot).get("audio")
    player = audio.player_manager.get(guild.id) if audio else None
    return player if player and player.is_connected else None


async def member_of(guild, uid):
    try:
        return guild.get_member(uid) or await guild.fetch_member(uid)
    except discord.NotFound:
        return None


def may_watch(bot, guild, member):
    if member is None or guild.unavailable or bot.get_guild(guild.id) is not guild:
        return False
    if guild.owner_id == member.id:
        return True
    player = current_player(bot, guild)
    channel = guild.get_channel(int(player.channel_id)) if player and player.channel_id else None
    return player is None or (channel is not None and channel.permissions_for(member).view_channel)


def track_key(track):
    return sha256(f"{id(track)} {track.title}".encode()).hexdigest()[:16]


async def song_details(bot, req, guild, member, action):
    player = current_player(bot, guild)
    track = player.current if player else None
    if not bot.community.enabled(guild.id, "music") or not playable_track(track) or req.query.get("key") != track_key(track):
        raise web.HTTPNotFound(text="That song has finished.")
    artwork = getattr(track, "artwork_url", None)
    if action == "cover":
        data = await covers.download(large_cover(artwork)) or await covers.download(artwork)
        kind = next((kind for start, kind in IMAGES if data and data.startswith(start)), None)
    else:
        lyrics, colour = await asyncio.gather(bot.lyrics.for_track(track), covers.get(artwork))
    if not may_watch(bot, guild, await member_of(guild, member.id)):
        raise web.HTTPForbidden()
    if action == "cover":
        if kind is None:
            raise web.HTTPNotFound(text="This song has no cover.")
        return web.Response(body=data, content_type=kind)
    timed = lyrics is not None and lyrics.timed
    return web.json_response({
        "colour": colour, "lines": [list(row) for row in zip(lyrics.times, lyrics.lines)] if timed else [],
    })


def player_state(bot, guild, member):
    player = current_player(bot, guild)
    current = player and player.current
    if not bot.community.enabled(guild.id, "music") or not playable_track(current):
        return None
    length = None if current.is_stream else current.duration
    tracks = [track for track in player.queue if playable_track(track)]
    owner, radio = guild.owner_id == member.id, player.fetch("radio") is True
    check = vars(bot).get("dashboard_music_locked")
    locked = check(guild, member) if check else "Music controls aren't available right now."
    return {
        "server": guild.name,
        "title": current.title[:200], "artist": (current.author or "")[:160],
        "position": player.position, "duration": length, "paused": player.paused,
        "queued": len(tracks),
        "queue": [{"title": track.title[:160], "artist": (track.author or "")[:100]}
                  for track in tracks[:100]] if owner else [],
        "controls": locked is None, "locked": locked,
        "loop": None if radio else player.loop, "shuffle": None if radio else player.shuffle,
        "revision": player_revision(player, tracks),
        "key": track_key(current), "source": "YouTube" if from_youtube(current) else "SoundCloud",
        "volume": getattr(player, "volume", 100), "eq": equalizer.current(player),
        "presets": equalizer.groups(equalizer.saved_presets(bot, guild.id)),
        "seekable": length is not None and getattr(current, "is_seekable", False) is True,
    }


async def player_page(bot, req, guild, uid, action):
    member = await member_of(guild, uid)
    if not may_watch(bot, guild, member):
        raise web.HTTPForbidden(text="You need to be in that server, and able to see its voice channel.")
    if action == "player":
        return web.json_response({"player": player_state(bot, guild, member)})
    return await song_details(bot, req, guild, member, action)


async def dashboard_tools(bot, req, guild, uid, ops):
    action = req.query.get("page", "")
    if not bot.is_ready() or guild.unavailable or (guild.owner_id != uid and action not in PLAYER_PAGES):
        raise web.HTTPForbidden()
    if req.method == "GET":
        if action in PLAYER_PAGES:
            return await player_page(bot, req, guild, uid, action)
        if action == "insights":
            enabled = bot.community.config(guild.id).get("insights") is True
            stats, insights = await asyncio.gather(
                asyncio.to_thread(monthly_activity, RUNTIME, guild.id),
                asyncio.to_thread(activity_insights, RUNTIME, guild.id) if enabled else asyncio.sleep(0, result=None),
            )
            if not bot.community.config(guild.id).get("insights"):
                insights = None
            if insights:
                channels = []
                for cid, count in insights["channels"]:
                    channel = guild.get_channel(cid)
                    if channel and channel.permissions_for(guild.default_role).view_channel:
                        channels.append({"name": channel.name, "count": count})
                insights["channels"] = channels[:5]
            if guild.owner_id != uid or guild.unavailable or bot.get_guild(guild.id) is not guild:
                raise web.HTTPForbidden()
            return web.json_response({"wrapped": stats, "members": guild.member_count, "insights": insights})
        if action == "timeline":
            actor = await guild.fetch_member(uid)
            return await timeline_response(bot, guild, actor, ops)
        if action == "mixtapes":
            saved = await asyncio.to_thread(get_record, RUNTIME / "guild_mixtape.json", guild.id) or {}
            if guild.owner_id != uid or guild.unavailable or bot.get_guild(guild.id) is not guild:
                raise web.HTTPForbidden()
            return web.json_response({"open": bool(saved.get("open")),
                "tracks": [row[1] for row in saved.get("tracks", ())], "prefix": bot.community.guild_prefix(guild.id)})
        if action == "members":
            query = req.query.get("q", "").strip().casefold()[:100]
            matches = []
            if query:
                matches = [{"id": str(m.id), "name": m.display_name} for m in guild.members
                           if query in m.display_name.casefold() or query in m.name.casefold() or query == str(m.id)][:12]
            return web.json_response({"members": matches})
        if action == "profile":
            return await passport_response(bot, guild, uid, req.query.get("member"))
        if action == "xproles":
            return await xp_roles_response(bot, guild, uid)
        if action == "personas":
            return web.json_response(await personas_cog(bot).details(guild))
        if action == "chatbackup":
            return web.json_response(await chat_backup_cog(bot).overview(guild))
        if action == "permissiondoctor":
            from security.permission_doctor import plan, scan

            protection = getattr(bot, "protection", None)
            actor = guild.get_member(uid) or await guild.fetch_member(uid)
            planned = plan(guild, actor, protection)
            return web.json_response(dict(scan(guild, protection),
                fixes=[{"id": f["id"], "text": f["text"], "reason": f["reason"]} for f in planned["fixes"]],
                manual=[{"text": a, "reason": b} for a, b in planned["manual"]]))
        if action == "personaart":
            return await persona_art(bot, guild, req.query.get("name", ""), req.query.get("kind", ""))
        if action == "studio":
            config = bot.community.config(guild.id)
            return web.json_response({"templates": {
                kind: config[kind] for kind in ("welcome", "goodbye", "announcement")
                if kind in config
            }})
        raise web.HTTPBadRequest()
    if bot.feature_state.data.get("maintenance"):
        raise web.HTTPServiceUnavailable()
    if action == "personaimage":
        return await persona_upload(bot, req, guild, uid, ops)
    data = await req.json()
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    try:
        if action == "xproles":
            return await xp_roles_change(bot, guild, uid, data, ops)
        if action == "personas":
            return await persona_change(bot, guild, uid, data, ops)
        if action == "chatbackup":
            return await chat_backup_change(bot, guild, uid, data, ops)
        if action == "permissiondoctor":
            from security.permission_doctor import apply

            fixes = data.get("fixes")
            if (data.get("op") != "apply" or not isinstance(fixes, list) or not 0 < len(fixes) <= 25
                    or not all(isinstance(f, str) and len(f) <= 80 for f in fixes)):
                raise UsageError("Choose the fixes to apply.")
            result = await apply(bot, guild, uid, fixes, getattr(bot, "protection", None))
            return web.json_response(dict(result, failed=[{"text": a, "reason": b} for a, b in result["failed"]]))
        if action == "player":
            op = data.get("op")
            if not isinstance(op, str) or op not in PLAYER_ACTIONS or not isinstance(data.get("revision"), str):
                raise UsageError("Choose a playback action.")
            try:
                actor = await guild.fetch_member(uid)
            except discord.NotFound:
                raise web.HTTPForbidden() from None
            if not bot.is_ready() or not may_watch(bot, guild, actor) or (op in OWNER_ACTIONS and guild.owner_id != uid):
                raise web.HTTPForbidden()
            from lavalink.errors import LavalinkError

            try:
                await bot.dashboard_playback(guild, actor, op, data["revision"], data.get("index"),
                                             data.get("value"))
            except (TimeoutError, OSError, LavalinkError):
                raise web.HTTPServiceUnavailable() from None
            return web.json_response({"message": "Playback updated."})
        if action == "profile":
            from urllib.parse import urlsplit
            bio, colour, banner = (data.get(key) for key in ("bio", "colour", "banner"))
            if not isinstance(bio, str) or len(bio) > 240 or not isinstance(banner, str) or len(banner) > 400:
                raise UsageError("Check the profile fields.")
            if type(colour) is not int or not 0 <= colour <= 0xFFFFFF:
                raise UsageError("Choose a valid accent.")
            if banner:
                url = urlsplit(banner)
                if (url.scheme != "https" or url.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}
                        or url.username or url.password or url.port not in {None, 443}
                        or any(c.isspace() for c in banner)):
                    raise UsageError("Use a Discord CDN image for the banner.")
            private, lastfm = data.get("private"), data.get("lastfm")
            if type(private) is not bool or type(lastfm) is not bool:
                raise UsageError("Choose profile visibility.")
            await guild.fetch_member(uid)
            if guild.owner_id != uid or guild.unavailable or bot.get_guild(guild.id) is not guild:
                raise web.HTTPForbidden()
            await asyncio.to_thread(update_record, RUNTIME / "passport.json", uid, lambda previous: dict(
                previous or {}, bio=bio.strip(), colour=colour, banner=banner, private=private, lastfm=lastfm,
            ))
            return web.json_response({"message": "Passport saved."})
        if action == "sandbox":
            message = data.get("text")
            if not isinstance(message, str) or not 1 <= len(message) <= 1500:
                raise UsageError("Enter 1–1,500 characters to test.")
            event_type = data.get("event", "words")
            if event_type == "automation":
                from security.ops_policy import automation_matches
                settings = ops.config(guild).get("automation", {}) if ops else {}
                matched = next((rule for rule in settings.get("rules", [])
                                if automation_matches(rule, "keyword", message, 30)), None)
                if not matched:
                    result = "No keyword rule matches a synthetic member aged 30 days."
                elif not settings.get("enabled"):
                    result = "A keyword rule matches, but Automation is off."
                else:
                    result = f"A keyword rule matched. Its configured action is {matched['action']}. Nothing was sent."
                return web.json_response({"message": result})
            if event_type != "words":
                raise UsageError("Choose a Sandbox test.")
            config = bot.protection.config(guild.id).get("badwords") or {}
            match = find_match(config, message)
            if match and not config.get("enabled"):
                return web.json_response({"message": f"The {match} tier matches, but the server filter is off."})
            return web.json_response({"message": (
                f"The {match} restricted-word tier matches this synthetic message."
                if match else "No restricted-word rule matches this synthetic message."
            )})
        if action != "studio" or data.get("mode") not in ("save", "test", "publish"):
            raise web.HTTPBadRequest()
        kind = data.get("kind")
        if kind not in ("welcome", "goodbye", "announcement"):
            raise UsageError("Choose a message type.")
        settings = template(data.get("template"))
        channel = guild.get_channel(snowflake(data.get("channel")))
        member = await guild.fetch_member(uid)
        if guild.owner_id != uid or guild.unavailable or not bot.is_ready() or bot.get_guild(guild.id) is not guild:
            raise web.HTTPForbidden()
        if not isinstance(channel, discord.TextChannel) or not channel.permissions_for(member).view_channel:
            raise web.HTTPForbidden()
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and (perms.embed_links or settings["layout"] == "components")):
            raise UsageError("Actualic needs permission to send that message in the selected channel.")
        if data["mode"] in ("test", "publish"):
            if data["mode"] == "test" and channel.permissions_for(guild.default_role).view_channel:
                raise UsageError("Choose a private channel for test delivery.")
            if data["mode"] == "publish" and (kind != "announcement" or data.get("confirm") != "PUBLISH"):
                raise UsageError("Confirm publishing the announcement.")
            await channel.send(**message_payload(settings, member, mention=kind == "welcome"), allowed_mentions=discord.AllowedMentions.none())
            return web.json_response({"message": "Message sent."})
        current = bot.community.config(guild.id).get(kind, {})
        if data.get("expected") != current:
            raise web.HTTPConflict(text="This template changed. Reload Studio.")
        def change(config):
            config = config or {}
            if config.get(kind, {}) != current:
                raise web.HTTPConflict(text="This template changed. Reload Studio.")
            config[kind] = {"channel": channel.id, "style": "embed", "text": settings["text"], "studio": settings}
            return config
        await asyncio.to_thread(bot.community.state.mutate, guild.id, change)
        if ops:
            before = {k: current.get("studio", {}).get(k) for k in ("layout", "colour")}
            after = {k: settings[k] for k in ("layout", "colour")}
            try:
                await ops.store.write(lambda db: event(db, guild.id, "audit", uid, None, {
                    "setting": f"studio.{kind}", "before": before, "after": after,
                    "fields": [k for k in settings if settings[k] != current.get("studio", {}).get(k)],
                }, 90))
            except (OSError, RuntimeError, sqlite3.Error):
                return web.json_response({"message": "Template saved. The history entry could not be recorded."})
        return web.json_response({"message": "Template saved."})
    except (RewardAccessError, OwnerSettingsRequired, discord.NotFound):
        raise web.HTTPForbidden() from None
    except (UsageError, ValueError, TypeError) as error:
        raise web.HTTPBadRequest(text=with_names(guild, str(error)) if isinstance(error, UsageError) else "Check the supplied settings.") from None


async def passport_response(bot, guild, uid, reference):
    from core.badges import badge_labels, change_badges

    target = guild.get_member(uid if reference == "me" else snowflake(reference))
    if target is None:
        raise web.HTTPNotFound()
    badges, profile, xp = await asyncio.gather(
        asyncio.to_thread(change_badges, RUNTIME, target.id, "list"),
        asyncio.to_thread(get_record, RUNTIME / "passport.json", target.id),
        asyncio.to_thread(member_xp, RUNTIME, guild.id, target.id)
        if bot.community.enabled(guild.id, "levels") else asyncio.sleep(0, result=None),
    )
    official = target.id == bot.user.id
    owner = await bot.is_owner(target) if not official else False
    own = uid == target.id
    profile = profile or {}
    stats = None
    service = vars(bot).get("lastfm_features")
    if service and profile.get("lastfm") and (own or not profile.get("private")):
        from lastfm.lastfm_client import LastFmError

        try:
            epoch = service.generation(target.id)
            account = service.account(target.id)
            result = await service.request("user.getInfo", user=account)
            stats = int(result.get("user", {}).get("playcount", ""))
            service.require_generation(target.id, epoch)
        except (LastFmError, TypeError, ValueError):
            stats = None
    latest_profile = await asyncio.to_thread(get_record, RUNTIME / "passport.json", target.id) or {}
    if latest_profile != profile:
        profile, stats = latest_profile, None
    if stats is not None and service.generation(target.id) != epoch:
        stats = None
    if guild.owner_id != uid or guild.unavailable or bot.get_guild(guild.id) is not guild or guild.get_member(target.id) is None:
        raise web.HTTPForbidden()
    public = {key: profile[key] for key in ("artist", "album", "bio", "colour", "banner", "private", "lastfm") if key in profile}
    return web.json_response({
        "name": target.display_name, "joined": target.joined_at.isoformat() if target.joined_at else None,
        "avatar": str(target.display_avatar.with_size(128).url),
        "badges": badge_labels(badges, owner=owner, official_bot=official, use_emojis=False),
        "profile": public if own or not profile.get("private") else {},
        "scrobbles": stats, "xp": xp, "own": own,
    })


async def timeline_response(bot, guild, actor, ops):
    def scopes(member):
        owner = guild.owner_id == member.id
        return (
            owner or bool(ops and ops.allowed(guild, member, "mod_cases")),
            owner or bool(ops and ops.allowed(guild, member, "incidents")),
            owner or bool(ops and ops.allowed(guild, member, "audit")),
        )

    moderation, incidents, audit = scopes(actor)
    if not any((moderation, incidents, audit)):
        raise web.HTTPForbidden()
    kinds = tuple(k for k, permitted in (("incident", incidents), ("audit", audit)) if permitted)
    records, cases_data = await asyncio.gather(
        ops.store.records(guild.id, kinds, limit=100) if ops and kinds else asyncio.sleep(0, result=[]),
        asyncio.to_thread(cases.read, RUNTIME, guild.id, limit=50) if moderation else asyncio.sleep(0, result=[]),
    )
    for row in cases_data:
        try:
            when = int(datetime.strptime(row["timestamp"], "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc).timestamp())
        except (KeyError, ValueError):
            continue
        records.append(dict(kind="moderation", created=when, actor=str(row.get("moderator_id") or ""),
                            subject=str(row.get("member") or ""), details={"action": row.get("action"), "reason": row.get("reason")}))
    try:
        actor = await guild.fetch_member(actor.id)
    except discord.NotFound:
        raise web.HTTPForbidden() from None
    allowed = dict(zip(("moderation", "incident", "audit"), scopes(actor)))
    if not any(allowed.values()) or guild.unavailable or bot.get_guild(guild.id) is not guild:
        raise web.HTTPForbidden()
    def name(value):
        user = guild.get_member(int(value)) if value and str(value).isdecimal() else None
        return user.display_name if user else ""
    records = sorted((record for record in records if allowed.get(record["kind"])),
                     key=lambda record: record["created"], reverse=True)
    return web.json_response({"records": [
        dict(record, actor_name=name(record.get("actor")), subject_name=name(record.get("subject")))
        for record in records[:100]
    ]})


async def xp_roles_response(bot, guild, uid):
    service = vars(bot).get("level_rewards")
    if service is None:
        raise web.HTTPServiceUnavailable()

    def named(rows):
        return [dict(row, problems=[with_names(guild, problem) for problem in row["problems"]]) for row in rows]

    try:
        rows = await service.rows(guild, uid)
    except RewardAccessError:
        raise web.HTTPForbidden() from None
    return web.json_response({
        "enabled": bot.community.enabled(guild.id, "levels"),
        "rewards": named(rows),
        "roles": named(service.choices(guild)),
        "max_level": MAX_REWARD_LEVEL,
    })


async def xp_roles_change(bot, guild, uid, data, ops):
    service = vars(bot).get("level_rewards")
    if service is None:
        raise web.HTTPServiceUnavailable()
    op = data.get("op")
    if op == "confirm":
        result = await service.confirm(guild, uid, data.get("token"))
        return web.json_response({"message": (
            f"Queued {result['queued']} members for {result['role']}. "
            "Actualic gives the roles gradually in the background.")})
    level = data.get("level")
    if type(level) is not int:
        raise UsageError("Choose a level.")
    if op == "preview":
        return web.json_response({"preview": await service.preview(guild, uid, level)})
    if op not in ("set", "remove"):
        raise UsageError("Choose an XP role action.")
    role = None
    if op == "set":
        role = guild.get_role(snowflake(data.get("role")))
        if role is None:
            raise UsageError("Choose a role from this server.")
    before = bot.community.config(guild.id).get("rewards", {}).get(str(level))
    message = with_names(guild, await service.set(guild, uid, level, role))
    if ops:
        try:
            await ops.store.write(lambda db: event(db, guild.id, "audit", uid, None, {
                "setting": f"rewards.{level}", "before": before, "after": role.id if role else None,
            }, 90))
        except (OSError, RuntimeError, sqlite3.Error):
            message += " The history entry could not be recorded."
    return web.json_response({"message": message})


def chat_backup_cog(bot):
    cog = bot.get_cog("ChatBackup")
    if cog is None:
        raise web.HTTPServiceUnavailable()
    return cog


async def chat_backup_change(bot, guild, uid, data, ops):
    from security.chat_backup import MemberId

    cog = chat_backup_cog(bot)
    op, owner = data.get("op"), MemberId(uid)
    if op == "channel":
        if type(data.get("on")) is not bool or not isinstance(data.get("channel"), str) or not data["channel"].isdecimal():
            raise UsageError("Choose a channel and on or off.")
        channel = guild.get_channel(int(data["channel"]))
        if not isinstance(channel, discord.TextChannel):
            raise UsageError("Choose a text channel in this server.")
        message, changed = await cog.change_channel(guild, owner, channel, data["on"],
                                                    bot.community.guild_prefix(guild.id))
        audit = {"setting": "chat backup", "channel": channel.id, "after": data["on"]}
    elif op == "autorestore":
        if type(data.get("on")) is not bool:
            raise UsageError("Choose on or off.")
        message = await cog.change_autorestore(guild, owner, data["on"])
        audit = {"setting": "chat backup autorestore", "after": data["on"]}
    elif op == "embeds":
        if type(data.get("on")) is not bool:
            raise UsageError("Choose on or off.")
        message = await cog.change_bots(guild, owner, data["on"])
        audit = {"setting": "chat backup bot messages", "after": data["on"]}
    elif op == "server":
        if type(data.get("on")) is not bool:
            raise UsageError("Choose on or off.")
        message = await cog.change_server(guild, owner, data["on"], bot.community.guild_prefix(guild.id))
        audit = {"setting": "chat backup whole server", "after": data["on"]}
    elif op == "restore":
        if not isinstance(data.get("channel"), str) or not data["channel"].isdecimal():
            raise UsageError("Choose a deleted channel.")
        message = await cog.dashboard_restore(guild, uid, int(data["channel"]))
        audit = {"setting": "chat backup restore", "channel": int(data["channel"])}
    else:
        raise UsageError("Choose a chat backup action.")
    if ops:
        try:
            await ops.store.write(lambda db: event(db, guild.id, "audit", uid, None, audit, 90))
        except (OSError, RuntimeError, sqlite3.Error):
            message += " The history entry could not be recorded."
    return web.json_response({"message": with_names(guild, message)})


def personas_cog(bot):
    cog = bot.get_cog("Personas")
    if cog is None:
        raise web.HTTPServiceUnavailable()
    return cog


async def persona_art(bot, guild, name, kind):
    from community.personas import lookup

    cog = personas_cog(bot)
    if kind not in ("avatar", "banner"):
        raise web.HTTPBadRequest()
    try:
        name = lookup(name, beta=cog.beta())
    except UsageError:
        raise web.HTTPNotFound() from None
    if name == "default":
        raise web.HTTPNotFound()
    if name == "custom":
        from community.persona_custom import picture_type

        look = await cog.look(guild.id)
        if look is None or not look[kind]:
            raise web.HTTPNotFound()
        return web.Response(body=look[kind], content_type=picture_type(look[kind]))
    if name == "nowplaying":
        banner = cog.album_art.get(guild.id)
        if banner is None or kind != "banner":
            raise web.HTTPNotFound()
        image = banner
    else:
        from community.persona_art import render

        avatar, banner = await asyncio.to_thread(render, name)
        image = avatar if kind == "avatar" else banner
    return web.Response(body=image, content_type="image/png", headers={"Cache-Control": "private, max-age=3600"})


async def persona_upload(bot, req, guild, uid, ops):
    from community.persona_custom import MAX_BYTES

    kind = req.query.get("kind", "")
    if kind not in ("avatar", "banner"):
        raise web.HTTPBadRequest()
    raw = bytearray()
    try:
        async with asyncio.timeout(45):
            async for chunk in req.content.iter_chunked(65536):
                raw += chunk
                if len(raw) > MAX_BYTES:
                    raise UsageError(f"That picture is over {MAX_BYTES >> 20} MB. Choose a smaller one.")
        if not raw:
            raise UsageError("Choose a picture.")
        await personas_cog(bot).update_look(guild, uid, pictures={kind: bytes(raw)})
    except TimeoutError:
        raise web.HTTPBadRequest(text="The picture took too long to arrive. Try again.") from None
    except (UsageError, OwnerSettingsRequired) as error:
        raise web.HTTPBadRequest(text=str(error)) from None
    return web.json_response({"message": await persona_history(
        ops, guild, uid, None, {"custom": kind}, f"The {'picture' if kind == 'avatar' else 'banner'} is saved.")})


async def persona_history(ops, guild, uid, before, after, message):
    if ops:
        try:
            await ops.store.write(lambda db: event(db, guild.id, "audit", uid, None, {
                "setting": "persona", "before": before, "after": after}, 90))
        except (OSError, RuntimeError, sqlite3.Error):
            message += " The history entry could not be recorded."
    return message


async def persona_change(bot, guild, uid, data, ops):
    cog = personas_cog(bot)
    before = cog.current(guild.id)
    op = data.get("op")
    if op == "apply":
        name = data.get("name")
        if not isinstance(name, str) or len(name) > 40:
            raise UsageError("Choose a persona.")
        chosen, notes = await cog.apply(guild, uid, name)
        from community.personas import PERSONAS

        message = " ".join([f"Actualic now uses the {PERSONAS[chosen]['label']} look here.", *notes]).replace("**", "")
    elif op == "seasonal":
        if type(data.get("on")) is not bool:
            raise UsageError("Choose on or off.")
        message = await cog.set_seasonal(guild, uid, data["on"])
    elif op == "custom":
        nick, bio = data.get("nick"), data.get("bio")
        if not isinstance(nick, str) or not isinstance(bio, str) or len(nick) > 200 or len(bio) > 1000:
            raise UsageError("Check the name and bio.")
        style = data.get("style")
        if not isinstance(style, dict) or not isinstance(style.get("colours"), str) or len(style["colours"]) > 60:
            raise UsageError("Check the name style.")
        await cog.update_look(guild, uid, nick=nick, bio=bio, style=(style.get("font"), style.get("effect"), style["colours"]))
        return web.json_response({"message": await persona_history(
            ops, guild, uid, None, {"custom": "name, style and bio"}, "Your look is saved. Choose Use this look to put it on.")})
    elif op == "delete":
        await cog.delete_look(guild, uid)
        return web.json_response({"message": await persona_history(
            ops, guild, uid, None, {"custom": "deleted"}, "Your look and its pictures are deleted.")})
    else:
        raise UsageError("Choose a persona action.")
    after = cog.current(guild.id)
    return web.json_response({"message": await persona_history(
        ops, guild, uid, {k: before.get(k) for k in ("name", "seasonal")},
        {k: after.get(k) for k in ("name", "seasonal")}, message)})
