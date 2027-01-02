from core import application_emojis as icons
import logging
from time import perf_counter
from core import metrics, own_commands, own_presses, slash_commands
from core.supervisor import finish, repeating_jobs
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
from utilities.owner_panel import panel
from utilities.utility_features import maintenance_notice
from core.clear_errors import problem_embed
from core.command_input import (
    send_command_error,
    send_slash_error,
    suggestions,
)
from core.command_ui import (
    MAIN_PREFIX,
    ActualicContext,
    UsageError,
    RestrictedView,
    send_embed_pages,
)
from moderation.authorization import check_target, require_moderation_scope
from moderation.commands import (
    apply_recorded_action,
    ban,
    ban_error,
    kick,
    kick_error,
    mute,
    mute_error,
    mw,
    nuke,
    purge,
    slowmode,
    delete,
    timeoutlist,
    unban,
    unban_error,
    unmute,
    unmute_error,
    warn,
    warn_error,
)
from moderation.case_commands import (
    CASE_LABELS,
    casefind,
    casehistory,
    casereason,
    cases,
    modstats,
    ms,
    parse_case_reference,
)
from core.modules import Registry
from discord.ext import commands
import aiohttp
import os
from dotenv import load_dotenv
from discord import app_commands
import asyncio
from database.storage import load_json, update_record
from itertools import chain, repeat
from core.update_announcer import UpdateAnnouncer
from lastfm.lastfm_client import LastFmClient
from lastfm.now_playing import NowPlaying
from lastfm.lastfm_features import (
    LastFmFeatures,
    install_lastfm_commands,
)

BASE_DIR = RUNTIME
BASE_DIR.mkdir(exist_ok=True)
load_dotenv(CONFIG / ".env", override=False)

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
LASTFM_API_KEY = os.getenv("LASTFM_API_KEY")
lastfm_client = LastFmClient(LASTFM_API_KEY, os.getenv("LASTFM_API_SECRET"))
DATA_FILE = BASE_DIR / "user_data.json"
COMMAND_PREFIX = MAIN_PREFIX


prefixes = {}
default_prefix = MAIN_PREFIX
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
        return await self.has_access(interaction)

    async def has_access(self, interaction):
        from core.access import MENUS, problem

        command = interaction.command
        if command is None or isinstance(command, commands.hybrid.HybridAppCommand):
            return True
        name = MENUS.get(command.name)
        reason = name and problem(self.client, interaction.guild, interaction.user, interaction.channel, name)
        if reason:
            await interaction.response.send_message(embed=problem_embed("You can’t use this here", reason), ephemeral=True)
        return not reason


