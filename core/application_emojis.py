"""Verified application emoji bindings for the two Actualic applications."""

import asyncio
import os

import discord

MAPPINGS = {'1547018483940982844': {'diag_backup': 1577663771319472209,
                         'diag_bug': 1577663773035200652,
                         'diag_latency': 1577663774503079958,
                         'diag_server': 1577660852247470241,
                         'diag_uptime': 1577663776499433605,
                         'lastfm_brand': 1577660855581941850,
                         'lastfm_loved': 1577663778244534302,
                         'lastfm_scrobble': 1577663779943092274,
                         'lastfm_top': 1577663781343993998,
                         'mod_ban': 1577663783310983180,
                         'mod_kick': 1577663785328582668,
                         'mod_lock': 1577663787069341810,
                         'mod_timeout': 1577663789233479863,
                         'mod_unlock': 1577663791154466888,
                         'mod_warn': 1577663792660348981,
                         'music_pause': 1577663794715566230,
                         'music_play': 1577663796678361109,
                         'music_queue': 1577663798280724582,
                         'music_repeat': 1577663799639543860,
                         'music_shuffle': 1577663801464066138,
                         'music_skip': 1577663803552702465,
                         'music_volume': 1577663805595586660,
                         'recovery_restore': 1577663807369642164,
                         'reply_error': 1577663809026396191,
                         'reply_help': 1577663810670698559,
                         'reply_info': 1577663813803581532,
                         'reply_loading': 1577663815720370238,
                         'reply_success': 1577663817733636106,
                         'security_panic': 1577663819210293310,
                         'starboard_featured': 1577663820887892118,
                         'starboard_pin': 1577663822309625989,
                         'starboard_star': 1577663824381739019,
                         'ticket_open': 1577663826177036369,
                         'voice_block': 1580695040445915166,
                         'voice_claim': 1580695042127962443,
                         'voice_hide': 1580695044090888192,
                         'voice_limit': 1580695054606016592,
                         'voice_permit': 1580695056031948830,
                         'voice_rename': 1580695057168859227,
                         'voice_reveal': 1580695058590597257,
                         'voice_room': 1580695060486557779,
                         'voice_transfer': 1580695064718610462},
 '1575483811410616351': {'diag_backup': 1577663426963050611,
                         'diag_bug': 1577663428779311188,
                         'diag_latency': 1577663431132184616,
                         'diag_server': 1577660341775769683,
                         'diag_uptime': 1577663432746860624,
                         'lastfm_brand': 1577660345173147709,
                         'lastfm_loved': 1577663434290626581,
                         'lastfm_scrobble': 1577663435905310815,
                         'lastfm_top': 1577663437964714144,
                         'mod_ban': 1577663439646621697,
                         'mod_kick': 1577663443979206758,
                         'mod_lock': 1577663445631766639,
                         'mod_timeout': 1577663447091384451,
                         'mod_unlock': 1577663448731484221,
                         'mod_warn': 1577663450505547950,
                         'music_pause': 1577663452858818691,
                         'music_play': 1577663454981001257,
                         'music_queue': 1577663457057185932,
                         'music_repeat': 1577663459305332821,
                         'music_shuffle': 1577663461083713668,
                         'music_skip': 1577663462803378378,
                         'music_volume': 1577663464472711229,
                         'recovery_restore': 1577663466141909133,
                         'reply_error': 1577663467739938857,
                         'reply_help': 1577663469480583311,
                         'reply_info': 1577663471397634048,
                         'reply_loading': 1577663472991477831,
                         'reply_success': 1577663474799214594,
                         'security_panic': 1577663477055750147,
                         'starboard_featured': 1577663479018688575,
                         'starboard_pin': 1577663480935354419,
                         'starboard_star': 1577663482818601131,
                         'ticket_open': 1577663484613890171,
                         'voice_block': 1580653886962667702,
                         'voice_claim': 1580653892348158236,
                         'voice_hide': 1580653898010730609,
                         'voice_limit': 1580653904042008617,
                         'voice_permit': 1580653909968560150,
                         'voice_rename': 1580653915844649021,
                         'voice_reveal': 1580653921716932719,
                         'voice_room': 1580653927588823090,
                         'voice_transfer': 1580653933494538431}}
