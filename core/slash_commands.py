import asyncio
import logging
import re
import types
from inspect import Parameter, Signature
from typing import Union, get_args, get_origin

import discord
from discord import app_commands
from discord.ext import commands
from discord.ext.commands.view import StringView

from core.clear_errors import problem_embed
from core.command_examples import SIGNATURES
from core.command_input import (CategoryReference, ChannelReference, MemberIDReference, MemberOrRoleReference, MemberReference, RoleReference,
                                TextChannelReference, matching_choices)
from core.command_ui import BriefUsageError, command_description, public_command
from core.help_catalogue import CATEGORIES, TOPICS

log = logging.getLogger(__name__)
MOST, INSIDE = 100, 25

GROUPS = {
    "music": ("Play music in a voice channel.", ("Playing", "Queue & sound")),
    "player": ("Fair turns, a sleep timer and join intros.", ("Extras",)),
    "lastfm": ("Your Last.fm: recent songs, loved tracks and settings.", ("Your music", "Settings", "Your listening")),
    "charts": ("Your top artists, albums and tracks.", ("Charts",)),
    "whoknows": ("Who listens to an artist, and look music up.", ("Who knows", "Look up")),
    "mod": ("Moderate members and messages.", ("Members", "Messages", "Protection")),
    "cases": ("Moderation history and incidents.", ("Cases",)),
    "community": ("Levels, tickets, posts and server features.", ("Levels & activity", "Events & posts", "Community/Set up")),
    "server": ("Server details, channels, snipe and setup.",
               ("Server tools/Set up", "Channels & roles", "Saved messages")),
    "money": ("Earn, save and spend.", ("Your money", "Earn it", "Spend it")),
    "risk": ("Bets, robberies and heists.", ("Risk it",)),
    "games": ("Games to play in the chat.", ("Games",)),
    "pictures": ("Edit a picture, or make one.", ("Pictures",)),
    "words": ("Quotes, jokes on your words, and AI.", ("Words",)),
    "friends": ("Call other servers, and marry, hug or slap people.", ("Friends",)),
    "random": ("Coins, dice, polls, facts and jokes.", ("Random",)),
    "tools": ("Handy things: search, avatars, screenshots and times.", ("Utilities", "Staff & safety")),
}
STAFF = frozenset({
    "mod", "cases", "access", "appeals", "automation", "autorole", "badwords", "emoji", "fakepermissions", "imagescan",
    "invitelinks", "panic", "persona", "protection", "quarantine", "reasons", "role", "category", "channel", "security", "serverbackup", "social",
    "staff", "stickymessage", "suggestions", "uwulock", "verification",
})
IN_DMS = frozenset({"remind", "lastfm", "charts", "whoknows", "pictures", "words", "random", "tools", "citrus", "fortnite", "virustotal",
                    "wordle"})
SKIPPED = frozenset({"s"})
LEAF_NAMES = {"music": "control", "cases": "list"}
OWN_NAMES = {
    "birthday": "upcoming", "call": "start", "crowns": "list", "library": "open", "panic": "start", "persona": "use", "quarantine": "member",
    "role": "toggle", "russianroulette": "play", "stats": "overview", "remind": "me", "uwulock": "start", "virustotal": "check",
    "wordle": "play",
}
FILES = frozenset({"setservericon", "virustotal", "emoji add", "emoji bulk", "shazam"})
NO_FILES = frozenset({"cat", "dog"})

