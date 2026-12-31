import asyncio
import logging
import re
import sqlite3
from types import SimpleNamespace

import discord
from discord.ext import commands

from community.events import LOG_EVENTS
from community.panels import publish_ticket_panel
from community.settings import MODULES, TITLES
from community.suggestions import channel_for as suggestion_channel, set_channel as set_suggestion_channel
from community.voice_rooms import controls_channel
from core import theme
from core.application_emojis import icon
from core.command_input import is_server_owner
from core.command_ui import card, field, UsageError

log = logging.getLogger(__name__)
ALERT_CHANNEL = "actualic-alerts"
AVOID = re.compile(r"rule|guideline|terms|polic|read-?me|announce|news|update|changelog|info|verify|verification|welcome-.gate", re.I)
STARTER = {"antinuke": "alerts", "automod": "delete", "recovery": "approval"}
REASON = "Actualic automatic setup"
EXTRAS = {
    "welcome": ("Welcome messages", "Greets new members", ()),
    "levels": ("Levels", "Members earn XP by chatting", ()),
    "starboard": ("Starboard", "Collects messages with 3 ⭐ in a new channel", ("manage_channels",)),
    "suggestions": ("Suggestions", "Members post ideas and vote in a new channel", ("manage_channels",)),
    "voicerooms": ("Voice rooms", "Members make their own voice channels",
                   ("manage_channels", "manage_roles", "connect", "move_members")),
    "tickets": ("Support tickets", "Private channels between a member and your staff", ("manage_channels",)),
    "logging": ("Server log", "Edits, deletions and staff actions, in a new staff-only channel",
                ("manage_channels",)),
}

MORE = {
    "goodbye": ("Goodbye messages", "Says when someone leaves", ()),
    "birthdays": ("Birthday messages", "Wishes members a happy birthday", ()),
    "clownboard": ("Clownboard", "Collects messages with 3 🤡 in a new channel", ("manage_channels",)),
    "confessions": ("Confessions", "Anonymous posts in a new channel", ("manage_channels",)),
    "honeypot": ("Honeypot", "A new trap channel. **Anyone who posts in it is softbanned**", ("ban_members", "manage_channels")),
    "images": ("Image checks", "Flags NSFW and graphic images across the server for staff", ()),
    "filters": ("Your saved filters", "On, with the punishments you saved", ()),
    "stickyroles": ("Sticky roles", "People who leave and come back get their ordinary roles back", ("manage_roles",)),
    "switches": ("Everything else", "", ()),
    "fullprotection": ("Full protection", "**Quarantines people and bots by itself**: anti-nuke, new bots, webhooks, "
                       "invites that give roles and raids. Deleted channels come back and spam is deleted", ("administrator",)),
}


def glyph(name):
    emoji = icon(name)
    return f"{emoji} " if emoji else ""


def for_reading(guild, channel):
    special = (getattr(guild, "rules_channel", None), getattr(guild, "public_updates_channel", None))
    news = getattr(channel, "is_news", None)
    return (any(channel is other for other in special if other is not None)
            or bool(news and news()) or bool(AVOID.search(getattr(channel, "name", None) or "")))


def welcome_channel(guild):
    def usable(channel):
        if not isinstance(channel, discord.TextChannel) or for_reading(guild, channel):
            return False
        perms = channel.permissions_for(guild.me)
        return perms.view_channel and perms.send_messages and perms.embed_links

    system = guild.system_channel
    if system is not None and usable(system):
        return system
    candidates = sorted(guild.text_channels, key=lambda c: (c.category.position if c.category else -1, c.position))
    return next((c for c in candidates if usable(c)), None)


class Step:
    def __init__(self, key, label, status, change=None, note=None):
        self.key, self.label, self.status, self.change, self.note = key, label, status, change, note


def private_alert_channel(guild, protection):
    channel = guild.get_channel(protection.config(guild.id).get("alert_channel") or 0)
    if isinstance(channel, discord.TextChannel):
        try:
            protection.check_alert_permissions(guild, channel)
            return channel
        except UsageError:
            return None
    return None


