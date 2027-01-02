import asyncio
import hmac
import logging
from ipaddress import ip_address
import os
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import discord
from aiohttp import web
from discord.ext import commands
from discord.ext.commands.view import StringView

from dashboard import settings
from dashboard.auth import DashboardAuth
from database import cases
from core.paths import RUNTIME
from core.command_input import OwnerSettingsRequired, typing_problem
from core.command_ui import UsageError, usage_text

log = logging.getLogger("actualic.dashboard")
ROOT = Path(__file__).parent
BRAND = ROOT.parent / "web" / "brand"
ASSETS = {
    "/": ROOT / "index.html",
    "/app.js": ROOT / "app.js",
    "/fields.js": ROOT / "fields.js",
    "/staff.js": ROOT / "staff.js",
    "/tools.js": ROOT / "tools.js",
    "/theme.js": ROOT / "theme.js",
    "/style.css": ROOT / "style.css",
    "/favicon.ico": BRAND / "assets" / "favicon.ico",
    **{
        f"/brand/{name}": BRAND / name
        for name in (
            "tokens.css",
            "base.css",
            "logo.css",
            "loader.css",
            "logo.js",
            "assets/actualic-logo-layers-dark.png",
            "assets/actualic-logo-layers-light.png",
            "assets/actualic-mark-256.png",
            "assets/icon-192.png",
            "assets/favicon-32.png",
            "assets/apple-touch-icon.png",
        )
    },
}
SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' https://cdn.discordapp.com https://media.discordapp.net; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
VERIFY_ASSETS = {"/verify.css": ROOT / "verify.css", "/brand/tokens.css": BRAND / "tokens.css",
                 "/brand/assets/actualic-mark-256.png": BRAND / "assets" / "actualic-mark-256.png",
                 "/favicon.ico": BRAND / "assets" / "favicon.ico"}
ACTIONS = {
    "Sticky messages": ["stickymessage set", "stickymessage clear"],
    "Honeypot": ["honeypot"],
    "Applications": ["applications configure"],
    "Setup": ["security setup", "setup-antinuke"],
    "Recovery": [
        "protection recovery",
        "recovermessages availability",
        "recovermessages server",
        "recovermessages category",
        "recovermessages configure",
    ],
    "Modules": ["modules", "prefix"],
    "Custom responses": ["response"],
    "Moderation": ["wl", "badwords mode", "badwords logging"],
    "Protection": [
        "antinuke",
        "automod",
        "protection threshold",
        "protection spam",
        "protection alerts",
        "protection exempt",
        "protection staff",
        "protection integrations",
        "protection recovery",
        "security raid",
    ],
    "Tickets": ["ticketpanel"],
    "Reaction roles": ["rolepanel"],
    "Logging": ["eventlog"],
    "Levels": ["levelchannel", "levelcooldown", "levelmessage", "levelreward", "insights"],
    "Greetings": ["greeting"],
    "Starboard": ["starboard", "clownboard"],
    "Voice rooms": ["voice setup", "voice template", "voice disable"],
    "Music": ["modules"],
    "Privacy": ["snipecapture", "snipeaccess", "snipepolicy", "activityretention"],
}


def connection(bot):
    from management.monitor import online

    up = online(bot)
    return {"online": up, "latency": round(bot.latency * 1000) if up else None}


def staff_dashboard_access(ops, guild, actor):
    return actor is not None and (
        ops.delegated(guild, actor) or any(
            ops.allowed(guild, actor, scope) is True
            for scope in ("mod_cases", "incidents", "audit")
        )
    )