OPTION_NAMES = {"eventlog selected": "events", "selected": "role", "lastfm_username": "username", "args": "details", "old_id": "entry"}
ABOUT = {
    "account": "The channel or account to follow", "action": "What to do", "actions": "What they may do, with spaces between",
    "album": "The album, and its artist if you know it", "amount": "How much. Some also take half or all",
    "appeal_id": "The appeal's number", "artist": "An artist's name. Leave it empty for what you're playing",
    "assignee": "Who the ticket goes to", "audit_entry": "The entry's ID in Discord's audit log",
    "backup_id": "The backup's ID", "before": "Show cases older than this number", "category": "Which category",
    "channel": "Which channel", "choice": "What you'd like to do", "choices": "The quote settings to change",
    "command": "A command's name", "commands": "Which commands. Leave it empty for all of them",
    "confirm": "Type DELETE to go ahead", "confirmation": "Leave it empty to see what would happen first",
    "cooldown": "Seconds between uses", "count": "How many", "date": "Your birthday, such as 14 March",
    "days": "How many days", "decision": "What you decided", "dice": "Such as 2d6. Leave it empty for one dice",
    "duration": "How long, such as 10m, 2h or 1d", "emoji": "An emoji", "emojis": "The emojis to copy",
    "details": "Anything the action needs", "entry": "The deleted item's ID", "event": "When to post it", "events": "The events to log, with spaces between",
    "excluded_channels": "Channels to leave out", "favourites": "Artists you love, with commas between",
    "feature": "The feature's name", "first": "The first person", "flavour": "The flavour you want",
    "form": "Up to five questions with | between them", "gates": "The channels that open, with spaces between",
    "giveaway": "The giveaway's message ID", "guild_id": "The server's ID", "hostname": "A website, such as example.com",
    "hour": "The most in one hour", "idea": "Your suggestion", "incident_id": "The incident's number", "item": "Which item",
    "items": "The roles, with spaces between", "keyword": "The word to listen for", "kind": "Which kind",
    "layout": "With names on, or just the artwork", "length": "How long, such as 10m", "level": "Which level",
    "link": "The link", "member": "Which person", "member_id": "Which person. An ID works if they've left", "members": "The members to add",
    "mentions": "How many mentions is too many", "message": "What it should say", "method": "How members verify",
    "min_days": "How many days old an account must be", "mode": "Which setting to use", "moderator": "Which moderator",
    "module": "The module's name", "name": "Its name", "new_name": "The new name", "note": "A note about it",
    "number": "Its number", "old_channel_id": "The deleted channel's ID", "operation": "The journal reference",
    "opponent": "Who to play against", "option": "The setting to change", "options": "The choices, with | between them",
    "page": "Which page", "panel": "Where the room controls go", "panel_id": "The ticket panel's message ID",
    "percent": "How sure to be, from 70 to 99", "period": "How far back to look", "phrase": "The words to look for",
    "place": "Wallet or bank", "platform": "Which site it's on", "plays": "How many plays a crown needs",
    "position": "Its place in the list", "preset": "How strict to be", "price": "The price, or off", "prize": "What they win",
    "query": "What to look for. Leave it empty for what's playing", "question": "Your question",
    "reason": "The reason why", "record_id": "The record's number", "reference": "Its reference",
    "repeats": "How many repeated messages is too many", "report": "The report's number", "review": "Where staff check images",
    "rights": "Such as view channel, send messages", "role": "Which role", "roles": "The roles, with spaces between", "rules": "Which rules", "scope": "How much it covers",
    "scopes": "What the role may do. Leave it empty to remove it", "search": "What to look for", "second": "The second person",
    "seconds": "How many seconds", "setting": "The setting to change", "severity": "How serious it is",
    "size": "How many covers across", "source": "A link to the picture", "sources": "Links to the pictures",
    "staff": "The role that answers tickets", "state": "On or off", "style": "How it should look",
    "target": "A member or a role", "text": "Your words", "thing": "What it's for", "time": "How long, such as 10m or 2h",
    "sum": "A sum to start with, such as 12 * 4", "types": "The kinds of ticket", "user": "Which person", "user_id": "Which person. Paste their ID if they aren't listed",
    "username": "A Last.fm username", "value": "The new value", "what": "Members or channels", "word": "A word, phrase or link",
    "when": "A date or time, such as tomorrow 6pm", "who": "Who it's for", "winners": "How many people win",
}
ABOUT_HERE = {
    "fmprofile bio": "A line to show on your profile, or off to remove it",
    "massdelete channels": "The channels, with spaces between", "category delete category": "This one, and every channel in it",
    "setservericon source": "Type off to remove the picture", "role perms mode": "Give these permissions, or take them away",
    "role create name": "Its name. Start with a colour such as #9d3ffd if you like",
    **dict.fromkeys(("role rename name", "category rename name", "channel rename name", "servername name"), "The new name"),
    "delete channel": "Which channel. Leave it empty for this one", "intro song": "A song and its artist, then at 1:05. Or off",
    "sleeptimer length": "Such as 30m or 1h, or off", "loop query": "The song, the whole queue, or off", "movequeue query": "Which song, then its new place, such as 3 1",
    "musicfilter query": "A preset, such as bass or rock", "eq query": "A preset, or a part and its level, such as bass 4", "play query": "A song and its artist, or a link", "playartist artist": "The artist's name",
    "queue query": "A title to look for. Leave it empty for the whole queue", "remove query": "The song's place in the queue",
    "search query": "What to search Google for", "seek query": "A time in the song, such as 1:30",
    "volume query": "From 0 to 100", "protection staff role": "The role that can see quarantine rooms",
    "purge options": "Such as skip 20, a member, bots, links or images", "slowmode time": "Such as 10s or 5m, or off",
    "shazam link": "A link to audio or video", "fmcompare username": "A Last.fm username, or @mention someone",
}
SOUND = ("flat", "bass", "treble", "vocals", "loudness", "rock", "pop", "hip-hop", "electronic", "dance", "jazz", "classical")
SWITCH, LISTENS = ("on", "off"), ("7day", "1month", "3month", "6month", "12month", "overall")
WORDS = {
    "discover period": ("week", "month", "year", "all"),
    "fmcollage period": LISTENS, "fmcompare period": LISTENS, "receipt period": LISTENS, "fmreport period": ("day", "week", "month", "year", "lifetime"),
    "topalbums period": LISTENS, "topartists period": LISTENS, "toptracks period": LISTENS,
    "wrapped period": ("week", "month", "year", "all"), "antinuke mode": ("status", "off", "alerts", "quarantine"),
    "confessions block days": ("1", "7", "30", "forever"), "giveaway require kind": ("role", "level", "age", "stay", "clear"),
    "greeting event": ("welcome", "goodbye"), "greeting style": ("text", "embed"),
    "honeypot action": ("setup", "status", "off", "action"),
    "honeypot choice": ("softban", "ban", "kick", "timeout", "quarantine", "alert"),
    "imagescan action action": ("alert", "mute", "mutewarn", "imute", "quarantine"),
    "invitelinks action choice": ("warn", "delete"), "mixtape action": ("show", "open", "add", "play", "close", "remove", "reset"),
    "modules mode": SWITCH, "stickyroles mode": SWITCH, "fairqueue mode": SWITCH, "loop query": ("track", "queue", "off"), "musicfilter query": SOUND, "eq query": ("presets", *SOUND),
    "call avoid choice": ("last", "clear"), "antinuke preset": ("light", "medium", "harsh"), "protection protected mode": ("status", "add", "remove"),
    "protection integrations kind": ("status", "bots", "webhooks", "contain", "guard"), "protection integrations mode": SWITCH,
    "protection watch mode": SWITCH, "protection inviteroles action": ("status", "off", "alert", "timeout", "quarantine"),
    "music action": ("join", "play", "queue", "pause", "resume", "skip", "loop", "disconnect"),
    "mw severity": ("low", "med", "high", "severe"), "protection recovery mode": ("status", "off", "approval", "auto"),
    "radio choice": ("favourites", "new", "group", "lyrics", "off"), "response style": (
        "text", "embed", "title", "footer", "image", "colour", "reaction", "emoji", "dm", "fields", "reset"),
    "role perms mode": ("allow", "remove"),
    **dict.fromkeys(("category perms mode", "channel perms mode"), ("allow", "deny", "reset")),
    "rolepanel kind": ("button", "dropdown", "reaction"), "scam punish action": ("alert", "timeout", "kick", "ban", "quarantine"),
    "security raid mode": ("status", "alerts", "off"), "snipeaccess who": ("everyone", "mods"),
    "social add platform": ("youtube", "bluesky", "twitch"), "social remove platform": ("youtube", "bluesky", "twitch"),
    "suggestion action": ("planned", "considering", "declined", "done", "open", "withdraw"),
    "ticket action": ("claim", "unclaim", "transfer", "access", "reopen", "close", "transcript"),
    "verification method method": ("website", "command"), "voteskip setting": ("quorum",), "whosong choice": ("join", "leave"),
    "wl action": ("add", "remove"), "library history mode": ("status", *SWITCH), "fmshare mode": ("status", *SWITCH),
    "insights mode": ("status", *SWITCH), "protection approval mode": ("status", *SWITCH),
    **dict.fromkeys((
        "badwords mode state", "chatbackup autorestore mode", "chatbackup embeds mode", "chatbackup server mode", "nonsense webhook mode", "call links mode",
        "persona seasonal setting", "recovermessages auto mode", "recovermessages availability mode", "staff incidents state",
        "staff module state", "staff restrict state", "imagescan server mode",
    ), SWITCH),
}
STAND_INS = frozenset({"amount", "item", "item or role", "days", "time", "member", "price", "thing", "7"})
PATHS = {}