def word_filter_outcome(words):
    from security.badwords import TIERS, rules

    actions = {rules(words, tier)["action"] for tier in TIERS}
    if actions & {"warn", "timeout"}:
        return None
    return "On, deleting matches and alerting staff" if "delete" in actions else "On, alerting staff"


def scam_outcome(scam):
    if scam.get("punish", "alert") != "alert":
        return None
    return ("On, deleting scam links and alerting staff" if scam.get("mode") == "delete"
            else "On, alerting staff (no automatic punishment)")


def plan(bot, guild):
    protection = bot.protection
    cfg = protection.config(guild.id)
    perms = guild.me.guild_permissions
    steps = []
    channel = private_alert_channel(guild, protection)
    if channel is not None:
        steps.append(Step("alerts", "Staff alerts", f"Already set to {channel.mention}"))
    elif perms.manage_channels:
        steps.append(Step("alerts", "Staff alerts", "Not set", f"Create a private #{ALERT_CHANNEL} channel"))
    else:
        steps.append(Step("alerts", "Staff alerts", "Not set",
                          note="Actualic needs Manage Channels to create a private alerts channel"))
    alerts_ready = channel is not None or perms.manage_channels

    if cfg["antinuke"] != "off":
        steps.append(Step("antinuke", "Anti-nuke", f"Already {cfg['antinuke']}"))
    elif not perms.view_audit_log:
        steps.append(Step("antinuke", "Anti-nuke", "Off", note="Actualic needs View Audit Log"))
    elif alerts_ready:
        steps.append(Step("antinuke", "Anti-nuke", "Off", "Alerts only"))
    if cfg["raid_mode"] != "off":
        steps.append(Step("raid", "Raid alerts", f"Already {cfg['raid_mode']}"))
    elif alerts_ready:
        steps.append(Step("raid", "Raid alerts", "Off", "Alerts only"))

    if cfg["automod"] != "off":
        steps.append(Step("automod", "Spam filter", f"Already {cfg['automod']}"))
    elif alerts_ready:
        steps.append(Step("automod", "Spam filter", "Off",
                          "Delete spam and alert staff" if perms.manage_messages else "Alerts only"))
    if cfg["recovery"] != "off":
        steps.append(Step("recovery", "Channel recovery", f"Already {cfg['recovery']}"))
    elif alerts_ready:
        steps.append(Step("recovery", "Channel recovery", "Off", "Staff approve each restore"))

    words = cfg.get("badwords", {})
    if words.get("enabled"):
        steps.append(Step("badwords", "Word filter", "Already on"))
    elif alerts_ready:
        outcome = word_filter_outcome(words)
        steps.append(Step("badwords", "Word filter", "Off", outcome,
                          note="Add phrases later with .badwords" if outcome else
                          "Your saved rules warn or time members out, so setup leaves it off. "
                          "Turn it on yourself with .badwords"))

    staff = getattr(bot, "staff_ops", None)
    if staff is not None:
        scam = staff.config(guild).get("scam", {})
        if scam.get("enabled"):
            steps.append(Step("scam", "Scam links", "Already on"))
        elif alerts_ready:
            outcome = scam_outcome(scam)
            steps.append(Step("scam", "Scam links", "Off", outcome,
                              note=None if outcome else "Your saved settings punish members, so setup leaves it off. "
                                                        "Turn it on yourself in the dashboard"))

    community = getattr(bot, "community", None)
    if community is not None:
        if community.enabled(guild.id, "music"):
            steps.append(Step("music", "Music", "Already on"))
        else:
            steps.append(Step("music", "Music", "Off", "On",
                              note=None if perms.connect and perms.speak else "Actualic needs Connect and Speak"))

    quarantine = "On" if cfg["antinuke"] == "quarantine" else "Off"
    steps.append(Step("quarantine", "Automatic quarantine", quarantine,
                      note=None if quarantine == "On" else "Optional. Confirm it separately after setup"))
    return steps


async def create_private_channel(guild, owner, name, topic):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                              read_message_history=True),
        owner: discord.PermissionOverwrite(view_channel=True),
    }
    return await guild.create_text_channel(name, overwrites=overwrites, topic=topic, reason=REASON)


