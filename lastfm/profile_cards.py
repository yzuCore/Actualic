import asyncio
import re
from datetime import timedelta
from html import unescape
from io import BytesIO
from types import SimpleNamespace
from urllib.parse import quote

import discord

from core.command_ui import OwnedView, PagesView, artwork_card, card, safe
from lastfm.artwork import SHARP, trusted_artwork
from lastfm.lastfm_client import LastFmError


PERIOD_NAMES = {
    "week": "7day",
    "weekly": "7day",
    "month": "1month",
    "monthly": "1month",
    "quarter": "3month",
    "year": "12month",
    "yearly": "12month",
    "6months": "6month",
    "lifetime": "overall",
    "all": "overall",
    "alltime": "overall",
}


def chart_period(value):
    term = value.casefold().replace(" ", "").replace("-", "")
    return PERIOD_NAMES.get(term, term)


def report_start(now, period):
    if period in {"day", "daily", "today"}:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period in {"week", "weekly"}:
        return now - timedelta(days=7)
    if period in {"month", "monthly"}:
        return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if period in {"year", "yearly"}:
        return now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    if period in {"all", "lifetime"}:
        return None
    raise LastFmError("Choose day, week, month, year or lifetime.")


def readable_count(value):
    value = str(value)
    return (
        f"{int(value):,}"
        if value.isascii() and value.isdecimal() and len(value) <= 20
        else "Unavailable"
    )


def music_links(artist, title=""):
    query = quote(f"{artist} {title}".strip(), safe="")
    return " · ".join(
        (
            f"[Spotify](https://open.spotify.com/search/{query})",
            f"[Apple Music](https://music.apple.com/search?term={query})",
            f"[YouTube](https://www.youtube.com/results?search_query={query})",
        )
    )


def number(value):
    digits = str(value)
    return (
        int(digits)
        if len(digits) <= 20 and digits.isascii() and digits.isdecimal()
        else None
    )


def clean_summary(value):
    if not isinstance(value, str):
        return ""
    value = re.sub(r"<a\b[^>]*>\s*Read more[^<]*</a>", "", value[:4000], flags=re.I)
    text = " ".join(unescape(re.sub(r"<[^>]*>", "", value)).split())
    return safe(text, 420) if text else ""


def art_urls(images):
    from lastfm.artwork import placeholder_artwork
    from lastfm.account_views import objects

    return list(
        dict.fromkeys(
            url
            for image in reversed(objects(images))
            if trusted_artwork(url := image.get("#text"))
            and not placeholder_artwork(url)
        )
    )


async def album_cover(service, album, artist):
    import aiohttp

    store = getattr(getattr(service, "bot", None), "stats_fm", None)
    if store is None or not album or album == "Unknown Album" or not artist:
        return None
    try:
        async with asyncio.timeout(3):
            return await store.cover(album, artist)
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError, AttributeError):
        return None


async def sharper_cover(service, url, album=None, artist=None):
    best, size = await service.artwork_colours.best([url]) if url else (None, 0)
    if size < SHARP and not (best and service.artwork_colours.animated(best)):
        other = await album_cover(service, album, artist)
        if other and await service.artwork_colours.resolution(other) > size:
            return other
    return best or url


async def choose_art(service, images, album=None, artist=None):
    found, colour = None, None
    for url in art_urls(images)[:3]:
        colour = await service.artwork_colours.get(url)
        if colour is not None:
            found = url
            break
    cover = await sharper_cover(service, found, album, artist)
    if cover is None:
        return None, None
    if found is None or trusted_artwork(cover) != trusted_artwork(found):
        other = await service.artwork_colours.get(cover)
        colour = colour if other is None else other
    return (cover, colour) if colour is not None else (None, None)


async def artist_picture(service, artist):
    import aiohttp

    store = getattr(getattr(service, "bot", None), "stats_fm", None)
    if store is None or not artist:
        return None, None
    try:
        async with asyncio.timeout(3):
            url, _ = await store.artist(artist)
            colour = await service.artwork_colours.get(url) if url else None
    except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError, AttributeError):
        return None, None
    return (url, colour) if colour is not None else (None, None)


async def genres_of(service, artist, title, info):
    import aiohttp
    from community.slurs import has_slur
    from lastfm.account_views import objects
    from lastfm.listening import name_key

    store = getattr(getattr(service, "bot", None), "stats_fm", None)
    found = []
    if store is not None:
        try:
            async with asyncio.timeout(3):
                _, found = await store.artist(artist)
        except (aiohttp.ClientError, TimeoutError, ValueError, LookupError, TypeError, AttributeError):
            pass
    if not found:
        tags = info.get("tags") or info.get("toptags")
        tags = objects(tags.get("tag")) if isinstance(tags, dict) else []
        skip = {name_key(artist), name_key(title), "seen live"}
        found = [name for tag in tags if isinstance(name := tag.get("name"), str) and 0 < len(name) <= 30
                 and name_key(name) not in skip and not has_slur(name)]
    return found[:2]


