from core import application_emojis as icons
import logging
from time import perf_counter
from core import metrics, theme
from core.paths import ROOT, RUNTIME, CONFIG

if __name__ == "__main__":
    from management.migrate import relocate
    from management.monitor import lock_instance, start_logging

    instance_lock = lock_instance()
    start_logging()
    logger = logging.getLogger("actualic.lifecycle")
    logger.info("Starting")
    relocate(ROOT)

import discord
from moderation.archive_features import install_archive_command
from security.security_features import install_protection
from utilities.community_commands import CommunityCommands
from utilities.fortnite import Fortnite
from utilities.service_commands import install_countdowns, newyear, shazam
from security.honeypot_features import install_honeypot
from security.security_tools import install_security_tools, show_security
from database.database_backups import install_backups
from utilities.diagnostic_eval import install_diagnostics
from utilities.utility_features import install_utility_commands, maintenance_notice, panel
from core.command_input import (
    MemberOrRoleReference,
    MemberReference,
    send_command_error,
    send_slash_error,
    suggestions,
)
from core.command_ui import (
    ActualicContext,
    coded,
    UsageError,
    ProfileView,
    HelpLayout,
    PagesView,
    search_help_pages,
    card,
    field,
    safe,
    avatar_url,
    RestrictedView,
    send_embed_pages,
)
from security.panic import install_panic
from moderation.nickname import install_nickname
from moderation.member_roles import install as install_member_roles
from moderation.authorization import check_target, require_moderation_scope
from moderation.commands import (
    CASE_LABELS,
    apply_recorded_action,
    ban,
    ban_error,
    casefind,
    casehistory,
    casereason,
    cases,
    kick,
    kick_error,
    modstats,
    ms,
    mute,
    mute_error,
    mw,
    nuke,
    parse_case_reference,
    purge,
    timeoutlist,
    unban,
    unban_error,
    unmute,
    unmute_error,
    warn,
    warn_error,
)
from security.doctor import install as install_doctor
from moderation.reconciliation import install as install_reconciliation
from core.modules import Registry
from discord.ext import commands
import re
import aiohttp
import os
from dotenv import load_dotenv
from discord import app_commands
import asyncio
from discord.ext import tasks
from database.storage import load_json, update_record
from contextlib import suppress
from core.update_announcer import UpdateAnnouncer
from lastfm.lastfm_client import LastFmClient
from lastfm.lastfm_features import (
    LastFmFeatures,
    install_lastfm_commands,
    objects,
    text_value,
)

BASE_DIR = RUNTIME
BASE_DIR.mkdir(exist_ok=True)
load_dotenv(CONFIG / ".env", override=False)

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY")
lastfm_client = LastFmClient(LASTFM_API_KEY, os.getenv("LASTFM_API_SECRET"))
DATA_FILE = BASE_DIR / "user_data.json"
COMMAND_PREFIX = "?"


prefixes = {}
default_prefix = "?"
exempt_data = {}
user_data = {}
moderator_stats = {}
user_warnings = {}

intents = discord.Intents.default()
intents.messages = True
intents.message_content = True
intents.guilds = True
intents.guild_messages = True
intents.members = True
intents.moderation = True
intents.presences = True


class ActualicTree(app_commands.CommandTree):
    async def on_error(self, interaction, error):
        await send_slash_error(interaction, error)

    async def interaction_check(self, interaction):
        if self.client.feature_state.data.get("maintenance"):
            await interaction.response.send_message(
                embed=maintenance_notice(self.client.feature_state.maintenance_reason),
                ephemeral=True,
            )
            return False
        return True


