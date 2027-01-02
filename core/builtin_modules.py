from functools import partial
from importlib import import_module

from core.modules import Module


def make_cog(path, name, args, ctx):
    values = {
        "bot": ctx.bot,
        "root": ctx.runtime,
        "lastfm": getattr(ctx.bot, "lastfm_service", None),
    }
    if "lastfm" in args and values["lastfm"] is None and not ctx.offline:
        return None
    return getattr(import_module(path), name)(*(values[arg] for arg in args))


def hook(path, name):
    return lambda *args: getattr(import_module(path), name)(*args)


def nothing(root, guild):
    pass


def cog(name, title, path, cls, *, args=("bot",), background=False, forgets=False, keeps=False, optional=False):
    return Module(
        name=name, title=title, configurable=False,
        cogs=(partial(make_cog, path, cls, args),), background=background, optional=optional,
        files=(path.replace(".", "/") + ".py",),
        forget_member=hook(path, "forget_member") if forgets else None,
        forget_guild=hook(path, "forget_guild") if forgets else None,
        left_guild=nothing if keeps else None,
    )


def run_installer(path, name, args, ctx):
    values = {"bot": ctx.bot, "root": ctx.runtime}
    if "lastfm_client" in args:
        values["lastfm_client"] = ctx.bot.lastfm_service.client
    return getattr(import_module(path), name)(*(values[arg] for arg in args))


def installer(name, title, path, callback="install", args=("bot", "root"), optional=False):
    return Module(name=name, title=title, configurable=False, optional=optional,
                  install=partial(run_installer, path, callback, args),
                  files=(path.replace(".", "/") + ".py",))


async def staff_operations(ctx):
    from security.ops_cog import start_staff_operations

    await start_staff_operations(ctx.bot, ctx.runtime, offline=ctx.offline)


