"""Social notifications from free sources: YouTube's upload feed, Bluesky's public
API and Twitch (needs TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET).

A new feed starts from what's already posted, so it never floods a channel.
"""

import asyncio
import logging
import os
import re
import time
import xml.etree.ElementTree as ET

import aiohttp
import discord
from discord.ext import commands, tasks

from core.command_input import RoleReference, TextChannelReference
from core.command_ui import UsageError, card, field
from core.paths import RUNTIME
from database.configuration import Configuration

log = logging.getLogger(__name__)

# Reddit is parsed but not offered: it blocks anonymous requests from servers.
PLATFORMS = {"youtube": "YouTube", "bluesky": "Bluesky", "twitch": "Twitch"}
RETIRED = {"reddit": "Reddit"}  # Older feeds stay listed and removable, but aren't checked.
ALIASES = {"yt": "youtube", "bsky": "bluesky"}
MAX_FEEDS = 25  # Per server.
INTERVAL = {"youtube": 300, "bluesky": 300, "reddit": 900, "twitch": 120}
MAX_BYTES = 2 * 1024 * 1024
SEEN = 30
DELIVERY_TRIES = 3  # Checks that retry a post Discord refused before it's dropped.
CONCURRENCY = 4
ATOM = "{http://www.w3.org/2005/Atom}"
AGENT = "ActualicBot/1.0 (Discord bot; social notifications)"


class SourceError(Exception):
    """The account doesn't exist or the source couldn't be reached."""


def platform_name(text, *, retired=False):
    name = ALIASES.get(text.casefold(), text.casefold())
    if name not in PLATFORMS and not (retired and name in RETIRED):
        raise UsageError("Choose youtube, bluesky or twitch.")
    return name


def label(platform):
    return PLATFORMS.get(platform) or RETIRED.get(platform) or platform.title()


def clean_account(platform, text):
    text = text.strip().strip("<>")
    if platform == "youtube":
        match = re.search(r"(UC[\w-]{22})", text)
        if not match:
            raise UsageError("Use the channel ID (starts with UC). On the channel: About → Share channel → "
                             "Copy channel ID.")
        return match.group(1)
    if platform == "bluesky":
        text = re.sub(r"^https?://bsky\.app/profile/", "", text).lstrip("@").split("/")[0].casefold()
        if not re.fullmatch(r"[a-z0-9.-]{3,253}", text) or "." not in text:
            raise UsageError("Use a Bluesky handle like `name.bsky.social`.")
        return text
    if platform == "reddit":
        text = re.sub(r"^(https?://(www\.)?reddit\.com)?/?r/", "", text).split("/")[0]
        if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", text):
            raise UsageError("Use a subreddit name like `r/aww`.")
        return text.casefold()
    text = re.sub(r"^https?://(www\.)?twitch\.tv/", "", text).split("/")[0].casefold()
    if not re.fullmatch(r"[a-z0-9_]{3,25}", text):
        raise UsageError("Use a Twitch username.")
    return text


def feed_key(guild_id, platform, account):
    return f"{guild_id}:{platform}:{account.casefold()}"


def parse_atom(body, *, youtube):
    """[(id, title, link)] newest first, from an Atom feed."""
    root = ET.fromstring(body)
    items = []
    for entry in root.findall(f"{ATOM}entry")[:15]:
        link = entry.find(f"{ATOM}link")
        items.append((
            (entry.findtext(f"{ATOM}id") or "").strip(),
            (entry.findtext(f"{ATOM}title") or "").strip()[:250],
            link.get("href") if link is not None else "",
        ))
    name = (root.findtext(f"{ATOM}title") or "").strip()
    if youtube:
        name = (root.findtext(f"{ATOM}author/{ATOM}name") or name).strip()
    return name, [item for item in items if item[0] and item[2]]