ASSET_NAMES = {'1547018483940982844': {'diag_backup': 'diag_backup_md098cb',
                         'diag_bug': 'diag_bug_m1758d4',
                         'diag_latency': 'diag_latency_m1901c9',
                         'diag_server': 'diag_server_m7dcbc5',
                         'diag_uptime': 'diag_uptime_m9ef836',
                         'lastfm_brand': 'lastfm_brand_m59928e',
                         'lastfm_loved': 'lastfm_loved_m4483a1',
                         'lastfm_scrobble': 'lastfm_scrobble_mec9dd3',
                         'lastfm_top': 'lastfm_top_m4ee454',
                         'mod_ban': 'mod_ban_me91bb4',
                         'mod_kick': 'mod_kick_macb8e2',
                         'mod_lock': 'mod_lock_m698ed1',
                         'mod_timeout': 'mod_timeout_mb2e92d',
                         'mod_unlock': 'mod_unlock_m679607',
                         'mod_warn': 'mod_warn_m578407',
                         'music_pause': 'music_pause_m859362',
                         'music_play': 'music_play_mf15275',
                         'music_queue': 'music_queue_m66cfa0',
                         'music_repeat': 'music_repeat_m5c7435',
                         'music_shuffle': 'music_shuffle_me1d655',
                         'music_skip': 'music_skip_m0ea976',
                         'music_volume': 'music_volume_m13e66f',
                         'recovery_restore': 'recovery_restore_m93215b',
                         'reply_error': 'reply_error_m87f189',
                         'reply_help': 'reply_help_m2cf317',
                         'reply_info': 'reply_info_m053623',
                         'reply_loading': 'reply_loading_mabf689',
                         'reply_success': 'reply_success_m0d9e15',
                         'security_panic': 'security_panic_mbab53e',
                         'starboard_featured': 'starboard_featured_mf5e574',
                         'starboard_pin': 'starboard_pin_m8d87e9',
                         'starboard_star': 'starboard_star_m044fc6',
                         'ticket_open': 'ticket_open_ma371a1',
                         'voice_block': 'voice_block_m91b207',
                         'voice_claim': 'voice_claim_mee1eae',
                         'voice_hide': 'voice_hide_me7d164',
                         'voice_limit': 'voice_limit_m11738c',
                         'voice_permit': 'voice_permit_mf1637a',
                         'voice_rename': 'voice_rename_m31a996',
                         'voice_reveal': 'voice_reveal_m1ffe3f',
                         'voice_room': 'voice_room_mb1b57a',
                         'voice_transfer': 'voice_transfer_m6ba100'},
 '1575483811410616351': {'diag_backup': 'diag_backup_md098cb',
                         'diag_bug': 'diag_bug_m1758d4',
                         'diag_latency': 'diag_latency_m1901c9',
                         'diag_server': 'diag_server_m7dcbc5',
                         'diag_uptime': 'diag_uptime_m9ef836',
                         'lastfm_brand': 'lastfm_brand_m59928e',
                         'lastfm_loved': 'lastfm_loved_m4483a1',
                         'lastfm_scrobble': 'lastfm_scrobble_mec9dd3',
                         'lastfm_top': 'lastfm_top_m4ee454',
                         'mod_ban': 'mod_ban_me91bb4',
                         'mod_kick': 'mod_kick_macb8e2',
                         'mod_lock': 'mod_lock_m698ed1',
                         'mod_timeout': 'mod_timeout_mb2e92d',
                         'mod_unlock': 'mod_unlock_m679607',
                         'mod_warn': 'mod_warn_m578407',
                         'music_pause': 'music_pause_m859362',
                         'music_play': 'music_play_mf15275',
                         'music_queue': 'music_queue_m66cfa0',
                         'music_repeat': 'music_repeat_m5c7435',
                         'music_shuffle': 'music_shuffle_me1d655',
                         'music_skip': 'music_skip_m0ea976',
                         'music_volume': 'music_volume_m13e66f',
                         'recovery_restore': 'recovery_restore_m93215b',
                         'reply_error': 'reply_error_m87f189',
                         'reply_help': 'reply_help_m2cf317',
                         'reply_info': 'reply_info_m053623',
                         'reply_loading': 'reply_loading_mabf689',
                         'reply_success': 'reply_success_m0d9e15',
                         'security_panic': 'security_panic_mbab53e',
                         'starboard_featured': 'starboard_featured_mf5e574',
                         'starboard_pin': 'starboard_pin_m8d87e9',
                         'starboard_star': 'starboard_star_m044fc6',
                         'ticket_open': 'ticket_open_ma371a1',
                         'voice_block': 'voice_block_m91b207',
                         'voice_claim': 'voice_claim_mee1eae',
                         'voice_hide': 'voice_hide_me7d164',
                         'voice_limit': 'voice_limit_m11738c',
                         'voice_permit': 'voice_permit_mf1637a',
                         'voice_rename': 'voice_rename_m31a996',
                         'voice_reveal': 'voice_reveal_m1ffe3f',
                         'voice_room': 'voice_room_mb1b57a',
                         'voice_transfer': 'voice_transfer_m6ba100'}}