class ActualicBot(commands.Bot):
    async def invoke(self, ctx):
        from core.command_input import is_server_owner, owner_settings_only

        if (
            ctx.command and owner_settings_only(ctx.command)
            and not is_server_owner(getattr(ctx, "guild", None), getattr(ctx, "author", None))
            and not getattr(getattr(getattr(ctx, "author", None), "guild_permissions", None), "administrator", False)
        ):
            return
        started = perf_counter()
        if ctx.command:
            ctx.first_reply_started = started
        try:
            if (
                ctx.command and ctx.command.name != "eval"
                and not await self.feature_state.maintenance_check(ctx)
            ):
                return
            await super().invoke(ctx)
        finally:
            if ctx.command:
                metrics.observe("command", perf_counter() - started)

    async def get_context(self, origin, /, *, cls=ActualicContext):
        return await super().get_context(origin, cls=cls)

    async def setup_hook(self):
        await icons.activate(self)
        from dashboard.server import start_dashboard
        from security.ops_cog import StaffOperations

        if self.get_cog("StaffOperations") is None:
            self.staff_ops_unavailable = True
            self.staff_ops = None
            try:
                from security.staff_commands import StaffCommands

                implementation = StaffOperations(self, BASE_DIR)
                await self.add_cog(implementation)
                try:
                    await self.add_cog(StaffCommands(implementation))
                except Exception:
                    await self.remove_cog("StaffOperations")
                    raise
                self.staff_ops_unavailable = False
            except OSError, RuntimeError, ValueError:
                self.staff_ops = None
                logging.getLogger(__name__).exception(
                    "Optional staff operations could not start."
                )
        from community.privacy import Privacy
        from security.message_recovery import MessageRecovery
        from security.badwords import BadWords

        if self.get_cog("Community") is None:
            from security.applications import Applications

            await self.add_cog(Applications(self))
            await self.add_cog(CommunityCommands(self))
            await self.add_cog(Fortnite())
            from utilities.message_effects import MessageEffects, install_effects

            effects = MessageEffects(self)
            await self.add_cog(effects)
            install_effects(effects)
        if self.get_cog("BadWords") is None:
            await self.add_cog(BadWords(self))
        if self.get_cog("MessageRecovery") is None:
            await self.add_cog(MessageRecovery(self, BASE_DIR))
        if self.get_cog("ChatBackup") is None:
            from security.chat_backup import ChatBackup

            await self.add_cog(ChatBackup(self, BASE_DIR))
        # Test bots are built without the Last.fm service.
        if self.get_cog("ListeningMilestones") is None and getattr(self, "lastfm_service", None) is not None:
            from lastfm.milestones import ListeningMilestones

            await self.add_cog(ListeningMilestones(self, self.lastfm_service, BASE_DIR))
        if self.get_cog("EmojiTools") is None:
            from utilities.emoji_tools import EmojiTools

            await self.add_cog(EmojiTools(self))
        if self.get_cog("AutoRole") is None:
            from community.auto_role import AutoRole

            await self.add_cog(AutoRole(self))
        if self.get_cog("WebVerification") is None:
            from security.web_verification import WebVerification

            await self.add_cog(WebVerification(self, BASE_DIR))
        if self.get_cog("PermissionDoctor") is None:
            from security.permission_doctor import PermissionDoctor

            await self.add_cog(PermissionDoctor(self))
        if self.get_cog("Privacy") is None:
            await self.add_cog(Privacy(self))
        from community.retention import Retention

        if self.get_cog("Retention") is None:
            await self.add_cog(Retention(self, BASE_DIR))
        from community.voice_rooms import VoiceRooms

        if self.get_cog("VoiceRooms") is None:
            await self.add_cog(VoiceRooms(self))
        from utilities.media_download import MediaDownloads

        if self.get_cog("Media downloads") is None:
            await self.add_cog(MediaDownloads(self))
        from security.image_safety import ImageSafety

        if self.get_cog("Image moderation") is None:
            await self.add_cog(ImageSafety(self))
        from community.onboarding import Onboarding

        if self.get_cog("Onboarding") is None:
            await self.add_cog(Onboarding(self))
        from community.personas import Personas

        if self.get_cog("Personas") is None:
            await self.add_cog(Personas(self))
        if self.get_cog("Inspirations") is None:
            from community.inspirations import Inspirations

            await self.add_cog(Inspirations(self))
        if self.get_cog("Crowns") is None:
            from lastfm.crowns import Crowns

            await self.add_cog(Crowns(self, BASE_DIR))
        # Bots built outside this file (tests) have no registry yet.
        if getattr(self, "module_registry", None) is None:
            self.module_registry = Registry.discover()
        await self.module_registry.setup_all(self, BASE_DIR)
        from community.giveaways import Giveaways

        if self.get_cog("Giveaways") is None:
            await self.add_cog(Giveaways(self))
        from community.birthdays import Birthdays

        if self.get_cog("Birthdays") is None:
            await self.add_cog(Birthdays(self))
        from community.confessions import Confessions
        from community.social import Social

        if self.get_cog("Confessions") is None:
            await self.add_cog(Confessions(self))
        if self.get_cog("Social") is None:
            await self.add_cog(Social(self))
        try:
            self.dashboard_runner = await start_dashboard(self)
        except (OSError, ValueError) as error:
            detail = (
                str(error)
                if isinstance(error, ValueError)
                else "Could not listen on 127.0.0.1:8765. Check whether another instance is using that port."
            )
            logging.getLogger("actualic.lifecycle").warning(
                "Dashboard bind failed"
                if isinstance(error, OSError)
                else "Dashboard origin invalid"
            )
            print(f"Dashboard unavailable. {detail}")
        if hasattr(self, "local_monitor"):
            self.monitor_task = asyncio.create_task(self.local_monitor())
        try:
            sync_result = await self.tree.sync()
            self.release_synced_slash = {cmd.name for cmd in sync_result}
        except (
            discord.HTTPException,
            aiohttp.ClientError,
            asyncio.TimeoutError,
        ) as sync_error:
            # A slash-command outage must not prevent prefix commands connecting.
            print(
                f"Slash command sync failed: {type(sync_error).__name__}; prefix commands can still start. Restart to retry sync."
            )
        # The task waits for readiness separately, avoiding a setup-hook deadlock.
        if self.update_announcer is not None:
            self.update_task = asyncio.create_task(
                self.update_announcer.run(), name="actualic-update-announcer"
            )

    async def close(self):
        expire_snipes.cancel()
        if getattr(self, "sessions_runner", None):
            await self.sessions_runner.cleanup()
        if getattr(self, "dashboard_runner", None):
            await self.dashboard_runner.cleanup()
        monitor = getattr(self, "monitor_task", None)
        if monitor and monitor is not asyncio.current_task():
            monitor.cancel()
            with suppress(asyncio.CancelledError):
                await monitor
        for name in (
            "database_maintenance",
            "moderation_recovery",
            "starboard_retries",
            "newyear_worker",
            "panic_expiry",
            "poll_expiry",
            "insight_flush",
        ):
            maintenance = getattr(self, name, None)
            if maintenance is not None:
                maintenance.cancel()
        task = getattr(self, "update_task", None)
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        worker = getattr(getattr(self, "lastfm_service", None), "sync_worker", None)
        if worker is not None:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        client = getattr(getattr(self, "lastfm_service", None), "client", None)
        if callable(getattr(client, "close", None)):
            # After the sync worker stops, release pooled Last.fm connections.
            with suppress(Exception):
                await client.close()
        from lastfm.artwork import close_artwork_session

        with suppress(Exception):
            await close_artwork_session()
        if hasattr(self, "music_sweep"):
            self.music_sweep.cancel()
        refreshes = [
            *getattr(self, "music_card_refreshes", {}).values(),
            *getattr(self, "music_retry_pickers", {}).values(),
        ]
        for task in refreshes:
            task.cancel()
        if refreshes:
            await asyncio.gather(*refreshes, return_exceptions=True)
        await super().close()
        if hasattr(self, "audio"):
            await self.audio.close()


