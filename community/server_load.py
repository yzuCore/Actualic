import asyncio
import io
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone

import aiohttp
import discord

from community import server_backup_store as store, server_settings
from core import theme
from core.application_emojis import icon, replace_leading
from core.command_ui import card, field, safe
from core.permissions import has_permission

log = logging.getLogger(__name__)
ROLES, CHANNELS = 250, 500
UPLOAD_DELAY = 1.5
PAINT_EVERY = 3
SLOW_AFTER = 45
ANSWER_WAIT = 3
REFUSED = (discord.HTTPException, aiohttp.ClientError, TimeoutError)
REASON = "Loading a server backup for the owner"
STAGES = ("Server", "Roles", "Categories", "Channels", "Emojis and stickers", "Actualic's setup")
BAR = 10
MARKS = {"done": ("step_done", "✅"), "now": ("step_now", "⏳"), "waiting": ("step_wait", "▫️"), "stopped": ("step_stop", "⏸️")}
SIMPLER = {"news": "text", "forum": "text", "media": "text", "stage_voice": "voice"}
NAMES = {"news": "announcement", "forum": "forum", "media": "media", "stage_voice": "stage"}


ONE = {"roles": "role", "categories": "category", "channels": "channel", "emojis": "emoji", "stickers": "sticker"}


def counted(number, kind):
    return f"{number} {ONE[kind] if number == 1 else kind}"


def box(title):
    return f"{icon('backup_box', '📦')} {title}"


def progress_bar(part):
    filled = int(part * BAR)
    ends = {0: "left", BAR - 1: "right"}
    return "".join(str(icon(f"bar_{ends.get(place, 'mid')}_{'full' if place < filled else 'empty'}", "▰" if place < filled else "▱"))
                   for place in range(BAR))


class Stopped(Exception):
    pass


@dataclass
class Step:
    stage: int
    label: str
    total: int = 1
    done: int = 0
    state: str = "waiting"
    counts: bool = False


def present(guild, kind, new_id):
    if kind == "roles":
        return guild.get_role(new_id)
    if kind in ("categories", "channels"):
        return guild.get_channel(new_id)
    return next((item for item in getattr(guild, kind) if item.id == new_id), None)


def plan(manifest, guild, made=None):
    made = made or {}
    ours = set(made.values())
    names = {kind: {item.name for item in getattr(guild, kind) if item.id not in ours} for kind in ("emojis", "stickers")}

    def needed(kind, items):
        return [item for item in items if not present(guild, kind, made.get(str(item["id"]), 0))]

    def split(kind, items, space):
        new = needed(kind, items)
        left = new[max(0, space):]
        gone = {item["id"] for item in left}
        return [item for item in items if item["id"] not in gone], len(left)

    result, left = {}, {}
    result["roles"], left["roles"] = split("roles", manifest["roles"], ROLES - len(guild.roles))
    space = CHANNELS - len(guild.channels) - 1
    result["categories"], left["categories"] = split("categories", manifest["categories"], space)
    space -= len(needed("categories", result["categories"]))
    result["channels"], left["channels"] = split("channels", manifest["channels"], space)
    result["emojis"], left["emojis"] = [], 0
    for animated in (False, True):
        used = sum(emoji.animated == animated for emoji in guild.emojis)
        wanted = [item for item in manifest["emojis"] if item["animated"] == animated and item["name"] not in names["emojis"]]
        kept, missed = split("emojis", wanted, guild.emoji_limit - used)
        result["emojis"] += kept
        left["emojis"] += missed
    wanted = [item for item in manifest["stickers"] if item["name"] not in names["stickers"]]
    result["stickers"], left["stickers"] = split("stickers", wanted, guild.sticker_limit - len(guild.stickers))
    return result, left


