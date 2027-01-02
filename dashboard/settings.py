from collections.abc import Callable
from dataclasses import dataclass
import re

import discord

from community.events import LOG_EVENTS
from community.responses import EDITABLE
from core.command_input import duration_label, duration_seconds
from core.command_ui import UsageError, with_names
from security.honeypot_features import HONEYPOT_ACTIONS
from security.protection_rules import PRESETS, RECOMMENDED

ID = re.compile(r"\d{17,20}")
KINDS = {"switch", "choice", "channel", "category", "role", "roles", "channels", "checks", "number", "text", "long"}


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str
    options: tuple = ()
    help: str = ""
    optional: bool = False
    low: int = 0
    high: int = 0
    longest: int = 100
    when: tuple = ()

    def shown(self, values):
        return not self.when or values.get(self.when[0]) in self.when[1]

    def clean(self, value):
        if self.kind == "switch":
            if type(value) is not bool:
                raise UsageError(f"{self.label}: choose on or off.")
            return value
        if self.kind in {"roles", "channels", "checks"}:
            allowed = {option for option, _ in self.options}
            if not isinstance(value, list) or len(value) > 100 or any(
                    not isinstance(item, str) or (item not in allowed if self.kind == "checks" else not ID.fullmatch(item))
                    for item in value):
                raise UsageError(f"{self.label}: choose from the list.")
            if not value and not self.optional:
                raise UsageError(f"{self.label}: choose at least one.")
            return sorted(set(value))
        if self.kind == "number":
            if isinstance(value, bool) or not isinstance(value, int) or not self.low <= value <= self.high:
                raise UsageError(f"{self.label}: enter a whole number from {self.low:,} to {self.high:,}.")
            return value
        if not isinstance(value, str) or "\x00" in value:
            raise UsageError(f"{self.label}: that isn't valid.")
        value = value.strip()
        if not value:
            if self.optional:
                return ""
            raise UsageError(f"{self.label}: {'choose one' if self.kind in {'choice', 'channel', 'category', 'role'} else 'fill this in'}.")
        if self.kind == "choice" and value not in {option for option, _ in self.options}:
            raise UsageError(f"{self.label}: choose from the list.")
        if self.kind in {"channel", "category", "role"} and not ID.fullmatch(value):
            raise UsageError(f"{self.label}: choose from the list.")
        if len(value) > self.longest and self.kind in {"text", "long"}:
            raise UsageError(f"{self.label}: use up to {self.longest:,} characters.")
        return value


@dataclass(frozen=True)
class Card:
    key: str
    page: str
    title: str
    text: str
    needs: str
    run: Callable | None
    fields: tuple[Field, ...] = ()
    read: Callable | None = None
    button: str = "Save"
    warn: tuple = ()
    discord: tuple | bool = False
    state: Callable | None = None

    def in_discord(self, values):
        return self.discord is True or bool(self.discord) and values.get(self.discord[0]) in self.discord[1]


class Current:
    def __init__(self, bot, guild):
        self.bot, self.guild = bot, guild
        self.community = bot.community.config(guild.id)
        self.protection = bot.protection.config(guild.id)

    def on(self, module):
        return self.bot.community.enabled(self.guild.id, module)

    def saved(self, key):
        value = self.community.get(key)
        return value if isinstance(value, dict) else {}

    def channel(self, number):
        channel = self.guild.get_channel(int(number or 0))
        return "#" + channel.name if channel else "a deleted channel"


def ident(value):
    return str(value) if value else ""


def switch(state):
    return "on" if state else "off"


def quoted(text):
    if re.search(r"\s", text) or '"' in text:
        raise UsageError("Leave out spaces and quotes there.")
    return text


def module(key, page, title, text):
    return Card(f"module-{key}", page, title, text, "modules", lambda v, _, key=key: [("modules", f"{key} {switch(v['on'])}")],
                (Field("on", "Turned on", "switch"),), lambda now, key=key: {"on": now.on(key)})


def with_module(key, command):
    def run(values, before):
        details = {name: value for name, value in values.items() if name != "on"}
        steps = [command(values)] if any(value != before.get(name) for name, value in details.items()) else []
        if values["on"] != before["on"]:
            steps.append(("modules", f"{key} {switch(values['on'])}"))
        return steps
    return run


WHILE_ON = ("on", (True,))