class Dashboard(DashboardAuth):
    async def api(self, req):
        _, uid, csrf = self.session(req)
        write = req.method == "POST"
        self.limit((uid, write), 30 if write else 90)
        if write and (
            req.headers.get("Origin") != self.origin
            or not hmac.compare_digest(
                req.headers.get("X-CSRF", "").encode(), csrf.encode()
            )
        ):
            raise web.HTTPForbidden()
        if req.path == "/api/logout":
            self.sessions.pop(req.cookies["actualic"], None)
            response = web.json_response({})
            response.del_cookie("actualic")
            return response
        if not self.bot.is_ready():
            raise web.HTTPServiceUnavailable()
        ops = vars(self.bot).get("staff_ops")
        if req.path == "/api/servers":
            return web.json_response(
                dict(
                    csrf=csrf,
                    servers=[
                        (
                            dict(id=str(g.id), name=g.name, delegated=g.owner_id != uid)
                            if ops
                            else dict(id=str(g.id), name=g.name)
                        )
                        for g in self.bot.guilds
                        if (
                            g.owner_id == uid
                            or (ops and staff_dashboard_access(ops, g, g.get_member(uid)))
                        )
                        and not g.unavailable
                    ],
                )
            )
        guild = self.bot.get_guild(int(req.match_info["gid"]))
        if req.path.startswith("/api/staff/"):
            if not ops or not guild or guild.unavailable:
                raise web.HTTPForbidden()
            actor = guild.get_member(uid)
            if guild.owner_id != uid and not staff_dashboard_access(ops, guild, actor):
                raise web.HTTPForbidden()
            try:
                actor = await guild.fetch_member(uid)
            except discord.NotFound:
                raise web.HTTPForbidden() from None
            if (
                guild.unavailable
                or self.bot.get_guild(guild.id) is not guild
                or (guild.owner_id != uid and not staff_dashboard_access(ops, guild, actor))
            ):
                raise web.HTTPForbidden()
            if write and self.bot.feature_state.data.get("maintenance"):
                raise web.HTTPServiceUnavailable()
            from dashboard.staff_api import staff_api

            return await staff_api(req, guild, actor, ops)
        if not guild or guild.unavailable:
            raise web.HTTPForbidden()
        if req.path.startswith("/api/tools/"):
            from dashboard.tools import dashboard_tools, PLAYER_PAGES

            if guild.owner_id != uid and req.query.get("page") not in PLAYER_PAGES:
                raise web.HTTPForbidden()

            return await dashboard_tools(self.bot, req, guild, uid, ops)
        if guild.owner_id != uid:
            raise web.HTTPForbidden()
        if not write:
            config = self.bot.community.config(guild.id)
            from community.activity_insights import activity_summary

            history, activity = await asyncio.gather(
                asyncio.to_thread(cases.read, RUNTIME, guild.id, limit=50),
                asyncio.to_thread(activity_summary, RUNTIME, guild.id),
            )
            for entry in history:
                reference = str(entry.get("member", ""))
                member = (
                    guild.get_member(int(reference))
                    if reference.isascii() and reference.isdecimal()
                    else None
                )
                entry["member_name"] = (
                    member.display_name if member else "Former or unavailable member"
                )
            if (
                guild.owner_id != uid
                or guild.unavailable
                or self.bot.get_guild(guild.id) is not guild
            ):
                raise web.HTTPForbidden()
            return web.json_response(
                dict(
                    name=guild.name,
                    members=guild.member_count,
                    **connection(self.bot),
                    modules=self.bot.community.module_status(guild.id),
                    prefix=(
                        config.get("prefix", ".")
                        if self.bot.community.enabled(guild.id, "prefix")
                        else "."
                    ),
                    cases=history,
                    activity=activity,
                    levels_enabled=self.bot.community.enabled(guild.id, "levels"),
                    roles=[
                        dict(id=str(role.id), name=role.name)
                        for role in guild.roles
                        if not role.is_default()
                    ],
                    categories=[
                        dict(id=str(c.id), name=c.name) for c in guild.categories
                    ],
                    channels=[
                        dict(id=str(c.id), name=c.name)
                        for c in guild.text_channels
                        if c.permissions_for(guild.me).send_messages
                    ],
                    cards=settings.described(self.bot, guild),
                )
            )
        if self.bot.feature_state.data.get("maintenance"):
            raise web.HTTPServiceUnavailable(text="Actualic is being worked on, so changes are paused. Try again soon.")
        try:
            data = await req.json()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="Send a valid JSON object.") from None
        if not isinstance(data, dict):
            raise web.HTTPBadRequest()
        if "setting" in data:
            return await self.save_setting(guild, uid, data)
        name = data.get("command")
        if not isinstance(name, str) or not any(
            name in names for names in ACTIONS.values()
        ):
            raise web.HTTPBadRequest()
        from security.ops_policy import snowflake

        try:
            channel_id = snowflake(data.get("channel"))
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="Select a valid channel.") from None
        channel = guild.get_channel(channel_id)
        try:
            member = await guild.fetch_member(uid)
        except discord.NotFound:
            raise web.HTTPForbidden() from None
        if (
            guild.owner_id != uid
            or not self.bot.is_ready()
            or guild.unavailable
            or self.bot.get_guild(guild.id) is not guild
            or not isinstance(channel, discord.TextChannel)
            or not channel.permissions_for(member).view_channel
            or not channel.permissions_for(guild.me).send_messages
        ):
            raise web.HTTPForbidden()
        args = data.get("arguments", "")
        if not isinstance(args, str) or len(args) > 1800 or "\x00" in args:
            raise web.HTTPBadRequest()
        replies = await self.run(guild, member, channel, name, args)
        return web.json_response(
            dict(
                message=(
                    " · ".join(replies)[:600]
                    if replies
                    else "Request completed. Check the selected Discord channel for the result or any required confirmation."
                )
            )
        )

    async def run(self, guild, member, channel, name, args, *, quiet=False):
        cmd = self.bot.get_command(name)
        if cmd is None or isinstance(cmd, commands.Group):
            raise web.HTTPBadRequest(text="This action is unavailable.")
        msg = discord.Message(
            state=self.bot._connection,
            channel=channel,
            data=dict(
                id=str(discord.utils.time_snowflake(discord.utils.utcnow())),
                type=0,
                content=args,
                attachments=[],
                embeds=[],
            ),
        )
        msg.author = member
        from core.command_ui import ActualicContext

        replies = []

        class DashboardContext(ActualicContext):
            async def send(self, content=None, **kwargs):
                embed = kwargs.get("embed")
                if quiet:
                    replies.append(settings.plain(guild, content, embed))
                    return settings.Unposted()
                sent = await super().send(content, **kwargs)
                summary = content or (embed.title if embed else None)
                if summary:
                    replies.append(str(summary))
                return sent

        ctx = DashboardContext(bot=self.bot, message=msg, view=StringView(args))
        ctx.command = cmd
        ctx.prefix = self.bot.community.prefixes(self.bot, msg)[-1]
        ctx.invoked_with = cmd.name
        ctx.invoked_parents = []
        try:
            await cmd.invoke(ctx)
        except commands.CommandOnCooldown as exc:
            raise web.HTTPTooManyRequests(
                text=f"Try again in {int(exc.retry_after)+1} seconds."
            ) from None
        except commands.CommandError as exc:
            raise web.HTTPBadRequest(text=problem(ctx, exc)) from None
        return replies

    async def save_setting(self, guild, uid, data):
        card = settings.BY_KEY.get(data.get("setting")) if isinstance(data.get("setting"), str) else None
        if card is None or card.run is None:
            raise web.HTTPBadRequest(text="This setting is unavailable.")
        try:
            values = settings.checked(card, data.get("values"))
        except UsageError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        try:
            member = await guild.fetch_member(uid)
        except discord.NotFound:
            raise web.HTTPForbidden() from None
        if (guild.owner_id != uid or not self.bot.is_ready() or guild.unavailable
                or self.bot.get_guild(guild.id) is not guild):
            raise web.HTTPForbidden()

        def usable(channel):
            return (isinstance(channel, discord.TextChannel) and channel.permissions_for(member).view_channel
                    and channel.permissions_for(guild.me).send_messages)

        posting = card.in_discord(values)
        if posting:
            chosen = str(data.get("channel") or "")
            channel = guild.get_channel(int(chosen)) if settings.ID.fullmatch(chosen) else None
            if not usable(channel):
                raise web.HTTPBadRequest(text="Choose a channel where Actualic can post.")
        else:
            channel = next(filter(usable, guild.text_channels), None)
            if channel is None:
                raise web.HTTPBadRequest(text="Actualic can't post in any channel here. Give it Send Messages in one, then try again.")

        def answered(message, saved):
            return web.json_response(dict(message=message, saved=saved, cards=settings.described(self.bot, guild)))

        before = card.read(settings.Current(self.bot, guild)) if card.read else {}
        try:
            steps = card.run(values, before)
        except UsageError as error:
            raise web.HTTPBadRequest(text=str(error)) from None
        if not steps:
            return answered("Nothing to change.", True)
        replies = []
        for done, (name, args) in enumerate(steps):
            try:
                replies += await self.run(guild, member, channel, name, args, quiet=not posting)
            except web.HTTPException as error:
                if done:
                    error.text = f"Part of this was saved, then: {error.text}"
                raise
        if posting:
            return answered(f"Sent to #{channel.name}. Finish there if Actualic asks you to confirm.", True)
        answer = next((reply for reply in reversed(replies) if reply), "Done.")
        if card.read is None:
            return answered(answer, True)
        saved = settings.kept(card, values, card.read(settings.Current(self.bot, guild)))
        return answered("Saved." if saved else answer, saved)