async def create_alert_channel(guild, owner):
    return await create_private_channel(guild, owner, ALERT_CHANNEL, "Private Actualic staff alerts.")


async def apply_plan(bot, guild, actor, steps):
    protection = bot.protection
    done = {}
    keys = {step.key for step in steps if step.change}
    if "alerts" in keys:
        if private_alert_channel(guild, protection) is None:
            channel = await create_alert_channel(guild, actor)
            owner_check(guild, await guild.fetch_member(actor.id))
            await asyncio.to_thread(protection.update, guild.id, alert_channel=channel.id)
            done["alerts"] = f"Created {channel.mention}"
    channel = private_alert_channel(guild, protection)
    if channel is None:
        keys &= {"music"}
    reviewed = dict(protection.config(guild.id))
    changes = {}
    if "antinuke" in keys and reviewed["antinuke"] == "off":
        changes["antinuke"] = "alerts"
    if "raid" in keys and reviewed["raid_mode"] == "off":
        changes["raid_mode"] = "alerts"
    if "automod" in keys and reviewed["automod"] == "off":
        changes["automod"] = "delete" if guild.me.guild_permissions.manage_messages else "alerts"
    if "recovery" in keys and reviewed["recovery"] == "off":
        changes["recovery"] = "approval"
    if changes:
        await protection.apply_setup(guild.id, reviewed, changes)
        if "antinuke" in changes:
            done["antinuke"] = "Alerts only"
        if "raid_mode" in changes:
            done["raid"] = "Alerts only"
        if "automod" in changes:
            done["automod"] = "Deleting spam and alerting staff" if changes["automod"] == "delete" else "Alerts only"
        if "recovery" in changes:
            done["recovery"] = "Staff approve each restore"
    words = bot.get_cog("BadWords")
    outcome = words and word_filter_outcome(words.config(guild.id))
    if "badwords" in keys and outcome and not words.config(guild.id).get("enabled"):
        await words.change(guild.id, None, lambda cfg: cfg.update(enabled=True))
        done["badwords"] = outcome
    staff = getattr(bot, "staff_ops", None)
    scam = staff.config(guild).get("scam", {}) if staff is not None else {}
    outcome = scam_outcome(scam)
    if "scam" in keys and staff is not None and outcome and not scam.get("enabled"):
        await staff.configure(guild, actor, "scam", {"enabled": True, "channel": str(channel.id)})
        done["scam"] = outcome
    community = getattr(bot, "community", None)
    if "music" in keys and community is not None and not community.enabled(guild.id, "music"):
        await asyncio.to_thread(community.set_module, guild.id, "music", True)
        done["music"] = "On"
    return done


def saved_place(guild, cfg, key, suggestions=None):
    if key == "suggestions":
        return guild.get_channel(suggestions or 0)
    if key == "tickets":
        for panel in cfg.get("panels", {}).values():
            place = guild.get_channel(panel.get("category") or 0)
            if panel.get("kind") == "ticket" and place and guild.get_role(panel.get("staff") or 0):
                return place
        return None
    section, name = {"voicerooms": ("voicerooms", "hub"), "logging": ("eventlog", "channel")}.get(key, (key, "channel"))
    return guild.get_channel((cfg.get(section) or {}).get(name) or 0)


def staff_role_problem(guild, role):
    if role is None:
        return "Choose your staff role below first"
    if role == guild.default_role or role.managed:
        return "Choose a role that only your staff have"
    return None


async def extra_steps(bot, guild, keys, staff=None):
    cfg = bot.community.config(guild.id)
    perms = guild.me.guild_permissions
    board = None
    if "suggestions" in keys and (cog := bot.get_cog("Suggestions")):
        board = await asyncio.to_thread(suggestion_channel, cog.root, guild.id)
    steps = []
    for key in keys:
        label, about, needs = EXTRAS[key]
        place = saved_place(guild, cfg, key, board)
        on = key == "suggestions" or bot.community.enabled(guild.id, key)
        missing = [name.replace("_", " ").title() for name in needs if not getattr(perms, name)]
        problem = None
        if on and (place is not None or key == "levels"):
            steps.append(Step(key, label, "Already on"))
            continue
        if place is not None:
            steps.append(Step(key, label, "Off", f"On, with your saved settings in {place.mention}"))
            continue
        if missing:
            problem = "Actualic needs " + ", ".join(missing)
        elif key == "tickets":
            problem = staff_role_problem(guild, staff)
        elif key == "welcome" and welcome_channel(guild) is None:
            problem = "There's no public channel Actualic can post in"
        change = about
        if key == "welcome" and not problem:
            change = f"{about} in {welcome_channel(guild).mention}"
        steps.append(Step(key, label, "Off", None if problem else change, problem))
    return steps


