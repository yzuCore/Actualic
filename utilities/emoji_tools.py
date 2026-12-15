"""Add, copy, rename and remove server emojis, one at a time or in bulk."""

import asyncio
import re
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands

from core.command_ui import UsageError, card, field
from core.permissions import has_permission

EMOJI_BYTES = 256 * 1024  # Discord's upload limit.
BULK_LIMIT = 20
POST_DELAY = 1.5  # Emoji uploads have a tight per-server rate limit.
# Only image CDNs: no redirects are followed, so a link can't point Actualic somewhere else.
HOSTS = {"cdn.discordapp.com", "media.discordapp.net", "cdn3.emoji.gg"}
CUSTOM = re.compile(r"<(a?):([A-Za-z0-9_~]{1,32}):(\d{15,21})>")
SIGNATURES = ((b"\x89PNG\r\n\x1a\n", "png"), (b"GIF87a", "gif"), (b"GIF89a", "gif"), (b"\xff\xd8\xff", "jpg"))


def clean_name(text, fallback="emoji"):
    name = re.sub(r"[^A-Za-z0-9_]", "_", text or "").strip("_")[:32]
    name = re.sub(r"__+", "_", name)
    return name if len(name) >= 2 else fallback


def name_from_url(url):
    stem = urlsplit(url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    # emoji.gg files are named like 4384_falco_stare.
    return clean_name(re.sub(r"^\d+[_-]", "", stem))


def image_kind(data):
    for signature, kind in SIGNATURES:
        if data.startswith(signature):
            return kind
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def parse_source(text):
    """(name, url, animated) for a custom emoji or an allowed image link."""
    match = CUSTOM.fullmatch(text.strip())
    if match:
        animated, name, eid = match.groups()
        return clean_name(name), f"https://cdn.discordapp.com/emojis/{eid}.{'gif' if animated else 'png'}", bool(animated)
    url = text.strip("<> ")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS or parts.username or parts.password \
            or parts.port not in (None, 443):
        raise UsageError("Use a custom emoji, an attached image, or an image link from Discord or emoji.gg. "
                         "On emoji.gg, right-click the emoji image and copy its link.")
    return name_from_url(url), url, parts.path.lower().endswith(".gif")


class EmojiTools(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.http = None
        self.busy = set()

    async def cog_unload(self):
        if self.http and not self.http.closed:
            await self.http.close()

    def session(self):
        if self.http is None or self.http.closed:
            self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10))
        return self.http

    async def download(self, url):
        try:
            async with self.session().get(url, allow_redirects=False) as response:
                if response.status != 200 or (response.content_length or 0) > EMOJI_BYTES:
                    raise UsageError("That image couldn't be downloaded, or it's over Discord's 256 KB emoji limit.")
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    data += chunk
                    if len(data) > EMOJI_BYTES:
                        raise UsageError("That image is over Discord's 256 KB emoji limit.")
        except (aiohttp.ClientError, TimeoutError):
            raise UsageError("That image couldn't be downloaded. Check the link and try again.") from None
        if image_kind(bytes(data)) is None:
            raise UsageError("That link isn't a PNG, JPEG, GIF or WebP image.")
        return bytes(data)

    @staticmethod
    def check_access(guild, member):
        if not has_permission(member, "manage_expressions"):
            raise UsageError("You need Manage Expressions to change emojis.")
        if not guild.me.guild_permissions.manage_expressions:
            raise UsageError("Actualic needs Manage Expressions to change emojis.")

    @staticmethod
    def free_slots(guild, animated):
        used = sum(1 for e in guild.emojis if e.animated == animated)
        return guild.emoji_limit - used

    async def create(self, guild, actor, name, url, animated):
        if self.free_slots(guild, animated) <= 0:
            raise UsageError(f"This server has no free {'animated' if animated else 'static'} emoji slots.")
        data = await self.download(url)
        try:
            return await guild.create_custom_emoji(name=name, image=data, reason=f"Added by {actor} ({actor.id})")
        except discord.Forbidden:
            raise UsageError("Discord didn't allow that. Actualic needs **Manage Expressions**.") from None
        except discord.HTTPException:
            raise UsageError("Discord didn't accept that emoji. Check the name, or try a smaller PNG or GIF.") from None

    @commands.group(name="emoji", aliases=["emote"], invoke_without_command=True)
    @commands.guild_only()
    async def emoji(self, ctx):
        """Add, copy, rename and remove server emojis."""
        g, p = ctx.guild, ctx.clean_prefix
        embed = card("Emojis", f"{self.free_slots(g, False)} static and {self.free_slots(g, True)} animated slots free "
                               f"of {g.emoji_limit} each.")
        field(embed, "Commands", "\n".join((
            f"`{p}emoji add name link` · add one emoji from a link or an attached image",
            f"`{p}emoji copy :emoji: :emoji:` · copy custom emojis from other servers",
            f"`{p}emoji bulk link link …` · add up to {BULK_LIMIT} at once from emojis or links",
            f"`{p}emoji rename :emoji: newname` · rename one",
            f"`{p}emoji remove :emoji:` · delete one",
        )), inline=False)
        field(embed, "Links", "Discord image links and emoji.gg images. On emoji.gg, right-click the emoji image "
                              "and copy its link.", inline=False)
        await ctx.send(embed=embed)

    @emoji.command(name="add")
    @commands.guild_only()
    @commands.cooldown(3, 30, commands.BucketType.guild)
    async def add(self, ctx, name: str, source: str = None):
        """Add one emoji from a link, a custom emoji or an attached image."""
        self.check_access(ctx.guild, ctx.author)
        if source is None:
            image = next((a for a in ctx.message.attachments if (a.content_type or "").startswith("image/")), None)
            if image is None:
                raise UsageError(f"Add a link or attach an image: `{ctx.clean_prefix}emoji add name link`.")
            source = image.url
        _, url, animated = parse_source(source)
        emoji = await self.create(ctx.guild, ctx.author, clean_name(name), url, animated)
        await ctx.send(f"Added {emoji} as `:{emoji.name}:`.")

    @emoji.command(name="copy", aliases=["steal"])
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.guild)
    async def copy(self, ctx, *, emojis: str):
        """Copy custom emojis from other servers by sending them in the command."""
        sources = [m.group(0) for m in CUSTOM.finditer(emojis)]
        if not sources:
            raise UsageError("Include at least one custom emoji, such as one from another server.")
        await self.bulk_add(ctx, sources)

    @emoji.command(name="bulk")
    @commands.guild_only()
    @commands.cooldown(2, 60, commands.BucketType.guild)
    async def bulk(self, ctx, *sources: str):
        """Add up to 20 emojis at once from custom emojis and image links."""
        sources = list(sources) + [a.url for a in ctx.message.attachments if (a.content_type or "").startswith("image/")]
        if not sources:
            raise UsageError(f"List emojis or image links: `{ctx.clean_prefix}emoji bulk link link`.")
        await self.bulk_add(ctx, sources)

    async def bulk_add(self, ctx, sources):
        self.check_access(ctx.guild, ctx.author)
        if len(sources) > BULK_LIMIT:
            raise UsageError(f"Add up to {BULK_LIMIT} emojis at a time.")
        if ctx.guild.id in self.busy:
            raise UsageError("Emojis are already being added here. Wait for that to finish.")
        self.busy.add(ctx.guild.id)
        added, failed = [], []
        try:
            status = await ctx.send(f"Adding {len(sources)} emoji{'s' if len(sources) != 1 else ''}…")
            taken = {e.name for e in ctx.guild.emojis}
            for number, source in enumerate(sources, 1):
                # Recheck each time: permissions can change during a slow bulk upload.
                member = ctx.guild.get_member(ctx.author.id)
                if member is None or not has_permission(member, "manage_expressions"):
                    failed.append((source, "you no longer have Manage Expressions"))
                    break
                try:
                    name, url, animated = parse_source(source)
                    base, suffix = name, 2
                    while name in taken:
                        name = f"{base[:29]}_{suffix}"
                        suffix += 1
                    emoji = await self.create(ctx.guild, member, name, url, animated)
                    taken.add(emoji.name)
                    added.append(str(emoji))
                except UsageError as error:
                    failed.append((source, str(error)))
                if number < len(sources):
                    await asyncio.sleep(POST_DELAY)
        finally:
            self.busy.discard(ctx.guild.id)
        embed = card("Emojis added", f"{len(added)} added · {len(failed)} couldn't be added")
        if added:
            field(embed, "Added", " ".join(added)[:1024], inline=False)
        if failed:
            field(embed, "Couldn't add", "\n".join(f"• {discord.utils.escape_markdown(s[:60])}: {r}"
                                                    for s, r in failed)[:1024], inline=False)
        try:
            await status.edit(content=None, embed=embed)
        except discord.HTTPException:
            await ctx.send(embed=embed)

    async def own_emoji(self, ctx, text):
        match = CUSTOM.fullmatch(text.strip())
        emoji = ctx.guild.get_emoji(int(match.group(3))) if match else \
            discord.utils.get(ctx.guild.emojis, name=text.strip(":"))
        if emoji is None:
            raise UsageError("Choose an emoji from this server.")
        return emoji

    @emoji.command(name="rename")
    @commands.guild_only()
    async def rename(self, ctx, emoji: str, name: str):
        """Rename one of this server's emojis."""
        self.check_access(ctx.guild, ctx.author)
        target = await self.own_emoji(ctx, emoji)
        await target.edit(name=clean_name(name), reason=f"Renamed by {ctx.author} ({ctx.author.id})")
        await ctx.send(f"Renamed {target} to `:{clean_name(name)}:`.")

    @emoji.command(name="remove", aliases=["delete"])
    @commands.guild_only()
    async def remove(self, ctx, emoji: str):
        """Delete one of this server's emojis."""
        self.check_access(ctx.guild, ctx.author)
        target = await self.own_emoji(ctx, emoji)
        await target.delete(reason=f"Removed by {ctx.author} ({ctx.author.id})")
        await ctx.send(f"Removed `:{target.name}:`.")