class ActualicBot(commands.Bot):
    async def is_owner(self, user, /):
        return own_commands.as_owner(user) or await super().is_owner(user)

    async def invoke(self, ctx):
        from core.command_input import owner_settings_only
        from moderation.authorization import owner_or_shared

        if (
            ctx.command and owner_settings_only(ctx.command)
            and not owner_or_shared(self, getattr(ctx, "guild", None), getattr(ctx, "author", None), ctx.command)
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
        from core.aliases import apply

        return apply(await super().get_context(origin, cls=cls))

    async def setup_features(self, runtime=BASE_DIR, *, offline=False):
        if getattr(self, "module_registry", None) is None:
            self.module_registry = Registry.discover()
        await self.module_registry.setup_all(self, runtime, offline=offline)
        slash_commands.install(self)

    async def setup_hook(self):
        await icons.activate(self)
        from dashboard.server import start_dashboard

        await self.setup_features()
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
        if not await self.sync_slash_commands():
            self.slash_retry = asyncio.create_task(self.keep_syncing(), name="actualic-slash-sync")
        if self.update_announcer is not None:
            self.update_task = asyncio.create_task(
                self.update_announcer.run(), name="actualic-update-announcer"
            )

    async def sync_slash_commands(self):
        logger = logging.getLogger("actualic.lifecycle")
        try:
            self.release_synced_slash = await slash_commands.sync(self)
        except (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError) as error:
            logger.warning("Slash command sync failed; trying again later")
            print(f"Slash command sync failed: {type(error).__name__}; prefix commands can still start. Trying again later.")
            return False
        logger.info("Slash commands synced")
        return True

    async def keep_syncing(self, waits=(60, 300, 900, 3600)):
        for wait in chain(waits, repeat(waits[-1])):
            await asyncio.sleep(wait)
            if await self.sync_slash_commands():
                return

    async def close(self):
        for name in ("sessions_runner", "dashboard_runner"):
            runner = getattr(self, name, None)
            if runner:
                await finish(runner.cleanup())
        service = getattr(self, "lastfm_service", None)
        work = [getattr(self, name, None) for name in ("monitor_task", "update_task", "slash_retry")]
        work += [getattr(service, "sync_worker", None),
                 *getattr(self, "music_card_refreshes", {}).values(), *getattr(self, "music_retry_pickers", {}).values()]
        work = [task for task in work if task is not None and task is not asyncio.current_task()]
        for task in work:
            task.cancel()
        for loop in repeating_jobs(self):
            task = loop.get_task()
            if task is not None and not task.done():
                loop.cancel()
                work.append(task)
        await finish(asyncio.gather(*work, return_exceptions=True), 15)
        client = getattr(service, "client", None)
        if callable(getattr(client, "close", None)):
            await finish(client.close())
        from lastfm.artwork import close_artwork_session

        await finish(close_artwork_session())
        await finish(super().close(), 20)
        if hasattr(self, "audio"):
            await finish(self.audio.close())


bot = ActualicBot(
    tree_cls=ActualicTree,
    command_prefix=COMMAND_PREFIX,
    case_insensitive=True,
    intents=intents,
    allowed_mentions=discord.AllowedMentions.none(),
    status=discord.Status.idle,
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
    from moderation.authorization import owner_or_shared

    if owner_settings_only(ctx.command) and not owner_or_shared(getattr(ctx, "bot", None), ctx.guild, ctx.author, ctx.command):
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


@bot.check
async def owner_never_waits(ctx):
    from core.permissions import no_waiting

    if ctx.command.cooldown and await no_waiting(ctx.bot, ctx.author):
        ctx.command.reset_cooldown(ctx)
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
        await ctx.send(embed=problem_embed(
            "I don’t know that command", f"Did you mean {options}?\n-# See every command with `{prefix}help`.",
            prefix=prefix, example=False,
        ))
        return
    await send_command_error(ctx, error)


warning = "⚠️"
success = "✅"
error = "❌"


@bot.event
async def on_ready():
    lastfm_features.start_sync_worker()
    print("done")


def load_user_data():
    return load_json(DATA_FILE)


def save_user_data(user_id, record):
    update_record(DATA_FILE, user_id, lambda _: record)


user_data = load_user_data()


async def lastfm_request(method, **params):
    return await lastfm_client.request(method, **params)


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
bot.now_playing = NowPlaying(lastfm_features, lambda method, **params: lastfm_request(method, **params), lambda: user_data)


bot.add_command(ban)
bot.add_command(kick)
bot.add_command(mute)


bot.add_command(panel)


@bot.event
async def on_message_delete(message):
    if bot.protection.was_deleted(message.id):
        return
    await sticky_service.repost(message.channel, message.id)
    bot.snipes.remember(message)


@bot.event
async def on_message(message):
    if message.author.bot:
        if own_commands.signed(bot, message):
            await own_commands.run(bot, message)
        else:
            await own_presses.heard(bot, message)
        return
    if await bot.honeypot.handle(message):
        return
    if await slash_commands.filtered(bot, message):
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
    calls = bot.get_cog("Calls")
    if calls:
        calls.hear(message)
    ask = bot.get_cog("Ask")
    if not handled and not (ask and await ask.heard(message)):
        await bot.process_commands(message)
    if message.guild and bot.community.enabled(message.guild.id, "levels"):
        await bot.award_xp(message)


bot.add_command(purge)
bot.add_command(slowmode)
bot.add_command(delete)
bot.add_command(warn)
bot.add_command(unmute)
bot.add_command(unban)


bot.add_command(timeoutlist)
bot.add_command(nuke)
bot.add_command(mw)


bot.add_command(cases)
bot.add_command(casefind)
bot.add_command(casereason)
bot.add_command(casehistory)
bot.add_command(modstats)
bot.add_command(ms)


bot.module_registry.install_all(bot, BASE_DIR)
sticky_service = bot.sticky_service
sticky_messages = sticky_service.records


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