HERE_INSTEAD = {
    "nowhere private to send alerts": "Choose where alerts go first. It's the first setting under Protection.",
    "voice setup": "Turn on voice rooms first.",
}


def problem(ctx, error):
    if isinstance(error, UsageError):
        for words, instead in HERE_INSTEAD.items():
            if words in str(error):
                return instead
    if isinstance(error, UsageError):
        return settings.plain(ctx.guild, usage_text(ctx, str(error)))
    if isinstance(error, (commands.BotMissingPermissions, commands.MissingPermissions)):
        names = ", ".join(name.replace("_", " ").title() for name in error.missing_permissions)
        return f"{'Actualic needs' if isinstance(error, commands.BotMissingPermissions) else 'You need'} the {names} permission for that."
    if isinstance(error, OwnerSettingsRequired):
        return str(error)
    if isinstance(error, commands.UserInputError):
        return settings.plain(ctx.guild, typing_problem(ctx, error)[1])
    if isinstance(getattr(error, "original", None), discord.Forbidden):
        return "Discord didn't let Actualic do that. Check that its role is high enough and has the permissions it needs."
    log.warning("A dashboard change failed: %s", type(getattr(error, "original", error)).__name__)
    return "That didn't work. Check that Actualic can see and use the channel or role you chose, then try again."