bot = ActualicBot(
    tree_cls=ActualicTree,
    command_prefix=COMMAND_PREFIX,
    case_insensitive=True,
    intents=intents,
    allowed_mentions=discord.AllowedMentions.none(),
)
bot.module_registry = Registry.discover()
try:
    bot.update_announcer = UpdateAnnouncer(
        bot, ROOT, config_dir=CONFIG, runtime_dir=RUNTIME
    )
except (OSError, RuntimeError, ValueError, TypeError) as update_error:
    bot.update_announcer = None
    print(
        f"Bot updates disabled: {type(update_error).__name__}; check update configuration and release notes."
    )


@bot.check
async def guild_context(ctx):
    from core.command_input import owner_settings_only, require_server_owner

    if owner_settings_only(ctx.command):
        require_server_owner(ctx.guild, ctx.author)
    if ctx.guild and ctx.command.name != "nickname":
        require_moderation_scope(ctx, ctx.command.name, ctx.author)
    names = {
        "ban",
        "unban",
        "kick",
        "mute",
        "unmute",
        "warn",
        "mw",
        "cases",
        "purge",
        "nuke",
        "ui",
        "userinfo",
        "timeoutlist",
        "modstats",
        "ms",
        "snipe",
        "s",
        "wl",
        "setup-antinuke",
        "antinuke-status",
        "setguild-antinuke",
        "stickymessage",
    }
    if ctx.command.name in names or (
        ctx.command.root_parent and ctx.command.root_parent.name in names
    ):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
    return True


unknown_command_cooldown = commands.CooldownMapping.from_cooldown(
    1, 15, commands.BucketType.user
)


@bot.listen("on_interaction")
async def expired_panels(interaction):
    from core.command_ui import explain_expired_panel

    await explain_expired_panel(interaction)