async def artist_art(service, artist, images):
    from lastfm.account_views import objects

    cover, colour = await choose_art(service, images)
    if cover:
        return cover, colour
    cover, colour = await artist_picture(service, artist)
    if cover:
        return cover, colour
    body = await optional_data(service, "artist.getTopAlbums", artist=artist, autocorrect=1, limit=5)
    for album in objects((body.get("topalbums") or {}).get("album"))[:5]:
        cover, colour = await choose_art(service, album.get("image"), album.get("name"), artist)
        if cover:
            return cover, colour
    return None, None


def nth(number):
    if 10 <= number % 100 <= 20:
        return f"{number:,}th"
    return f"{number:,}" + {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")


def glyph(name):
    from core.application_emojis import icon

    emoji = icon(name)
    return f"{emoji} " if emoji is not None else ""


def link_text(value, limit):
    return safe(value, limit).replace("[", "(").replace("]", ")")


def milestone_card(*, position, total, track, artist, album, stamp, colour,
                   member, username=None, url=None, cover=None, indexed=False):
    if position == 1:
        title = "Your first indexed scrobble" if indexed else "Your first scrobble"
    else:
        title = f"{nth(position)} {'indexed ' if indexed else ''}scrobble"
    name = link_text(track, 160)
    if url and url.startswith("https://www.last.fm/"):
        name = f"[{name}]({url})"
    share = position / total * 100 if total else 0
    lines = [
        f"### {name}",
        f"by **{safe(artist, 120)}**" + (f" · *{safe(album, 120)}*" if album else ""),
        "",
        f"{glyph('diag_uptime')}Played <t:{stamp}:D> · <t:{stamp}:R>",
        f"{glyph('lastfm_top')}`#{position:,}` of `{total:,}`"
        + (f" · `{share:.1f}%` through your {'index' if indexed else 'history'}" if total else ""),
    ]
    embed = artwork_card(glyph("lastfm_scrobble") + title, "\n".join(lines), colour)
    embed.timestamp = None
    profile = f"https://www.last.fm/user/{quote(username)}" if username else None
    embed.set_author(
        name=f"{getattr(member, 'display_name', 'You')}" + (f" · {username}" if username else ""),
        icon_url=getattr(getattr(member, "display_avatar", None), "url", None),
        url=profile,
    )
    if cover:
        embed.set_thumbnail(url=cover)
    if indexed:
        embed.set_footer(text="Some older listens may be missing")
    return embed


async def track_cover(service, artist, track, album, images):
    cover, colour = await choose_art(service, images, album, artist)
    if cover:
        return cover, colour
    try:
        async with asyncio.timeout(5):
            if album:
                info = await optional_data(service, "album.getInfo", artist=artist, album=album, autocorrect=1)
                cover, colour = await choose_art(service, (info.get("album") or {}).get("image"), album, artist)
            if not cover:
                info = await optional_data(service, "track.getInfo", artist=artist, track=track, autocorrect=1)
                found = (info.get("track") or {}).get("album") or {}
                cover, colour = await choose_art(service, found.get("image"), found.get("title"), artist)
    except TimeoutError:
        pass
    return cover, colour


def time_label(seconds):
    hours, minutes = divmod(round(seconds / 60), 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


CHART_TILE = 216


def chart_tile(cover):
    from PIL import Image, ImageOps
    from lastfm.artwork import MAX_PIXELS

    if cover:
        try:
            with Image.open(BytesIO(cover)) as artwork:
                if artwork.width * artwork.height <= MAX_PIXELS:
                    return ImageOps.fit(
                        artwork.convert("RGB"), (CHART_TILE, CHART_TILE)
                    )
        except (ValueError, OSError, Image.DecompressionBombError, SyntaxError):
            pass
    return None


async def collage_cover(artwork, images):
    for url in art_urls(images)[:3]:
        data = await artwork.download(url)
        if data and await asyncio.to_thread(chart_tile, data) is not None:
            return data
    return None


def chart_image(covers, size, accent, *, labelled=True, with_status=False):
    from PIL import Image, ImageDraw

    tile, gap = CHART_TILE, 6
    rows = max(1, (len(covers) + size - 1) // size)
    columns = min(size, max(1, len(covers)))
    image = Image.new(
        "RGB", (columns * (tile + gap) + gap, rows * (tile + gap) + gap), "#211817"
    )
    draw = ImageDraw.Draw(image)
    missing = 0
    for rank, cover in enumerate(covers, 1):
        x, y = ((rank - 1) % size) * (tile + gap) + gap, ((rank - 1) // size) * (
            tile + gap
        ) + gap
        artwork = chart_tile(cover)
        if artwork is not None:
            image.paste(artwork, (x, y))
        else:
            missing += 1
            draw.rectangle((x, y, x + tile - 1, y + tile - 1), fill=accent)
            draw.text(
                (x + tile // 2, y + tile // 2),
                "No artwork",
                anchor="mm",
                fill="white",
                stroke_width=2,
                stroke_fill="black",
            )
        if labelled:
            draw.rounded_rectangle(
                (x + 6, y + 6, x + 43, y + 28), radius=4, fill="#141010"
            )
            draw.text((x + 11, y + 10), f"#{rank}", fill="white")
    output = BytesIO()
    image.save(output, format="PNG")
    output.seek(0)
    return (output, missing) if with_status else output


class MusicDetailView(discord.ui.View):
    def __init__(
        self, ctx, service, generation, kind, artist, title, colour, entries, cover
    ):
        super().__init__(timeout=180)
        self.ctx, self.service, self.generation = ctx, service, generation
        self.kind, self.artist, self.title, self.colour = kind, artist, title, colour
        self.entries, self.cover = entries, cover
        self.cover_button.disabled = cover is None
        self.request_slots = asyncio.Semaphore(1)
        self.albums.disabled = kind != "artist"
        if kind != "artist":
            self.remove_item(self.albums)
        self.listeners.disabled = ctx.guild is None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "Run the command to open your own controls.", ephemeral=True
            )
            return False
        try:
            self.service.require_generation(interaction.user.id, self.generation)
        except LastFmError:
            await interaction.response.send_message(
                "Your account changed. Open a new card.", ephemeral=True
            )
            return False
        return True

    async def send_entries(self, interaction, kind):
        from lastfm.account_views import objects, text_value

        await interaction.response.defer(ephemeral=True)
        entries = self.entries
        if self.kind == "artist":
            method = (
                "artist.getTopAlbums" if kind == "albums" else "artist.getTopTracks"
            )
            async with self.request_slots:
                self.service.require_generation(interaction.user.id, self.generation)
                data = await self.service.request(
                    method, artist=self.artist, limit=24, autocorrect=1
                )
            entries = objects(
                data.get("top" + kind, {}).get("album" if kind == "albums" else "track")
            )
        rows = []
        for index, item in enumerate(entries[:60], 1):
            name = safe(text_value(item.get("name")), 110)
            seconds = number(item.get("duration")) if self.kind == "album" else None
            length = f" · `{seconds // 60}:{seconds % 60:02d}`" if seconds else ""
            rows.append(f"`{index:02d}`  {name}{length}")
        section = "Album tracks" if self.kind == "album" else f"Top {kind}"
        pages = []
        for offset in range(0, len(rows) or 1, 10):
            content = "\n".join(rows[offset : offset + 10])
            lead = f"**{safe(self.artist, 150)}** · {len(rows)} listed" if rows else f"Last.fm returned no {kind}."
            embed = artwork_card(glyph("lastfm_scrobble") + safe(self.title, 180),
                                 lead + ("\n\n" + content if content else ""), self.colour)
            embed.set_author(name=section)
            if self.cover:
                embed.set_thumbnail(url=self.cover)
            if self.kind == "album":
                embed.url = "https://www.last.fm/music/" + quote(self.artist, safe="") + "/" + quote(self.title, safe="")
            pages.append(embed)
        self.service.require_generation(interaction.user.id, self.generation)
        view = (
            DetailPages(self.ctx, pages, self.service, self.generation)
            if len(pages) > 1
            else None
        )
        payload = {"embed": view.embed(), "view": view} if view else {"embed": pages[0]}
        await interaction.followup.send(
            **payload, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @discord.ui.button(label="Tracks")
    async def tracks(self, interaction, button):
        await self.send_entries(interaction, "tracks")

    @discord.ui.button(label="Albums")
    async def albums(self, interaction, button):
        await self.send_entries(interaction, "albums")

    @discord.ui.button(label="Cover")
    async def cover_button(self, interaction, button):
        embed = card(self.title, colour=self.colour)
        embed.set_image(url=self.cover)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @discord.ui.button(label="Listeners")
    async def listeners(self, interaction, button):
        await interaction.response.defer(ephemeral=True)
        ctx = SimpleNamespace(
            author=interaction.user,
            guild=interaction.guild,
            clean_prefix=self.ctx.clean_prefix,
            send=interaction.followup.send,
        )
        async with self.service.write_lock:
            self.service.require_generation(interaction.user.id, self.generation)
            rows, incomplete = await self.service.index.visible_rows(
                ctx.guild, False, self.artist, self.title, self.kind
            )

            async def private_send(**kwargs):
                await interaction.followup.send(**kwargs, ephemeral=True)

            ctx.send = private_send
            await self.service.index.send_report(
                ctx,
                self.kind,
                False,
                self.artist,
                "" if self.kind == "artist" else self.title,
                self.cover,
                self.colour,
                rows,
                incomplete,
            )

    async def on_error(self, interaction, error, item):
        message = (
            "Last.fm details are unavailable. Open a new card or try again shortly."
        )
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


class DetailPages(PagesView):
    def __init__(self, ctx, pages, service, generation):
        super().__init__(ctx, pages)
        self.service, self.generation = service, generation

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        try:
            self.service.require_generation(interaction.user.id, self.generation)
        except LastFmError:
            await interaction.response.send_message(
                "Your account changed. Open a new card.", ephemeral=True
            )
            return False
        return True


async def optional_data(service, method, **params):
    import aiohttp

    try:
        return await service.request(method, **params)
    except (LastFmError, aiohttp.ClientError, TimeoutError):
        return {}


PERIOD_PAGE_SIZES = (1000, 200)
PERIOD_PAGES = 3


async def period_scrobbles(service, username, start, now, *, pages=PERIOD_PAGES):
    bounds = {"to": int(now.timestamp())}
    if start:
        bounds["from"] = int(start.timestamp())
    rows, total, size, page = [], None, PERIOD_PAGE_SIZES[0], 1
    while page <= pages:
        try:
            body = await service.request(
                "user.getRecentTracks", user=username, limit=size, page=page, **bounds
            )
        except LastFmError as error:
            if page == 1 and size != PERIOD_PAGE_SIZES[-1] and error.code not in (6, 17, 29):
                size = PERIOD_PAGE_SIZES[-1]
                continue
            if rows:
                break
            raise
        payload = body.get("recenttracks", {}) if isinstance(body, dict) else {}
        attrs = payload.get("@attr", {}) if isinstance(payload.get("@attr"), dict) else {}
        if page == 1:
            total = number(attrs.get("total"))
            reported = number(attrs.get("perPage"))
            if reported and reported != size:
                size = reported
        elif number(attrs.get("perPage")) not in (None, size):
            break
        from lastfm.account_views import objects

        batch = period_sample(payload, start, now, limit=size)
        rows.extend(batch)
        last = number(attrs.get("totalPages"))
        if (
            len(objects(payload.get("track"))) < size
            or (last is not None and page >= last)
            or (total is not None and len(rows) >= total)
        ):
            break
        page += 1
    return rows, total


async def optional_period(service, username, start, now, *, pages=PERIOD_PAGES):
    import aiohttp

    try:
        return await period_scrobbles(service, username, start, now, pages=pages)
    except (LastFmError, aiohttp.ClientError, TimeoutError):
        return [], None


def period_sample(body, start, now, *, limit=PERIOD_PAGE_SIZES[0]):
    from lastfm.account_views import objects, text_value

    results = []
    for item in objects(body.get("track"))[:limit]:
        date = item.get("date")
        stamp = number(date.get("uts")) if isinstance(date, dict) else None
        if (
            stamp is None
            or stamp > int(now.timestamp())
            or (start and stamp < int(start.timestamp()))
        ):
            continue
        results.append(
            (
                stamp,
                text_value(item.get("artist"), ""),
                text_value(item.get("album"), ""),
                text_value(item.get("name"), ""),
            )
        )
    return results


class MilestoneView(OwnedView):
    def __init__(self, ctx, number, load):
        super().__init__(ctx)
        self.number, self.load = number, load
        self.lock = asyncio.Lock()

    def update_buttons(self, total):
        self.previous.disabled = self.number <= 1
        self.next.disabled = self.number >= total

    async def move(self, interaction, offset):
        await interaction.response.defer()
        async with self.lock:
            number = self.number + offset
            try:
                embed, total = await self.load(number)
            except LastFmError as error:
                await interaction.followup.send(str(error), ephemeral=True)
                return
            self.number = number
            self.update_buttons(total)
            await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        await self.move(interaction, -1)

    @discord.ui.button(label="Next")
    async def next(self, interaction, button):
        await self.move(interaction, 1)
