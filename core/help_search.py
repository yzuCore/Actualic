from difflib import get_close_matches
from functools import lru_cache
import re
from weakref import WeakKeyDictionary

from core.aliases import exact, find, other_names
from core.command_ui import command_description, public_command

MOST = 30
CLOSE = 0.55
COMMON = frozenset("""a about actualic again all am an and any anyone anything are as at be bot can channel's command commands could
do does each every for from get give giving going has have help her him his how i if in into is it its just let like make making me
member members my need new of off on one or our out people person please put server server's set setting should so some someone
something that the their them then there these they thing things this to up us use user users using want wants was way we what when
where which who will with would you your""".split())
ALSO = {
    "access": "restrict limit who role allowed disable",
    "alias": "shortcut rename custom name",
    "antinuke": "stop prevent nuke nuker raid raiders wreck hacked compromised rogue admin protect protection",
    "archivenuke": "reset clear channel",
    "autorole": "join role automatic welcome newcomer",
    "automation": "custom command autoresponder autoresponse trigger reply",
    "automod": "stop prevent spam spammer spamming flood mention moderation filter automatic",
    "autosetup": "quick start install configure begin everything",
    "badwords": "swear swearing slur slurs filter profanity blacklist blocked banned words language",
    "balance": "money coins wallet cash bank",
    "birthday": "bday birthdate celebrate",
    "cases": "history record warnings punishments infractions",
    "confessions": "anonymous secret",
    "connectfour": "game friend two player board",
    "disconnect": "stop leave kick voice",
    "download": "video tiktok instagram reel twitter save clip",
    "emoji": "steal sticker add",
    "eq": "bass treble boost sound",
    "eventlog": "log logs logging audit record",
    "fakepermissions": "moderator without discord permissions",
    "fm": "lastfm scrobble listening song now playing",
    "fmcollage": "chart grid picture albums",
    "fmlogin": "connect link lastfm account",
    "forgetprofile": "delete data erase remove privacy",
    "giveaway": "raffle prize winner nitro",
    "greeting": "welcome goodbye leave join message newcomer",
    "honeypot": "trap bots scam spam",
    "imagescan": "nsfw porn gore image filter",
    "invitelinks": "advertising advertise adverts invites discord links",
    "kick": "boot throw",
    "leaderboard": "top xp levels ranking",
    "loop": "repeat again same",
    "levelreward": "level role xp",
    "lock": "close freeze stop talking",
    "lyrics": "words karaoke sing",
    "modules": "enable disable turn features toggle",
    "musicfilter": "bass boost nightcore slowed reverb effect sound preset",
    "mute": "silence timeout quiet shut",
    "mydata": "privacy stored data",
    "nowplaying": "current song playing",
    "panic": "raid raided raids emergency lockdown attack",
    "persona": "avatar name look picture appearance change",
    "play": "song songs music track",
    "prefix": "symbol change",
    "purge": "clear clean delete remove messages bulk chat",
    "quarantine": "jail isolate suspicious",
    "queue": "next songs upcoming list",
    "radio": "endless autoplay similar songs",
    "rank": "level xp",
    "recovermessages": "backup save own messages",
    "remind": "reminder alarm timer later",
    "removebackground": "transparent cutout background",
    "rolepanel": "reaction roles button buttons dropdown self pick colour",
    "serverinfo": "count members statistics size",
    "scam": "phishing links malicious dangerous hacked",
    "serverbackup": "backup copy restore save clone template",
    "setup": "configure start begin install",
    "slowmode": "cooldown slow chat",
    "snipe": "deleted message see recover",
    "social": "youtube twitch bluesky notifications stream upload alerts",
    "stats": "statistics numbers graph activity",
    "stickyroles": "rejoin keep roles",
    "temprole": "temporary timed give role week days",
    "tictactoe": "game friend two player noughts crosses",
    "ticketpanel": "ticket tickets support system contact",
    "toptracks": "top songs favourite most played month",
    "verification": "verify captcha gate newcomers alts raid",
    "virustotal": "virus malware scan file safe",
    "voice": "private temporary room join create vc call",
    "warn": "warning strike",
    "wk": "who knows artist listens",
    "work": "earn money coins job",
    "wrapped": "recap year listening",
}

read = WeakKeyDictionary()


@lru_cache(maxsize=8192)
def stem(word):
    for ending, left in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ers", ""), ("ed", ""), ("er", ""), ("es", ""), ("s", "")):
        if word.endswith(ending) and len(word) - len(ending) >= 3 and not word.endswith("ss"):
            word = word[:-len(ending)] + left
            break
    if len(word) > 3 and word[-1] == word[-2]:
        word = word[:-1]
    return word[:-1] if len(word) > 3 and word.endswith("e") else word


def split(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("last.fm", "lastfm").replace("stats.fm", "statsfm").replace("'", "").replace("’", ""))


def stems(text):
    return frozenset(map(stem, split(text)))


def words_of(command):
    if command not in read:
        plain = type("Plain", (), {"clean_prefix": "."})()
        read[command] = (stems(command.qualified_name), stems(" ".join(other_names(command))),
                         stems(ALSO.get(command.qualified_name, "")),
                         stems(f"{command_description(plain, command)} {command.help or ''}"))
    return read[command]


def worth(word, command):
    name, others, also, about = words_of(command)
    if word in name:
        return 10 / len(name) ** 0.5
    if word in others:
        return 8
    if word in also:
        return 7
    if len(word) >= 3 and any(part.startswith(word) or (len(word) >= 5 and word in part) for part in (*name, *others)):
        return 4
    return 3 if word in about else 0


def named(bot, guild_id, query):
    command = find(bot, guild_id, query)
    words = query.split()
    if command is None or len(words) == 1:
        return command
    return command if exact(bot, query) or words[-1] in (command.name, *command.aliases) else None


def search(bot, query):
    found = [command for command in bot.walk_commands() if public_command(command)]
    typed = split(query)
    wanted = {stem(word): word for word in typed if word not in COMMON} or {stem(word): word for word in typed}
    if not wanted or not found:
        return []
    scores = dict.fromkeys(found, 0)
    known = None
    for word, whole in wanted.items():
        points = {command: value for command in found if (value := worth(word, command))}
        if not points and len(whole) >= 4:
            known = known or {part for command in found for part in split(" ".join(
                (command.qualified_name, *other_names(command), ALSO.get(command.qualified_name, ""))))}
            if near := get_close_matches(whole, known, n=1, cutoff=0.79):
                points = {command: value * 0.8 for command in found if (value := worth(stem(near[0]), command))}
        rarity = 1 / (1 + len(points) / 40)
        for command, value in points.items():
            scores[command] += value * (0.5 + rarity)
    for command in found:
        if command.parent:
            scores[command] *= 0.8
    best = max(scores.values())
    if not best:
        return []
    kept = [command for command, score in scores.items() if score >= best * CLOSE]
    return sorted(kept, key=lambda command: (-scores[command], command.qualified_name))[:MOST]
