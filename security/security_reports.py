"""Read-only security summaries: the permission audit, protection states and the overview card."""

from core import theme
from core.application_emojis import prefix
from core.command_input import duration_label
from core.command_ui import card, field, usage_text, UsageError

SENSITIVE = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "mention_everyone",
)


def audit_roles(guild):
    for role in guild.roles:
        perms = [p.replace("_", " ") for p in SENSITIVE if getattr(role.permissions, p)]
        if perms:
            yield role.mention, ", ".join(perms)


def alert_problems(guild, service):
    """What stops alerts from reaching staff, or lets everyone read them."""
    cfg = service.config(guild.id)
    try:
        service.validate_alert_channel(guild)
    except UsageError as error:
        yield (
            "Choose **Set up alerts** and select a staff channel."
            if not cfg["alert_channel"]
            else str(error)
        )
    else:
        channel = guild.get_channel(cfg["alert_channel"])
        if channel.permissions_for(guild.default_role).view_channel:
            yield "Everyone can view the alert channel. Review access before posting moderation details."
    if cfg["antinuke"] != "off" and not guild.me.guild_permissions.view_audit_log:
        yield "Grant Actualic View Audit Log to receive anti-nuke events."


def recommendations(guild, service):
    cfg = service.config(guild.id)
    yield from alert_problems(guild, service)
    if cfg["antinuke"] == "off":
        yield "Open **Anti-nuke** and choose **Enable alerts only** to monitor destructive actions."
    if cfg["automod"] == "off":
        yield "Open **Spam filter** and choose **Enable spam alerts** to monitor message floods."
    if cfg["raid_mode"] == "off":
        yield "Enable join alerts with `?security raid alerts`."


def audit_report(ctx, service):
    embed = card(
        "Server security audit",
        "Review each grant with your staff. Listed permissions can be intentional.",
        ctx=ctx,
    )
    for name, value in audit_roles(ctx.guild):
        embed.add_field(name="Privileged role", value=f"{name} · {value}", inline=False)
    for channel in ctx.guild.channels:
        overwrite = channel.overwrites_for(ctx.guild.default_role)
        grants = [
            p.replace("_", " ")
            for p in SENSITIVE
            if getattr(overwrite, p, None) is True
        ]
        if grants:
            embed.add_field(
                name="Explicit @everyone channel grant",
                value=f"{channel.mention} · {', '.join(grants)}",
                inline=False,
            )
    for item in recommendations(ctx.guild, service):
        embed.add_field(name="Configuration review", value=item, inline=False)
    if not embed.fields:
        field(embed, "Result", "No findings in the checks performed.")
    return embed


def spam_response(cfg):
    if cfg["automod"] == "delete" and cfg["spam_timeout"]:
        return f"delete, alert and time out for {duration_label(cfg['spam_timeout'])}"
    return {"off": "off", "alerts": "alert staff", "delete": "delete and alert"}[cfg["automod"]]


def protection_states(cfg):
    """(on, one line saying what it does) for each protection on the overview."""
    trigger = ("first qualifying action" if cfg["preset"] == "harsh"
               else f"{cfg['threshold']} actions in {cfg['window']}s")
    antinuke = {"alerts": f"alert staff · {trigger}", "quarantine": f"quarantine · {trigger}"}
    recovery = {"approval": "staff approve each restore", "auto": "restores on its own"}
    joins = f"{cfg['raid_count']} accounts in {cfg['raid_seconds']}s"
    return (
        (cfg["antinuke"] != "off", f"Anti-nuke · {antinuke.get(cfg['antinuke'], cfg['antinuke'])}"),
        (cfg["automod"] != "off", f"Spam filter · {spam_response(cfg)}"),
        (cfg["raid_mode"] != "off", "Join alerts · " + (
            "off" if cfg["raid_mode"] == "off" else
            f"{'contain' if cfg['raid_mode'] == 'contain' else 'alert staff'} · {joins}")),
        (cfg["recovery"] != "off", f"Channel recovery · {recovery.get(cfg['recovery'], cfg['recovery'])}"),
    )


def dashboard(ctx, service):
    cfg = service.config(ctx.guild.id)
    states = protection_states(cfg)
    on = [line for active, line in states if active]
    off = [line for active, line in states if not active]
    embed = card("Server protection", f"## {len(on)} of {len(states)} protections on", colour=theme.SECURITY)
    embed.remove_footer()
    embed.timestamp = None
    if on:
        field(embed, "Watching", "\n".join(prefix("reply_success", line) for line in on), inline=False)
    if off:
        field(embed, "Switched off", "\n".join(prefix("reply_error", line) for line in off), inline=False)
    channel = ctx.guild.get_channel(cfg["alert_channel"] or 0)
    if on:
        field(embed, "Alerts go to", channel.mention if channel else "Nowhere yet, so staff won't hear about problems")
        # Only real problems. A protection someone switched off isn't one.
        if problem := next(alert_problems(ctx.guild, service), None):
            field(embed, "Needs fixing", usage_text(ctx, problem), inline=False)
    return embed