BUILTIN = (
    Module(name="staff-operations", title="Staff operations", configurable=False, setup=staff_operations,
           files=("security/ops_cog.py", "security/staff_commands.py")),
    installer("general", "Help and status", "core.general_commands", args=("bot",)),
    installer("now-playing", "Now playing", "lastfm.now_playing", args=("bot",)),
    installer("profiles", "Member profiles", "community.profile_commands", args=("bot",)),
    installer("snipe", "Snipe", "community.snipe"),
    installer("antinuke-shortcuts", "Older anti-nuke commands", "security.antinuke_shortcuts", args=("bot",)),
    installer("offline-games", "Offline games", "utilities.offline_games", "install_games", ("bot",), optional=True),
    installer("service-commands", "Countdowns and sound recognition", "utilities.service_commands", optional=True),
    installer("community-settings", "Community settings", "community.settings"),
    installer("custom-responses", "Custom responses", "community.responses"),
    installer("sticky-messages", "Sticky messages", "moderation.sticky", args=("bot",)),
    installer("levels", "Levels", "community.levels"),
    installer("guild-events", "Guild events", "community.events", args=("bot",)),
    installer("community-panels", "Community panels", "community.panels", args=("bot",)),
    installer("music", "Voice playback", "community.music", args=("bot",)),
    installer("utilities", "Utility commands", "utilities.utility_features", "install_utility_commands"),
    installer("message-archive", "Message archive", "moderation.archive_features", "install_archive_command"),
    installer("protection", "Protection", "security.protection_commands", "install_protection"),
    installer("panic", "Panic lockdown", "security.panic", "install_panic"),
    installer("nickname", "Nickname", "moderation.nickname", "install_nickname"),
    installer("member-roles", "Member roles", "moderation.member_roles"),
    installer("server-commands", "Server commands", "moderation.server_commands", args=("bot",)),
    Module(name="timed-roles", title="Image mutes and timed roles", configurable=False, background=True,
           cogs=(partial(make_cog, "moderation.member_roles", "TimedRoles", ("bot", "root")),),
           files=("moderation/member_roles.py",), forget_guild=hook("moderation.member_roles", "forget_guild"),
           forget_member=hook("moderation.member_roles", "forget_member")),
    installer("honeypot", "Honeypot", "security.honeypot_features", "install_honeypot"),
    installer("security-tools", "Security tools", "security.security_tools", "install_security_tools", ("bot",)),
    installer("moderation-reconciliation", "Moderation reconciliation", "moderation.reconciliation"),
    installer("setup-doctor", "Setup doctor", "security.doctor", args=("bot", "root", "lastfm_client")),
    installer("database-backups", "Database backups", "database.database_backups", "install_backups"),
    cog("applications", "Applications", "security.applications", "Applications"),
    cog("community", "Community commands", "utilities.community_commands", "CommunityCommands",
        args=("bot", "root"), background=True, forgets=True),
    cog("fortnite", "Fortnite", "utilities.fortnite", "Fortnite", args=(), optional=True),
    cog("message-effects", "Message effects", "utilities.message_effects", "MessageEffects", optional=True),
    cog("bad-words", "Bad Words", "security.badwords", "BadWords"),
    cog("message-recovery", "Saved messages", "security.message_recovery", "MessageRecovery",
        args=("bot", "root"), background=True),
    cog("chat-backup", "Chat backup", "security.chat_backup", "ChatBackup",
        args=("bot", "root"), background=True),
    cog("listening-milestones", "Listening milestones", "lastfm.milestones", "ListeningMilestones",
        args=("bot", "lastfm", "root"), background=True, optional=True),
    cog("emoji-tools", "Emoji tools", "utilities.emoji_tools", "EmojiTools", optional=True),
    cog("auto-role", "Auto role", "community.auto_role", "AutoRole"),
    cog("web-verification", "Web verification", "security.web_verification", "WebVerification",
        args=("bot", "root")),
    cog("permission-doctor", "Permission Doctor", "security.permission_doctor", "PermissionDoctor"),
    cog("privacy", "Privacy", "community.privacy", "Privacy"),
    cog("retention", "Retention", "community.retention", "Retention", args=("bot", "root"), background=True),
    cog("voice-rooms", "Voice rooms", "community.voice_rooms", "VoiceRooms", background=True),
    cog("media-downloads", "Media downloads", "utilities.media_download", "MediaDownloads", background=True, optional=True),
    cog("web-screenshots", "Website screenshots", "utilities.web_screenshot", "WebScreenshots", optional=True),
    cog("image-safety", "Image safety", "security.image_safety", "ImageSafety", background=True),
    cog("onboarding", "Onboarding", "community.onboarding", "Onboarding"),
    cog("personas", "Personas", "community.personas", "Personas", args=("bot", "root"), forgets=True, keeps=True),
    cog("presence", "Status line", "core.presence", "Presence", args=("bot", "root"), background=True, optional=True),
    cog("status-notes", "Status notes", "core.presence", "StatusNotes", args=("bot", "root"), background=True, optional=True),
    cog("server-notes", "New server notes", "utilities.owner_panel", "ServerNotes", optional=True),
    cog("inspirations", "Inspirations", "community.inspirations", "Inspirations", optional=True),
    cog("crowns", "Crowns", "lastfm.crowns", "Crowns", args=("bot", "root"), optional=True),
    cog("citrus", "Citrus scripts", "utilities.citrus_scripts", "Citrus", args=("bot", "root"), forgets=True),
    "core.aliases",
    "core.access",
    "community.economy",
    "community.ask",
    "community.calls",
    "security.file_checks",
    "community.suggestions",
    "community.server_stats",
    "moderation.reason_templates",
    "moderation.uwulock",
    "moderation.fake_permissions",
    "utilities.fun_commands",
    "utilities.fun_games",
    "lastfm.music_games",
    "utilities.quotes",
    "community.families",
    "community.stats_fm",
    "community.listening_card",
    "community.nonsense",
    "security.invite_links",
    "community.server_backup",
    cog("plans", "Reminders and events", "utilities.polls", "Plans", args=("bot", "root"), background=True, forgets=True),
    cog("giveaways", "Giveaways", "community.giveaways", "Giveaways", args=("bot", "root"), background=True),
    cog("birthdays", "Birthdays", "community.birthdays", "Birthdays", args=("bot", "root"), optional=True),
    cog("confessions", "Confessions", "community.confessions", "Confessions", args=("bot", "root"), background=True),
    cog("social", "Social feeds", "community.social", "Social", args=("bot", "root"), optional=True),
)