@bot.event
async def on_command_error(ctx, error):
    if ctx.command is not None and ctx.command.has_error_handler():
        return
    if isinstance(error, commands.CommandNotFound):
        entered = ctx.invoked_with or ""
        matches = suggestions(ctx.bot, entered)
        if not matches:
            return
        if unknown_command_cooldown.update_rate_limit(ctx.message):
            return
        prefix = ctx.clean_prefix
        options = " · ".join(f"`{prefix}{match}`" for match in matches)
        await ctx.send(
            coded("001", f"Command not found. Did you mean {options}? Browse commands with `{prefix}help`.")
        )
        return
    await send_command_error(ctx, error)


warning = "⚠️"
success = "✅"
error = "❌"


@bot.event
async def on_ready():
    lastfm_features.start_sync_worker()
    status = "actualic.py"
    await bot.change_presence(
        status=discord.Status.online, activity=discord.Game(name=status)
    )
    print("done")


def load_user_data():
    return load_json(DATA_FILE)


def save_user_data(user_id, record):
    update_record(DATA_FILE, user_id, lambda _: record)


user_data = load_user_data()


@bot.command(
    name="setfm",
    help="Link your Last.fm account through Last.fm.",
)
@commands.cooldown(2, 60, commands.BucketType.user)
async def setfm(ctx, lastfm_username):
    from lastfm.lastfm_features import username_value

    try:
        await lastfm_features.login(ctx, expected=username_value(lastfm_username))
    except ValueError as error:
        raise UsageError(str(error)) from None


async def lastfm_request(method, **params):
    return await lastfm_client.request(method, **params)


def recent_tracks(result):
    recent = result.get("recenttracks") if isinstance(result, dict) else None
    return objects(recent.get("track")) if isinstance(recent, dict) else []


@bot.command(
    name="verifyfm", help="Prove you own the account by approving Actualic on Last.fm."
)
@commands.cooldown(2, 60, commands.BucketType.user)
async def verifyfm(ctx):
    record = user_data.get(str(ctx.author.id), {})
    try:
        await lastfm_features.login(ctx, expected=record.get("lastfm_username"))
    except ValueError as error:
        raise UsageError(str(error)) from None


async def currentfm(lastfm_username, *, include_recent=False, fresh=False):
    tracks = recent_tracks(
        await lastfm_request(
            "user.getrecenttracks", user=lastfm_username, limit=1, _fresh=fresh
        )
    )
    if not tracks:
        return None
    track = tracks[0]
    attributes = track.get("@attr")
    playing = isinstance(attributes, dict) and attributes.get("nowplaying") == "true"
    if not playing and not include_recent:
        return None
    from lastfm.artwork import ranked_covers

    covers = ranked_covers(objects(track.get("image")))
    rank, cover = covers[0] if covers else (0, None)
    return {
        "artist": text_value(track.get("artist"), "Unknown Artist"),
        "song": text_value(track.get("name"), "Unknown Track"),
        "album": text_value(track.get("album"), "Unknown Album"),
        "url": track.get("url"),
        "cover": cover,
        "cover_rank": rank,
        "covers": [url for _, url in covers],
        "now_playing": playing,
    }


@bot.hybrid_command(
    name="fm",
    help="Share your current track, album artwork and personal scrobble counts.",
)
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@commands.cooldown(3, 5, commands.BucketType.user)
@commands.max_concurrency(4, per=commands.BucketType.default, wait=False)
async def fm(ctx):
    await send_fm(ctx)



@bot.command(
    aliases=["fmrefresh"],
    help="Check Last.fm directly and show your latest track if playback looks out of sync.",
)
@commands.cooldown(1, 10, commands.BucketType.user)
@commands.max_concurrency(2, per=commands.BucketType.default, wait=False)
async def outofsync(ctx):
    await send_fm(ctx, fresh=True)


def fm_reply_is_private(ctx, interaction):
    # Keep /fm private wherever the server or channel denies external apps by
    # default, for both install types.
    if interaction.guild_id is None:
        return False
    if not interaction.permissions.use_external_apps:
        return True
    channel = getattr(interaction, "channel", None)
    if isinstance(channel, discord.Thread):
        channel = channel.parent
    guild = getattr(ctx, "guild", None)
    overwrites_for = getattr(channel, "overwrites_for", None)
    return bool(guild and overwrites_for and
                overwrites_for(guild.default_role).use_external_apps is False)


