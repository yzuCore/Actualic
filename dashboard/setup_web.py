import asyncio
import logging
import os
import secrets
import sqlite3
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

import discord
from aiohttp import web
from discord.ext import commands

from community.events import LOG_GROUPS
from community.server_setup import (best_fit, EXTRAS, LOG_LAYOUTS, LOG_ROOMS, MORE, NEW, SPOT_LABELS, STAFF_ONLY, Step, everything_guide,
                                    everything_steps, extra_steps, more_ready, owner_check, plan, private_alert_channel,
                                    run_setup, saved_place, spot_problem)
from core.command_ui import UsageError
from dashboard.auth import SERVER_ID, discord_user_id
from dashboard.settings import plain
from security.protection_rules import PRESETS as LEVELS, RECOMMENDED, untouched

log = logging.getLogger("actualic.setup")
ROOT = Path(__file__).parent
BRAND = ROOT.parent / "web" / "brand"
ASSETS = {
    "/": ROOT / "setup.html",
    "/setup.css": ROOT / "setup.css",
    "/setup.js": ROOT / "setup.js",
    "/setup-eye.js": ROOT / "setup-eye.js",
    "/brand/tokens.css": BRAND / "tokens.css",
    "/favicon.ico": BRAND / "assets" / "favicon.ico",
}
CSP = ("default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
       "frame-ancestors https://discord.com https://ptb.discord.com https://canary.discord.com https://discordapp.com "
       "https://*.discordsays.com")
LASTS = 30 * 60
MOST_VISITS = 512
OPENS_PER_MINUTE = 120
REQUESTS_PER_MINUTE = 90
MOST_BOTS = 100
WHY = {
    "alerts": "A private channel where I tell your staff what I notice. The rest of this page needs it.",
    "antinuke": "Tells staff when someone deletes channels, bans people or changes roles too quickly.",
    "raid": "Tells staff when a lot of accounts join at once.",
    "automod": "Removes spam messages. It doesn't time out, kick or ban anyone.",
    "recovery": "Puts deleted channels back. Staff approve each one, unless chat backup is on too.",
    "badwords": "Catches the words you choose. It starts with an empty list.",
    "scam": "Catches known scam links.",
    "music": "Plays songs in voice channels.",
}


def configured():
    origin, key = os.getenv("ACTUALIC_SETUP_ORIGIN", "").rstrip("/"), os.getenv("ACTUALIC_SETUP_EDGE_KEY", "")
    if not origin or not os.getenv("ACTUALIC_DASHBOARD_SECRET"):
        return None
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.hostname != url.netloc or url.path or url.query or url.fragment
            or len(key) < 43 or not key.isascii()):
        raise ValueError("Set ACTUALIC_SETUP_ORIGIN to an exact HTTPS origin, with an edge key of at least 43 characters.")
    return url.netloc, key


def refuse(status, text):
    kinds = {400: web.HTTPBadRequest, 401: web.HTTPUnauthorized, 403: web.HTTPForbidden, 409: web.HTTPConflict,
             429: web.HTTPTooManyRequests, 503: web.HTTPServiceUnavailable}
    return kinds[status](text=text)


async def body(req):
    try:
        data = await req.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise refuse(400, "Something was missing. Close this and open it again.")
    return data


class Visit:
    def __init__(self, uid, guild_id):
        self.uid, self.guild_id, self.ends = uid, guild_id, monotonic() + LASTS
        self.shown = self.job = None
        self.window, self.count = 0.0, 0

    def spend(self):
        now = monotonic()
        if now - self.window >= 60:
            self.window, self.count = now, 0
        self.count += 1
        if self.count > REQUESTS_PER_MINUTE:
            raise refuse(429, "That was a lot at once. Wait a minute, then carry on.")


