import hmac
import re
import logging
import os
import secrets
from time import monotonic
from urllib.parse import urlencode

import aiohttp
from aiohttp import web

log = logging.getLogger(__name__)
SERVER_ID = re.compile(r"[0-9]{15,20}")
MOST_SESSIONS = 8192


def sign_in_unavailable():
    return web.HTTPServiceUnavailable(text="Discord sign-in is unavailable right now. Return to the sign-in page and try again.")


async def oauth_field(response, name):
    if response.status == 429 or response.status >= 500:
        raise sign_in_unavailable()
    if response.status != 200:
        raise web.HTTPUnauthorized()
    payload = await response.json()
    if not isinstance(payload, dict) or not isinstance(payload.get(name), str) or not payload[name]:
        raise sign_in_unavailable()
    return payload[name]


async def discord_user_id(bot, code, redirect_uri, *, revoke=False):
    if not code:
        raise web.HTTPUnauthorized()
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12)) as http:
            credentials = dict(client_id=str(bot.application_id), client_secret=os.environ["ACTUALIC_DASHBOARD_SECRET"])
            async with http.post(
                "https://discord.com/api/v10/oauth2/token",
                data=dict(grant_type="authorization_code", code=code, **({"redirect_uri": redirect_uri} if redirect_uri else {}),
                          **credentials),
            ) as token:
                access = await oauth_field(token, "access_token")
            try:
                async with http.get(
                    "https://discord.com/api/v10/users/@me",
                    headers={"Authorization": "Bearer " + access},
                ) as user:
                    return int(await oauth_field(user, "id"))
            finally:
                if revoke:
                    try:
                        async with http.post("https://discord.com/api/v10/oauth2/token/revoke",
                                             data=dict(token=access, token_type_hint="access_token", **credentials)) as gone:
                            if gone.status != 200:
                                log.warning("Discord didn't revoke a verification token (HTTP %s).", gone.status)
                    except (aiohttp.ClientError, TimeoutError) as error:
                        log.warning("Verification token revocation failed: %s", type(error).__name__)
    except (aiohttp.ClientError, ValueError, TimeoutError) as error:
        log.warning("Discord sign-in response unavailable (%s).", type(error).__name__)
        raise sign_in_unavailable() from None


class DashboardAuth:
    def __init__(self, bot, origin):
        self.bot = bot
        self.origin = origin
        self.sessions = {}
        self.states = {}
        self.limits = {}

    def limit(self, key, limit):
        now = monotonic()
        if len(self.limits) >= 2 * MOST_SESSIONS:
            self.limits = {k: v for k, v in self.limits.items() if v[0] > now}
        end, count = self.limits.get(key, (0, 0))
        if now >= end:
            end, count = now + 60, 0
        if count >= limit or (key not in self.limits and len(self.limits) >= 2 * MOST_SESSIONS):
            raise web.HTTPTooManyRequests()
        self.limits[key] = end, count + 1

    def cookie(self, response, key, value, age):
        response.set_cookie(
            key,
            value,
            max_age=age,
            httponly=True,
            secure=self.origin.startswith("https:"),
            samesite="Lax",
            path="/",
        )

    def session(self, req):
        value = self.sessions.get(req.cookies.get("actualic"))
        if not value or value[0] <= monotonic():
            raise web.HTTPUnauthorized()
        return value

    async def login(self, req, *, peer=None):
        self.limit(("login", peer or req.remote), 12)
        now = monotonic()
        self.states = {k: v for k, v in self.states.items() if v[0] > now}
        if len(self.states) >= 1024:
            raise web.HTTPTooManyRequests()
        state = secrets.token_urlsafe(32)
        song = req.query.get("song", "")
        self.states[state] = now + 300, "/#song=" + song if SERVER_ID.fullmatch(song) else "/"
        params = dict(
            client_id=str(self.bot.application_id),
            redirect_uri=self.origin + "/callback",
            response_type="code",
            scope="identify",
            state=state,
        )
        response = web.HTTPFound(
            "https://discord.com/oauth2/authorize?" + urlencode(params)
        )
        self.cookie(response, "actualic_login", state, 300)
        return response

    async def callback(self, req):
        state = req.query.get("state", "")
        if (
            not state
            or not hmac.compare_digest(
                state.encode(), req.cookies.get("actualic_login", "").encode()
            )
            or (started := self.states.pop(state, (0, "/")))[0] <= monotonic()
        ):
            raise web.HTTPForbidden()
        uid = await discord_user_id(self.bot, req.query.get("code", ""), self.origin + "/callback")
        self.sessions = {k: v for k, v in self.sessions.items() if v[0] > monotonic()}
        if len(self.sessions) >= MOST_SESSIONS:
            raise web.HTTPTooManyRequests()
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = (monotonic() + 3600, uid, secrets.token_urlsafe(32))
        response = web.HTTPFound(started[1])
        self.cookie(response, "actualic", sid, 3600)
        response.del_cookie("actualic_login")
        return response
