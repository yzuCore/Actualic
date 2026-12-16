"""verify.actualic.net: link → Turnstile → Discord sign-in → role or review.

No IP address is read, forwarded to Turnstile or stored. Rate limits use the link and a global cap.
"""

import asyncio
import hmac
import secrets
import uuid
from html import escape
from time import monotonic
from urllib.parse import urlencode, urlsplit

import aiohttp
import discord
from aiohttp import web

from core.command_ui import UsageError
from dashboard.auth import discord_user_id

SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
COOKIE = "actualic_verify"
ATTEMPTS = 5
GLOBAL_PER_MINUTE = 300
CSP = ("default-src 'self'; script-src 'self' https://challenges.cloudflare.com; "
       "frame-src https://challenges.cloudflare.com; connect-src 'self'; img-src 'self'; style-src 'self'; "
       "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self' https://discord.com")
# With "no-referrer", browsers send "Origin: null" with the form, and check() has to refuse that.
REFERRER = "same-origin"
PAGE = """<!DOCTYPE html>
<html lang="en-GB"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="{referrer}"><title>Verify · Actualic</title>
<link rel="stylesheet" href="/brand/tokens.css"><link rel="stylesheet" href="/verify.css">{script}</head>
<body><main class="verify"><img src="/brand/assets/actualic-mark-256.png" alt="" width="56" height="56">
<h1>{title}</h1>{body}
<p class="small"><a href="https://actualic.net/privacy">Privacy Policy</a></p></main></body></html>"""


def page(title, body, *, status=200, turnstile=False):
    script = '<script src="https://challenges.cloudflare.com/turnstile/v0/api.js" async defer></script>' if turnstile else ""
    return web.Response(text=PAGE.format(title=escape(title), body=body, script=script, referrer=REFERRER),
                        content_type="text/html", charset="utf-8", status=status)


def message(title, text, status=200):
    return page(title, f"<p>{escape(text)}</p>", status=status)


EXPIRED = ("This link has expired or was already used",
           "Go back to Discord and select Verify again for a new link.")