async def send_fm(ctx, *, fresh=False):
    record = user_data.get(str(ctx.author.id))
    interaction = getattr(ctx, "interaction", None)
    if not record or not record.get("verified"):
        login = "/fmlogin" if interaction else f"{ctx.clean_prefix}fmlogin"
        await ctx.send(f"Use `{login}` to link your Last.fm account.", ephemeral=bool(interaction))
        return
    private = False
    if interaction:
        private = fm_reply_is_private(ctx, interaction)
        if not interaction.response.is_done():
            await interaction.response.defer(ephemeral=private, thinking=True)
    generation = lastfm_features.generation(ctx.author.id)
    username = record["lastfm_username"]
    try:
        track = await currentfm(username, include_recent=True, fresh=fresh)
        if track is None:
            await ctx.send(
                "Last.fm returned no recent tracks. If a song is playing, check that your music app is scrobbling."
            )
            return
    except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
        raise UsageError(
            "Last.fm is temporarily unavailable. Try again shortly."
        ) from None

    async def track_details():
        try:
            return await lastfm_features.track_metadata(
                username, track["artist"], track["song"]
            )
        except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
            return None, None

    async def artist_total():
        return (
            await get_artist_scrobbles(username, track["artist"])
            if settings["scrobbles"]
            else None
        )

    settings = lastfm_features.settings(ctx.author.id)
    artwork_colour, scrobbles, (track_scrobbles, loved) = await asyncio.gather(
        lastfm_features.track_colour(ctx.author.id, track),
        artist_total(),
        (
            track_details()
            if settings["scrobbles"] or settings["buttons"]
            else asyncio.sleep(0, result=(None, None))
        ),
    )
    if generation is not lastfm_features.generation(ctx.author.id):
        raise UsageError(
            "Your Last.fm account changed while loading the track. Run the command again."
        )
    embed = lastfm_features.render_track(
        ctx.author.id,
        username,
        track,
        scrobbles,
        ctx.author.display_avatar.url,
        artwork_colour=artwork_colour,
        track_scrobbles=track_scrobbles,
        display_name=getattr(ctx.author, "display_name", None),
    )
    view = lastfm_features.track_view(ctx.author.id, track, loved)
    message = await ctx.send(embed=embed, view=view)
    if interaction is None or (not private and interaction.is_guild_integration() and ctx.guild and ctx.guild.me):
        await lastfm_features.react(ctx.author.id, message)


async def get_artist_scrobbles(username, artist):
    try:
        data = await lastfm_request(
            "artist.getInfo", username=username, artist=artist, autocorrect=1
        )
        return (
            data.get("artist", {}).get("stats", {}).get("userplaycount", "Unavailable")
        )
    except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
        return "Unavailable"


async def get_scrobbles(username, artist, track):
    try:
        result = await lastfm_request(
            "track.getInfo", username=username, artist=artist, track=track
        )
        info = result.get("track")
        return info.get("userplaycount", 0) if isinstance(info, dict) else "Unavailable"
    except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
        return "Unavailable"


lastfm_features = LastFmFeatures(
    bot,
    BASE_DIR,
    lastfm_client,
    lambda method, **params: lastfm_request(method, **params),
    lambda: user_data,
    save_user_data,
)
bot.lastfm_service = lastfm_features
bot.lastfm_features = lastfm_features
install_lastfm_commands(bot, lastfm_features)


bot.add_command(ban)
bot.add_command(kick)
bot.add_command(mute)


async def send_profile(ctx, member):
    from core.badges import change_badges, badge_labels

    target = member or ctx.author
    official_bot = isinstance(getattr(bot.user, "id", None), int) and target.id == bot.user.id
    is_owner = await bot.is_owner(target) if bot.user is not None and not official_bot else False
    custom = await asyncio.to_thread(change_badges, BASE_DIR, target.id, "list")
    from database.storage import get_record

    from community.levels import member_xp

    prefs, xp = await asyncio.gather(
        asyncio.to_thread(get_record, BASE_DIR / "passport.json", target.id),
        asyncio.to_thread(member_xp, BASE_DIR, ctx.guild.id, target.id)
        if bot.community.enabled(ctx.guild.id, "levels") else asyncio.sleep(0, result=None),
    )
    badges = badge_labels(custom, owner=is_owner, official_bot=official_bot)
    view = ProfileView(ctx, target, presences=bot.intents.presences, badges=badges, music=None if (prefs or {}).get("private") and ctx.author.id != target.id else prefs, xp=xp)
    view.message = await ctx.send(embed=view.overview(), view=view)


@bot.command()
@commands.guild_only()
async def ui(ctx, member: MemberReference = None):
    await send_profile(ctx, member)


