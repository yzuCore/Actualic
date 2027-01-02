import asyncio
import re
import sqlite3

import aiohttp
import discord
from discord.ext import commands

from community.birthdays import guild_key as birthdays_key
from community.confessions import settings_key as confessions_key
from community.panels import Panel
from community.server_setup import arm_honeypot
from community.settings import MODULES
from community.suggestions import channel_for, set_channel
from core import theme
from core.command_ui import UsageError, card
from security.ops_policy import FIELDS
from security.protection_rules import DEFAULTS

COMMUNITY = {
    "modules": "which features are on", "prefix": "prefix", "welcome": "welcome messages", "goodbye": "goodbye messages",
    "starboard": "starboard", "clownboard": "clownboard", "eventlog": "server log", "autorole": "auto roles",
    "rewards": "level roles", "xp_cooldown": None, "level_message": None, "level_channel": None, "insights": None,
    "responses": "custom replies", "command_aliases": "command shortcuts", "access": "command limits",
    "reason_templates": "saved reasons", "music_eqs": None, "music_dj_roles": "DJ roles", "music_vote_quorum": None,
    "music_fair_queue": None, "music_intros": None, "imagescan": "image checks", "virustotal": None,
    "invitelinks": "invite links",
    "snipe_exclusions": None, "sticky_roles": None, "imute_role": None, "economy": None,
}
NEEDS = {"welcome": "channel", "goodbye": "channel", "starboard": "channel", "clownboard": "channel", "eventlog": "channel",
         "autorole": "roles", "imagescan": "review"}
PROTECTION = (set(DEFAULTS) - {"exempt_users"}) | {
    "alert_bots", "alert_webhooks", "alert_escalation", "alert_longwindow", "alert_overwrites", "alert_server_changes",
    "guard_integrations", "contain_integrations", "independent_removal", "invite_roles", "invite_roles_since",
    "invite_roles_seconds", "badwords"}
STAFF = ("staff", "scam", "appeals", "incidents", "delegation", "automation", "retention")
MOST_PANELS, LOOKUPS = 25, 40
MENTION = re.compile(r"(<(?:#|@&|a?:\w+:))(\d{15,21})(?=>)")
GONE = object()


class Lost(Exception):
    pass


FAILED = (Lost, UsageError, commands.CommandError, ValueError, KeyError, OSError, sqlite3.Error, discord.HTTPException,
          aiohttp.ClientError)