def switches_off(bot, guild):
    placed = {"music", "goodbye", "clownboard", *EXTRAS}
    return [name for name in MODULES if name not in placed and not bot.community.enabled(guild.id, name)]


def saved_filters(bot, guild):
    found = []
    words = bot.protection.config(guild.id).get("badwords", {})
    if not words.get("enabled") and word_filter_outcome(words) is None:
        found.append("badwords")
    staff = getattr(bot, "staff_ops", None)
    scam = staff.config(guild).get("scam", {}) if staff is not None else {}
    if staff is not None and not scam.get("enabled") and scam_outcome(scam) is None:
        found.append("scam")
    return found


def more_ready(bot, guild, key):
    from security.security_setup import full_protection

    cfg = bot.community.config(guild.id)
    if key in ("goodbye", "clownboard"):
        return bot.community.enabled(guild.id, key) and saved_place(guild, cfg, key) is not None
    if key in ("birthdays", "confessions"):
        cog = bot.get_cog(key.capitalize())
        return cog is not None and guild.get_channel(cog.settings(guild.id).get("channel") or 0) is not None
    if key == "honeypot":
        trap = getattr(bot, "honeypot", None)
        saved = trap.settings.data.get(str(guild.id), {}) if trap is not None else {}
        return bool(saved.get("armed") and guild.get_channel(saved.get("channel", 0)))
    if key == "images":
        cog = bot.get_cog("Image moderation")
        return cog is not None and bool(cog.config(guild.id).get("enabled"))
    if key == "filters":
        return not saved_filters(bot, guild)
    if key == "stickyroles":
        return bool(cfg.get("sticky_roles"))
    if key == "switches":
        return not switches_off(bot, guild)
    return not full_protection(bot.protection.config(guild.id))


def more_problem(bot, guild, key):
    needs = MORE[key][2]
    missing = [name.replace("_", " ").title() for name in needs if not getattr(guild.me.guild_permissions, name)]
    if missing:
        return "Actualic needs " + ", ".join(missing)
    if key in ("goodbye", "birthdays") and welcome_channel(guild) is None:
        return "There's no public channel Actualic can post in"
    if key == "images":
        cog = bot.get_cog("Image moderation")
        if cog is None or not cog.classifier.available():
            return "Image checks aren't available on this copy of Actualic"
    return None


def more_steps(bot, guild):
    steps = []
    for key, (label, about, _) in MORE.items():
        if more_ready(bot, guild, key):
            if key != "filters":
                steps.append(Step(key, label, "Already on"))
            continue
        if key == "switches":
            about = "On: " + ", ".join(TITLES.get(name, name.capitalize()) for name in switches_off(bot, guild))
        problem = more_problem(bot, guild, key)
        steps.append(Step(key, label, "Off", None if problem else about, problem))
    return steps


async def everything_steps(bot, guild, staff=None):
    replaced = {"antinuke", "raid", "automod", "recovery", "quarantine", *saved_filters(bot, guild)}
    more = more_steps(bot, guild)
    if any(step.key == "fullprotection" and step.note for step in more):
        replaced = set(saved_filters(bot, guild))
    return [step for step in plan(bot, guild) if step.key not in replaced] + await extra_steps(bot, guild, EXTRAS, staff) + more


async def still_owner(guild, actor):
    owner_check(guild, await guild.fetch_member(actor.id))


async def read_only_channel(guild, name, topic):
    return await guild.create_text_channel(name, topic=topic, reason=REASON, overwrites={
        guild.default_role: discord.PermissionOverwrite(send_messages=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                              read_message_history=True)})