@bot.command(aliases=["passport"], help="View a member’s server profile, badges, roles and avatar.")
@commands.guild_only()
async def userinfo(ctx, member: MemberReference = None):
    await send_profile(ctx, member)


@bot.command(help="Share favourite music on your public Passport or use off to hide it. Example: ?passportmusic Artist | Album")
@commands.guild_only()
@commands.cooldown(2, 15, commands.BucketType.user)
async def passportmusic(ctx, *, favourites: str = ""):
    from database.storage import update_record

    value = favourites.strip()
    if not value:
        raise UsageError(f"Use {ctx.clean_prefix}passportmusic Artist | Album, or {ctx.clean_prefix}passportmusic off.")
    if value.casefold() == "off":
        def hide(current):
            remaining = dict(current or {})
            remaining.pop("artist", None)
            remaining.pop("album", None)
            return remaining or None
        await asyncio.to_thread(update_record, BASE_DIR / "passport.json", ctx.author.id, hide)
        await ctx.send("Music is hidden from your Passport.")
        return
    items = [item.strip() for item in value.split("|")]
    if len(items) > 2 or any(not item or len(item) > 100 for item in items):
        raise UsageError("Enter a favourite artist and optionally an album, up to 100 characters each.")
    await asyncio.to_thread(
        update_record, BASE_DIR / "passport.json", ctx.author.id,
        lambda current: dict(current or {}, artist=items[0], album=items[1] if len(items) == 2 else ""),
    )
    await ctx.send("Your favourites are now visible on your Passport.")

@bot.command(help="Opt in or out of linked-account comparisons when someone uses fmcompare with your Discord mention.")
@commands.guild_only()
@commands.cooldown(2, 15, commands.BucketType.user)
async def fmshare(ctx, mode: str = "status"):
    from database.storage import get_record, update_record

    path = BASE_DIR / "passport.json"
    mode = mode.casefold()
    if mode not in {"on", "off", "status"}:
        raise UsageError("Choose on, off or status.")
    account = None
    if mode == "on":
        from lastfm.lastfm_client import LastFmError
        try:
            account = lastfm_features.account(ctx.author.id).casefold()
        except LastFmError as error:
            raise UsageError(str(error)) from None
    if mode != "status":
        def change(current):
            current = current or {}
            if mode == "on":
                current["compare"] = account
            else:
                current.pop("compare", None)
            return current or None
        record = await asyncio.to_thread(update_record, path, ctx.author.id, change)
    else:
        record = await asyncio.to_thread(get_record, path, ctx.author.id)
    await ctx.send("Linked-account comparisons are on." if (record or {}).get("compare") else "Linked-account comparisons are off.")


bot.add_command(panel)


SNIPE_FILE = BASE_DIR / "snipe_settings.json"
snipe_disabled = load_json(SNIPE_FILE)

sniped_messages = {}


def snipe_blocked(guild_id, channel_id):
    return snipe_disabled.get(
        str(guild_id), True
    ) or channel_id in bot.community.config(guild_id).get("snipe_exclusions", [])


def expired_snipe(record, now):
    seconds = bot.community.config(record.get("guild_id")).get("snipe_seconds", 3600)
    return (now - record["time"]).total_seconds() >= seconds


def clear_snipes(guild_id, channel_ids):
    for cid, record in list(sniped_messages.items()):
        if record.get("guild_id") == guild_id and (
            channel_ids is None or cid in channel_ids
        ):
            sniped_messages.pop(cid, None)


snipe_policy_lock = asyncio.Lock()


async def write_snipe_policy(guild_id, disabled):
    async with snipe_policy_lock:
        await asyncio.to_thread(update_record, SNIPE_FILE, guild_id, lambda _: disabled)
        if disabled is None:
            snipe_disabled.pop(str(guild_id), None)
        else:
            snipe_disabled[str(guild_id)] = disabled
        if disabled is not False:
            clear_snipes(guild_id, None)


async def forget_snipe_policy(guild_id):
    await write_snipe_policy(guild_id, None)


bot.write_snipe_policy = write_snipe_policy
bot.snipe_enabled = lambda guild_id: not snipe_disabled.get(str(guild_id), True)


def forget_user_snipes(user_id):
    for channel_id, item in list(sniped_messages.items()):
        if getattr(item.get("author"), "id", None) == user_id:
            sniped_messages.pop(channel_id, None)


bot.forget_user_snipes = forget_user_snipes
bot.forget_snipe_policy = forget_snipe_policy
bot.clear_snipes = clear_snipes