LOGICAL_NAMES = {'diag_backup_md098cb': 'diag_backup',
 'diag_bug_m1758d4': 'diag_bug',
 'diag_latency_m1901c9': 'diag_latency',
 'diag_server_m7dcbc5': 'diag_server',
 'diag_uptime_m9ef836': 'diag_uptime',
 'lastfm_brand_m59928e': 'lastfm_brand',
 'lastfm_loved_m4483a1': 'lastfm_loved',
 'lastfm_scrobble_mec9dd3': 'lastfm_scrobble',
 'lastfm_top_m4ee454': 'lastfm_top',
 'mod_ban_me91bb4': 'mod_ban',
 'mod_kick_macb8e2': 'mod_kick',
 'mod_lock_m698ed1': 'mod_lock',
 'mod_timeout_mb2e92d': 'mod_timeout',
 'mod_unlock_m679607': 'mod_unlock',
 'mod_warn_m578407': 'mod_warn',
 'music_pause_m859362': 'music_pause',
 'music_play_mf15275': 'music_play',
 'music_queue_m66cfa0': 'music_queue',
 'music_repeat_m5c7435': 'music_repeat',
 'music_shuffle_me1d655': 'music_shuffle',
 'music_skip_m0ea976': 'music_skip',
 'music_volume_m13e66f': 'music_volume',
 'recovery_restore_m93215b': 'recovery_restore',
 'reply_error_m87f189': 'reply_error',
 'reply_help_m2cf317': 'reply_help',
 'reply_info_m053623': 'reply_info',
 'reply_loading_mabf689': 'reply_loading',
 'reply_success_m0d9e15': 'reply_success',
 'security_panic_mbab53e': 'security_panic',
 'starboard_featured_mf5e574': 'starboard_featured',
 'starboard_pin_m8d87e9': 'starboard_pin',
 'starboard_star_m044fc6': 'starboard_star',
 'ticket_open_ma371a1': 'ticket_open',
 'voice_block_m91b207': 'voice_block',
 'voice_claim_mee1eae': 'voice_claim',
 'voice_hide_me7d164': 'voice_hide',
 'voice_limit_m11738c': 'voice_limit',
 'voice_permit_mf1637a': 'voice_permit',
 'voice_rename_m31a996': 'voice_rename',
 'voice_reveal_m1ffe3f': 'voice_reveal',
 'voice_room_mb1b57a': 'voice_room',
 'voice_transfer_m6ba100': 'voice_transfer'}
_active = {}
_ICON_PREFIXES = {
    "⚠️": "mod_warn",
    "⚠": "mod_warn",
    "✅": "reply_success",
    "❌": "reply_error",
    "❤️": "lastfm_loved",
    "⏳": "mod_timeout",
}


async def activate(bot):
    _active.clear()
    expected = MAPPINGS.get(str(bot.application_id))
    if not expected:
        return
    try:
        entries = await asyncio.wait_for(bot.fetch_application_emojis(), timeout=5)
    except (discord.HTTPException, OSError, TimeoutError):
        return
    logical_names = {ASSET_NAMES.get(str(bot.application_id), {}).get(name, name): name for name in expected}
    _active.update(
        (name, entry)
        for entry in entries
        if (name := logical_names.get(entry.name)) is not None
        and expected.get(name) == entry.id
        and entry.available
        and not entry.animated
    )

    animated_id = os.getenv("ACTUALIC_SHAZAM_EMOJI_ID", "")
    for entry in entries:
        if entry.available and entry.animated and entry.name == "shazam_loading" and str(entry.id) == animated_id:
            _active["shazam_loading"] = entry
            break