class SlashMessage(discord.Message):
    __slots__ = ()

    async def delete(self, *, delay=None):
        return None

    async def add_reaction(self, emoji, /):
        return None


def inner(annotation):
    if get_origin(annotation) in (Union, types.UnionType):
        kinds = [kind for kind in get_args(annotation) if kind is not type(None)]
        return kinds[0] if len(kinds) == 1 else tuple(kinds)
    return annotation


def is_a(kind, *wanted):
    return isinstance(kind, type) and issubclass(kind, wanted)


def option_type(param):
    kind = inner(param.annotation)
    if param.kind is Parameter.VAR_POSITIONAL:
        return str
    if is_a(kind, MemberReference, MemberIDReference, discord.Member) or kind.__class__ is MemberReference:
        return discord.User
    if param.name in {"user", "user_id"} or (param.name == "member" and param.kind is Parameter.POSITIONAL_OR_KEYWORD):
        return discord.User
    if is_a(kind, RoleReference, discord.Role):
        return discord.Role
    if is_a(kind, MemberOrRoleReference):
        return Union[discord.User, discord.Role]
    if is_a(kind, TextChannelReference, discord.TextChannel):
        return discord.TextChannel
    if is_a(kind, ChannelReference):
        return discord.abc.GuildChannel
    if is_a(kind, CategoryReference):
        return discord.CategoryChannel
    if kind is bool:
        return bool
    if kind is int and not param.name.endswith("_id") and param.name != "audit_entry":
        return int
    return str