async def build_extra(bot, guild, actor, key, staff, made):
    service = bot.community

    async def save(**values):
        await still_owner(guild, actor)
        await asyncio.to_thread(service.change, guild.id, **values)

    if key == "welcome":
        channel = welcome_channel(guild)
        await save(welcome=dict(channel=channel.id, style="embed", text="Welcome to {server}, {user}!"))
        return f"New members are greeted in {channel.mention}"
    if key == "starboard":
        made.append(channel := await read_only_channel(guild, "starboard", "Messages this server starred."))
        await save(starboard=dict(channel=channel.id, emoji="⭐", count=3))
        return f"3 ⭐ puts a message in {channel.mention}"
    if key == "suggestions":
        made.append(channel := await read_only_channel(guild, "suggestions", "Ideas from members. Post one with suggest."))
        await still_owner(guild, actor)
        await asyncio.to_thread(set_suggestion_channel, bot.get_cog("Suggestions").root, guild.id, channel.id)
        return f"Ideas go to {channel.mention}"
    if key == "logging":
        made.append(channel := await create_private_channel(guild, actor, "server-log", "Actualic's server log, for staff."))
        await save(eventlog=dict(channel=channel.id, events=sorted(LOG_EVENTS)))
        return f"Logging to {channel.mention}, which only you and admins can see"
    if key == "voicerooms":
        made.append(category := await guild.create_category("Voice rooms", overwrites={}, reason=REASON))
        made.append(panel := await controls_channel(guild, category, REASON))
        await still_owner(guild, actor)
        hub = await bot.get_cog("VoiceRooms").publish(guild, panel, category)
        return f"Join {hub.mention} to make a room"
    if key == "tickets":
        hidden = {guild.default_role: discord.PermissionOverwrite(view_channel=False),
                  guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True),
                  staff: discord.PermissionOverwrite(view_channel=True)}
        made.append(category := await guild.create_category("Tickets", overwrites=hidden, reason=REASON))
        made.append(panel := await read_only_channel(guild, "open-a-ticket", "Get help from staff in private."))
        await still_owner(guild, actor)
        await publish_ticket_panel(bot.community, guild.id, panel.send, category, staff,
                                   "Need help? Open a ticket and talk to staff in private.")
        return f"Members open tickets in {panel.mention}"
    return "Members earn XP by chatting"


async def arm_honeypot(bot, guild, actor, prefix):
    trap, said = bot.honeypot, []

    async def send(text=None, **_):
        said.append(text)

    if guild.id in trap.setup_busy:
        raise UsageError("Someone is already setting up the honeypot.")
    trap.setup_busy.add(guild.id)
    try:
        await trap.configure(SimpleNamespace(guild=guild, author=actor, clean_prefix=prefix, send=send), "setup")
    finally:
        trap.setup_busy.discard(guild.id)
    if not more_ready(bot, guild, "honeypot"):
        raise UsageError(said[-1] if said and said[-1] else "The honeypot couldn't be set up.")
    return f"Armed in {guild.get_channel(trap.settings.data[str(guild.id)]['channel']).mention}. Don't post in it"