async def start_dashboard(bot):
    secret = os.getenv("ACTUALIC_DASHBOARD_SECRET")
    if not secret:
        return None
    port = int(os.getenv("ACTUALIC_DASHBOARD_PORT", "8765"))
    if not 1024 <= port <= 65535:
        raise ValueError("Invalid dashboard port.")
    loopback = f"http://127.0.0.1:{port}"
    origin = os.getenv("ACTUALIC_DASHBOARD_ORIGIN", loopback).rstrip("/")
    url = urlsplit(origin)
    if (
        url.path
        or url.query
        or url.fragment
        or url.username
        or not url.hostname
        or (url.scheme != "https" and origin != loopback)
    ):
        raise ValueError(
            "Set ACTUALIC_DASHBOARD_ORIGIN to the exact HTTPS origin or http://127.0.0.1:8765."
        )
    dashboard = Dashboard(bot, origin)
    cloud_origin = os.getenv("ACTUALIC_DASHBOARD_CLOUD_ORIGIN", "")
    cloud_key = os.getenv("ACTUALIC_DASHBOARD_CLOUD_KEY", "")
    cloud_dashboard = cloud_host = None
    if cloud_origin:
        cloud = urlsplit(cloud_origin)
        if (cloud.scheme != "https" or not cloud.hostname or cloud.hostname != cloud.netloc
                or cloud.path or cloud.query or cloud.fragment
                or cloud.netloc == url.netloc or len(cloud_key) < 43
                or not cloud_key.isascii()):
            raise ValueError("Configure an exact HTTPS Cloudflare origin and edge key.")
        cloud_host = cloud.netloc
        cloud_dashboard = Dashboard(bot, cloud_origin)

    verify = verify_host = verify_key = None
    from security.web_verification import configured

    if configured():
        from dashboard.verify_web import VerifyWeb

        verify_origin = os.environ["ACTUALIC_VERIFY_ORIGIN"].rstrip("/")
        verify_key = os.environ["ACTUALIC_VERIFY_EDGE_KEY"]
        parsed = urlsplit(verify_origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.hostname != parsed.netloc or parsed.path
                or len(verify_key) < 43 or not verify_key.isascii()
                or parsed.netloc in (url.netloc, cloud_host)):
            raise ValueError("Configure an exact HTTPS verification origin and edge key.")
        verify_host = parsed.netloc
        verify = VerifyWeb(bot, verify_origin, os.environ["ACTUALIC_TURNSTILE_SITE_KEY"],
                           os.environ["ACTUALIC_TURNSTILE_SECRET"])

    setup = setup_host = setup_key = None
    from dashboard import setup_web

    if address := setup_web.configured():
        setup_host, setup_key = address
        if setup_host in (url.netloc, cloud_host, verify_host):
            raise ValueError("The setup page needs an address of its own.")
        setup = setup_web.SetupWeb(bot)

    @web.middleware
    async def security(req, handler):
        try:
            if setup and req.host == setup_host:
                if not hmac.compare_digest(req.headers.get("X-Actualic-Edge-Key", "").encode(), setup_key.encode()):
                    raise web.HTTPForbidden()
                if req.path not in setup_web.ASSETS and not req.path.startswith("/setup/"):
                    raise web.HTTPNotFound()
                req["setup"] = setup
            elif req.path.startswith("/setup"):
                raise web.HTTPNotFound()
            elif verify and req.host == verify_host:
                if not hmac.compare_digest(req.headers.get("X-Actualic-Edge-Key", "").encode(), verify_key.encode()):
                    raise web.HTTPForbidden()
                if not (req.path in VERIFY_ASSETS or req.path.startswith("/v/") or req.path == "/oauth"):
                    raise web.HTTPNotFound()
                req["verify"] = verify
            elif req.path.startswith("/v/") or req.path in ("/oauth", "/verify.css"):
                raise web.HTTPNotFound()
            elif req.host == url.netloc:
                req["dashboard"] = dashboard
            elif cloud_dashboard and req.host == cloud_host and hmac.compare_digest(
                req.headers.get("X-Actualic-Edge-Key", "").encode(), cloud_key.encode()
            ):
                try:
                    req["dashboard_peer"] = str(ip_address(req.headers.get("X-Actualic-Client-IP", "")))
                except ValueError:
                    raise web.HTTPForbidden() from None
                req["dashboard"] = cloud_dashboard
            else:
                raise web.HTTPForbidden()
            response = await handler(req)
        except (aiohttp.ClientError, asyncio.TimeoutError, discord.HTTPException):
            response = web.Response(
                status=503, text="Discord is unavailable. Try again shortly."
            )
        except (ValueError, TypeError):
            response = web.Response(status=400, text="Invalid request")
        except web.HTTPException as exc:
            response = exc
        response.headers.update(SECURITY_HEADERS)
        if req.get("verify"):
            from dashboard.verify_web import CSP as VERIFY_CSP, REFERRER

            response.headers["Content-Security-Policy"] = VERIFY_CSP
            response.headers["Referrer-Policy"] = REFERRER
        if req.get("setup"):
            response.headers["Content-Security-Policy"] = setup_web.CSP
            del response.headers["X-Frame-Options"]
        if req.get("setup") or req.get("verify") or url.scheme == "https" or (cloud_dashboard is not None and req.get("dashboard") is cloud_dashboard):
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        if isinstance(response, web.HTTPException):
            raise response
        return response

    app = web.Application(middlewares=[security], client_max_size=8192)

    async def asset(req):
        if req.get("setup"):
            path = setup_web.ASSETS.get(req.path)
            if path is None or not path.is_file():
                raise web.HTTPNotFound()
            return web.FileResponse(path)
        if req.get("verify"):
            path = VERIFY_ASSETS.get(req.path)
            if path is None or not path.is_file():
                raise web.HTTPNotFound()
            return web.FileResponse(path)
        if req.path not in ASSETS:
            raise web.HTTPNotFound()
        path = ASSETS[req.path]
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)

    for path in set(ASSETS) | set(VERIFY_ASSETS) | set(setup_web.ASSETS):
        app.router.add_get(path, asset)

    def verification(name):
        async def handle(req):
            if not req.get("verify"):
                raise web.HTTPNotFound()
            return await getattr(req["verify"], name)(req)
        return handle

    def setting_up(name):
        async def handle(req):
            if not req.get("setup"):
                raise web.HTTPNotFound()
            return await getattr(req["setup"], name)(req)
        return handle

    for method, name in (("GET", "app"), ("POST", "open"), ("POST", "preview"), ("POST", "apply"), ("GET", "status")):
        app.router.add_route(method, f"/setup/{name}", setting_up(name))
    app.router.add_get(r"/v/{token:[A-Za-z0-9_-]{20,64}}", verification("show"))
    app.router.add_post(r"/v/{token:[A-Za-z0-9_-]{20,64}}", verification("check"))
    app.router.add_get("/oauth", verification("oauth"))
    async def login(req):
        return await req["dashboard"].login(req, peer=req.get("dashboard_peer"))

    async def callback(req):
        return await req["dashboard"].callback(req)

    async def api(req):
        return await req["dashboard"].api(req)

    app.router.add_get("/login", login)
    app.router.add_get("/callback", callback)
    app.router.add_get("/api/servers", api)
    app.router.add_post("/api/logout", api)
    for method in ("GET", "POST"):
        app.router.add_route(method, r"/api/guild/{gid:\d+}", api)
        app.router.add_route(method, r"/api/staff/{gid:\d+}", api)
        app.router.add_route(method, r"/api/tools/{gid:\d+}", api)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
    except Exception:
        await runner.cleanup()
        raise
    return runner