class Social(commands.Cog, name="Social"):
    def __init__(self, bot, root=RUNTIME):
        self.bot = bot
        self.store = Configuration(root / "social_feeds.json")
        self.http = None
        self.gate = asyncio.Semaphore(CONCURRENCY)
        self.twitch_token = (None, 0)

    async def cog_unload(self):
        self.poll.cancel()
        if self.http:
            await self.http.close()

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.poll.is_running():
            self.poll.start()

    def session(self):
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12),
                                              headers={"User-Agent": AGENT})
        return self.http

    async def get(self, url, *, json=False, headers=None, params=None):
        async with self.gate:
            async with self.session().get(url, headers=headers, params=params, allow_redirects=True) as response:
                if response.status in (400, 404):
                    raise SourceError("not found")
                if response.status != 200:
                    raise SourceError(f"HTTP {response.status}")
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise SourceError("too large")
                body = bytes(body)
                if json:
                    import json as _json
                    return _json.loads(body)
                return body

    # Each returns (display name, [(id, title, link)] newest first).

    async def youtube(self, account):
        body = await self.get("https://www.youtube.com/feeds/videos.xml", params={"channel_id": account})
        name, items = parse_atom(body, youtube=True)
        return name, items, account

    async def bluesky(self, account):
        data = await self.get("https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed", json=True,
                              params={"actor": account, "limit": "15", "filter": "posts_no_replies"})
        items, name = [], account
        for entry in data.get("feed", []):
            if entry.get("reason"):  # Reposts.
                continue
            post = entry.get("post", {})
            author = post.get("author", {})
            name = author.get("displayName") or author.get("handle") or name
            rkey = post.get("uri", "").rsplit("/", 1)[-1]
            text = (post.get("record", {}).get("text") or "").strip()
            if rkey:
                items.append((post["uri"], text[:250],
                              f"https://bsky.app/profile/{author.get('handle', account)}/post/{rkey}"))
        return name, items, account

    async def reddit(self, account):
        body = await self.get(f"https://www.reddit.com/r/{account}/new/.rss")
        _name, items = parse_atom(body, youtube=False)
        return f"r/{account}", items, account

    async def twitch_auth(self):
        token, expires = self.twitch_token
        if token and expires > time.time() + 60:
            return token
        client, secret = os.getenv("TWITCH_CLIENT_ID"), os.getenv("TWITCH_CLIENT_SECRET")
        if not (client and secret):
            raise SourceError("Twitch isn't set up")
        async with self.gate:
            async with self.session().post("https://id.twitch.tv/oauth2/token", data={
                    "client_id": client, "client_secret": secret, "grant_type": "client_credentials"}) as response:
                if response.status != 200:
                    raise SourceError(f"Twitch sign-in HTTP {response.status}")
                data = await response.json()
        self.twitch_token = (data["access_token"], time.time() + int(data.get("expires_in", 3600)))
        return self.twitch_token[0]

    async def twitch(self, account):
        try:
            return await self.twitch_lookup(account)
        except SourceError as error:
            if str(error) != "HTTP 401":
                raise
            self.twitch_token = (None, 0)  # Revoked or expired early; sign in again.
            return await self.twitch_lookup(account)

    async def twitch_lookup(self, account):
        token = await self.twitch_auth()
        headers = {"Client-Id": os.getenv("TWITCH_CLIENT_ID", ""), "Authorization": f"Bearer {token}"}
        users = await self.get("https://api.twitch.tv/helix/users", json=True, headers=headers,
                               params={"login": account})
        if not users.get("data"):
            raise SourceError("not found")
        name = users["data"][0].get("display_name") or account
        streams = await self.get("https://api.twitch.tv/helix/streams", json=True, headers=headers,
                                 params={"user_login": account})
        live = streams.get("data") or []
        items = [(f"stream:{s['id']}", (s.get("title") or "Live now")[:250], f"https://twitch.tv/{account}")
                 for s in live]
        return name, items, account

    async def fetch(self, platform, account):
        return await getattr(self, platform)(account)


    async def check(self, key, record):
        try:
            name, items, _ = await self.fetch(record["platform"], record["source"])
        except (SourceError, aiohttp.ClientError, asyncio.TimeoutError, ET.ParseError, ValueError, KeyError):
            await asyncio.to_thread(self.store.patch, key, {"checked": time.time(),
                                                            "failures": record.get("failures", 0) + 1})
            return
        seen = list(record.get("seen", []))
        fresh = [item for item in reversed(items) if item[0] not in seen][-5:]  # Oldest first, at most 5.
        await asyncio.to_thread(self.store.patch, key, {
            "checked": time.time(), "failures": 0, "name": name,
            "seen": (seen + [item[0] for item in items if item[0] not in seen])[-SEEN:]})
        if not fresh:
            if record.get("undelivered"):
                await asyncio.to_thread(self.store.patch, key, {"undelivered": 0})
            return
        sent = await self.deliver(record, name, fresh)
        unsent = [item[0] for item in fresh if item[0] not in sent]
        tries = record.get("undelivered", 0) + 1 if unsent else 0
        if unsent and tries <= DELIVERY_TRIES:
            # Seen was saved first so a restart mid-send can't repeat posts; unsent ones are retried next check.
            current = self.store.data.get(key, {}).get("seen", [])
            await asyncio.to_thread(self.store.patch, key, {
                "undelivered": tries, "seen": [i for i in current if i not in unsent]})
        elif record.get("undelivered") or unsent:
            await asyncio.to_thread(self.store.patch, key, {"undelivered": 0})

    async def deliver(self, record, name, fresh):
        """Post new items in order. Returns the IDs that were posted."""
        guild = self.bot.get_guild(record["guild"])
        channel = guild and guild.get_channel(record["channel"])
        if channel is None or not channel.permissions_for(guild.me).send_messages:
            return set()
        role = guild.get_role(record.get("role") or 0)
        verb = {"youtube": "uploaded", "bluesky": "posted", "reddit": "has a new post", "twitch": "is live"}
        safe = discord.utils.escape_markdown
        sent = set()
        for item_id, title, link in fresh:
            text = f"{role.mention + ' ' if role else ''}**{safe(name)}** {verb[record['platform']]}: {safe(title)}\n{link}"
            try:
                await channel.send(text[:2000], allowed_mentions=discord.AllowedMentions(
                    roles=[role] if role else False, users=False, everyone=False))
            except discord.HTTPException:
                break
            sent.add(item_id)
        return sent

    @tasks.loop(seconds=60)
    async def poll(self):
        now = time.time()
        due = []
        for key, record in list(self.store.data.items()):
            if record["platform"] in RETIRED:
                continue
            backoff = min(record.get("failures", 0), 6)
            if now - record.get("checked", 0) >= INTERVAL[record["platform"]] * (2 ** backoff):
                due.append((key, record))
        # Spread work: at most 20 feeds a minute, oldest first.
        due.sort(key=lambda pair: pair[1].get("checked", 0))
        await asyncio.gather(*(self.check(key, record) for key, record in due[:20]), return_exceptions=True)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        def purge():
            for key, record in list(self.store.data.items()):
                if record["guild"] == guild.id:
                    self.store.remove(key)

        await asyncio.to_thread(purge)


    async def can_manage(self, ctx):
        member = await ctx.guild.fetch_member(ctx.author.id)
        if ctx.guild.owner_id != member.id and not member.guild_permissions.manage_guild:
            raise commands.MissingPermissions(["manage_guild"])

    @commands.group(name="social", aliases=["socials", "feeds"], invoke_without_command=True, case_insensitive=True,
                    help="Post new YouTube videos, Bluesky posts and Twitch streams in a channel.")
    @commands.guild_only()
    async def social(self, ctx):
        feeds = sorted((r for r in self.store.data.values() if r["guild"] == ctx.guild.id),
                       key=lambda r: (r["platform"], r["source"]))
        embed = card("Social notifications", None if feeds else
                     f"No feeds yet. Example: `{ctx.clean_prefix}social add bluesky name.bsky.social #news`.")
        for record in feeds[:25]:
            role = ctx.guild.get_role(record.get("role") or 0)
            status = (f" · no longer checked: remove it with `{ctx.clean_prefix}social remove {record['platform']} "
                      f"{record['source']}`" if record["platform"] in RETIRED
                      else " · not reachable lately" if record.get("failures", 0) >= 3 else "")
            field(embed, f"{label(record['platform'])} · {record.get('name') or record['source']}"[:250],
                  f"<#{record['channel']}>{' · pings ' + role.mention if role else ''}{status}", inline=False)
        twitch = "" if os.getenv("TWITCH_CLIENT_ID") else " · Twitch not set up"
        embed.set_footer(text=f"{ctx.clean_prefix}social add <platform> <account> #channel [@role] · remove{twitch}")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @social.command(name="add", help="Manage Server: add a feed. Example: ?social add youtube UC... #videos @Fans")
    @commands.guild_only()
    async def add(self, ctx, platform: str, account: str, channel: str, *, role: str = None):
        await self.can_manage(ctx)
        platform = platform_name(platform)
        account = clean_account(platform, account)
        target = await TextChannelReference().convert(ctx, channel)
        if not target.permissions_for(ctx.guild.me).send_messages:
            raise UsageError(f"Actualic needs Send Messages in {target.mention}.")
        ping = await RoleReference().convert(ctx, role) if role else None
        if ping and (ping.is_default() or (not ping.mentionable and not target.permissions_for(ctx.guild.me).mention_everyone)):
            raise UsageError("Actualic can't ping that role. Make it mentionable or pick another.")
        if sum(1 for r in self.store.data.values() if r["guild"] == ctx.guild.id) >= MAX_FEEDS:
            raise UsageError(f"This server already has {MAX_FEEDS} feeds.")
        async with ctx.typing():
            try:
                name, items, source = await self.fetch(platform, account)
            except SourceError as error:
                if str(error) == "Twitch isn't set up":
                    raise UsageError("Twitch alerts need the bot owner to add Twitch keys first.") from None
                raise UsageError(f"Couldn't find that {PLATFORMS[platform]} account, or it isn't reachable right now.") from None
            except (aiohttp.ClientError, asyncio.TimeoutError, ET.ParseError, ValueError):
                raise UsageError(f"{PLATFORMS[platform]} isn't reachable right now. Try again later.") from None
        await self.can_manage(ctx)  # The lookup took a while; check again.
        key = feed_key(ctx.guild.id, platform, source)
        await asyncio.to_thread(self.store.put, key, {
            "guild": ctx.guild.id, "channel": target.id, "platform": platform, "source": source, "name": name,
            "input": account,
            "role": ping and ping.id, "seen": [item[0] for item in items][-SEEN:], "checked": time.time()})
        await ctx.send(f"New {PLATFORMS[platform]} activity from **{name}** will be posted in {target.mention}.",
                       allowed_mentions=discord.AllowedMentions.none())

    @social.command(name="remove", aliases=["delete"], help="Manage Server: remove a feed. Example: ?social remove bluesky name.bsky.social")
    @commands.guild_only()
    async def remove(self, ctx, platform: str, account: str):
        await self.can_manage(ctx)
        platform = platform_name(platform, retired=True)
        account = clean_account(platform, account)
        matches = [key for key, r in self.store.data.items() if r["guild"] == ctx.guild.id and r["platform"] == platform
                   and account.casefold() in (r["source"].casefold(), (r.get("input") or "").casefold(),
                                              (r.get("name") or "").casefold())]
        if not matches:
            raise UsageError(f"No {label(platform)} feed for that account. See `{ctx.clean_prefix}social`.")
        for key in matches:
            await asyncio.to_thread(self.store.remove, key)
        await ctx.send(f"Removed the {label(platform)} feed.")