def translate(value, new, *, keep=False):
    if isinstance(value, str) and re.fullmatch(r"\d{15,21}", value):
        found = translate(int(value), new, keep=keep)
        return found if found is GONE else str(found)
    if isinstance(value, str):
        return MENTION.sub(lambda match: match[1] + str(new(int(match[2])) or match[2]), value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 10 ** 14:
        return new(value) or (value if keep else GONE)
    if isinstance(value, (list, tuple)):
        return [item for old in value if (item := translate(old, new, keep=keep)) is not GONE]
    if isinstance(value, dict):
        pairs = ((translate(key, new, keep=keep), translate(item, new, keep=keep)) for key, item in value.items())
        return {key: item for key, item in pairs if key is not GONE and item is not GONE}
    return value


def community_settings(cfg, new):
    kept, lost = {}, []
    for name, label in COMMUNITY.items():
        if name not in cfg:
            continue
        value = translate(cfg[name], new, keep=name == "access")
        needed = NEEDS.get(name)
        if value is GONE or needed and cfg[name].get(needed) and not value.get(needed):
            lost.append(label or name.replace("_", " "))
        else:
            kept[name] = value
    if "modules" in kept:
        kept["modules"] = {name: on for name, on in kept["modules"].items() if name in MODULES}
    if "imagescan" in kept:
        kept["imagescan"].pop("test_channel", None)
    return kept, lost


def staff_settings(cfg, new):
    kept = {}
    for section in (*STAFF, "verification"):
        if section not in cfg:
            continue
        value = translate(cfg[section], new)
        if section == "automation":
            pairs = zip(cfg[section].get("rules", ()), value.get("rules", ()))
            value["rules"] = [rule for old, rule in pairs if not old.get("channel") or rule.get("channel")]
        kept[section] = value if section == "retention" else {key: item for key, item in value.items() if key in FIELDS[section]}
    return kept


def place_of(guild, message_id, record):
    known = guild.get_channel(record.get("channel") or 0)
    if known is not None:
        return [known]

    def readable(channel):
        allowed = channel.permissions_for(guild.me)
        return (channel.id < message_id <= (channel.last_message_id or 0) and allowed.view_channel
                and allowed.read_message_history)

    def unlikely(channel):
        named = re.search(r"ticket|support|help|role|verif", channel.name, re.I)
        return not named, channel.permissions_for(guild.default_role).send_messages, channel.position

    return sorted(filter(readable, guild.text_channels), key=unlikely)


async def save_panels(guild, panels, known):
    saved, missed, lookups = [], 0, LOOKUPS
    for message_id, record in list(panels.items())[:MOST_PANELS]:
        message = None
        for channel in place_of(guild, int(message_id), record):
            if channel.id not in known or not lookups:
                continue
            lookups -= 1
            try:
                message = await channel.fetch_message(int(message_id))
                break
            except discord.HTTPException:
                continue
        if message is None or not message.embeds:
            missed += 1
            continue
        embed = message.embeds[0]
        saved.append({**record, "channel": channel.id, "message": str(message_id), "title": embed.title,
                      "text": embed.description, "colour": embed.colour.value if embed.colour else None})
    return saved, missed + max(0, len(panels) - MOST_PANELS)


async def other_places(bot, guild):
    found = {}
    if cog := bot.get_cog("Suggestions"):
        found["suggestions"] = {"channel": await asyncio.to_thread(channel_for, cog.root, guild.id)}
    if cog := bot.get_cog("Birthdays"):
        found["birthdays"] = {key: cog.settings(guild.id).get(key) for key in ("channel", "role")}
    if cog := bot.get_cog("Confessions"):
        found["confessions"] = {key: cog.settings(guild.id).get(key) for key in ("channel", "reports", "threads")}
    return {name: values for name, values in found.items() if values["channel"]}


async def save(bot, guild, manifest):
    known = {role.id for role in guild.roles} | {guild.id}
    known |= {item["id"] for kind in ("roles", "categories", "channels", "emojis") for item in manifest[kind]}

    def same(old):
        return old if old in known else None

    cfg = bot.community.config(guild.id)
    protection = bot.protection.config(guild.id)
    saved = {"community": community_settings(cfg, same)[0],
             "protection": translate({key: protection[key] for key in PROTECTION if key in protection}, same),
             "places": translate(await other_places(bot, guild), same)}
    rooms = cfg.get("voicerooms") or {}
    if rooms.get("hub") in known and rooms.get("panel_channel") in known:
        saved["voicerooms"] = {key: rooms.get(key) for key in ("hub", "panel_channel", "template")}
    staff = getattr(bot, "staff_ops", None)
    if staff is not None:
        saved["staff"] = staff_settings(staff.config(guild), same)
    trap = getattr(bot, "honeypot", None)
    record = trap.settings.data.get(str(guild.id), {}) if trap is not None else {}
    if record.get("armed") and record.get("channel") in known:
        saved["honeypot"] = {key: record[key] for key in ("channel", "action", "seconds") if key in record}
    access = bot.get_cog("Fake permissions")
    if access is not None:
        saved["grants"] = [[target, sorted(actions)] for (server, kind, target), actions in access.grants.items()
                           if server == guild.id and kind == "role" and target in known]
        saved["limits"] = {action: list(limit) for (server, action), limit in access.limits.items() if server == guild.id}
    saved["panels"], saved["missed"] = await save_panels(guild, cfg.get("panels") or {}, known)
    return {name: value for name, value in saved.items() if value}


def included(saved):
    names = [label for key, label in COMMUNITY.items() if label and saved.get("community", {}).get(key)]
    names += list(saved.get("places", ()))
    if saved.get("voicerooms"):
        names.append("voice rooms")
    if saved.get("panels"):
        names.append("ticket and role panels")
    if saved.get("staff", {}).get("verification", {}).get("enabled"):
        names.append("verification")
    if saved.get("grants") or saved.get("staff"):
        names.append("staff access")
    if saved.get("honeypot"):
        names.append("honeypot")
    return names + ["protection"]


def enforces(saved):
    rules = saved.get("protection", {})
    return bool(saved.get("honeypot") or rules.get("antinuke") not in (None, "off") or rules.get("automod") not in (None, "off")
                or rules.get("invite_roles") not in (None, "off") or rules.get("guard_integrations"))


class Restore:
    def __init__(self, load):
        self.load, self.bot, self.saved = load, load.bot, load.manifest["actualic"]
        self.pieces = [(name, title, work) for name, title, work in (
            ("community", "Features", self.community), ("places", "Suggestions, birthdays and confessions", self.places),
            ("grants", "Moderation access", self.grants), ("staff", "Staff tools", self.staff),
            ("voicerooms", "Voice rooms", self.voicerooms))
            if self.saved.get(name) or name == "grants" and self.saved.get("limits")]
        for panel in self.saved.get("panels", ()):
            title = "A ticket panel" if panel["kind"] == "ticket" else "A role panel"
            self.pieces.append((f"panel {panel['message']}", title, lambda panel=panel: self.panel(panel)))
        if self.saved.get("staff", {}).get("verification"):
            self.pieces.append(("verification", "Verification", self.verification))
        if self.saved.get("honeypot"):
            self.pieces.append(("honeypot", "Honeypot", self.honeypot))
        self.pieces.append(("protection", "Protection", self.protection))

    @property
    def guild(self):
        return self.load.guild

    def find(self, old):
        return next((found for kind in ("roles", "categories", "channels", "emojis")
                     if old and (found := self.load.have(kind, old))), None)

    def new(self, old):
        if old == self.load.manifest["guild"]:
            return self.guild.id
        return getattr(self.find(old), "id", None)

    def need(self, old):
        found = self.find(old)
        if found is None:
            raise Lost
        return found

    def again(self, name):
        self.load.note("Set these up again, because they couldn't be put back:", name)

    async def owner(self):
        return await self.guild.fetch_member(self.load.job["owner"])

    async def piece(self, title, work):
        try:
            await work()
        except FAILED:
            self.again(title)

    async def community(self):
        kept, lost = community_settings(self.saved["community"], self.new)
        await asyncio.to_thread(self.bot.community.change, self.guild.id, **kept)
        for name in lost:
            self.again(name)

    async def places(self):
        for name, old in self.saved["places"].items():
            values = translate(old, self.new)
            cog = self.bot.get_cog(name.capitalize())
            if cog is None or not values.get("channel"):
                self.again(name)
            elif name == "suggestions":
                await asyncio.to_thread(set_channel, cog.root, self.guild.id, values["channel"])
            else:
                key = (birthdays_key if name == "birthdays" else confessions_key)(self.guild.id)
                await asyncio.to_thread(cog.store.patch, key, values)

    async def grants(self):
        from moderation.fake_permissions import GRANTS, Limit

        access = self.bot.get_cog("Fake permissions")
        for action, limit in self.saved.get("limits", {}).items():
            await access.set_limit(self.guild.id, action, Limit(*limit))
        for old, actions in self.saved.get("grants", ()):
            await access.set_grant(self.guild, self.need(old), [action for action in actions if action in GRANTS])

    async def staff(self):
        actor = await self.owner()
        for section, values in staff_settings(self.saved["staff"], self.new).items():
            if section != "verification" and values:
                async def work(section=section, values=values):
                    await self.bot.staff_ops.configure(self.guild, actor, section, values)

                await self.piece(f"{section} settings", work)

    async def verification(self):
        values = staff_settings(self.saved["staff"], self.new)["verification"]
        posted = values.pop("posted", None) or {}
        was = self.saved["staff"]["verification"]
        if any(was.get(name) and not values.get(name) for name in ("role", "unverified", "lobby")):
            raise Lost
        actor = await self.owner()
        await self.bot.staff_ops.configure(self.guild, actor, "verification", values)
        if values.get("enabled") and was.get("posted"):
            channel = self.guild.get_channel(int(posted.get("channel") or 0))
            if channel is None:
                raise Lost
            await self.bot.get_cog("WebVerification").post_panel(self.guild, actor, channel)

    async def voicerooms(self):
        saved = self.saved["voicerooms"]
        hub, panel = self.need(saved["hub"]), self.need(saved["panel_channel"])
        fresh = {"hub": hub.id, **({"template": saved["template"]} if saved["template"] else {})}
        await asyncio.to_thread(self.bot.community.change, self.guild.id, voicerooms=fresh)
        await self.bot.get_cog("VoiceRooms").publish(self.guild, panel, hub.category)

    async def panel(self, saved):
        channel, roles = self.need(saved["channel"]), [self.need(old) for old in saved.get("roles", ())]
        record = {"kind": saved["kind"], "channel": channel.id}
        if saved["kind"] == "ticket":
            record.update(category=self.need(saved["category"]).id, staff=self.need(saved["staff"]).id)
            if saved.get("types"):
                record["types"] = saved["types"]
        else:
            record.update(emoji=translate(saved.get("emoji"), self.new), roles=[role.id for role in roles])
        embed = card(saved["title"], translate(saved["text"], self.new),
                     colour=theme.COMMUNITY if saved["colour"] is None else saved["colour"])
        embed.remove_footer()
        embed.timestamp = None
        view = {} if saved["kind"] == "reaction" else {
            "view": Panel(self.bot.community, saved["kind"], roles, saved.get("types", ()))}
        message = await channel.send(embed=embed, **view)
        await self.bot.community.change_entries(self.guild.id, "panels", set_values={str(message.id): record})
        if saved["kind"] == "reaction":
            await message.add_reaction(record["emoji"])

    async def honeypot(self):
        trap, saved = self.bot.honeypot, self.saved["honeypot"]
        now = trap.settings.data.get(str(self.guild.id), {})
        if now.get("armed") and self.guild.get_channel(now.get("channel") or 0):
            return
        fresh = {**saved, "channel": self.need(saved["channel"]).id, "armed": False}
        await asyncio.to_thread(trap.settings.patch, self.guild.id, fresh)
        await arm_honeypot(self.bot, self.guild, await self.owner(), self.bot.community.guild_prefix(self.guild.id))

    async def protection(self):
        saved = self.saved.get("protection", {})
        values = translate(saved, self.new)
        if saved.get("alert_channel"):
            if not values.get("alert_channel"):
                raise Lost
            self.bot.protection.check_alert_permissions(self.guild, self.guild.get_channel(values["alert_channel"]))
        await self.bot.protection.change(self.guild.id, values)
