"""Built-in feature cogs, in startup order."""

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


def cog(name, title, path, cls, *, args=("bot",), background=False):
    return Module(
        name=name, title=title, configurable=False,
        cogs=(partial(make_cog, path, cls, args),), background=background,
        files=(path.replace(".", "/") + ".py",),
    )


BUILTIN = (
    cog("applications", "Applications", "security.applications", "Applications"),
    cog("community", "Community commands", "utilities.community_commands", "CommunityCommands"),
    cog("fortnite", "Fortnite", "utilities.fortnite", "Fortnite", args=()),
    cog("message-effects", "Message effects", "utilities.message_effects", "MessageEffects"),
    cog("bad-words", "Bad Words", "security.badwords", "BadWords"),
    cog("message-recovery", "Message recovery", "security.message_recovery", "MessageRecovery",
        args=("bot", "root"), background=True),
    cog("chat-backup", "Chat backup", "security.chat_backup", "ChatBackup",
        args=("bot", "root"), background=True),
    cog("listening-milestones", "Listening milestones", "lastfm.milestones", "ListeningMilestones",
        args=("bot", "lastfm", "root"), background=True),
    cog("emoji-tools", "Emoji tools", "utilities.emoji_tools", "EmojiTools"),
    cog("auto-role", "Auto role", "community.auto_role", "AutoRole"),
    cog("web-verification", "Web verification", "security.web_verification", "WebVerification",
        args=("bot", "root")),
    cog("permission-doctor", "Permission Doctor", "security.permission_doctor", "PermissionDoctor"),
    cog("privacy", "Privacy", "community.privacy", "Privacy"),
    cog("retention", "Retention", "community.retention", "Retention", args=("bot", "root"), background=True),
    cog("voice-rooms", "Voice rooms", "community.voice_rooms", "VoiceRooms", background=True),
    cog("media-downloads", "Media downloads", "utilities.media_download", "MediaDownloads", background=True),
    cog("image-safety", "Image safety", "security.image_safety", "ImageSafety", background=True),
    cog("onboarding", "Onboarding", "community.onboarding", "Onboarding"),
    cog("personas", "Personas", "community.personas", "Personas"),
    cog("inspirations", "Inspirations", "community.inspirations", "Inspirations"),
    cog("crowns", "Crowns", "lastfm.crowns", "Crowns", args=("bot", "root")),
    "community.suggestions",
    "moderation.reason_templates",
    cog("giveaways", "Giveaways", "community.giveaways", "Giveaways", args=("bot", "root"), background=True),
    cog("birthdays", "Birthdays", "community.birthdays", "Birthdays", args=("bot", "root")),
    cog("confessions", "Confessions", "community.confessions", "Confessions", args=("bot", "root"), background=True),
    cog("social", "Social feeds", "community.social", "Social", args=("bot", "root")),
)
