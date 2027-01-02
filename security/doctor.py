import asyncio
import os
from contextlib import closing
import sqlite3
from time import monotonic, time

import discord
from discord.ext import commands

from community.events import log_channels
from core import metrics, theme
from core.command_ui import OwnedView, card, field, UsageError
from core.permissions import has_permission
from database.database_backups import checked
from management import audio_node


def local_health(root):
    path = root / "actualic.sqlite3"
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            checked(db)
    except (sqlite3.Error, OSError, RuntimeError):
        database = "Unavailable · Run local Diagnostics and verify the latest backup."
    else:
        database = "Healthy · SQLite integrity passed."
    backups = root / "actualic_backups"
    try:
        newest = max(
            (
                int(path.stat().st_mtime)
                for pattern in (
                    "actualic-*.sqlite3",
                    "manual-*.sqlite3",
                    "release-*/before-cutover.sqlite3",
                )
                for path in backups.glob(pattern)
                if path.is_file()
            ),
            default=None,
        )
    except OSError:
        return database, "Degraded · Could not read the backup directory."
    if newest is None:
        return database, "Degraded · Create a backup in the local console."
    if time() - newest > 30 * 3600:
        return (
            database,
            f"Degraded · Newest copy <t:{newest}:R>. Check backup scheduling.",
        )
    return database, f"Present · Newest copy <t:{newest}:R>."


def destination(guild, channel_id, hint, *, private=False):
    channel = guild.get_channel(channel_id)
    if not isinstance(channel, discord.TextChannel):
        return f"Misconfigured · Choose an existing text channel with `{hint}`."
    if private and channel.permissions_for(guild.default_role).view_channel:
        return (
            f"Misconfigured · Restrict View Channel for @everyone, then run `{hint}`."
        )
    perms = channel.permissions_for(guild.me)
    required = ("view_channel", "send_messages", "embed_links")
    missing = [
        key.replace("_", " ").title() for key in required if not getattr(perms, key)
    ]
    if missing:
        return f"Misconfigured · Give Actualic {', '.join(missing)} in the destination."
    return "Healthy · Destination permissions pass."


def lastfm_health(configured, recent, now):
    if not configured:
        return "Unavailable · Configure the Last.fm API key locally."
    last = recent.get("last_seen", {})
    success = last.get("lastfm_success", 0)
    failure = max(last.get("lastfm_error", 0), last.get("lastfm_429", 0))
    order = recent.get("event_order", {})
    more_recent_failure = max(order.get("lastfm_error", 0), order.get("lastfm_429", 0))
    if (
        failure
        and now - failure <= 900
        and (
            more_recent_failure > order.get("lastfm_success", 0)
            if order
            else failure >= success
        )
    ):
        state = "Degraded · Last.fm recently failed or rate-limited requests."
    elif success and now - success <= 900:
        state = "Healthy · A recent Last.fm request succeeded."
    else:
        state = "Unverified · No recent live request."
    if success:
        state += f" Last success <t:{success}:R>."
    if failure and now - failure <= 900:
        state += f" Recent failure <t:{failure}:R>."
    return state


def worker_checks(bot, recent, now):
    seen, order = recent.get("last_seen", {}), recent.get("event_order", {})
    rows = []
    for name, label, max_age in (
        ("database_maintenance", "Backups", 7 * 3600),
        ("moderation_recovery", "Moderation recovery", 180),
        ("starboard_retries", "Starboard recovery", 900),
        ("clownboard_retries", "Clownboard recovery", 900),
        ("message_recovery", "Message retention", 1200),
        ("newyear_worker", "Scheduled greetings", 120),
    ):
        job = getattr(bot, name, None)
        if name == "newyear_worker" and job is None:
            continue
        if name == "message_recovery":
            cog = bot.get_cog("MessageRecovery") if hasattr(bot, "get_cog") else None
            if cog is None:
                continue
            job = cog.prune
        success, error = name + "_success", name + "_error"
        stamp, failure = seen.get(success, 0), seen.get(error, 0)
        if job is None or not job.is_running():
            state = "Stopped"
        elif (
            failure
            and now - failure <= max_age
            and order.get(error, 0) > order.get(success, 0)
        ):
            state = f"Degraded · failed <t:{failure}:R>"
        elif stamp and now - stamp <= max_age:
            state = "Healthy"
        elif stamp:
            state = "Stale"
        else:
            state = "Awaiting first successful sweep"
        if stamp:
            state += f" · Last success <t:{stamp}:R>"
        rows.append((label, state))
    return rows


def worker_health(bot, recent, now):
    return "\n".join(
        f"**{label}** · {state}" for label, state in worker_checks(bot, recent, now)
    )