def words_for(command, params):
    written = re.findall(r"[<\[]([^>\]]*)[>\]]", SIGNATURES.get(command.qualified_name, ""))
    found = {}
    for index, param in enumerate(params):
        known = WORDS.get(f"{command.qualified_name} {param.name}")
        if param.name == "feature" and command.name == "modules":
            from community.settings import MODULES

            known = MODULES
        if known is None and len(written) == len(params) and "|" in written[index]:
            known = [word for word in written[index].split("|") if re.fullmatch(r"[a-z0-9]+", word) and word not in STAND_INS]
        if known:
            found[param.name] = tuple(known)
    return found


def option_name(command, param):
    return OPTION_NAMES.get(f"{command.qualified_name} {param.name}") or OPTION_NAMES.get(param.name, param.name)


def quoted(text):
    return '"' + text.replace('"', '\\"') + '"'


def written(param, value):
    if isinstance(value, discord.Role):
        return f"<@&{value.id}>"
    if isinstance(value, discord.abc.User):
        return str(value.id) if inner(param.annotation) in (str, MemberIDReference) else f"<@{value.id}>"
    if isinstance(value, (bool, int)):
        return str(value).lower()
    if hasattr(value, "id"):
        return str(value.id) if value.type is discord.ChannelType.category else f"<#{value.id}>"
    return quoted(value) if param.kind is Parameter.POSITIONAL_OR_KEYWORD else value