@tasks.loop(minutes=1)
async def expire_snipes():
    now = discord.utils.utcnow()
    for channel_id, cached in list(sniped_messages.items()):
        if expired_snipe(cached, now) or snipe_blocked(
            cached.get("guild_id"), channel_id
        ):
            sniped_messages.pop(channel_id, None)


@bot.event
async def on_message_delete(message):
    if bot.protection.was_deleted(message.id):
        return
    await sticky_service.repost(message.channel, message.id)
    if (
        message.author.bot
        or message.guild is None
        or snipe_blocked(message.guild.id, message.channel.id)
    ):
        return
    if not expire_snipes.is_running():
        expire_snipes.start()
    sniped_messages.pop(message.channel.id, None)
    if len(sniped_messages) >= 2048:
        sniped_messages.pop(next(iter(sniped_messages)))
    sniped_messages[message.channel.id] = {
        "guild_id": message.guild.id,
        "content": message.content,
        "author": message.author,
        "time": discord.utils.utcnow(),
    }


@bot.command()
@commands.has_permissions(read_message_history=True)
async def snipe(ctx):
    """Show the last deleted message in this channel."""
    if snipe_blocked(ctx.guild.id, ctx.channel.id):
        sniped_messages.pop(ctx.channel.id, None)
        await ctx.send("Snipe is disabled for this channel or server.")
        return

    if ctx.channel.id not in sniped_messages:
        await ctx.send("There's nothing to snipe!")
        return

    snipe_data = sniped_messages[ctx.channel.id]
    if expired_snipe(snipe_data, discord.utils.utcnow()):
        sniped_messages.pop(ctx.channel.id, None)
        await ctx.send("There is no recent deleted message to snipe.")
        return
    embed = discord.Embed(
        title="Recently deleted message",
        description=snipe_data["content"] or "This message had no text content.",
        color=theme.INFORMATION,
        timestamp=snipe_data["time"],
    )
    embed.set_author(
        name=str(snipe_data["author"]), icon_url=snipe_data["author"].display_avatar.url
    )
    await ctx.send(embed=embed)


@bot.command()
@commands.has_permissions(read_message_history=True)
async def s(ctx):
    """Show the last deleted message in this channel."""
    if snipe_blocked(ctx.guild.id, ctx.channel.id):
        sniped_messages.pop(ctx.channel.id, None)
        await ctx.send("Snipe is disabled for this channel or server.")
        return

    if ctx.channel.id not in sniped_messages:
        await ctx.send("There's nothing to snipe!")
        return

    snipe_data = sniped_messages[ctx.channel.id]
    if expired_snipe(snipe_data, discord.utils.utcnow()):
        sniped_messages.pop(ctx.channel.id, None)
        await ctx.send("There is no recent deleted message to snipe.")
        return
    embed = discord.Embed(
        title="Recently deleted message",
        description=snipe_data["content"] or "This message had no text content.",
        color=theme.INFORMATION,
        timestamp=snipe_data["time"],
    )
    embed.set_author(
        name=str(snipe_data["author"]), icon_url=snipe_data["author"].display_avatar.url
    )
    await ctx.send(embed=embed)