def audio_health(password):
    if not password:
        return "Unavailable · Configure Lavalink locally."
    if not os.getenv("ACTUALIC_LAVALINK_PORT") and not (audio_node.HOME / "Lavalink.jar").is_file():
        return "Unverified · No managed Lavalink installation found locally."
    if audio_node.ready(password):
        return "Healthy · Local Lavalink responded to an authenticated check."
    return (
        "Degraded · Check Java, Lavalink credentials and source plugins in the console."
    )


def report(prefix, sections, *, detailed=False):
    colours = (theme.SUCCESS, theme.WARNING, theme.CRITICAL)
    indicators = ("🟢", "🟠", "🔴")
    highest = 0
    lines = {}
    for section, rows in sections:
        lines[section] = []
        for label, value in rows:
            status, _, detail = value.partition(" · ")
            if status == "Off":
                if detailed:
                    lines[section].append(f"⚪ **{label}** · Off")
                continue
            level = (
                0
                if status in {"Healthy", "Present"}
                else 2 if label == "Database" and status == "Unavailable" else 1
            )
            highest = max(highest, level)
            display = detail or status
            if status in {"Stale", "Stopped", "Awaiting first successful sweep"}:
                display = value
            if not (detailed or level or label in {"Database", "Backups"}):
                display = ""
            suffix = f" · {display}" if display else ""
            lines[section].append(f"{indicators[level]} **{label}**{suffix}")
    level = highest
    status = ("All checked systems ready", "Needs attention", "Critical issue")[level]
    embed = card(
        "Actualic Doctor" + (" · Details" if detailed else ""),
        f"{indicators[level]} **{status}**\nOpen `{prefix}setup` for server settings.",
        colour=colours[level],
    )
    embed.remove_footer()
    embed.timestamp = None
    for section, entries in lines.items():
        if entries:
            field(embed, section, "\n".join(entries), inline=False)
    return embed