def greeting(event, title, text, example):
    def read(now):
        saved = now.saved(event)
        return {"on": now.on(event), "channel": ident(saved.get("channel")), "style": saved.get("style", "embed"),
                "message": saved.get("text", example)}
    return Card(event, "Greetings", title, text, "greeting",
                with_module(event, lambda v: ("greeting", f"{event} {v['channel']} {v['style']} {v['message']}")),
                (Field("on", "Turned on", "switch"), Field("channel", "Channel", "channel", when=WHILE_ON),
                 Field("message", "Message", "long", longest=1500, when=WHILE_ON,
                       help="{user} becomes the member, {server} your server's name and {count} the number of members."),
                 Field("style", "Look", "choice", (("embed", "In a box"), ("text", "Plain text")), when=WHILE_ON)), read)


def board(key, command, title, text, emoji):
    def read(now):
        saved = now.saved(key)
        return {"on": now.on(key), "channel": ident(saved.get("channel")), "emoji": saved.get("emoji", emoji),
                "count": saved.get("count", 3)}

    return Card(key, "Starboard", title, text, command,
                with_module(key, lambda v: (command, f"{v['channel']} {quoted(v['emoji'])} {v['count']}")),
                (Field("on", "Turned on", "switch"), Field("channel", "Post them in", "channel", when=WHILE_ON),
                 Field("emoji", "Reaction", "text", longest=64, when=WHILE_ON),
                 Field("count", "Reactions needed", "number", low=1, high=100, when=WHILE_ON)), read)


def antinuke_run(values, before):
    mode, level = values["mode"], values.get("level", "custom")
    if mode == "off" or level != "custom":
        return [("antinuke", mode if mode == "off" else f"{mode} {level}")]
    limits = [("protection threshold", before["limits"])] if before["level"] != "custom" else []
    return [*limits, ("antinuke", mode)]


def spam_read(now):
    cfg = now.protection
    seconds = cfg.get("spam_timeout", 0)
    timeout = cfg["automod"] == "delete" and seconds
    return {"mode": "timeout" if timeout else cfg["automod"], "length": duration_label(seconds).replace(" ", "") if timeout else "10m"}


def integration_run(values, before):
    order = ("webhooks", "bots", "guard", "contain")
    if not values["contain"]:
        order = ("contain", *order[:-1])
    changed = [kind for kind in order if values[kind] != before[kind]]
    return [("protection integrations", f"{kind} {switch(values[kind])}") for kind in changed]


def logging_read(now):
    saved = now.saved("eventlog")
    return {"on": now.on("logging"), "channel": ident(saved.get("channel")), "events": sorted(saved.get("events") or LOG_EVENTS)}


def snipe_read(now):
    access = now.community.get("snipe_access") or "everyone"
    return {"who": "roles" if isinstance(access, list) else access, "roles": sorted(map(str, access)) if isinstance(access, list) else []}


def honeypot_record(now):
    trap = vars(now.bot).get("honeypot")
    return trap.settings.data.get(str(now.guild.id), {}) if trap else {}


def honeypot_state(now):
    record = honeypot_record(now)
    channel = now.guild.get_channel(record.get("channel", 0))
    return [f"On in #{channel.name}" if record.get("armed") and channel else "Off"]


def applications_read(now):
    ops = vars(now.bot).get("staff_ops")
    config = ops.config(now.guild).get("applications", {}) if ops else {}
    return {"mode": "open" if config.get("enabled") else "off", "questions": "\n".join(config.get("questions", ()))}


def panels_state(kinds):
    def read(now):
        rows = [row for row in now.saved("panels").values() if isinstance(row, dict) and row.get("kind") in kinds]
        return [f"{len(rows)} posted" if rows else "None posted yet"]
    return read


def exempt_state(now):
    names = []
    for kind, find in (("roles", now.guild.get_role), ("users", now.guild.get_member)):
        for number in sorted(now.bot.protection.exemption_ids(now.guild.id, kind)):
            found = find(number)
            names.append((getattr(found, "display_name", None) or found.name) if found else f"Someone who left ({number})")
    return names or ["Nobody"]


def response_state(now):
    return [f"{name}: {', '.join(sorted(value))}" for name, value in sorted(now.saved("responses").items())
            if isinstance(value, dict)] or ["Every reply uses Actualic's usual wording"]