@bot.tree.command(name="disable_snipe", description="Disable the snipe command")
@app_commands.guild_only()
@app_commands.checks.has_permissions(administrator=True)
async def disable_snipe(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    await write_snipe_policy(interaction.guild.id, True)
    await interaction.edit_original_response(
        content="Snipe is now off in this server."
    )


@bot.tree.command(name="enable_snipe", description="Enable the snipe command")
@app_commands.guild_only()
@app_commands.checks.has_permissions(administrator=True)
async def enable_snipe(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    await write_snipe_policy(interaction.guild.id, False)
    await interaction.edit_original_response(
        content="Snipe is now on in this server."
    )


# Removed remote Python execution (?eval). Never execute Discord message content.
@bot.event
async def on_message(message):
    if message.author.bot:
        return
    if await bot.honeypot.handle(message):
        return
    words = bot.get_cog("BadWords")
    if words and await words.enforce(message):
        return
    if await bot.protection.moderate(message):
        return
    staff = bot.get_cog("StaffOperations")
    handled = False
    if staff:
        try:
            if await staff.scan(message):
                return
            if (
                message.guild
                and not bot.feature_state.data.get("maintenance")
                and staff.ops.enabled(message.guild, "automation")
            ):
                ctx = await bot.get_context(message)
                handled = await staff.custom_message(message, ctx)
        except OSError, RuntimeError, discord.HTTPException:
            logging.getLogger(__name__).warning(
                "An optional protection operation failed."
            )
    if not handled:
        await bot.process_commands(message)
    if message.guild and bot.community.enabled(message.guild.id, "levels"):
        await bot.award_xp(message)


bot.add_command(purge)
bot.add_command(warn)
bot.add_command(unmute)
bot.add_command(unban)


@bot.command(name="updates", help="Get the most recent updates")
async def updates(ctx):
    if bot.update_announcer is None:
        await ctx.send(
            "Update announcements are unavailable. Ask the bot owner to check the update configuration."
        )
        return
    await ctx.send(
        embed=bot.update_announcer.current_embed(),
        allowed_mentions=discord.AllowedMentions.none(),
    )


@bot.command(name="ping", help="Show the current Discord gateway latency.")
async def ping(ctx):
    from math import isfinite

    latency = bot.latency * 1000
    if not isfinite(latency):
        embed = discord.Embed(
            title="Connection status",
            description="Waiting for Discord’s heartbeat.",
            colour=theme.NEUTRAL,
        )
    else:
        colour = (
            theme.SUCCESS
            if latency < 100
            else theme.WARNING if latency < 250 else theme.ERROR
        )
        embed = discord.Embed(
            title="Connection status",
            description=f"**{latency:.0f} ms** to Discord",
            colour=colour,
        )
    await ctx.send(embed=embed)


bot.add_command(timeoutlist)
bot.add_command(nuke)
bot.add_command(mw)


bot.remove_command("help")


@bot.command()
async def help(ctx, *, name: str = ""):
    """Browse categories or look up a command by name or alias."""
    if name:
        pages = search_help_pages(ctx, bot, name)
        if len(pages) == 1:
            await ctx.send(embed=pages[0])
        else:
            view = PagesView(ctx, pages)
            view.message = await ctx.send(embed=view.embed(), view=view)
        return
    view = HelpLayout(ctx, bot)
    view.message = await ctx.send(view=view)


bot.add_command(cases)
bot.add_command(casefind)
bot.add_command(casereason)
bot.add_command(casehistory)
bot.add_command(modstats)
bot.add_command(ms)


@bot.command(name="wl", help="Manage the whitelist (add/remove users or roles).")
@commands.has_permissions(administrator=True)
async def whitelist(ctx, action: str, target: MemberOrRoleReference):
    from security.security_features import exemption_command

    await exemption_command(ctx, ctx.bot.protection, action, target)


@bot.command(name="setup-antinuke", help="Setup anti-nuke settings for your server.")
@commands.has_permissions(administrator=True)
async def setup_antinuke(ctx):
    await show_security(ctx, bot.protection, "antinuke")


@bot.command(name="antinuke-status", help="Show the anti-nuke status.")
@commands.has_permissions(administrator=True)
async def antinuke_status(ctx):
    await show_security(ctx, bot.protection, "antinuke")


@bot.command(name="setguild-antinuke", help="Setup anti-nuke for your server.")
@commands.has_permissions(administrator=True)
async def setup_guild_antinuke(ctx):
    await setup_antinuke.callback(ctx)


from utilities.offline_games import install_games

install_games(bot)
bot.add_command(newyear)
install_countdowns(bot, BASE_DIR)
bot.add_command(shazam)

from community import settings, levels, events, music, panels

settings.install(bot, BASE_DIR)
from moderation.sticky import install as install_sticky

sticky_service = install_sticky(bot)
sticky_messages = sticky_service.records
levels.install(bot, BASE_DIR)
events.install(bot)
panels.install(bot)
music.install(bot)
install_utility_commands(bot, BASE_DIR)
install_diagnostics(bot)
install_archive_command(bot, BASE_DIR)
install_protection(bot, BASE_DIR)
install_panic(bot, BASE_DIR)
install_nickname(bot, BASE_DIR)
install_member_roles(bot, BASE_DIR)
install_honeypot(bot, BASE_DIR)
install_security_tools(bot)
install_reconciliation(bot, BASE_DIR)
install_doctor(bot, BASE_DIR, lastfm_client)
install_backups(bot, BASE_DIR)
bot.module_registry.install_all(bot, BASE_DIR)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        logger.error("Startup failed")
        raise SystemExit(
            "DISCORD_TOKEN is missing. Configure .env beside the bot script."
        )
    from management.monitor import install_monitor

    bot.local_monitor = install_monitor(bot)
    try:
        bot.run(DISCORD_TOKEN, log_handler=None)
    except Exception:
        logger.error("Startup failed")
        raise