class SetupWeb:
    def __init__(self, bot):
        self.bot = bot
        self.visits, self.tasks = {}, set()
        self.window = (0.0, 0)

    def owned(self, uid, guild_id):
        if not self.bot.is_ready():
            raise refuse(503, "I'm still waking up. Try again in a moment.")
        guild = self.bot.get_guild(guild_id)
        if guild is None or guild.unavailable:
            raise refuse(403, "I'm not in this server. Add me first, then open this again.")
        if guild.owner_id != uid:
            raise refuse(403, "Only the server owner can set me up.")
        return guild

    def visit(self, req):
        kind, _, token = req.headers.get("Authorization", "").partition(" ")
        visit = self.visits.get(token) if kind == "Bearer" else None
        if visit is None or visit.ends <= monotonic():
            raise refuse(401, "This has been open for a while. Close it and open it again.")
        visit.spend()
        return visit, self.owned(visit.uid, visit.guild_id)

    async def app(self, req):
        return web.json_response({"client": str(self.bot.application_id)})

    async def open(self, req):
        now = monotonic()
        start, count = self.window if now - self.window[0] < 60 else (now, 0)
        self.visits = {token: visit for token, visit in self.visits.items() if visit.ends > now}
        if count >= OPENS_PER_MINUTE or len(self.visits) >= MOST_VISITS:
            raise refuse(429, "Lots of people are setting up right now. Try again in a minute.")
        self.window = start, count + 1
        data = await body(req)
        code, server = data.get("code"), data.get("guild")
        if not isinstance(code, str) or not 0 < len(code) <= 512:
            raise refuse(400, "Discord didn't say who you are. Close this and open it again.")
        if not isinstance(server, str) or not SERVER_ID.fullmatch(server):
            raise refuse(400, "Open this from a channel in your server.")
        uid = await discord_user_id(self.bot, code, None)
        guild = self.owned(uid, int(server))
        token = secrets.token_urlsafe(32)
        self.visits[token] = Visit(uid, guild.id)
        return web.json_response({"token": token, "server": self.describe(guild)})

    def bots(self, guild):
        from security.antinuke_shortcuts import TrustBots

        found = [member for member in guild.members if member.bot and member.id != guild.me.id]
        return sorted(found, key=lambda bot: (-len(TrustBots.powers(bot)), bot.name.casefold()))[:MOST_BOTS]

    def places(self, guild):
        cfg = self.bot.community.config(guild.id)
        rows = []
        for slot, label in SPOT_LABELS.items():
            if (slot == "alerts" and private_alert_channel(guild, self.bot.protection)
                    or slot == "levels" and self.bot.community.enabled(guild.id, slot)
                    or slot in EXTRAS and slot not in ("levels", "suggestions") and saved_place(guild, cfg, slot)
                    or slot in MORE and more_ready(self.bot, guild, slot)):
                continue
            found = best_fit(guild, slot)
            fresh = "Wherever they're chatting" if slot == "levels" else "A new channel"
            rows.append(dict(key=slot, label=label, needs="logging" if slot in LOG_ROOMS else slot, more=slot in MORE,
                             staff=slot in STAFF_ONLY, fresh=fresh, found=str(found.id) if found else None))
        return rows

    @staticmethod
    def rooms(guild):
        ready = [channel for channel in guild.text_channels if spot_problem(guild, None, channel) is None]
        ready.sort(key=lambda channel: (channel.category.position if channel.category else -1, channel.position))
        return [dict(id=str(channel.id), name=channel.name, category=channel.category.name if channel.category else "",
                     open=spot_problem(guild, "alerts", channel) is not None) for channel in ready]

    def describe(self, guild):
        from community.onboarding import LITERALLY, PRESETS, guild_prefix
        from security.antinuke_shortcuts import TrustBots
        from security.permission_doctor import LABELS

        trusted = self.bot.protection.exemption_ids(guild.id, "users")
        steps = [step for step in plan(self.bot, guild) if step.key in WHY]
        kinds = [dict(key=key, label=label, about=about, features=list(features))
                 for key, (label, about, features) in PRESETS.items()]
        kinds.append(dict(key=LITERALLY, label="Literally Everything", features=list(EXTRAS),
                          about="Every feature, plus protection that acts on people by itself"))
        return dict(
            name=guild.name, members=guild.member_count, channels=len(guild.channels),
            prefix=guild_prefix(self.bot, guild), kinds=kinds,
            protection=[dict(self.row(guild, step), why=WHY[step.key]) for step in steps],
            features=[dict(key=key, label=label, about=about) for key, (label, about, _) in EXTRAS.items()],
            logs=dict(on=saved_place(guild, self.bot.community.config(guild.id), "logging") is not None,
                      layouts=[dict(key=key, label=label, about=about) for key, (label, about) in LOG_LAYOUTS.items()],
                      kinds=[dict(key=key, name=name, about=about) for key, (name, about, _) in LOG_GROUPS.items()]),
            places=self.places(guild), rooms=self.rooms(guild),
            levels=dict(recommended=RECOMMENDED, own=not untouched(self.bot.protection.config(guild.id)),
                        choices=[dict(key=key, count=count, seconds=seconds) for key, (count, seconds) in LEVELS.items()]),
            roles=[dict(id=str(role.id), name=role.name) for role in sorted(guild.roles, reverse=True)
                   if not role.is_default() and not role.managed],
            bots=[dict(id=str(bot.id), name=bot.display_name, trusted=bot.id in trusted,
                       can=[LABELS.get(name, name.replace("_", " ").title()) for name in TrustBots.powers(bot)[:3]])
                  for bot in self.bots(guild)])

    @staticmethod
    def row(guild, step):
        return dict(key=step.key, label=step.label, status=plain(guild, step.status),
                    change=plain(guild, step.change) if step.change else None, note=plain(guild, step.note) if step.note else None)

    def trust(self, guild, chosen):
        trusted = self.bot.protection.exemption_ids(guild.id, "users")
        changes = [(bot, bot.id in chosen) for bot in self.bots(guild) if (bot.id in chosen) != (bot.id in trusted)]
        parts = [f"{words} {', '.join(bot.display_name for bot, on in changes if on is wanted)}"
                 for words, wanted in (("Trust", True), ("Stop trusting", False)) if any(on is wanted for _, on in changes)]
        return changes, Step("trust", "Trusted bots", "Your choice", ". ".join(parts) or None)

    async def preview(self, req):
        visit, guild = self.visit(req)
        data = await body(req)
        everything = data.get("everything") is True
        lists = {name: data.get(name, []) for name in ("features", "skip", "trust", "logs")}
        if not all(isinstance(items, list) and all(isinstance(item, str) for item in items) for items in lists.values()):
            raise refuse(400, "Something was missing. Close this and open it again.")
        logs, level = tuple(lists["logs"]) or None, data.get("level") or None
        if set(logs or ()) - {*LOG_LAYOUTS, *LOG_GROUPS} or level not in (None, *LEVELS):
            raise refuse(400, "Something was missing. Close this and open it again.")
        places = data.get("places") or {}
        if not isinstance(places, dict) or not all(
                slot in SPOT_LABELS and isinstance(place, str) and (place == NEW or SERVER_ID.fullmatch(place))
                for slot, place in places.items()):
            raise refuse(400, "Something was missing. Close this and open it again.")
        staff = None
        if data.get("staff"):
            staff = guild.get_role(int(data["staff"])) if SERVER_ID.fullmatch(str(data["staff"])) else None
            if staff is None:
                raise refuse(400, "That role is gone. Choose another one.")
        try:
            if everything:
                steps = await everything_steps(self.bot, guild, staff, logs, level, places)
            else:
                chosen = tuple(key for key in EXTRAS if key in lists["features"])
                steps = (plan(self.bot, guild, level, places, restore="chatbackup" in chosen)
                         + await extra_steps(self.bot, guild, chosen, staff, logs, places))
                self.leave_out(steps, set(lists["skip"]))
        except UsageError as error:
            raise refuse(400, plain(guild, error)) from None
        wanted = {int(item) for item in lists["trust"] if SERVER_ID.fullmatch(item)}
        changes, step = self.trust(guild, wanted)
        if step.change:
            steps.insert(0, step)
        visit.shown = dict(id=secrets.token_urlsafe(9), steps=steps, staff=staff, everything=everything, trust=changes)
        return web.json_response(dict(id=visit.shown["id"], everything=everything, steps=[self.row(guild, step) for step in steps]))

    @staticmethod
    def leave_out(steps, skip):
        alone = any(step.key == "alerts" and step.change and "alerts" in skip for step in steps)
        for step in steps:
            if step.key not in WHY or not step.change:
                continue
            if step.key in skip:
                step.change, step.note = None, "Left as it is"
            elif alone and step.key != "music":
                step.change, step.note = None, "Needs staff alerts"

    async def apply(self, req):
        visit, guild = self.visit(req)
        data = await body(req)
        shown = visit.shown
        if visit.job and visit.job["state"] == "working":
            raise refuse(409, "I'm already on it.")
        if shown is None or data.get("id") != shown["id"]:
            raise refuse(409, "Your choices changed. Check them again first.")
        if shown["everything"] and data.get("agreed") is not True:
            raise refuse(400, "Confirm that protection may act on people by itself.")
        if self.bot.feature_state.data.get("maintenance"):
            raise refuse(503, "Actualic is being worked on, so changes are paused. Try again soon.")
        visit.shown = None
        visit.job = dict(state="working", done={}, failed={}, error=None, next=[])
        task = asyncio.create_task(self.work(guild, visit.uid, shown, visit.job), name="actualic-setup-activity")
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return web.json_response(self.progress(guild, visit.job))

    async def status(self, req):
        visit, guild = self.visit(req)
        if visit.job is None:
            raise refuse(409, "Nothing is being set up.")
        return web.json_response(self.progress(guild, visit.job))

    @staticmethod
    def progress(guild, job):
        told = {name: {key: plain(guild, text) for key, text in job[name].items()} for name in ("done", "failed")}
        return dict(job, **told)

    async def work(self, guild, uid, shown, job):
        from community.onboarding import guild_prefix

        prefix = guild_prefix(self.bot, guild)
        try:
            if shown["trust"]:
                actor = await guild.fetch_member(uid)
                owner_check(guild, actor)
                for bot, on in shown["trust"]:
                    if guild.get_member(bot.id) is not None:
                        await self.bot.protection.change_exemption(guild, actor, "add" if on else "remove", bot)
                job["done"]["trust"] = "Saved"
            await run_setup(self.bot, guild, uid, shown["steps"], shown["staff"], everything=shown["everything"], prefix=prefix,
                            done=job["done"], failed=job["failed"])
            job["next"] = self.next_steps(guild, prefix, shown)
            job["state"] = "finished"
        except (UsageError, commands.CommandError) as error:
            job.update(state="stopped", error=plain(guild, error))
        except discord.HTTPException:
            job.update(state="stopped", error="Discord refused part of this. Check my permissions, then try again.")
        except (OSError, sqlite3.Error) as error:
            log.warning("The setup Activity couldn't save: %s", type(error).__name__)
            job.update(state="stopped", error="I couldn't save that. Try again in a moment.")
        except Exception as error:
            log.error("The setup Activity failed: %s", type(error).__name__)
            job.update(state="stopped", error="Something went wrong on my side. What's ticked is on; the rest isn't.")

    def next_steps(self, guild, prefix, shown):
        if shown["everything"]:
            tickets = shown["staff"] is not None
            return [plain(guild, row).split(". ", 1)[-1] for row in everything_guide(self.bot, guild, prefix, tickets)]
        return [f"{prefix}rolepanel button @Role lets members pick their own roles",
                f"{prefix}autorole gives everyone who joins a role",
                f"{prefix}levelreward 5 @Role gives a role for reaching a level",
                f"{prefix}setup changes any of this later"]