def icon(name, fallback=None):
    """Suitable for a Discord button, with a Unicode or label-only fallback."""
    return _active.get(name, fallback)


def prefix(name, text, *, limit=4096):
    """Leave wording and content limits intact when an emoji is unavailable."""
    emoji = icon(name)
    if emoji is None:
        return text
    result = f"{emoji} {text}" if text else str(emoji)
    return result if len(result) <= limit else text


def replace_leading(text, *, limit=4096):
    if isinstance(text, str):
        for original, name in _ICON_PREFIXES.items():
            if text.startswith(original):
                emoji = icon(name)
                result = (
                    str(emoji) + text[len(original) :] if emoji is not None else text
                )
                return result if len(result) <= limit else text
    return text


ACCENTS = {
    **dict.fromkeys(("music_play", "music_pause", "music_queue", "music_repeat",
                     "music_shuffle", "music_skip", "reply_help", "reply_loading",
                     "starboard_featured"), 0xDDD1FF),
    **dict.fromkeys(("diag_server", "diag_uptime", "reply_info"), 0x60D9FA),
    **dict.fromkeys(("diag_bug", "reply_success"), 0xCEFFE3),
    **dict.fromkeys(("diag_latency", "mod_warn", "mod_timeout", "mod_lock",
                     "starboard_star"), 0xFFD263),
    **dict.fromkeys(("lastfm_brand", "lastfm_loved", "lastfm_scrobble",
                     "starboard_pin"), 0xFFCAD5),
    **dict.fromkeys(("reply_error", "mod_ban"), 0xFF718F),
    "lastfm_top": 0xFFD263,
    "mod_kick": 0xFF9B62,
    # Voice rooms (artwork in assets/application-emojis).
    **dict.fromkeys(("voice_room", "voice_rename", "voice_limit", "voice_transfer"), 0xDDD1FF),
    **dict.fromkeys(("voice_hide", "voice_reveal"), 0x60D9FA),
    "voice_permit": 0xCEFFE3,
    "voice_block": 0xFF718F,
    "voice_claim": 0xFFD263,
}

COMMAND_ACCENTS = {
    "serverinfo": ("starboard_star", "⭐"),
    "botinfo": ("diag_bug", "🤖"),
    "uptime": ("diag_uptime", "🕒"),
    "ban": ("mod_ban", "🚫"),
    "kick": ("mod_kick", "↪️"),
    "mute": ("mod_timeout", "⏱️"),
    "warn": ("mod_warn", "⚠️"),
    "role": ("reply_info", "ℹ️"),
    "recovermessages": ("recovery_restore", "🔎"),
    "queue": ("music_queue", "🎵"),
    "play": ("music_play", "▶️"),
    "starboard": ("starboard_star", "⭐"),
    "backup": ("diag_backup", "💾"),
    "help": ("reply_help", "❔"),
    # Custom emoji only: no Unicode stand-in when the application emoji is missing.
    "unmute": ("mod_timeout", None),
    **dict.fromkeys(("purge", "unban", "nickname"), ("reply_success", None)),
    "timeoutlist": ("mod_timeout", None),
    "lock": ("mod_lock", None),
    "unlock": ("mod_unlock", None),
    "ticketpanel": ("ticket_open", None),
    "ticket": ("ticket_open", None),
    "cases": ("mod_warn", None),
    "casefind": ("mod_warn", None),
    "casehistory": ("mod_warn", None),
    "modstats": ("mod_warn", None),
    "ms": ("mod_warn", None),
    **dict.fromkeys(("security", "protection", "antinuke", "panic", "scam", "honeypot", "badwords",
                     "imagescan", "quarantine", "automod", "doctor", "incidents", "verification"),
                    ("security_panic", None)),
    "volume": ("music_volume", None),
    "nowplaying": ("music_play", None),
    "skip": ("music_skip", None),
    "shuffle": ("music_shuffle", None),
    "loop": ("music_repeat", None),
    "pause": ("music_pause", None),
    "rank": ("starboard_featured", None),
    "leaderboard": ("starboard_featured", None),
}
# Every other command gets its help category's emoji in the title (no recolouring).
CATEGORY_ICONS = {
    "Music": "music_play",
    "Last.fm": "lastfm_scrobble",
    "Moderation": "mod_warn",
    "Staff & safety": "security_panic",
    "Community": "starboard_star",
    "Server tools": "diag_server",
    "Fun": "starboard_featured",
    "Utilities": "diag_uptime",
}