class ServerLoad:
    def __init__(self, bot, root, box, guild, manifest, job, *, resumed=False):
        self.bot, self.root, self.box, self.guild = bot, root, box, guild
        self.manifest, self.job, self.resumed = manifest, job, resumed
        self.stopping = False
        self.reason = ""
        self.message = None
        self.view = None
        self.current = ""
        self.objects = {}
        self.begun = self.moved = time.monotonic()
        self.since = int(time.time())
        self.painted = 0.0
        self.shown_slow = False
        self.items, left = plan(manifest, guild, job["made"])
        for kind, number in left.items():
            if number:
                job["notes"].setdefault(f"{counted(number, kind)} didn't fit in this server.", [])
        self.restore = server_settings.Restore(self) if manifest.get("actualic") else None
        self.mine = self.owner_roles()
        self.steps = self.make_steps()

    def make_steps(self):
        steps = {"look": Step(0, "Name, icon and banner"), "everyone": Step(1, "Permissions for @everyone")}
        for stage, kind in ((1, "roles"), (2, "categories"), (3, "channels"), (4, "emojis"), (4, "stickers")):
            number = len(self.items[kind])
            if number:
                steps[kind] = Step(stage, counted(number, kind), number, counts=True)
            if kind == "roles":
                steps["order"] = Step(1, "Role order")
                if self.mine:
                    steps["mine"] = Step(1, "Giving you your roles")
        steps["settings"] = Step(3, "Welcome and AFK channels")
        if self.restore:
            steps["actualic"] = Step(5, "Actualic's setup", len(self.restore.pieces), counts=True)
        return dict(sorted(steps.items(), key=lambda pair: pair[1].stage))

    def embed(self):
        state = self.job["state"]
        title, colour = {"finished": ("Your server is ready", theme.SUCCESS), "stopped": ("Loading stopped", theme.WARNING)}.get(
            state, ("Loading your backup", theme.MUSIC))
        total = sum(step.total for step in self.steps.values())
        part = sum(step.total if step.state == "done" else step.done for step in self.steps.values()) / total
        spent = f"Took {self.taken()}" if state == "finished" else f"Ran for {self.taken()}" if state == "stopped" else f"Started <t:{self.since}:R>"
        lines = [f"**{safe(self.manifest['name'], 100)}** → **{safe(self.guild.name, 100)}**", "",
                 f"{progress_bar(part)} **{int(part * 100)}%**", f"-# {spent}", ""]
        for number, name in enumerate(STAGES):
            steps = [step for step in self.steps.values() if step.stage == number]
            if steps:
                lines += self.stage(name, steps, running=state == "running")
        if state == "running" and self.slow():
            lines.append("\n-# Discord limits how fast this can go, so it's waiting. It carries on by itself.")
        embed = card(box(title), "\n".join(lines), colour=colour)
        if self.guild.icon:
            embed.set_thumbnail(url=self.guild.icon.url)
        if self.reason:
            field(embed, "Why it stopped", self.reason, inline=False)
        if self.job["notes"]:
            field(embed, replace_leading("⚠️ Worth checking"), self.notes(), inline=False)
        if state == "finished":
            field(embed, "What's next", "Invite your members and any other bots, then give people their roles. "
                                        "You can delete this channel.", inline=False)
        return embed

    def stage(self, name, steps, *, running):
        finished = all(step.state == "done" for step in steps)
        started = any(step.state != "waiting" for step in steps)
        mark = "done" if finished else "waiting" if not started else "now" if running else "stopped"
        amounts = [f"{step.done}/{step.total}" if step.state == "now" else str(step.total) for step in steps if step.counts]
        lines = [f"{icon(*MARKS[mark])} **{name}**" + (f" · {' and '.join(amounts)}" if amounts else "")]
        if mark == "now":
            step = next((step for step in steps if step.state == "now"), None)
            doing = step and (self.current if step.counts else step.label)
            if doing:
                lines.append(f"> -# {safe(doing, 60)}")
        return lines

    def notes(self):
        lines = []
        for text, names in self.job["notes"].items():
            shown = ", ".join(safe(name, 40) for name in names[:4])
            more = f" and {len(names) - 4} more" if len(names) > 4 else ""
            lines.append(f"• {text}" + (f" {shown}{more}" if names else ""))
        kept, size = [], 0
        for line in lines:
            size += len(line) + 1
            if size > 960:
                kept.append(f"…and {len(lines) - len(kept)} more.")
                break
            kept.append(line)
        return "\n".join(kept)

    def taken(self):
        seconds = int(time.monotonic() - self.begun)
        if seconds < 60:
            return f"{seconds} second{'' if seconds == 1 else 's'}"
        return f"{seconds // 60} minute{'' if seconds < 120 else 's'}"

    def slow(self):
        return time.monotonic() - self.moved > SLOW_AFTER

    async def paint(self, *, force=False):
        if self.message is None or not force and time.monotonic() - self.painted < PAINT_EVERY:
            return
        self.painted = time.monotonic()
        self.shown_slow = self.slow()
        try:
            await self.message.edit(embed=self.embed(), view=self.view if self.job["state"] == "running" else None)
        except discord.NotFound:
            self.message = None
        except REFUSED:
            pass

    async def tick(self):
        while True:
            await asyncio.sleep(15)
            if self.slow() != self.shown_slow:
                await self.paint(force=True)

    async def save(self):
        if not await asyncio.to_thread(store.update_job, self.root, self.job):
            raise Stopped("The backup it was using has been deleted.")

    def note(self, text, name=None):
        names = self.job["notes"].setdefault(text, [])
        if name is not None:
            names.append(name[:100])

    async def check(self):
        if self.stopping:
            raise Stopped("You stopped it. Load the same backup again to carry on.")
        for _ in range(12):
            guild = self.bot.get_guild(self.guild.id)
            if guild is not None:
                break
            await asyncio.sleep(5)
        else:
            raise Stopped("Actualic can't see this server any more.")
        self.guild = guild
        if guild.owner_id != self.job["owner"]:
            raise Stopped("This server has a new owner.")
        if not has_permission(guild.me, "administrator"):
            raise Stopped("Actualic needs Administrator to do this. Give it back, then load the same backup again.")
        quarantine = getattr(getattr(self.bot, "protection", None), "quarantine", None)
        if quarantine is not None and quarantine.records(guild.id):
            raise Stopped("Someone is quarantined here, and they'd be able to see the new channels. "
                          "Release or remove them, then load the same backup again.")

    async def run(self):
        ticker = asyncio.create_task(self.tick())
        try:
            await self.paint(force=True)
            await self.work()
            self.job["state"] = "finished"
        except Stopped as stopped:
            self.job["state"], self.reason = "stopped", str(stopped)
        except Exception:
            log.exception("Loading a server backup stopped.")
            self.job["state"] = "stopped"
            self.reason = "Something went wrong. Load the same backup again to carry on from here."
        finally:
            ticker.cancel()
        try:
            await self.save()
        except Stopped, OSError:
            log.warning("A finished server backup load couldn't be recorded.")
        await self.paint(force=True)

    async def work(self):
        await self.once("look", self.copy_look)
        await self.once("everyone", self.copy_everyone)
        await self.each("roles", self.make_role)
        await self.once("order", self.check_order)
        if self.mine:
            await self.once("mine", self.give_owner_roles)
        await self.each("categories", self.make_category)
        await self.each("channels", self.make_channel)
        await self.once("settings", self.copy_settings)
        await self.each("emojis", self.make_emoji, delay=UPLOAD_DELAY)
        await self.each("stickers", self.make_sticker, delay=UPLOAD_DELAY)
        if self.restore:
            await self.put_back()

    async def put_back(self):
        step = self.steps["actualic"]
        step.state = "now"
        for key, title, work in self.restore.pieces:
            self.current = title
            if f"actualic {key}" not in self.job["done"]:
                await self.check()
                await self.restore.piece(title, work)
                self.job["done"].append(f"actualic {key}")
                await self.save()
            step.done += 1
            self.moved = time.monotonic()
            await self.paint()
        self.finish(step)

    async def once(self, key, work):
        step = self.steps[key]
        step.state = "now"
        if key not in self.job["done"]:
            await self.check()
            await self.paint()
            await work()
            self.job["done"].append(key)
            await self.save()
        self.finish(step)
        await self.paint()

    def finish(self, step):
        step.state, step.done, self.moved = "done", step.total, time.monotonic()

    async def each(self, kind, make, *, delay=0):
        step = self.steps.get(kind)
        if step is None:
            return
        step.state = "now"
        for item in self.items[kind]:
            self.current = item["name"]
            if not self.have(kind, item["id"]):
                await self.check()
                obj = self.found(kind, item) if self.resumed else None
                if obj is None:
                    obj = await self.attempt(kind, item, make)
                    await asyncio.sleep(delay)
                if obj is not None:
                    self.objects[obj.id] = obj
                    self.job["made"][str(item["id"])] = obj.id
                await self.save()
            step.done += 1
            self.moved = time.monotonic()
            await self.paint()
        self.finish(step)
        await self.paint()

    def have(self, kind, old_id):
        new_id = self.job["made"].get(str(old_id))
        return new_id and (self.objects.get(new_id) or present(self.guild, kind, new_id))

    def found(self, kind, item):
        since = discord.utils.time_snowflake(datetime.fromtimestamp(self.job["started"], timezone.utc))
        taken = set(self.job["made"].values()) | {self.job["channel"]}
        return next((obj for obj in getattr(self.guild, kind) if obj.name == item["name"] and obj.id not in taken
                     and obj.id > since and (kind != "channels" or not isinstance(obj, discord.CategoryChannel))), None)

    async def attempt(self, kind, item, make):
        try:
            return await make(item)
        except REFUSED as error:
            if getattr(error, "status", 500) >= 500:
                await asyncio.sleep(ANSWER_WAIT)
                obj = self.found(kind, item)
                if obj is not None:
                    return obj
            self.note(f"Discord didn't accept {'an' if kind == 'emojis' else 'a'} {ONE[kind]}:", item["name"])
            return None

    async def picture(self, key):
        return await asyncio.to_thread(store.picture, self.root, self.box, self.job["backup"], key)

    async def copy_look(self):
        features, saved = self.guild.features, self.manifest
        await self.change("The server's name wasn't accepted.", name=saved["name"])
        still = await self.picture("icon-still")
        moving = await self.picture("icon") if "ANIMATED_ICON" in features else None
        if moving or still:
            if not moving and saved["animated_icon"]:
                self.note("The icon isn't animated here, because that needs a boosted server.")
            await self.change("The server's icon wasn't accepted.", icon=moving or still)
        if saved["description"]:
            if "COMMUNITY" in features:
                await self.change("The server's description wasn't accepted.", description=saved["description"])
            else:
                self.note("The description wasn't copied, because that needs Community turned on.")
        banner = await self.picture("banner")
        if banner:
            if "BANNER" in features:
                await self.change("The server's banner wasn't accepted.", banner=banner)
            else:
                self.note("The banner wasn't copied, because that needs a boosted server.")

    async def change(self, failed, **options):
        try:
            await self.guild.edit(reason=REASON, **options)
        except REFUSED:
            self.note(failed)
        except ValueError:
            self.note(failed)

    async def copy_everyone(self):
        try:
            await self.guild.default_role.edit(permissions=discord.Permissions(self.manifest["everyone"]), reason=REASON)
        except REFUSED:
            raise Stopped("Discord didn't accept the permissions for @everyone, so it stopped before making any "
                          "channels that could have been too open.") from None

    async def make_role(self, item):
        options = dict(name=item["name"], permissions=discord.Permissions(item["permissions"]),
                       colour=discord.Colour(item["colour"]), hoist=item["hoist"], mentionable=item["mentionable"],
                       reason=REASON)
        extra = {}
        if item["secondary"] is not None:
            if "ENHANCED_ROLE_COLORS" in self.guild.features:
                extra["secondary_colour"] = discord.Colour(item["secondary"])
                if item["tertiary"] is not None:
                    extra["tertiary_colour"] = discord.Colour(item["tertiary"])
            else:
                self.note("Gradient role colours need a boosted server, so these have one colour:", item["name"])
        if item["emoji"] or item["icon"]:
            icon = item["emoji"] or await self.picture(f"role-{item['id']}")
            if icon and "ROLE_ICONS" in self.guild.features:
                extra["display_icon"] = icon
            else:
                self.note("Role icons weren't copied, because they need a boosted server:", item["name"])
        if extra:
            try:
                return await self.guild.create_role(**options, **extra)
            except discord.HTTPException as error:
                if error.status != 400:
                    raise
                self.note("Copied without its icon or gradient:", item["name"])
        return await self.guild.create_role(**options)

    async def check_order(self):
        wanted = [new.id for item in reversed(self.items["roles"]) if (new := self.have("roles", item["id"]))]
        try:
            roles = sorted(role for role in await self.guild.fetch_roles() if not role.is_default())
            now = [role.id for role in roles if role.id in set(wanted)]
            if now == wanted:
                return
            fixed = iter(wanted)
            order = [next(fixed) if role.id in set(wanted) else role.id for role in roles if role < self.guild.me.top_role]
            await self.guild.edit_role_positions(
                {discord.Object(role_id): place for place, role_id in enumerate(order, 1)}, reason=REASON)
        except REFUSED:
            self.note("The roles may be in a different order. You can drag them in Server Settings.")
        except StopIteration:
            self.note("Some roles are above Actualic's, so check the role order in Server Settings.")

    def owner_roles(self):
        if "owner_roles" in self.manifest:
            return self.manifest["owner_roles"]
        source = self.bot.get_guild(self.manifest["guild"])
        if source is None or source.owner_id != self.job["owner"]:
            return []
        owner = source.get_member(source.owner_id)
        return [role.id for role in owner.roles if not role.is_default()] if owner else []

    async def give_owner_roles(self):
        roles = [role for old in self.mine if (role := self.have("roles", old))]
        if not roles:
            return
        try:
            owner = await self.guild.fetch_member(self.job["owner"])
            await owner.edit(roles=list(dict.fromkeys([*(role for role in owner.roles if not role.is_default()), *roles])),
                             reason=REASON)
        except REFUSED:
            self.note("Your own roles couldn't be given back. You can add them in Server Settings.")

    def overwrites(self, item):
        result = {}
        for saved in item["overwrites"]:
            if saved["id"] == self.manifest["guild"]:
                target = self.guild.default_role
            elif saved["id"] == self.manifest.get("bot_role"):
                target = getattr(self.guild, "self_role", None)
            else:
                target = self.have("roles", saved["id"])
            if target:
                result[target] = discord.PermissionOverwrite.from_pair(
                    discord.Permissions(saved["allow"]), discord.Permissions(saved["deny"]))
        if own := item.get("own"):
            result[self.guild.me] = discord.PermissionOverwrite.from_pair(*map(discord.Permissions, own))
        return result

    async def make_category(self, item):
        return await self.guild.create_category(item["name"], overwrites=self.overwrites(item), reason=REASON)

    async def make_channel(self, item):
        kind = item["kind"]
        if kind in ("news", "stage_voice") and "COMMUNITY" not in self.guild.features:
            kind = self.simplify(item)
        parent = self.have("categories", item["parent"]) if item["parent"] else None
        basics = dict(name=item["name"], category=parent, overwrites=self.overwrites(item), reason=REASON)
        try:
            return await self.create(kind, basics, self.channel_options(kind, item))
        except discord.HTTPException as error:
            if error.status != 400:
                raise
        if kind in SIMPLER:
            kind = self.simplify(item)
            return await self.create(kind, basics, self.channel_options(kind, item))
        self.note("Copied without some of its settings:", item["name"])
        return await self.create(kind, basics, {"nsfw": item["nsfw"]})

    def simplify(self, item):
        simple = SIMPLER[item["kind"]]
        self.note(f"Made as normal {simple} channels, because this server can't have {NAMES[item['kind']]} channels yet:",
                  item["name"])
        return simple

    def channel_options(self, kind, item):
        options = {"nsfw": item["nsfw"]}
        if kind in ("voice", "stage_voice"):
            if "bitrate" in item:
                options.update(bitrate=min(item["bitrate"], int(self.guild.bitrate_limit)), rtc_region=item["rtc_region"],
                               user_limit=min(item["user_limit"], 99) if kind == "voice" else item["user_limit"],
                               video_quality_mode=discord.VideoQualityMode(item["video"]))
            return options
        options.update({key: item[key] for key in ("slowmode_delay", "default_auto_archive_duration",
                                                   "default_thread_slowmode_delay") if item.get(key) is not None})
        if item.get("topic"):
            options["topic"] = item["topic"] if kind in ("forum", "media") else item["topic"][:1024]
        if kind in ("forum", "media"):
            options["available_tags"] = [discord.ForumTag(**tag) for tag in item["tags"]]
            if item["sort"] is not None:
                options["default_sort_order"] = discord.ForumOrderType(item["sort"])
            if kind == "forum":
                options["default_layout"] = discord.ForumLayoutType(item["layout"])
            if item["reaction"]:
                options["default_reaction_emoji"] = item["reaction"]
        return options

    async def create(self, kind, basics, options):
        if kind == "voice":
            return await self.guild.create_voice_channel(**basics, **options)
        if kind == "stage_voice":
            return await self.guild.create_stage_channel(**basics, **options)
        if kind in ("forum", "media"):
            return await self.guild.create_forum(**basics, media=kind == "media", **options)
        return await self.guild.create_text_channel(**basics, news=kind == "news", **options)

    async def copy_settings(self):
        saved, options = self.manifest["settings"], {}
        for name, kind in (("system_channel", discord.TextChannel), ("afk_channel", discord.VoiceChannel)):
            channel = self.have("channels", saved[name]) if saved[name] else None
            if isinstance(channel, kind):
                options[name] = channel
        if "afk_channel" in options:
            options["afk_timeout"] = saved["afk_timeout"]
        for name, level in (("verification_level", discord.VerificationLevel), ("explicit_content_filter", discord.ContentFilter)):
            if saved[name] > getattr(self.guild, name).value:
                options[name] = level(saved[name])
        options["default_notifications"] = discord.NotificationLevel(saved["default_notifications"])
        await self.change("The welcome channel, AFK channel and safety level weren't accepted. Check them in Server Settings.",
                          **options)

    async def make_emoji(self, item):
        data = await self.picture(f"emoji-{item['id']}")
        if data is None:
            self.note("The picture for an emoji wasn't saved:", item["name"])
            return None
        roles = [role for old in item["roles"] if (role := self.have("roles", old))]
        if item["roles"] and not roles:
            self.note("Left out, because only roles that weren't copied could use them:", item["name"])
            return None
        return await self.guild.create_custom_emoji(name=item["name"], image=data, reason=REASON,
                                                    **({"roles": roles} if roles else {}))

    async def make_sticker(self, item):
        data = await self.picture(f"sticker-{item['id']}")
        if data is None:
            self.note("The picture for a sticker wasn't saved:", item["name"])
            return None
        return await self.guild.create_sticker(
            name=item["name"], description=item["description"], emoji=item["emoji"],
            file=discord.File(io.BytesIO(data), filename=f"sticker.{item['extension']}"), reason=REASON)