def typed(command, params, given):
    parts, last = [command.qualified_name], max((i for i, p in enumerate(params) if given.get(p.name) is not None), default=-1)
    for param in params[:last + 1]:
        value = given.get(param.name)
        if value is not None:
            parts.append(written(param, value))
        elif type(None) in get_args(param.annotation):
            continue
        elif isinstance(param.default, str):
            parts.append(quoted(param.default))
        elif isinstance(param.default, (bool, int)):
            parts.append(str(param.default).lower())
        else:
            raise BriefUsageError(f"Fill in `{option_name(command, param)}` as well, so I know what the rest is for.")
    return " ".join(parts)


ENTRY_POINT = 4
LAUNCH_MISSING = 50240


async def sync(bot):
    try:
        return {command.name for command in await bot.tree.sync()}
    except discord.HTTPException as error:
        if error.code != LAUNCH_MISSING:
            raise
    saved = await bot.http.get_global_commands(bot.application_id)
    launch = [command for command in saved if command.get("type") == ENTRY_POINT]
    ours = [command.to_dict(bot.tree) for command in bot.tree._get_all_commands(guild=None)]
    sent = await bot.http.bulk_upsert_global_commands(bot.application_id, payload=ours + launch)
    return {command["name"] for command in sent if command.get("type") != ENTRY_POINT}


async def filtered(bot, message):
    words = bot.get_cog("BadWords")
    if words and await words.enforce(message):
        return True
    invite_links = bot.get_cog("InviteLinks")
    if invite_links and await invite_links.enforce(message):
        return True
    return bool(await bot.protection.moderate(message))


async def scanned(bot, message):
    staff = bot.get_cog("StaffOperations")
    try:
        return bool(staff and await staff.scan(message))
    except (OSError, RuntimeError, discord.HTTPException):
        log.warning("A slash command's links couldn't be checked.")
        return False


async def run(interaction, command, params, given):
    bot = interaction.client
    if interaction.guild_id and bot.get_guild(interaction.guild_id) is None:
        await interaction.response.send_message("Add Actualic to this server first, then try again.", ephemeral=True)
        return
    try:
        text = typed(command, params, given)
    except BriefUsageError as error:
        await interaction.response.send_message(embed=problem_embed("One more thing", str(error)), ephemeral=True)
        return
    await interaction.response.defer()
    ctx = await bot.get_context(interaction)
    root = command.root_parent or command
    message = ctx.message
    message.__class__ = SlashMessage
    message.content = f"{bot.community.guild_prefix(interaction.guild_id)}{text}"
    ctx.as_typed = True
    ctx.command, ctx.invoked_with, ctx.view = root, root.name, StringView(text)
    ctx.view.skip_string(root.name)
    if await filtered(bot, message) or await scanned(bot, message):
        await ctx.send(embed=problem_embed("That’s not allowed here", "This server's filters stopped it."))
        return
    await bot.invoke(ctx)
    if ctx.command_failed:
        for _ in range(30):
            if ctx.answered:
                break
            await asyncio.sleep(0.1)
    if not ctx.answered:
        if ctx.args and not ctx.command_failed:
            await ctx.send("✅ Done.")
        else:
            await ctx.send(embed=problem_embed("You can’t use this here", "This one is for the server's owner or staff."))


def needed(command, param):
    return param.required and (param.kind is not Parameter.VAR_POSITIONAL or command.require_var_positional)


def takes_file(command):
    return command.qualified_name in FILES or (command.name not in NO_FILES and command.parent is None
                                               and command.name in TOPICS["Fun"]["Pictures"])