# Titles that are the content itself (a verse, a search result, a member's name) stay plain.
PLAIN_TITLES = frozenset({"bible", "quran", "search", "avatar", "ui", "userinfo", "randomwiki", "shazam"})


def category_icon(command):
    from core.help_catalogue import CATEGORIES

    if command in PLAIN_TITLES:
        return None
    for category, names in CATEGORIES.items():
        if command in names:
            return CATEGORY_ICONS.get(category)
    return None


# Icons that say something happened, or is wrong. A neutral reply doesn't start with one.
ALARMING = frozenset({"reply_success", "mod_warn", "mod_ban", "mod_kick", "mod_timeout", "security_panic"})


def lead(embed, command, *, done=False):
    """Give a one-line reply an icon to start with: what happened, or else which part of Actualic is talking.

    Cards with a title or author have one already. Quotes, and fun commands whose text is the point, stay as written.
    """
    from core import theme

    text = embed.description
    if embed.title or embed.author.name or not text or starts_with_emoji(text) or text.startswith(">"):
        return embed
    colour = embed.colour.value if embed.colour is not None else None
    if done or colour == theme.SUCCESS:
        mark = "✅"  # Becomes Actualic's own icon where it has one, and so do the next two.
    elif colour == theme.WARNING:
        mark = "⚠️"
    elif colour == theme.ERROR:
        mark = "❌"
    else:
        name = COMMAND_ACCENTS.get(command, (None,))[0] or category_icon(command)
        if name is None or name in ALARMING:
            name = "reply_info"  # Nothing went wrong and nothing was done.
        plain = command in PLAIN_TITLES or command == "fm" or name == CATEGORY_ICONS["Fun"]
        mark = None if plain else icon(name)
    if not mark:
        return embed
    display = embed.copy()
    display.description = f"{mark} {text}"[:4096]
    return display


def starts_with_emoji(text):
    import unicodedata

    return bool(text) and (text[0] == "<" or unicodedata.category(text[0]) == "So")

def leading_icon(text):
    if isinstance(text, str):
        for original, name in _ICON_PREFIXES.items():
            if text.startswith(original):
                return name
        if text.startswith("<:"):
            name = text[2:].partition(":")[0]
            name = LOGICAL_NAMES.get(name, name)
            emoji = icon(name)
            if emoji is not None and text.startswith(str(emoji)):
                return name
    return None


def decorate_embed(embed, command):
    """Theme ordinary replies and give titles a custom emoji.

    Warning and error colours are left alone entirely; security cards keep their
    colour but still get an icon. Unicode stand-ins are only used for the original
    command accents, so instances without application emoji don't get stock emoji.
    """
    from core import theme

    if command == "ping":
        return embed
    colour = embed.colour.value if embed.colour is not None else None
    ordinary = colour is None or colour in {
        theme.PRIMARY, theme.NEUTRAL, theme.SUCCESS, theme.MUSIC, theme.COMMUNITY,
    }
    if not ordinary and colour != theme.SECURITY:
        return embed
    name = leading_icon(embed.title) or leading_icon(embed.description)
    prefix = None
    recolour = True
    if name is None:
        if command in COMMAND_ACCENTS:
            name, fallback = COMMAND_ACCENTS[command]
        else:
            name, fallback, recolour = category_icon(command), None, False
        prefix = icon(name, fallback) if name else None
    if not (ordinary and recolour and name in ACCENTS) and prefix is None:
        return embed
    display = embed.copy()
    if ordinary and recolour and name in ACCENTS:
        display.colour = ACCENTS[name]
    if prefix and display.title and not starts_with_emoji(display.title):
        title = f"{prefix} {display.title}"
        if len(title) <= 256:
            display.title = title
    return display