def voice_read(now):
    saved = now.saved("voicerooms")
    hub = now.guild.get_channel(saved.get("hub") or 0)
    return {"on": now.on("voicerooms"), "panel": ident(saved.get("panel_channel")), "category": ident(hub and hub.category_id)}


ADD_REMOVE = (("add", "Add"), ("remove", "Remove"))
LEVELS = tuple((name, f"{name.title()}: {count} action{'s' * (count != 1)} in {seconds} seconds{' (recommended)' * (name == RECOMMENDED)}")
               for name, (count, seconds) in PRESETS.items())

CARDS = (
    Card("alerts", "Protection", "Where alerts go", "A channel only your staff can see. Most protections need this first.",
         "protection alerts", lambda v, _: [("protection alerts", v["channel"])], (Field("channel", "Alert channel", "channel"),),
         lambda now: {"channel": ident(now.protection.get("alert_channel"))}),
    Card("antinuke", "Protection", "Anti-nuke", "Notices when someone deletes channels or roles, or kicks and bans people, in quick succession.",
         "antinuke", antinuke_run,
         (Field("mode", "When it happens", "choice", (("off", "Do nothing"), ("alerts", "Alert staff"),
                                                     ("quarantine", "Alert staff and quarantine the person"))),
          Field("level", "How sensitive", "choice", (("custom", "Your own limits, set below"), *LEVELS), when=("mode", ("alerts", "quarantine")))),
         lambda now: {"mode": now.protection["antinuke"], "level": now.protection["preset"],
                      "limits": f"{now.protection['threshold']} {now.protection['window']}"},
         discord=("mode", ("quarantine",))),
    Card("spam", "Protection", "Spam filter", "Handles mass mentions and the same message sent again and again.",
         "automod", lambda v, _: [("automod", f"timeout {quoted(v['length'])}" if v["mode"] == "timeout" else v["mode"])],
         (Field("mode", "When it happens", "choice", (("off", "Do nothing"), ("alerts", "Alert staff"), ("delete", "Delete it and alert staff"),
                                                     ("timeout", "Delete it and time the member out"))),
          Field("length", "Timeout length", "text", longest=10, help="Such as 10m, 1h or 1d.", when=("mode", ("timeout",)))), spam_read),
    Card("raid", "Protection", "Raid alerts", "Notices when many accounts join at once.", "security raid",
         lambda v, _: [("security raid", "off" if v["mode"] == "off" else f"{v['mode']} {v['count']} {v['seconds']}")],
         (Field("mode", "When it happens", "choice", (("off", "Do nothing"), ("alerts", "Alert staff"),
                                                     ("contain", "Alert staff and quarantine the accounts"))),
          Field("count", "Accounts joining", "number", low=2, high=100, when=("mode", ("alerts", "contain"))),
          Field("seconds", "Within how many seconds", "number", low=5, high=300, when=("mode", ("alerts", "contain")))),
         lambda now: {"mode": now.protection["raid_mode"], "count": now.protection["raid_count"], "seconds": now.protection["raid_seconds"]}),
    Card("panic", "Protection", "Panic mode", "Hides every channel during an attack. Start or stop it in Discord with .panic.", "panic", None,
         state=lambda now: [now.bot.panic_service.summary(now.guild.id, markdown=False)] if vars(now.bot).get("panic_service") else []),
    Card("spam-limits", "Protection", "What counts as spam", "Lower numbers are stricter.", "protection spam",
         lambda v, _: [("protection spam", f"{v['mentions']} {v['repeats']} {v['seconds']}")],
         (Field("mentions", "Mentions in one message", "number", low=3, high=20),
          Field("repeats", "Same message sent this many times", "number", low=3, high=10),
          Field("seconds", "Within how many seconds", "number", low=3, high=30)),
         lambda now: {"mentions": now.protection["mention_limit"], "repeats": now.protection["repeat_limit"],
                      "seconds": now.protection["repeat_window"]}),
    Card("threshold", "Protection", "Your own anti-nuke limits", "Saving these replaces Light, Medium or Harsh.", "protection threshold",
         lambda v, _: [("protection threshold", f"{v['count']} {v['seconds']}")],
         (Field("count", "Deletions, kicks or bans", "number", low=1, high=10),
          Field("seconds", "Within how many seconds", "number", low=5, high=60)),
         lambda now: {"count": now.protection["threshold"], "seconds": now.protection["window"]}),
    Card("integrations", "Protection", "New bots and webhooks", "Watches for apps being added to your server.", "protection integrations",
         integration_run,
         (Field("bots", "Alert staff about new bots", "switch"), Field("webhooks", "Alert staff about new webhooks", "switch"),
          Field("contain", "Count them towards anti-nuke", "switch", help="Needs anti-nuke set to quarantine."),
          Field("guard", "Quarantine new bots and delete new webhooks", "switch", help="Unless someone you've exempted added them.")),
         lambda now: {"bots": bool(now.protection.get("alert_bots")), "webhooks": bool(now.protection.get("alert_webhooks")),
                      "contain": bool(now.protection.get("contain_integrations")), "guard": bool(now.protection.get("guard_integrations"))}),
    Card("exempt", "Protection", "People the filters ignore", "Exempt members and roles skip anti-nuke and the spam filter. Keep this list short.",
         "protection exempt", lambda v, _: [("protection exempt", f"{v['action']} {v['role'] if v['kind'] == 'role' else quoted(v['member'])}")],
         (Field("action", "Change", "choice", ADD_REMOVE), Field("kind", "Who", "choice", (("role", "A role"), ("member", "A member"))),
          Field("role", "Role", "role", when=("kind", ("role",))),
          Field("member", "Member's Discord ID", "text", longest=20, when=("kind", ("member",)))), button="Update list", state=exempt_state),
    Card("quarantine-staff", "Protection", "Who can see quarantine rooms", "Administrators always can.", "protection staff",
         lambda v, _: [("protection staff", f"{v['action']} {v['role']}")],
         (Field("action", "Change", "choice", ADD_REMOVE), Field("role", "Staff role", "role")), button="Update list",
         state=lambda now: [role.name for number in now.protection["staff_roles"] if (role := now.guild.get_role(number))] or ["Administrators only"]),
    Card("word-filter", "Moderation", "Word filter", "Deletes messages with words you've blocked. Add words in Discord with .badwords.",
         "badwords mode", lambda v, _: [("badwords mode", switch(v["on"]))], (Field("on", "Turned on", "switch"),),
         lambda now: {"on": bool((now.protection.get("badwords") or {}).get("enabled"))}),
    Card("recovery", "Recovery", "Deleted channels and roles", "Actualic can remember them and put them back.", "protection recovery",
         lambda v, _: [("protection recovery", v["mode"])],
         (Field("mode", "When something is deleted", "choice", (("off", "Do nothing"), ("approval", "Save it and ask staff"),
                                                               ("auto", "Put it back automatically"))),),
         lambda now: {"mode": now.protection["recovery"]}),
    Card("saved-availability", "Recovery", "Saved messages", "Lets members save copies of their own messages, which only they can get back.",
         "recovermessages availability", lambda v, _: [("recovermessages availability", v["mode"])],
         (Field("mode", "New copies", "choice", (("on", "Allow"), ("off", "Pause"))),), button="Apply"),
    Card("saved-length", "Recovery", "How long saved messages are kept", "For the whole server, a category or one channel.", "recovermessages server",
         lambda v, _: [{"server": ("recovermessages server", quoted(v["length"])),
                        "category": ("recovermessages category", f"{v.get('category')} {quoted(v['length'])}"),
                        "channel": ("recovermessages configure", f"{v.get('channel')} {quoted(v['length'])}")}[v["scope"]]],
         (Field("scope", "Where", "choice", (("server", "Whole server"), ("category", "One category"), ("channel", "One channel"))),
          Field("category", "Category", "category", when=("scope", ("category",))),
          Field("channel", "Channel", "channel", when=("scope", ("channel",))),
          Field("length", "How long", "text", longest=12, help="Such as 7d or forever. 0 keeps none and deletes what's saved there. "
                                                               "-1 makes a category or channel follow the server.")), button="Apply",
         warn=("length", ("0", "off", "exclude"), "Delete the copies already saved there?")),
    Card("honeypot", "Honeypot", "Honeypot channel", "A channel with a clear warning not to post. Spam bots post anyway, and get caught.",
         "honeypot", lambda v, _: [("honeypot", "setup" if v["on"] else "off")], (Field("on", "Turned on", "switch"),),
         lambda now: {"on": bool(honeypot_record(now).get("armed"))}, state=honeypot_state,
         warn=("on", (True,), "Set up a #honeypot channel now? Anyone who posts in it is removed, unless you've chosen another action.")),
    Card("honeypot-action", "Honeypot", "What happens to whoever posts there", "The channel's warning always says what it is.", "honeypot",
         lambda v, _: [("honeypot", f"action {v['action']}" + (f" {quoted(v['length'])}" if v["action"] == "timeout" else ""))],
         (Field("action", "Action", "choice", tuple((name, {"softban": "Softban: remove them and their messages", "alert": "Only alert staff",
                                                            "timeout": "Time out"}.get(name, name.title())) for name in HONEYPOT_ACTIONS)),
          Field("length", "Timeout length", "text", longest=10, help="Such as 1h or 1d.", when=("action", ("timeout",)))),
         lambda now: {"action": honeypot_record(now).get("action", "softban"),
                      "length": duration_label(honeypot_record(now).get("seconds", 86400)).replace(" ", "")}),
    greeting("welcome", "Welcome message", "Says hello when someone joins.", "Welcome to {server}, {user}!"),
    greeting("goodbye", "Goodbye message", "Lets everyone know when someone leaves.", "{user} left {server}."),
    module("levels", "Levels", "Levels", "Members earn XP by chatting and level up."),
    Card("level-message", "Levels", "Level-up message", "Sent when someone reaches a new level.", "levelmessage",
         lambda v, _: [("levelmessage", v["message"])],
         (Field("message", "Message", "long", longest=1500, help="{user} becomes the member and {level} their new level."),),
         lambda now: {"message": now.community.get("level_message", "{user} reached level {level}!")}),
    Card("level-pace", "Levels", "How quickly XP builds up", "The shortest wait between two messages that earn XP.", "levelcooldown",
         lambda v, _: [("levelcooldown", str(v["seconds"]))], (Field("seconds", "Seconds", "number", low=15, high=3600),),
         lambda now: {"seconds": now.community.get("xp_cooldown", 60)}),
    module("reactionroles", "Reaction roles", "Reaction roles", "Members pick their own roles from a message."),
    Card("role-panel", "Reaction roles", "Post a role picker", "Choose up to five roles that don't give any permissions.", "rolepanel",
         lambda v, _: [("rolepanel", " ".join((v["kind"], *([quoted(v["emoji"])] if v["kind"] == "reaction" else []), *v["roles"])))],
         (Field("kind", "Members choose with", "choice", (("button", "Buttons"), ("dropdown", "A menu"), ("reaction", "A reaction"))),
          Field("emoji", "Emoji", "text", longest=64, when=("kind", ("reaction",))), Field("roles", "Roles", "roles")),
         button="Post it", discord=True, state=panels_state({"button", "dropdown", "reaction"})),
    module("tickets", "Tickets", "Tickets", "Members open a private channel to talk to your staff."),
    Card("ticket-panel", "Tickets", "Post a ticket button", "Members press it to open a ticket.", "ticketpanel",
         lambda v, _: [("ticketpanel", f"{v['category']} {v['staff']} {v['message']}")],
         (Field("category", "Open tickets in this category", "category"), Field("staff", "Staff role that answers them", "role"),
          Field("message", "Message above the button", "long", longest=1500)), button="Post it", discord=True, state=panels_state({"ticket", "tickets"})),
    Card("applications", "Applications", "Staff applications", "Members answer your questions with .applications, and administrators review them.",
         "applications configure", lambda v, _: [("applications configure", "off" if v["mode"] == "off" else
                                                  "|".join(line.strip() for line in v["questions"].splitlines() if line.strip()))],
         (Field("mode", "Applications are", "choice", (("open", "Open"), ("off", "Closed"))),
          Field("questions", "Questions, one on each line", "long", longest=260, help="Up to five, 45 characters each.", when=("mode", ("open",)))), applications_read),
    board("starboard", "starboard", "Starboard", "Collects messages people react to with a star.", "⭐"),
    board("clownboard", "clownboard", "Clownboard", "The same idea, for the worst messages.", "🤡"),
    module("responses", "Custom responses", "Custom replies", "Use your own wording for Actualic's replies."),
    Card("response", "Custom responses", "Change a reply", "Pick a command, then what to change about its reply.", "response",
         lambda v, _: [("response", f"{v['command']} {v['style']} {v.get('value', '')}".rstrip())],
         (Field("command", "Command", "choice", tuple((name, "." + name) for name in sorted(EDITABLE))),
          Field("style", "Change", "choice", (("text", "Plain text"), ("embed", "Text in a box"), ("title", "Title"), ("footer", "Footer"), ("image", "Picture"),
                                              ("colour", "Colour"), ("dm", "The DM a member gets"),
                                              ("reaction", "Add a reaction"), ("emoji", "Emoji"), ("fields", "Details shown"),
                                              ("reset", "Back to normal"))),
          Field("value", "New value", "long", longest=1500, help="{user}, {server}, {channel}, {member_count} and {date} are filled in for you, and {member}, {moderator}, {reason} and {duration} in moderation replies.",
                when=("style", ("text", "embed", "title", "footer", "image", "dm", "colour", "reaction", "emoji", "fields")))), state=response_state),
    Card("sticky", "Sticky messages", "Sticky message", "Stays at the bottom of a channel. Each channel can have one.", "stickymessage set",
         lambda v, _: [("stickymessage set", f"{v['channel']} {v['message']}") if v["action"] == "set" else ("stickymessage clear", v["channel"])],
         (Field("action", "Change", "choice", (("set", "Add or replace"), ("clear", "Remove"))), Field("channel", "Channel", "channel"),
          Field("message", "Message", "long", longest=1700, when=("action", ("set",)))),
         button="Apply", state=lambda now: [now.channel(number) for number in now.saved("sticky")] or ["None yet"]),
    module("music", "Music", "Music", "Members can play songs in voice channels."),
    Card("voice-setup", "Voice rooms", "Voice rooms", "Members join one channel to get a voice room of their own. "
         "Setting it up adds that channel, and posts the room controls.", "voice setup",
         with_module("voicerooms", lambda v: ("voice setup", f"{v['panel']} {v['category']}".rstrip())),
         (Field("on", "Turned on", "switch"), Field("panel", "Post the controls in", "channel", when=WHILE_ON),
          Field("category", "Put new rooms in", "category", optional=True, help="Leave this empty to use the same category.", when=WHILE_ON)),
         voice_read),
    Card("voice-name", "Voice rooms", "Room names", "What new rooms are called.", "voice template",
         lambda v, _: [("voice template", v["name"])],
         (Field("name", "Name", "text", longest=100, help="{user} becomes the name of whoever made it."),),
         lambda now: {"name": now.saved("voicerooms").get("template", "{user}'s room")}),
    Card("voice-remove", "Voice rooms", "Remove voice rooms", "Deletes the Join to create channel and the controls. Open rooms close once they're empty.",
         "voice disable", lambda v, _: [("voice disable", "")], button="Remove",
         warn=("Remove the Join to create channel and the room controls?",)),
    Card("security-setup", "Setup", "Guided safety setup", "Actualic walks you through it in Discord.", "security setup",
         lambda v, _: [("security setup", "")], button="Open in Discord", discord=True),
    Card("antinuke-setup", "Setup", "Anti-nuke panel", "Every anti-nuke option on one panel in Discord.", "setup-antinuke",
         lambda v, _: [("setup-antinuke", "")], button="Open in Discord", discord=True),
    Card("prefix", "Modules", "Prefix", "What goes in front of a command, such as ? in .help.", "prefix",
         lambda v, _: [("prefix", quoted(v["prefix"]))], (Field("prefix", "Prefix", "text", longest=8),),
         lambda now: {"prefix": now.community.get("prefix", ".")}),
    module("prefix", "Modules", "Custom prefix", "Turn this off to go back to ?."),
    module("downloads", "Modules", "Downloads", "Members can save videos and pictures from links."),
    module("welcome", "Modules", "Welcome message", "Set up under Greetings."),
    module("goodbye", "Modules", "Goodbye message", "Set up under Greetings."),
    module("voicerooms", "Modules", "Voice rooms", "Set up under Voice rooms."),
    module("logging", "Modules", "Server log", "Set up under Logging."),
    module("starboard", "Modules", "Starboard", "Set up under Starboard."),
    module("clownboard", "Modules", "Clownboard", "Set up under Starboard."),
    Card("event-log", "Logging", "Server log", "Keeps a record of what happens in a channel only your staff can see.", "eventlog",
         with_module("logging", lambda v: ("eventlog", " ".join((v["channel"], *v["events"])))),
         (Field("on", "Turned on", "switch"), Field("channel", "Log channel", "channel", when=WHILE_ON),
          Field("events", "Record", "checks", when=WHILE_ON, options=tuple((name, {"delete": "Deleted messages", "edit": "Edited messages", "ban": "Bans", "kick": "Kicks",
                                                            "mute": "Timeouts", "role": "Role changes", "channel": "Channel changes",
                                                            "protection": "Protection alerts",
                                                            "join": "Members joining", "leave": "Members leaving", "server": "Server settings, emojis and webhooks"}.get(name, name)) for name in sorted(LOG_EVENTS)))),
         logging_read),
    Card("insights", "Insights", "Collect activity", "Counts messages in public channels and members joining. Turning this off deletes the counts.", "insights",
         lambda v, _: [("insights", switch(v["on"]))], (Field("on", "Turned on", "switch"),), lambda now: {"on": now.community.get("insights") is True},
         warn=("on", (False,), "Stop collecting activity and delete the counts so far?")),
    Card("snipe", "Privacy", "Snipe", "Lets people bring back the last deleted message with .snipe. Turning this off deletes what's saved.", "snipecapture",
         lambda v, _: [("snipecapture", switch(v["on"]))], (Field("on", "Turned on", "switch"),),
         lambda now: {"on": bool(now.bot.snipe_enabled(now.guild.id))},
         warn=("on", (False,), "Turn off snipe and delete the messages it has saved?")),
    Card("snipe-access", "Privacy", "Who can use snipe", "Administrators always can.", "snipeaccess",
         lambda v, _: [("snipeaccess", " ".join(v["roles"]) if v["who"] == "roles" else v["who"])],
         (Field("who", "Who", "choice", (("everyone", "Everyone"), ("mods", "Moderators"), ("roles", "Chosen roles"))),
          Field("roles", "Roles", "roles", when=("who", ("roles",)))), snipe_read),
    Card("snipe-limits", "Privacy", "Snipe limits", "How long a deleted message can be brought back, and where it never can.", "snipepolicy",
         lambda v, _: [("snipepolicy", " ".join((str(v["seconds"]), *v["channels"])))],
         (Field("seconds", "Seconds", "number", low=60, high=3600), Field("channels", "Never in these channels", "channels", optional=True)),
         lambda now: {"seconds": now.community.get("snipe_seconds", 3600), "channels": sorted(map(str, now.community.get("snipe_exclusions", ())))}),
    Card("xp-expiry", "Privacy", "Old XP", "Removes a member's XP after this long without activity.", "activityretention",
         lambda v, _: [("activityretention", str(v["days"]))], (Field("days", "Days", "number", low=0, high=3650, help="0 keeps it for good."),),
         lambda now: {"days": now.community.get("activity_days", 0)}),
)
BY_KEY = {card.key: card for card in CARDS}