async def build_more(bot, guild, actor, key, prefix, made):
    community = bot.community
    if key == "goodbye":
        place = saved_place(guild, community.config(guild.id), key)
        if place is None:
            place = welcome_channel(guild)
            await asyncio.to_thread(community.change, guild.id,
                                    goodbye=dict(channel=place.id, style="embed", text="Goodbye {user}."))
        await asyncio.to_thread(community.set_module, guild.id, key, True)
        return f"Leavers are mentioned in {place.mention}"
    if key == "birthdays":
        from community.birthdays import guild_key

        place = welcome_channel(guild)
        await asyncio.to_thread(bot.get_cog("Birthdays").store.patch, guild_key(guild.id), {"channel": place.id})
        return f"Announced in {place.mention}"
    if key == "clownboard":
        place = saved_place(guild, community.config(guild.id), key)
        if place is None:
            made.append(place := await read_only_channel(guild, "clownboard", "This server's worst messages."))
            await still_owner(guild, actor)
            await asyncio.to_thread(community.change, guild.id, clownboard=dict(channel=place.id, emoji="🤡", count=3))
        await asyncio.to_thread(community.set_module, guild.id, key, True)
        return f"3 🤡 puts a message in {place.mention}"
    if key == "confessions":
        made.append(place := await read_only_channel(guild, "confessions", "Anonymous posts from members."))
        await still_owner(guild, actor)
        await bot.get_cog("Confessions").open_in(place)
        return f"Open in {place.mention}"
    if key == "honeypot":
        return await arm_honeypot(bot, guild, actor, prefix)
    if key == "images":
        cog, review = bot.get_cog("Image moderation"), private_alert_channel(guild, bot.protection)
        cfg = cog.config(guild.id)
        if guild.get_channel(cfg.get("review") or 0) is None:
            if review is None:
                raise UsageError("Image checks need a private staff channel first.")
            await cog.set_review(guild, actor.id, review)
        if not cfg.get("channels"):
            await cog.set_scope(guild, actor.id, True)
        await cog.set_enabled(guild, actor.id, True)
        return "Flagged images go to staff to check"
    if key == "filters":
        names = saved_filters(bot, guild)
        if "badwords" in names:
            await bot.get_cog("BadWords").change(guild.id, None, lambda cfg: cfg.update(enabled=True))
        if "scam" in names:
            changes = {"enabled": True}
            if not bot.staff_ops.config(guild).get("scam", {}).get("channel"):
                changes["channel"] = str(bot.protection.config(guild.id)["alert_channel"])
            await bot.staff_ops.configure(guild, actor, "scam", changes)
        return "On, with the punishments you saved"
    if key == "stickyroles":
        await asyncio.to_thread(community.change, guild.id, sticky_roles=True)
        return "Roles come back when people do, except staff roles"
    if key == "switches":
        names = switches_off(bot, guild)
        for name in names:
            await asyncio.to_thread(community.set_module, guild.id, name, True)
        return "Turned on " + ", ".join(TITLES.get(name, name.capitalize()) for name in names)
    from security.security_setup import turn_on_full_protection

    channel = await turn_on_full_protection(bot.protection, guild, actor)
    return f"On. Alerts go to {channel.mention}"


async def undo(made):
    inside = [room for place in made for room in getattr(place, "channels", ())]
    for channel in dict.fromkeys([*inside, *reversed(made)]):
        try:
            await channel.delete(reason="Actualic setup couldn't finish")
        except discord.HTTPException:
            pass


async def apply_more(bot, guild, actor, keys, prefix="."):
    done, failed = {}, {}
    for key in (key for key in MORE if key in keys):
        if more_ready(bot, guild, key) or more_problem(bot, guild, key):
            continue
        made = []
        try:
            await still_owner(guild, actor)
            done[key] = await build_more(bot, guild, actor, key, prefix, made)
        except (discord.HTTPException, OSError, sqlite3.Error, commands.CommandError) as error:
            await undo(made)
            if not is_server_owner(guild, actor):
                raise
            log.info("Setup couldn't turn on %s in one server.", key)
            failed[key] = (str(error) if isinstance(error, UsageError) else
                           "Couldn't be set up. Check Actualic's permissions, then run setup again")
    return done, failed


def everything_guide(bot, guild, prefix, tickets):
    from security.security_setup import protection_next_steps

    rows = protection_next_steps(guild, prefix) if more_ready(bot, guild, "fullprotection") else []
    if not tickets:
        rows.append(f"**Choose who answers tickets**: run `{prefix}autosetup` again and pick your staff role.")
    rows += [
        f"**Add words to block**: `{prefix}badwords`",
        f"**Give out roles**: `{prefix}autorole` when people join, `{prefix}levelreward 5 @Role` for levels, "
        f"`{prefix}rolepanel button @Role` to pick their own",
        f"**Make it yours**: `{prefix}persona` for its name and look, `{prefix}greeting` for the welcome message",
        f"**Don't want something?** `{prefix}modules` turns features off, and `{prefix}honeypot off` turns off the trap",
    ]
    return [f"{number}. {row}" for number, row in enumerate(rows, 1)]