def build(command, name, description):
    params = list(command.clean_params.values())
    names = {param.name: option_name(command, param) for param in params}
    suggestions = {names[key]: words for key, words in words_for(command, params).items()}

    async def callback(interaction, **given):
        await run(interaction, command, params, {param.name: given.get(names[param.name]) for param in params})

    options = [Parameter("interaction", Parameter.POSITIONAL_OR_KEYWORD, annotation=discord.Interaction)]
    options += [Parameter(names[param.name], Parameter.KEYWORD_ONLY, annotation=option_type(param),
                          default=Parameter.empty if needed(command, param) else None) for param in params]
    about = {names[param.name]: ABOUT_HERE.get(f"{command.qualified_name} {param.name}") or ABOUT.get(names[param.name], "Your answer")
             for param in params}
    if takes_file(command):
        options.append(Parameter("file", Parameter.KEYWORD_ONLY, annotation=discord.Attachment, default=None))
        about["file"] = "A file from your device"
    callback.__signature__ = Signature(options)
    if about:
        callback = app_commands.describe(**about)(callback)
    made = app_commands.Command(name=name, description=description, callback=callback, extras={"typed": command.qualified_name})
    for option, words in suggestions.items():
        if option_type(next(param for param in params if names[param.name] == option)) is str:
            made.autocomplete(option)(suggester(words))
    return made


def suggester(words):
    async def suggest(interaction, current):
        return matching_choices(words, current)
    return suggest


def short(command):
    context = types.SimpleNamespace(clean_prefix="/")
    text = " ".join(command_description(context, command).replace("`", "").split())
    if len(text) <= 100:
        return text
    first = re.split(r"(?<=[\w)])[.:] ", text, maxsplit=1)[0]
    return first if len(first) <= 100 else first[:99].rsplit(" ", 1)[0].rstrip(",;") + "…"


def topic_groups():
    places = {}
    for group, (_, topics) in GROUPS.items():
        for topic in topics:
            category, _, name = topic.rpartition("/")
            names = CATEGORIES.get(topic) or next(
                (found[name] for title, found in TOPICS.items() if category in ("", title) and name in found), ())
            places.update(dict.fromkeys(names, group))
    return places


def make_group(name, description):
    return app_commands.Group(
        name=name, description=description, guild_only=name not in IN_DMS,
        default_permissions=discord.Permissions(manage_messages=True) if name in STAFF else None)


def add_to(group, command, name):
    if len(group.commands) >= INSIDE or group.get_command(name):
        log.warning("%s has no slash version: /%s is full.", command.qualified_name, group.name)
        return
    group.add_command(build(command, name, short(command)))
    PATHS[command.qualified_name] = f"{group.name} {name}"


def install(bot):
    PATHS.clear()
    existing = {command.name: command for command in bot.tree.get_commands(type=discord.AppCommandType.chat_input)
                if not command.extras.get("typed")}
    places, groups = topic_groups(), {}
    category_of = {name: category for category, names in CATEGORIES.items() for name in names}
    for command in sorted(bot.commands, key=lambda command: command.name):
        if not public_command(command) or command.name in SKIPPED:
            continue
        if command.name in existing:
            for part in (command, *getattr(command, "walk_commands", tuple)()):
                PATHS[part.qualified_name] = part.qualified_name
            if isinstance(existing[command.name], app_commands.Group):
                PATHS[command.name] = f"{command.name} {command.fallback}"
            continue
        if isinstance(command, commands.Group):
            group = groups[command.name] = make_group(command.name, short(command))
            add_to(group, command, OWN_NAMES.get(command.name, "show"))
            for child in sorted(command.commands, key=lambda child: child.name):
                if public_command(child):
                    add_to(group, child, child.name)
            continue
        name = places.get(command.name) or places.get(category_of.get(command.name)) or "tools"
        if name not in groups:
            groups[name] = make_group(name, GROUPS[name][0])
        add_to(groups[name], command, LEAF_NAMES.get(command.name, command.name))
    room = MOST - len(existing)
    for group in list(groups.values())[:room]:
        group.extras["typed"] = group.name
        bot.tree.add_command(group, override=True)
    if len(groups) > room:
        log.warning("%s slash groups were left out: Discord allows %s.", len(groups) - room, MOST)