def install(bot, root, lastfm_client):
    health_lock = asyncio.Lock()
    health_cache = None
    health_expires = 0
    last_integrity = None
    health_sampled_at = float("-inf")

    async def snapshot(guild, prefix, *, detailed=False, refresh=False):
        nonlocal health_cache, health_expires, last_integrity, health_sampled_at
        if guild.me is None:
            raise UsageError(
                "Actualic is still loading this server. Try again shortly."
            )
        cfg = bot.community.config(guild.id)
        protection = bot.protection.config(guild.id)
        rows = {}
        perms = guild.me.guild_permissions
        missing = [
            label
            for key, label in (
                ("ban_members", "Ban Members"),
                ("kick_members", "Kick Members"),
                ("moderate_members", "Moderate Members"),
                ("view_audit_log", "View Audit Log"),
            )
            if not getattr(perms, key)
        ]
        rows["Moderation"] = (
            "Degraded · Grant only the permissions your enabled workflows need: "
            + ", ".join(missing)
            if missing
            else "Healthy · Keep Actualic’s highest role above the roles it moderates."
        )
        for label, module, key, hint, private in (
            ("Server logs", "logging", "eventlog", "eventlog #staff-logs", True),
            ("Starboard", "starboard", "starboard", "starboard #starboard", False),
            ("Clownboard", "clownboard", "clownboard", "clownboard #clownboard", False),
        ):
            saved = cfg.get(key, {})
            places = log_channels(saved) if key == "eventlog" else {saved.get("channel")}
            states = [destination(guild, place, prefix + hint, private=private) for place in places or {None}]
            rows[label] = (
                next((state for state in states if not state.startswith("Healthy")), states[0])
                if bot.community.enabled(guild.id, module)
                else f"Off · Open `{prefix}setup` to get started."
            )
        rows["Protection alerts"] = destination(
            guild,
            protection.get("alert_channel"),
            prefix + "protection alerts #staff-alerts",
            private=True,
        )
        tickets = [
            panel
            for panel in cfg.get("panels", {}).values()
            if panel.get("kind") == "ticket"
        ]
        ready = any(
            (category := guild.get_channel(panel.get("category")))
            and isinstance(category, discord.CategoryChannel)
            and category.permissions_for(guild.me).manage_channels
            and (role := guild.get_role(panel.get("staff")))
            and role != guild.default_role
            for panel in tickets
        )
        rows["Tickets"] = (
            "Off"
            if not bot.community.enabled(guild.id, "tickets")
            else (
                "Healthy · A ticket panel has an accessible category and staff role."
                if ready
                else f"Misconfigured · Review staff roles and category permissions, then run `{prefix}ticketpanel`."
            )
        )
        async with health_lock:
            now = monotonic()
            if (
                health_cache is None
                or now >= health_expires
                or (refresh and now - health_sampled_at >= 15)
            ):
                health_cache = await asyncio.gather(
                    asyncio.to_thread(local_health, root),
                    asyncio.to_thread(audio_health, os.getenv("LAVALINK_PASSWORD")),
                )
                if health_cache[0][0].startswith("Healthy"):
                    last_integrity = int(time())
                health_sampled_at = monotonic()
                health_expires = health_sampled_at + 60
        (database, backups), audio_status = health_cache
        if last_integrity:
            database += f" Last verified <t:{last_integrity}:R>."
        if not bot.community.enabled(guild.id, "music") and audio_status.startswith(
            "Unavailable"
        ):
            audio_status = "Off"
        audio = getattr(bot, "audio", None)
        if audio and audio.node_manager.available_nodes:
            audio_status += " Bot voice transport is connected to a node."
        recent, now = metrics.snapshot(), int(time())
        services = [
            ("Database", database),
            ("Backups", backups),
            ("Audio", audio_status),
            ("Last.fm", lastfm_health(bool(lastfm_client.api_key), recent, now)),
        ]
        ops = vars(bot).get("staff_ops")
        links = getattr(ops, "links", None)
        if links is not None:
            from security.link_checks import feed_health
            from security.scam_links import doctor_row

            enabled = bool(ops.config(guild).get("scam", {}).get("enabled"))
            try:
                summary = await asyncio.to_thread(links.summary, guild.id, now)
                services.append(("Scam links", doctor_row(summary, enabled, feed_health(ops, enabled))))
            except (OSError, sqlite3.Error):
                services.append(("Scam links", "Degraded · The scam link store couldn't be read."))
        if detailed and recent.get("message_capture_busy"):
            skipped = recent["message_capture_busy"]
            stamp = recent["last_seen"]["message_capture_busy"]
            services.append(("Recovery capture", f"Healthy · {skipped:,} skipped while busy since startup. Last <t:{stamp}:R>."))
        return report(
            prefix,
            (
                ("Server setup", rows.items()),
                ("Services", services),
                ("Background tasks", worker_checks(bot, recent, now)),
            ),
            detailed=detailed,
        )

    class DoctorView(OwnedView):
        def __init__(self, ctx):
            super().__init__(ctx)
            self.timeout = 300
            self.guild = ctx.guild
            self.prefix = ctx.clean_prefix
            self.detailed = False
            self.lock = asyncio.Lock()
            self.next_refresh = 0

        async def update(self, interaction, *, toggle=False):
            await interaction.response.defer()
            async with self.lock:
                if monotonic() < self.next_refresh:
                    await interaction.followup.send(
                        "Try again in a moment.", ephemeral=True
                    )
                    return
                self.next_refresh = monotonic() + 2
                guild = bot.get_guild(self.guild.id)
                detailed = not self.detailed if toggle else self.detailed
                embed = (
                    await snapshot(
                        guild, self.prefix, detailed=detailed, refresh=not toggle
                    )
                    if guild
                    else None
                )
                try:
                    actor = (
                        await guild.fetch_member(interaction.user.id) if guild else None
                    )
                except discord.HTTPException:
                    actor = None
                if (
                    embed is None
                    or actor is None
                    or not has_permission(actor, "manage_guild")
                ):
                    await interaction.followup.send(
                        "You need Manage Server to view this report.", ephemeral=True
                    )
                    return

                self.detailed = detailed
                self.details.label = "Summary" if detailed else "Detailed diagnostics"
                await interaction.edit_original_response(embed=embed, view=self)

        @discord.ui.button(label="Refresh", style=discord.ButtonStyle.primary)
        async def refresh(self, interaction, button):
            await self.update(interaction)

        @discord.ui.button(
            label="Detailed diagnostics", style=discord.ButtonStyle.secondary
        )
        async def details(self, interaction, button):
            await self.update(interaction, toggle=True)

    @bot.command(help="Check server setup, service health and backup age.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.cooldown(1, 30, commands.BucketType.guild)
    async def doctor(ctx):
        guild = ctx.guild
        embed = await snapshot(guild, ctx.clean_prefix)
        actor = guild.get_member(ctx.author.id)
        if actor is None or not has_permission(actor, "manage_guild"):
            raise UsageError("You need Manage Server to view setup diagnostics.")
        view = DoctorView(ctx)
        try:
            view.message = await ctx.author.send(
                embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden:
            raise UsageError("Turn on DMs to get your setup report.") from None
        await ctx.send("📬 Sent your setup report by DM.")
