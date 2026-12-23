import asyncio
from collections import OrderedDict
import json
import os
from random import choice
from time import monotonic, time
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands

from core.command_ui import BriefUsageError, OwnedView, card, field, safe, send_pages

API = "https://fortnite-api.com"
IMAGE_HOSTS = {"fortnite-api.com", "cdn.fortnite-api.com"}


def object_rows(value, limit):
    return (row for row in value[:limit] if isinstance(row, dict)) if isinstance(value, list) else ()


def image(embed, value, *, thumbnail=False):
    if isinstance(value, str) and len(value) <= 2048:
        try:
            url = urlsplit(value)
        except ValueError:
            return
        if url.scheme == "https" and url.netloc in IMAGE_HOSTS:
            (embed.set_thumbnail if thumbnail else embed.set_image)(url=value)


def map_image(embed, data):
    """The map keeps one address for ever, and Discord keeps showing its first copy, so the address changes hourly."""
    url = (data.get("images") or {}).get("pois")
    if isinstance(url, str):
        image(embed, f"{url}{'&' if '?' in url else '?'}v={int(time() // 3600)}")


def game_card(title, description=None):
    embed = card(title, description)
    embed.set_footer(text="Fortnite-API")
    embed.timestamp = None
    return embed


def named_locations(data):
    seen = set()
    locations = []
    for poi in object_rows(data.get("pois"), 300):
        name = poi.get("name")
        if isinstance(name, str) and 1 <= len(name.strip()) <= 100 and not name.startswith("#"):
            key = name.strip().casefold()
            if key not in seen:
                seen.add(key)
                locations.append(name.strip())
    return locations


def shop_pages(data):
    rows = []
    for entry in object_rows(data.get("entries"), 360):
        bundle = entry.get("bundle") or {}
        name = bundle.get("name") if isinstance(bundle, dict) else None
        if not name:
            for key in ("brItems", "tracks", "instruments", "cars", "legoKits"):
                item = next(iter(object_rows(entry.get(key), 3)), None)
                if item:
                    name = item.get("name") or item.get("title")
                    if name:
                        break
        price = entry.get("finalPrice")
        if name and type(price) is int and price >= 0:
            rows.append(f"**{safe(name, 90)}** · {price:,} V-Bucks")
    if not rows:
        raise BriefUsageError("Today's shop isn't out yet. Try again in a few minutes.")
    return [game_card("Fortnite item shop", "\n".join(rows[start:start + 10]))
            for start in range(0, len(rows), 10)]


class DropView(OwnedView):
    def __init__(self, ctx, data, locations):
        super().__init__(ctx)
        self.data, self.locations = data, locations
        self.location = choice(locations)
        self.reroll.disabled = len(locations) < 2

    def embed(self):
        embed = game_card("Fortnite drop", f"Land at **{safe(self.location, 100)}**.")
        map_image(embed, self.data)
        return embed

    @discord.ui.button(label="Reroll", style=discord.ButtonStyle.primary)
    async def reroll(self, interaction, button):
        self.location = choice([name for name in self.locations if name != self.location])
        await interaction.response.edit_message(embed=self.embed(), view=self)


