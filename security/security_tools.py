from collections import OrderedDict
from time import monotonic

import discord
from discord.ext import commands

from core.command_ui import card, field, UsageError
from core.permissions import has_permission
from security.security_setup import AuditPrompt, ServerSetupView, SetupView, show_security


def staff_command(callback):
    callback = commands.has_guild_permissions(administrator=True)(callback)
    callback = commands.guild_only()(callback)
    return commands.cooldown(2, 10, commands.BucketType.member)(callback)


def install_security_tools(bot):
    service = bot.protection

    @bot.command(name="setup", help="Open the guided server configuration centre.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.cooldown(2, 15, commands.BucketType.member)
    async def server_setup(ctx):
        view = ServerSetupView(ctx, service)
        embed = card("Server setup", "Choose a feature below. Actualic will open its settings or show what to run.")
        field(embed, "New server?", f"`{ctx.clean_prefix}autosetup` walks you through a starter configuration.", inline=False)
        field(embed, "Check permissions", f"`{ctx.clean_prefix}doctor` sends you a private readiness report.", inline=False)
        embed.timestamp = None
        embed.remove_footer()
        view.message = await ctx.send(embed=embed, view=view)

    @bot.group(
        case_insensitive=True,
        invoke_without_command=True,
        help="Server security dashboard, audit, raid settings and setup.",
    )
    @staff_command
    async def security(ctx):
        await show_security(ctx, service)

    @security.command(
        name="audit",
        help="Review privileged roles, channel overrides and protection settings.",
    )
    @staff_command
    async def audit(ctx):
        view = AuditPrompt(ctx, service)
        view.message = await ctx.send(view=view)

    @security.command(
        name="dashboard", help="Show protection modes and recommended actions."
    )
    @staff_command
    async def show_dashboard(ctx):
        await show_security(ctx, service)

    monitor = JoinMonitor(service)
    bot.join_monitor = monitor
    bot.add_listener(monitor.joined, "on_member_join")

    @security.command(
        name="raid", help="Join alerts: ?security raid alerts 8 30, off, or status."
    )
    @staff_command
    async def raid(ctx, mode: str = "status", count: int = None, seconds: int = None):
        mode = mode.lower()
        if mode == "status" and count is None and seconds is None:
            await show_security(ctx, service)
            return
        if (
            mode not in ("off", "alerts", "contain")
            or ((count is None) != (seconds is None))
            or (mode == "off" and count is not None)
        ):
            raise UsageError(
                "Use `?security raid alerts|contain [count seconds]`, `off`, or `status`."
            )
        changes = {"raid_mode": mode}
        if mode != "off":
            service.validate_alert_channel(ctx.guild)
        if mode == "contain":
            if not has_permission(ctx.author, "administrator"):
                raise commands.MissingPermissions(["administrator"])
            if not ctx.guild.me.guild_permissions.administrator:
                raise commands.BotMissingPermissions(["administrator"])
        if count is not None:
            if not (2 <= count <= 100 and 5 <= seconds <= 300):
                raise UsageError("Choose 2–100 accounts and a window of 5–300 seconds.")
            changes.update(raid_count=count, raid_seconds=seconds)
        await service.change(ctx.guild.id, changes)
        monitor.windows.pop(ctx.guild.id, None)
        await show_security(ctx, service)

    @security.command(
        name="setup", help="Choose a moderator channel and preview alerts-only setup."
    )
    @staff_command
    async def setup(ctx):
        view = SetupView(ctx, service)
        view.message = await ctx.send(embed=view.embed(), view=view)


class JoinMonitor:
    def __init__(self, service):
        self.service = service
        self.windows = OrderedDict()
        self.last_containment = OrderedDict()
        self.bursts = OrderedDict()

    def burst_recent(self, guild_id, seconds=600):
        """Whether a rapid-join alert fired here recently. Web verification uses it as a review signal."""
        stamp = self.bursts.get(guild_id)
        return stamp is not None and monotonic() - stamp <= seconds

    async def joined(self, member):
        guild = member.guild
        cfg = self.service.config(guild.id)
        if (
            cfg["raid_mode"] not in {"alerts", "contain"}
            or not cfg["alert_channel"]
            or member.bot
        ):
            return
        now = monotonic()
        recent = self.windows.get(guild.id, {})
        recent = {uid: t for uid, t in recent.items() if t > now - cfg["raid_seconds"]}
        recent[member.id] = now
        triggered = len(recent) >= cfg["raid_count"]
        self.service.bounded(
            self.windows, guild.id, {} if triggered else recent, limit=2048
        )
        if not triggered:
            return
        self.service.bounded(self.bursts, guild.id, now, limit=2048)
        result = "Review recent joins."
        if (
            cfg["raid_mode"] == "contain"
            and now - self.last_containment.get(guild.id, -1000)
            >= max(60, cfg["raid_seconds"])
            and not self.service.exempt(guild, member.id, member)
            and 0
            <= (discord.utils.utcnow() - member.created_at).total_seconds()
            < 86400
        ):
            current = self.service.config(guild.id)
            if current == cfg:
                try:
                    self.service.validate_alert_channel(guild)
                    self.service.bounded(
                        self.last_containment, guild.id, now, limit=2048
                    )
                    result = await self.service.quarantine.apply(
                        guild,
                        member.id,
                        "Raid threshold crossed by an account younger than one day",
                    )
                except (
                    commands.CommandError,
                    discord.HTTPException,
                    OSError,
                    RuntimeError,
                ):
                    result = "Containment could not be confirmed. Review the quarantine record."
        await self.service.alert(
            guild,
            "Rapid member joins",
            f"{len(recent)} distinct accounts joined in {cfg['raid_seconds']} seconds. {result}",
            key="join-raid",
        )