class VerifyWeb:
    def __init__(self, bot, origin, site_key, secret):
        self.bot, self.origin, self.site_key, self.secret = bot, origin.rstrip("/"), site_key, secret
        self.host = urlsplit(self.origin).netloc
        self.states = {}
        self.window = (0.0, 0)
        self.gate = asyncio.Semaphore(8)

    @property
    def cog(self):
        cog = self.bot.get_cog("WebVerification")
        if cog is None:
            raise web.HTTPServiceUnavailable()
        return cog

    def budget(self):
        # A global cap, since per-visitor limits would need IP addresses.
        start, count = self.window
        now = monotonic()
        if now - start >= 60:
            start, count = now, 0
        if count >= GLOBAL_PER_MINUTE:
            raise web.HTTPTooManyRequests()
        self.window = start, count + 1

    async def show(self, req):
        token = req.match_info["token"]
        ticket = self.cog.tickets.get(token, "new")
        if ticket is None:
            return message(*EXPIRED, status=410)
        guild = self.bot.get_guild(ticket["guild"])
        name = escape(guild.name if guild else "this server")
        body = (f"<p>Verify in <strong>{name}</strong>.</p>"
                "<p>First a quick check, then sign in with Discord. Actualic only learns who you are: not your email, "
                "servers or messages. Your IP address isn't stored or sent anywhere by Actualic.</p>"
                f'<form method="post"><div class="cf-turnstile" data-sitekey="{escape(self.site_key)}" '
                f'data-action="verify" data-cdata="{escape(ticket["cdata"])}" data-theme="auto"></div>'
                '<button type="submit">Continue to Discord</button></form>')
        return page("Verify your account", body, turnstile=True)

    async def check(self, req):
        if req.headers.get("Origin") != self.origin:
            raise web.HTTPForbidden()
        self.budget()
        token = req.match_info["token"]
        ticket = self.cog.tickets.get(token, "new")
        if ticket is None:
            return message(*EXPIRED, status=410)
        ticket["attempts"] += 1
        if ticket["attempts"] > ATTEMPTS:
            ticket["state"] = "used"
            return message("Too many attempts", "Go back to Discord and select Verify again.", status=429)
        form = await req.post()
        response = form.get("cf-turnstile-response", "")
        if not isinstance(response, str) or not 0 < len(response) <= 2048:
            return message("Finish the check first", "Wait for the check to finish, then select Continue.", status=400)
        if not await self.turnstile(response, ticket["cdata"]):
            return message("The check didn't pass", "Go back and try again.", status=403)
        if self.cog.tickets.advance(token, "new", "passed") is None:
            return message(*EXPIRED, status=410)
        now = monotonic()
        self.states = {k: v for k, v in self.states.items() if v[1] > now}
        if len(self.states) >= 2048:
            raise web.HTTPTooManyRequests()
        state = secrets.token_urlsafe(32)
        self.states[state] = (token, now + 300)
        params = dict(client_id=str(self.bot.application_id), redirect_uri=self.origin + "/oauth",
                      response_type="code", scope="identify", state=state)
        response = web.HTTPSeeOther("https://discord.com/oauth2/authorize?" + urlencode(params))
        response.set_cookie(COOKIE, state, max_age=300, httponly=True, secure=True, samesite="Lax", path="/oauth")
        return response

    async def turnstile(self, response, cdata):
        # No remoteip: Turnstile still works, and Actualic never handles the visitor's address.
        async with self.gate:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
                    async with http.post(SITEVERIFY, data={"secret": self.secret, "response": response,
                                                           "idempotency_key": str(uuid.uuid4())}) as reply:
                        result = await reply.json(content_type=None)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                return False
        return (isinstance(result, dict) and result.get("success") is True and result.get("hostname") == self.host
                and result.get("action") == "verify" and result.get("cdata") == cdata)

    async def oauth(self, req):
        state = req.query.get("state", "")
        cookie = req.cookies.get(COOKIE, "")
        entry = self.states.pop(state, None) if state else None
        if not entry or not hmac.compare_digest(state.encode(), cookie.encode()) or entry[1] <= monotonic():
            return message(*EXPIRED, status=403)
        token = entry[0]
        if req.query.get("error") or not req.query.get("code"):
            self.cog.tickets.advance(token, "passed", "used")
            return message("Sign-in cancelled", "Go back to Discord and select Verify again when you're ready.")
        ticket = self.cog.tickets.get(token, "passed")
        if ticket is None:
            return message(*EXPIRED, status=410)
        try:
            uid = await discord_user_id(self.bot, req.query["code"], self.origin + "/oauth", revoke=True)
        except web.HTTPServiceUnavailable:
            return message("Discord sign-in is temporarily unavailable",
                           "Go back to Discord and select Verify again in a moment.", status=503)
        except web.HTTPUnauthorized:
            self.cog.tickets.advance(token, "passed", "used")
            return message("Discord sign-in didn't finish",
                           "Go back to Discord and select Verify again for a new link.", status=401)
        if uid != ticket["member"]:
            self.cog.tickets.advance(token, "passed", "used")
            return message("That's a different account",
                           "Sign in with the Discord account that selected Verify. Go back and get a new link.", status=403)
        if self.cog.tickets.advance(token, "passed", "used") is None:
            return message(*EXPIRED, status=410)
        try:
            outcome, text = await self.cog.finish(ticket["guild"], ticket["member"])
        except UsageError as error:
            outcome, text = "error", str(error)
        except discord.HTTPException:
            # Usually Actualic's role sits below the verification role, or Discord is briefly unavailable.
            outcome, text = "error", ("Actualic couldn't give you the role. Let the server's staff know, "
                                      "then select Verify again.")
        titles = {"verified": "You're verified", "review": "Waiting for a moderator",
                  "declined": "Not yet", "error": "Verification didn't finish"}
        response = message(titles[outcome], text)
        response.del_cookie(COOKIE, path="/oauth")
        return response