async def apply_extras(bot, guild, actor, keys, staff=None):
    done, failed = {}, {}
    for key in keys:
        step, = await extra_steps(bot, guild, (key,), staff)
        if not step.change:
            continue
        made = []
        try:
            if step.change.startswith("On, "):
                await still_owner(guild, actor)
                text = step.change
            else:
                text = await build_extra(bot, guild, actor, key, staff, made)
            if key != "suggestions":
                await asyncio.to_thread(bot.community.set_module, guild.id, key, True)
            done[key] = text
        except (discord.HTTPException, OSError, sqlite3.Error, UsageError) as error:
            await undo(made)
            if isinstance(error, UsageError) and not is_server_owner(guild, actor):
                raise
            log.info("Setup couldn't turn on %s in one server.", key)
            failed[key] = "Couldn't be set up. Check Actualic's permissions, then run setup again"
    return done, failed


GUIDE = (
    ("music", "music_play", "Music", "`{p}play <song>` in a voice channel · `{p}queue` · `{p}skip`"),
    (None, "lastfm_brand", "Last.fm", "`{p}setfm <username>`, then `{p}fm` to share what you're playing"),
    (None, "reply_help", "Games and fun", "`{p}trivia` · `{p}wordle` · `{p}blacktea` · `{p}ship`"),
    ("levels", "starboard_featured", "Levels", "`{p}rank` · `{p}leaderboard`"),
    ("voicerooms", "voice_permit", "Voice rooms", "Join {place} to make your own, then `{p}voice lock` or `{p}voice rename`"),
    ("suggestions", "reply_info", "Suggestions", "`{p}suggest <your idea>` posts it in {place}"),
    ("starboard", "starboard_star", "Starboard", "React with {emoji} to get a message into {place}"),
    ("tickets", "ticket_open", "Support", "Open a private ticket with staff from the ticket panel"),
    (None, "diag_server", "You", "`{p}userinfo` · `{p}birthday` · `{p}privacy` for what Actualic keeps about you"),
)


async def guide_embed(bot, guild, prefix):
    cfg = bot.community.config(guild.id)
    cog = bot.get_cog("Suggestions")
    board = await asyncio.to_thread(suggestion_channel, cog.root, guild.id) if cog else None
    embed = card(f"{glyph('reply_help')}What you can do with Actualic",
                 f"`{prefix}help` has the rest.", colour=theme.PRIMARY)
    for key, symbol, label, text in GUIDE:
        place = saved_place(guild, cfg, key, board) if key and key != "music" else None
        if key and key != "suggestions" and not bot.community.enabled(guild.id, key):
            continue
        if key in ("suggestions", "starboard", "voicerooms", "tickets") and place is None:
            continue
        emoji = (cfg.get("starboard") or {}).get("emoji", "⭐")
        field(embed, f"{glyph(symbol)}{label}",
              text.format(p=prefix, place=getattr(place, "mention", ""), emoji=emoji), inline=False)
    embed.timestamp = None

    return embed


def unchosen(protection, guild):
    saved = protection.state.data.get(str(guild.id), {})
    return [key for key in STARTER if key not in saved]


async def start_protection(bot, guild):
    protection = bot.protection
    perms = guild.me.guild_permissions
    channel = private_alert_channel(guild, protection)
    wanted = unchosen(protection, guild)
    if not perms.view_audit_log:
        wanted = [key for key in wanted if key != "antinuke"]
    if not wanted or (channel is None and not perms.manage_channels):
        return [], channel
    if channel is None:
        owner = guild.owner or await guild.fetch_member(guild.owner_id)
        channel = await create_alert_channel(guild, owner)
        await protection.change(guild.id, {"alert_channel": channel.id})

    applied = []

    def fill(_):
        still = set(unchosen(protection, guild))
        changes = {key: STARTER[key] for key in wanted if key in still}
        if changes.get("automod") == "delete" and not perms.manage_messages:
            changes["automod"] = "alerts"
        applied[:] = changes
        return changes

    await protection.change(guild.id, fill)
    return applied, channel


def owner_check(guild, member):
    if guild is None:
        raise UsageError("Run automatic setup in a server.")
    if not is_server_owner(guild, member):
        raise UsageError("Only the server owner can run automatic setup.")
