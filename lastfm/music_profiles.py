"""Public music stats built on Actualic's existing Last.fm client."""

import asyncio
from collections import Counter
from html import unescape
import re
from types import SimpleNamespace
from io import BytesIO

import discord
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from core.application_emojis import prefix
from core.command_ui import OwnedView, PagesView, card, field, safe
from lastfm.listening import name_key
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
    from lastfm.artwork import placeholder_artwork, trusted_artwork
    from lastfm.lastfm_features import objects

    return list(
        dict.fromkeys(
            url
            for image in reversed(objects(images))
            if trusted_artwork(url := image.get("#text"))
            and not placeholder_artwork(url)
        )
    )


async def choose_art(service, images):
    for url in art_urls(images)[:3]:
        colour = await service.artwork_colours.get(url)
        if colour is not None:
            return url, colour
    return None, None


def nth(number):
    if 10 <= number % 100 <= 20:
        return f"{number:,}th"
    return f"{number:,}" + {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")


def glyph(name):
    """A custom emoji plus a space, or nothing when the bot can't use it."""
    from core.application_emojis import icon

    emoji = icon(name)
    return f"{emoji} " if emoji is not None else ""


def link_text(value, limit):
    return safe(value, limit).replace("[", "(").replace("]", ")")


def milestone_card(*, position, total, track, artist, album, stamp, colour,
                   member, username=None, url=None, cover=None, indexed=False):
    """Shared layout for the Last.fm and listening-index milestone cards."""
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
    embed = card(glyph("lastfm_scrobble") + title, "\n".join(lines), colour=colour)
    embed.timestamp = None
    profile = f"https://www.last.fm/user/{quote(username)}" if username else None
    embed.set_author(
        name=f"{getattr(member, 'display_name', 'You')}" + (f" · {username}" if username else ""),
        icon_url=getattr(getattr(member, "display_avatar", None), "url", None),
        url=profile,
    )
    if cover:
        embed.set_thumbnail(url=cover)
    embed.set_footer(
        text="Indexed order only · older or unsynced listens may be missing" if indexed
        else "Counted from your first Last.fm scrobble"
    )
    return embed


async def track_cover(service, artist, track, album, images):
    """Artwork for a scrobble: its own images, else the album's, else the track's album."""
    cover, colour = await choose_art(service, images)
    if cover:
        return cover, colour
    try:
        async with asyncio.timeout(5):
            if album:
                info = await optional_data(service, "album.getInfo", artist=artist, album=album, autocorrect=1)
                cover, colour = await choose_art(service, (info.get("album") or {}).get("image"))
            if not cover:
                info = await optional_data(service, "track.getInfo", artist=artist, track=track, autocorrect=1)
                cover, colour = await choose_art(service, ((info.get("track") or {}).get("album") or {}).get("image"))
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
        from lastfm.lastfm_features import objects, text_value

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
            embed = card(glyph("lastfm_scrobble") + safe(self.title, 180),
                         lead + ("\n\n" + content if content else ""), colour=self.colour)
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
        # Use the same opted-in ranking and just-before-send consent checks as Who Knows.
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


PERIOD_PAGE_SIZES = (1000, 200)  # Last.fm honours up to 1,000 (tested live); 200 is documented.
PERIOD_PAGES = 3  # Up to 3,000 scrobbles per report, so periods are counted exactly, not sampled.


async def period_scrobbles(service, username, start, now, *, pages=PERIOD_PAGES):
    """Fetch every scrobble in a period, up to pages x 1,000.

    Returns (rows, total), where total is Last.fm's count for the period. Rows are
    complete whenever len(rows) >= total; otherwise they are the latest scrobbles."""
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
                size = reported  # Page 1 holds the first `reported` scrobbles either way.
        elif number(attrs.get("perPage")) not in (None, size):
            break
        from lastfm.lastfm_features import objects

        batch = period_sample(payload, start, now, limit=size)
        rows.extend(batch)
        last = number(attrs.get("totalPages"))
        if (
            len(objects(payload.get("track"))) < size  # A short page is the last one.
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
    from lastfm.lastfm_features import objects, text_value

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


def register_profiles(register, service):
    def empty_index_message(ctx, partial, total=0):
        progress = f" Check `{ctx.clean_prefix}fmindex status` for progress."
        if partial:
            return (f"{total:,} matching listens are available so far." if total else
                    "The index is still importing. No matching listens are available yet.") + progress
        if total:
            return f"Choose a scrobble from 1 to {total:,} in the current index."
        return f"No matching listens are in your index yet. Use `{ctx.clean_prefix}fmindex sync` to check for new listens."

    async def lastfm_milestone(ctx, first):
        """Find scrobble #N straight from Last.fm: no index or finished import needed.

        Last.fm lists newest first, so #N of T is page T-N+1 at one scrobble per page.
        Every lookup uses the same end time so Previous and Next stay consistent."""
        from lastfm.lastfm_features import objects, text_value

        user = ctx.author.id
        username = service.account(user)
        epoch = service.generation(user)
        anchor = int(datetime.now(timezone.utc).timestamp())

        async def total_scrobbles():
            head = (await service.request(
                "user.getRecentTracks", user=username, limit=1, page=1, to=anchor
            )).get("recenttracks", {})
            return number((head.get("@attr") or {}).get("total"))

        async def load(position):
            total = await total_scrobbles()
            if not total:
                raise LastFmError("No public scrobbles were found on this Last.fm account.")
            if not 1 <= position <= total:
                raise LastFmError(f"Choose a scrobble from 1 to {total:,}.")
            body = (await service.request(
                "user.getRecentTracks", user=username, limit=1,
                page=total - position + 1, to=anchor,
            )).get("recenttracks", {})
            if number((body.get("@attr") or {}).get("total")) != total:
                raise LastFmError("Your Last.fm history changed while loading. Try again.")
            items = [
                item for item in objects(body.get("track"))
                if isinstance(item.get("date"), dict) and number(item["date"].get("uts"))
            ]
            if not items:
                raise LastFmError("Last.fm did not return that scrobble. Try again shortly.")
            item = items[0]
            stamp = number(item["date"]["uts"])
            track = text_value(item.get("name"), "Unknown track")
            artist_name = text_value(item.get("artist"), "Unknown artist")
            album = text_value(item.get("album"), "")
            cover, colour = await track_cover(service, artist_name, track, album, item.get("image"))
            service.require_generation(user, epoch)
            embed = milestone_card(
                position=position, total=total, track=track, artist=artist_name, album=album,
                stamp=stamp, colour=service.embed_colour(service.settings(user), colour),
                member=ctx.author, username=username, url=item.get("url"), cover=cover,
            )
            return embed, total

        embed, total = await load(first)
        view = MilestoneView(ctx, first, load)
        view.update_buttons(total)
        view.message = await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())

    async def numbered_milestone(ctx, raw_number, artist=None):
        from database.storage import _connection
        from lastfm.listening import prepare

        raw_number = raw_number.strip()
        if not re.fullmatch(r"[0-9]{1,12}", raw_number) or int(raw_number) < 1:
            raise LastFmError("Enter a positive scrobble number.")
        user = ctx.author.id
        username = service.account(user)
        epoch = service.generation(user)
        if artist == "":
            artist, _ = await service.latest(user)
        if artist is not None and len(artist) > 200:
            raise LastFmError("Choose an artist name of up to 200 characters.")
        if artist is None:
            await lastfm_milestone(ctx, int(raw_number))
            return
        artist_key = name_key(artist)

        def find(number):
            with _connection(service.root) as db:
                prepare(db)
                participant = db.execute("SELECT username,partial FROM fm_participants WHERE member=?", (str(user),)).fetchone()
                if not participant or name_key(participant[0]) != name_key(username):
                    return None, None, None
                clause = " AND artist=?" if artist_key is not None else ""
                args = (str(user), artist_key) if clause else (str(user),)
                total = db.execute("SELECT coalesce(sum(copies),0) FROM fm_listens WHERE member=?" + clause, args).fetchone()[0]
                result = db.execute(
                    """SELECT stamp, artist, track FROM
                       (SELECT stamp, artist, track, album,
                        sum(copies) OVER (ORDER BY stamp,artist,track,album) AS ordinal
                        FROM fm_listens WHERE member=?""" + clause +
                    ") WHERE ordinal>=? ORDER BY ordinal LIMIT 1",
                    (*args, number),
                ).fetchone() if 1 <= number <= total else None
                if result:
                    from lastfm.listening import display_names

                    stamp, artist_key_found, track_key = result
                    result = (
                        stamp,
                        display_names(db, user, "artist", [artist_key_found])[artist_key_found],
                        display_names(db, user, "track", [track_key])[track_key],
                    )
                return result, total, participant[1]

        async def load(number):
            result, total, partial = await asyncio.to_thread(find, number)
            service.require_generation(user, epoch)
            if total is None:
                raise LastFmError(f"Use {ctx.clean_prefix}fmindex on to opt into the free listening index.")
            if result is None:
                raise LastFmError(empty_index_message(ctx, partial, total))
            stamp, artist_name, track_name = result
            embed = milestone_card(
                position=number, total=total, track=track_name, artist=artist_name, album="",
                stamp=stamp, colour=service.embed_colour(service.settings(user)),
                member=ctx.author, username=username, indexed=True,
            )
            return embed, total

        number = int(raw_number)
        embed, total = await load(number)
        view = MilestoneView(ctx, number, load)
        view.update_buttons(total)
        view.message = await ctx.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())

    async def listening_history(ctx, kind, artist=""):
        from database.storage import _connection
        from lastfm.listening import name_key, prepare

        user = str(ctx.author.id)
        username = service.account(ctx.author.id)
        epoch = service.generation(ctx.author.id)
        artist = artist.strip()
        if kind in {"first", "last", "artist"} and not artist:
            artist, _ = await service.latest(ctx.author.id)
        if len(artist) > 200:
            raise LastFmError("Choose an artist name of up to 200 characters.")

        def load():
            with _connection(service.root) as db:
                prepare(db)
                participant = db.execute("SELECT username,partial FROM fm_participants WHERE member=?", (user,)).fetchone()
                if not participant or name_key(participant[0]) != name_key(username):
                    return None
                if kind == "discoveries":
                    from lastfm.listening import display_names

                    result = db.execute(
                        "SELECT artist,min(stamp) AS first FROM fm_listens WHERE member=? GROUP BY artist ORDER BY first DESC,artist LIMIT 10",
                        (user,),
                    ).fetchall()
                    shown = display_names(db, user, "artist", [name for name, _ in result])
                    result = [(shown[name], first) for name, first in result]
                elif kind == "milestone":
                    result = db.execute("SELECT sum(copies),min(stamp),max(stamp) FROM fm_listens WHERE member=?", (user,)).fetchone()
                else:
                    result = db.execute("SELECT sum(copies),min(stamp),max(stamp) FROM fm_listens WHERE member=? AND artist=?",
                                        (user, name_key(artist))).fetchone()
                return result, participant[1]

        data = await asyncio.to_thread(load)
        service.require_generation(ctx.author.id, epoch)
        if data is None:
            raise LastFmError(f"Use {ctx.clean_prefix}fmindex on to opt into the free listening index.")
        result, partial = data
        if not result or (kind != "discoveries" and not result[0]):
            await ctx.send(empty_index_message(ctx, partial))
            return
        if kind == "discoveries":
            title = glyph("starboard_featured") + "Recent discoveries"
            description = "\n".join(
                f"`{index}.` **{safe(name, 100)}** · first heard <t:{stamp}:R>"
                for index, (name, stamp) in enumerate(result, 1)
            )
        else:
            count, first, last = result
            title = {"first": glyph("starboard_featured") + "First listen",
                     "last": glyph("diag_uptime") + "Last listen",
                     "artist": glyph("lastfm_top") + "Artist milestone",
                     "milestone": glyph("lastfm_scrobble") + "Listening milestone"}[kind]
            name = f"### {safe(artist, 140)}\n" if artist else ""
            if kind in {"first", "last"}:
                stamp = first if kind == "first" else last
                description = name + f"{glyph('diag_uptime')}<t:{stamp}:D> · <t:{stamp}:R>"
            else:
                days = max(1, (last - first) // 86400)
                description = name + "\n".join((
                    f"{glyph('lastfm_scrobble')}`{count:,}` indexed scrobbles",
                    f"{glyph('diag_uptime')}<t:{first}:D> → <t:{last}:D>",
                    f"{glyph('lastfm_top')}About `{count / days:,.1f}` a day",
                ))
        service.require_generation(ctx.author.id, epoch)
        embed = card(title, description, colour=service.embed_colour(service.settings(ctx.author.id)))
        embed.timestamp = None
        embed.set_author(
            name=getattr(ctx.author, "display_name", "You") + f" · {username}",
            icon_url=getattr(getattr(ctx.author, "display_avatar", None), "url", None),
        )
        embed.set_footer(text="Indexed history · older or unsynced listens may be missing")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @register("milestone", "Show milestones from your free Last.fm listening index.")
    async def milestone(ctx, *, number: str = ""):
        if number:
            await numbered_milestone(ctx, number)
        else:
            await listening_history(ctx, "milestone")

    @register("discoverydate", "Show your first indexed listen for an artist.", aliases=("dd",))
    async def discoverydate(ctx, *, artist: str = ""):
        await listening_history(ctx, "first", artist)

    @register("lastlistened", "Show your last indexed listen for an artist.")
    async def lastlistened(ctx, *, artist: str = ""):
        await listening_history(ctx, "last", artist)

    @register("discoveries", "Show artists you recently discovered in your listening index.")
    async def discoveries(ctx):
        await listening_history(ctx, "discoveries")

    @register("artistmilestone", "Show your indexed total and listening dates for an artist.")
    async def artistmilestone(ctx, *, artist: str = ""):
        name, separator, number = artist.rpartition("|")
        if separator:
            await numbered_milestone(ctx, number, name.strip())
        else:
            await listening_history(ctx, "artist", artist)

    @register(
        "artist", "Explore an artist, your scrobbles and their top releases.",
        aliases=("fmartist",), slash=True, slash_name="fmartist",
    )
    async def fmartist(ctx, *, artist: str = None):
        username = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        if not artist:
            artist, _ = await service.latest(ctx.author.id)
        body = await service.request(
            "artist.getInfo", artist=artist, username=username, autocorrect=1
        )
        info = body.get("artist") or {}
        stats = info.get("stats") or {}
        name = info.get("name")
        if not name:
            raise LastFmError("Last.fm could not resolve that artist.")
        personal = number(stats.get("userplaycount"))
        if personal:
            (cover, colour), profile = await asyncio.gather(
                choose_art(service, info.get("image")),
                optional_data(service, "user.getInfo", user=username),
            )
        else:
            cover, colour = await choose_art(service, info.get("image"))
            profile = {}
        selected_colour = service.embed_colour(service.settings(ctx.author.id), colour)
        bio = clean_summary((info.get("bio") or {}).get("summary"))
        embed = card(
            glyph("lastfm_top") + safe(name, 180),
            bio or None,
            colour=selected_colour,
        )
        embed.url = "https://www.last.fm/music/" + quote(name, safe="")
        if cover:
            embed.set_thumbnail(url=cover)
        total = number(profile.get("user", {}).get("playcount"))
        listening = f"`{personal:,}` scrobbles" if personal is not None else "Play count unavailable"
        if personal is not None and total and personal <= total:
            listening += f" · `{personal/total:.1%}` of your lifetime plays"
        field(embed, glyph("lastfm_scrobble") + "Your listening", listening, inline=False)
        global_stats = []
        for key, label in (("listeners", "listeners"), ("playcount", "scrobbles")):
            count = number(stats.get(key))
            if count is not None:
                global_stats.append(f"`{count:,}` {label}")
        if global_stats:
            field(embed, "Across Last.fm", " · ".join(global_stats), inline=False)
        field(embed, "Find the artist", music_links(name), inline=False)
        service.require_generation(ctx.author.id, generation)
        await ctx.send(
            embed=embed,
            view=MusicDetailView(
                ctx,
                service,
                generation,
                "artist",
                name,
                name,
                selected_colour,
                [],
                cover,
            ),
        )

    @register(
        "fmalbum",
        "Look up an album with artist | album, or use your latest album.",
        aliases=("album",), slash=True,
    )
    async def fmalbum(ctx, *, query: str = None):
        from lastfm.lastfm_features import objects, text_value

        username = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        if query:
            artist, _, title = map(str.strip, query.partition("|"))
        else:
            recent = await service.request(
                "user.getRecentTracks", user=username, limit=1
            )
            tracks = objects(recent.get("recenttracks", {}).get("track"))
            track = tracks[0] if tracks else {}
            artist = text_value(track.get("artist"), "")
            title = text_value(track.get("album"), "")
        if not artist or not title:
            raise LastFmError("Enter an artist and album separated by |.")
        body = await service.request(
            "album.getInfo",
            artist=artist,
            album=title,
            username=username,
            autocorrect=1,
        )
        album = body.get("album") or {}
        name = album.get("name")
        if not name:
            raise LastFmError("Last.fm could not resolve that album.")
        artist = text_value(album.get("artist"), artist)
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=30)
        (cover, colour), profile, recent = await asyncio.gather(
            choose_art(service, album.get("image")),
            optional_data(service, "user.getInfo", user=username),
            optional_period(service, username, start, now, pages=2),
        )
        description = clean_summary((album.get("wiki") or {}).get("summary"))
        selected_colour = service.embed_colour(service.settings(ctx.author.id), colour)
        embed = card(
            glyph("lastfm_scrobble") + safe(name, 180),
            f"Album by **{safe(artist,160)}**"
            + ("\n\n" + description if description else ""),
            colour=selected_colour,
        )
        embed.url = "https://www.last.fm/music/" + quote(artist, safe="") + "/" + quote(name, safe="")
        if cover:
            embed.set_thumbnail(url=cover)
        release = album.get("releasedate") or album.get("releaseDate")
        label = album.get("label") or album.get("recordlabel")
        metadata = [safe(value.strip(), 100) for value in (release, label)
                    if isinstance(value, str) and value.strip()]
        if metadata:
            embed.description += "\n-# " + " · ".join(metadata)
        personal = number(album.get("userplaycount"))
        lifetime = number(profile.get("user", {}).get("playcount"))
        sample, month_total = recent
        month_matches = sum(
            name_key(a) == name_key(artist) and name_key(b) == name_key(name)
            for _, a, b, _ in sample
        )
        plays = [f"`{personal:,}` lifetime plays"] if personal is not None else []
        if month_total is not None and month_total <= len(sample):
            plays.append(f"`{month_matches:,}` in the last 30 days")
        elif month_matches:
            plays.append(f"At least `{month_matches:,}` in the last 30 days")
        details = []
        if personal is not None and lifetime and personal <= lifetime:
            details.append(f"{personal/lifetime:.1%} of all your plays")
        entries = objects((album.get("tracks") or {}).get("track"))
        durations = [number(entry.get("duration")) for entry in entries]
        if personal and durations and all(d and d <= 86400 for d in durations):
            details.append(f"~{time_label(personal * sum(durations)/len(durations))} listened")
        if plays:
            listening = " · ".join(plays)
            if details:
                listening += "\n-# " + " · ".join(details)
            field(embed, "Your listening", listening, inline=False)

        totals = []
        for key, metric in (("playcount", "plays"), ("listeners", "listeners")):
            count = number(album.get(key))
            if count is not None:
                totals.append(f"**{count:,}** {metric}")
        if totals:
            field(embed, "Across Last.fm", " · ".join(totals), inline=False)
        view = MusicDetailView(
            ctx,
            service,
            generation,
            "album",
            artist,
            name,
            selected_colour,
            entries,
            cover,
        )
        async with service.write_lock:
            service.require_generation(ctx.author.id, generation)
            if ctx.guild:
                rows, incomplete = await service.index.visible_rows(
                    ctx.guild, False, artist, name, "album"
                )
                if rows:
                    listeners = "listener" if len(rows) == 1 else "listeners"
                    label = f"**{sum(row[2] for row in rows):,}** indexed plays · **{len(rows)}** opted-in {listeners}"
                    if incomplete:
                        label += "\n-# Some listening histories are incomplete."
                    field(embed, "This server", label, inline=False)
            field(embed, "Listen on", music_links(artist, name), inline=False)
            await asyncio.wait_for(ctx.send(embed=embed, view=view), timeout=10)

    @register(
        "fmreport",
        "Show your Last.fm scrobbles for day, week, month, year or lifetime.",
        slash=True,
    )
    async def fmreport(ctx, period: str = "week"):
        username = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        now = datetime.now(timezone.utc)
        period = period.casefold()
        start = report_start(now, period)
        # Lifetime top lists come from Last.fm's own charts, so one page covers its trends.
        rows, total = await period_scrobbles(
            service, username, start, now, pages=PERIOD_PAGES if start else 1
        )
        label = (
            "Lifetime"
            if start is None
            else f"<t:{int(start.timestamp())}:d> to <t:{int(now.timestamp())}:d> · UTC"
        )
        embed = card(
            f"Listening report · {safe(username,60)}",
            label,
            colour=service.embed_colour(service.settings(ctx.author.id)),
        )
        field(embed, "Scrobbles", f"{total:,}" if total is not None else "Unavailable")
        if start is None and total is not None:
            profile = await optional_data(service, "user.getInfo", user=username)
            registration = profile.get("user", {}).get("registered") or {}
            stamp = (
                number(registration.get("unixtime"))
                if isinstance(registration, dict)
                else None
            )
            if stamp and stamp <= int(now.timestamp()):
                days = (
                    now.date() - datetime.fromtimestamp(stamp, timezone.utc).date()
                ).days + 1
                field(
                    embed,
                    "Daily average since registration",
                    f"{total/days:,.1f} plays",
                )
        if start and total is not None:
            days = max(
                1,
                (now.date() - start.date()).days
                + (0 if period in ("week", "weekly") else 1),
            )
            field(embed, "Daily average", f"{total/days:,.1f} plays")
        charts = [
            ("Artists", Counter(a for _, a, _, _ in rows if a)),
            ("Albums", Counter((a, b) for _, a, b, _ in rows if a and b)),
            ("Tracks", Counter((a, c) for _, a, _, c in rows if a and c)),
        ]
        if start is None:
            top_sections = await asyncio.gather(
                *(
                    optional_data(
                        service,
                        "user.getTop" + category,
                        user=username,
                        period="overall",
                        limit=3,
                    )
                    for category, _ in charts
                )
            )
            from lastfm.lastfm_features import objects

            for (category, _), response in zip(charts, top_sections):
                key = category.lower()
                entries = objects(response.get("top" + key, {}).get(key[:-1]))
                values = [
                    f"{safe(entry.get('name'),100)} · {readable_count(entry.get('playcount'))}"
                    for entry in entries[:3]
                ]
                if values:
                    field(
                        embed, f"Top {key} · lifetime", "\n".join(values), inline=False
                    )
        else:
            for category, chart in charts:
                values = [
                    f"{safe(' · '.join(name) if isinstance(name,tuple) else name,100)} · {count:,}"
                    for name, count in chart.most_common(3)
                ]
                if values:
                    field(
                        embed,
                        f"Top {category.lower()}",
                        "\n".join(values),
                        inline=False,
                    )
        if rows:
            by_day = Counter(
                datetime.fromtimestamp(stamp, timezone.utc).date() for stamp, *_ in rows
            )
            trend = sorted(by_day.items())[-7:]
            field(
                embed,
                "Recent active days (UTC)",
                " · ".join(f"{day:%b %d}: {plays}" for day, plays in trend),
                inline=False,
            )
            top = charts[-1][1].most_common(3)
            details = await asyncio.gather(
                *(
                    optional_data(
                        service, "track.getInfo", artist=a, track=c, autocorrect=1
                    )
                    for (a, c), _ in top
                )
            )
            seconds = measured = 0
            for ((_, _), plays), info in zip(top, details):
                ms = number(info.get("track", {}).get("duration"))
                if ms and ms <= 86_400_000:
                    seconds += ms * plays / 1000
                    measured += plays
            if measured:
                field(
                    embed,
                    "Estimated listening time",
                    f"{time_label(seconds)} for {measured:,} sampled plays with known track lengths",
                    inline=False,
                )
            if total is None or len(rows) < total:
                section = (
                    "Trends and estimates"
                    if start is None
                    else "Top lists, trends and estimates"
                )
                embed.set_footer(
                    text=f"{section} use the latest {len(rows):,} scrobbles in this period."
                )
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)

    @register("fmcompare", "Compare music taste with a public Last.fm username or an opted-in Discord member.")
    async def fmcompare(ctx, username: str, period: str = "month"):
        from lastfm.lastfm_features import PERIODS, objects, username_value
        from lastfm.listening import name_key

        current = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        from database.storage import get_record
        import re

        mention = re.fullmatch(r"<@!?(\d{1,20})>", username)
        target = int(mention[1]) if mention else None
        target_generation = None
        if target is not None:
            path = service.root / "passport.json"
            if not ctx.guild or ctx.guild.get_member(target) is None:
                raise LastFmError("Choose a member of this server.")
            privacy = await asyncio.to_thread(get_record, path, target)
            if not (privacy or {}).get("compare"):
                raise LastFmError("That member has not opted in to linked-account comparisons.")
            other = service.account(target)
            if privacy["compare"] != other.casefold():
                raise LastFmError("That member must opt in with their current Last.fm account.")
            target_generation = service.generation(target)
        else:
            other = username_value(username)
        window = chart_period(period)
        if window not in PERIODS:
            raise LastFmError("Choose week, month, quarter, 6months, year or lifetime.")
        first, second = await asyncio.gather(
            *(
                service.request(
                    "user.getTopArtists", user=user, period=window, limit=25
                )
                for user in (current, other)
            )
        )

        def artists(response):
            return {
                name_key(item["name"]): item["name"]
                for item in objects(response.get("topartists", {}).get("artist"))
                if isinstance(item.get("name"), str) and item["name"]
            }

        a, b = artists(first), artists(second)
        shared = a.keys() & b.keys()
        union = a.keys() | b.keys()
        if not a or not b:
            empty = [
                safe(user, 60)
                for user, chart in ((current, a), (other, b))
                if not chart
            ]
            summary = (
                "No chart entries for "
                + " and ".join(empty)
                + " in this period. Try a longer period."
            )
        else:
            ratio = len(shared) / len(union)
            ranks = [{key: 25 - position for position, key in enumerate(chart)}
                     for chart in (a, b)]
            compatibility = sum(min(ranks[0][key], ranks[1][key]) for key in shared)
            compatibility /= sum(max(ranks[0].get(key, 0), ranks[1].get(key, 0)) for key in union)
            cells = round(10 * compatibility)
            summary = (
                f"**{compatibility:.0%} compatibility**  `{'▰' * cells}{'▱' * (10 - cells)}`"
                f"\n-# {len(shared)} shared artists · {ratio:.0%} overlap"
            )
            if not shared:
                summary += "\nBoth charts returned artists. None overlap in the top 25."
        period_label = {"7day": "Past week", "1month": "Past month", "3month": "Past 3 months",
                        "6month": "Past 6 months", "12month": "Past year", "overall": "Lifetime"}[window]
        embed = card(
            f"{safe(current,65)} × {safe(other,65)}",
            f"-# {period_label} · Last.fm top artists\n\n{summary}",
            colour=service.embed_colour(service.settings(ctx.author.id)),
        )
        embed.set_author(name="Music compatibility")
        for label, chart, keys in (
            ("Shared artists", a, shared),
            (f"Only in {safe(current,40)}’s chart", a, a.keys() - b.keys()),
            (f"Only in {safe(other,40)}’s chart", b, b.keys() - a.keys()),
        ):
            names = [safe(chart[k], 60) for k in chart if k in keys][:5]
            if names:
                label = prefix("lastfm_scrobble", label) if chart is a and keys is shared else label
                field(embed, label, " · ".join(names), inline=keys is not shared)
        embed.set_footer(text="Compatibility weights chart rank · Up to 25 artists per listener")
        service.require_generation(ctx.author.id, generation)
        if target is not None:
            privacy = await asyncio.to_thread(get_record, path, target)
            if (privacy or {}).get("compare") != other.casefold() or ctx.guild.get_member(target) is None:
                raise LastFmError("That member is no longer sharing compatibility.")
            service.require_generation(target, target_generation)
            service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)

    @register(
        "fmcollage",
        "Make an album or artist artwork grid. Example: ?fmcollage album month 3 art",
    )
    async def fmcollage(
        ctx,
        kind: str = "album",
        period: str = "month",
        size: int = 3,
        layout: str = "labelled",
    ):
        from lastfm.lastfm_features import PERIODS, objects

        user = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        window = chart_period(period)
        kind = kind.casefold().removesuffix("s")
        layout = layout.casefold()
        if (
            kind not in {"album", "artist"}
            or window not in PERIODS
            or size not in {2, 3}
            or layout not in {"art", "labelled"}
        ):
            raise LastFmError(
                "Choose album or artist, a chart period, size 2 or 3, and labelled or art."
            )
        method, key = (
            ("user.getTopAlbums", "topalbums")
            if kind == "album"
            else ("user.getTopArtists", "topartists")
        )
        response = await service.request(
            method, user=user, period=window, limit=size**2
        )
        items = objects(response.get(key, {}).get(kind))[: size**2]
        if not items:
            raise LastFmError("No entries in that chart.")
        covers = []
        for offset in range(0, len(items), 3):
            covers.extend(
                await asyncio.gather(
                    *(
                        collage_cover(service.artwork_colours, item.get("image"))
                        for item in items[offset : offset + 3]
                    )
                )
            )
        accent = service.embed_colour(service.settings(ctx.author.id))
        output, missing = await asyncio.to_thread(
            chart_image,
            covers,
            size,
            f"#{accent:06x}",
            labelled=layout == "labelled",
            with_status=True,
        )
        embed = card(f"Top {kind}s · {window}", colour=accent)
        embed.set_image(url="attachment://collage.png")
        if missing:
            embed.set_footer(
                text=f"Artwork unavailable for {missing} of {len(items)} entries."
            )
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed, file=discord.File(output, filename="collage.png"))