def described(bot, guild):
    now = Current(bot, guild)
    return [dict(
        key=card.key, page=card.page, title=card.title, text=card.text, button=card.button if card.run else "",
        values=card.read(now) if card.read else None,
        state=card.state(now) if card.state else [],
        discord=card.discord, warn=card.warn,
        fields=[{key: value for key, value in dict(
            key=field.key, label=field.label, kind=field.kind, options=field.options, help=field.help, optional=field.optional,
            low=field.low, high=field.high, longest=field.longest, when=field.when).items() if value not in ("", (), False)}
            for field in card.fields],
    ) for card in CARDS if bot.get_command(card.needs)]


def checked(card, sent):
    if not isinstance(sent, dict):
        raise UsageError("Those settings aren't valid.")
    values = {}
    for field in card.fields:
        if field.shown(values):
            values[field.key] = field.clean(sent.get(field.key, [] if field.kind in {"roles", "channels", "checks"} else ""))
    return values


def kept(card, values, now):
    for field in card.fields:
        if field.key not in values or (field.optional and values[field.key] in ("", [])):
            continue
        chosen, saved = values[field.key], now.get(field.key)
        if field.key == "length":
            chosen, saved = (duration_seconds(str(item), maximum=10**9) for item in (chosen, saved))
        if chosen != saved:
            return False
    return True


class Unposted:
    id = 0

    async def edit(self, **_):
        return self

    async def delete(self, **_):
        pass

    async def add_reaction(self, _):
        pass


def plain(guild, content, embed=None):
    text = str(content or (embed and (embed.description or embed.title)) or "")
    text = re.sub(r"<a?:\w+:\d+>\s*", "", with_names(guild, text))
    return " ".join(discord.utils.remove_markdown(text).replace("✅", "").split())[:300]