class Fortnite(commands.Cog):
    def __init__(self):
        self.cache = OrderedDict()
        self.limit = asyncio.Semaphore(3)
        self.retry_at = 0

    async def fetch(self, endpoint, *, ttl=0, params=None, key=None):
        token = endpoint, tuple(sorted((params or {}).items()))
        cached = self.cache.get(token) if ttl else None
        if cached and monotonic() < cached[0]:
            return cached[1]
        if self.limit.locked() or monotonic() < self.retry_at:
            raise BriefUsageError("Fortnite data is busy. Try again in a moment.")
        async with self.limit:
            headers = {"User-Agent": "Actualic/1.0 (Fortnite commands)"}
            if key:
                headers["Authorization"] = key
            try:
                async with aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=6), headers=headers,
                ) as session:
                    async with session.get(API + endpoint, params=params, allow_redirects=False) as response:
                        if response.status == 404:
                            raise BriefUsageError("No match found. Check the spelling and try again.")
                        if response.status == 403 and key:
                            raise BriefUsageError("That player's stats are private, or can't be looked up.")
                        if response.status == 429:
                            self.retry_at = monotonic() + 30
                            raise BriefUsageError("Too many people are looking up Fortnite right now. Try again in 30 seconds.")
                        if response.status != 200:
                            raise BriefUsageError("Fortnite information isn't loading right now. Try again in a few minutes.")
                        body = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            body.extend(chunk)
                            if len(body) > 5_000_000:
                                raise BriefUsageError("Fortnite information didn't load properly. Try again in a minute.")
                data = json.loads(body)["data"]
                if not isinstance(data, dict):
                    raise ValueError("Invalid data")
            except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
                raise BriefUsageError("Fortnite information didn't load properly. Try again in a minute.") from None
        if ttl:
            self.cache[token] = (monotonic() + ttl, data)
            self.cache.move_to_end(token)
            if len(self.cache) > 48:
                self.cache.popitem(last=False)
        return data

    @commands.group(case_insensitive=True, invoke_without_command=True, help="Look up Fortnite Battle Royale maps, cosmetics and news.")
    async def fortnite(self, ctx):
        prefix = ctx.clean_prefix
        await ctx.send(embed=game_card("Fortnite", f"`{prefix}fortnite map` · `drop` · `shop` · `skin` · `news` · `stats`"))

    @fortnite.command(name="map", help="Show the current Battle Royale map and named locations.")
    @commands.cooldown(3, 12, commands.BucketType.user)
    async def map_command(self, ctx):
        data = await self.fetch("/v1/map", ttl=900)
        locations = named_locations(data)
        embed = game_card("Battle Royale map", f"{len(locations)} named locations" if locations else None)
        map_image(embed, data)
        if not embed.image.url:
            raise BriefUsageError("The current map isn't available right now.")
        await ctx.send(embed=embed)

    @fortnite.command(help="Pick a named landing spot and reroll it with a button.")
    @commands.cooldown(3, 12, commands.BucketType.user)
    async def drop(self, ctx):
        data = await self.fetch("/v1/map", ttl=900)
        locations = named_locations(data)
        if not locations:
            raise BriefUsageError("The places on this map aren't listed yet.")
        view = DropView(ctx, data, locations)
        view.message = await ctx.send(embed=view.embed(), view=view)

    @fortnite.command(help="Browse today’s Fortnite item shop.")
    @commands.cooldown(3, 12, commands.BucketType.user)
    async def shop(self, ctx):
        await send_pages(ctx, shop_pages(await self.fetch("/v2/shop", ttl=300)))

    @fortnite.command(help="Find a Fortnite cosmetic by exact name, such as Peely.")
    @commands.cooldown(3, 12, commands.BucketType.user)
    async def skin(self, ctx, *, name: str):
        name = name.strip()
        if not 1 <= len(name) <= 80:
            raise BriefUsageError("Enter a cosmetic name of 1–80 characters.")
        data = await self.fetch("/v2/cosmetics/br/search", ttl=900, params={"name": name.casefold()})
        embed = game_card(safe(data.get("name") or name, 100), safe(data.get("description") or "", 500))
        field(embed, "Rarity", safe((data.get("rarity") or {}).get("displayValue") or "Unlisted", 80))
        field(embed, "Type", safe((data.get("type") or {}).get("displayValue") or "Cosmetic", 80))
        images = data.get("images") or {}
        image(embed, images.get("largeIcon") or images.get("icon"))
        await ctx.send(embed=embed)

    @fortnite.command(help="Read current Fortnite Battle Royale announcements.")
    @commands.cooldown(3, 12, commands.BucketType.user)
    async def news(self, ctx):
        br = (await self.fetch("/v2/news", ttl=300)).get("br") or {}
        pages = []
        for item in object_rows(br.get("motds"), 20):
            if item.get("hidden") or not item.get("title"):
                continue
            embed = game_card(safe(item["title"], 160), safe(item.get("body") or "", 1800))
            image(embed, item.get("image"))
            pages.append(embed)
        if not pages:
            raise BriefUsageError("There are no Battle Royale announcements available right now.")
        await send_pages(ctx, pages)

    @fortnite.command(help="Look up public lifetime Battle Royale stats by Epic display name.")
    @commands.cooldown(2, 15, commands.BucketType.user)
    async def stats(self, ctx, *, name: str):
        key = os.getenv("ACTUALIC_FORTNITE_API_KEY")
        if not key:
            raise BriefUsageError("Player stats aren't set up on this copy of Actualic. The person who runs it can add them.")
        name = name.strip()
        if not 1 <= len(name) <= 32:
            raise BriefUsageError("Enter an Epic display name of 1–32 characters.")
        data = await self.fetch("/v2/stats/br/v2", params={"name": name}, key=key)
        overall = ((data.get("stats") or {}).get("all") or {}).get("overall") or {}
        embed = game_card(safe((data.get("account") or {}).get("name") or name, 100), "Lifetime Battle Royale stats")
        for label, item in (("Matches", "matches"), ("Wins", "wins"), ("Eliminations", "kills")):
            value = overall.get(item)
            if type(value) is int and value >= 0:
                field(embed, label, f"{value:,}")
        if not embed.fields:
            raise BriefUsageError("That player has no public Battle Royale stats.")
        await ctx.send(embed=embed)
