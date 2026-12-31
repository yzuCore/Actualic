import asyncio
from collections import Counter

import discord
from discord import app_commands
from datetime import datetime, timedelta, timezone
import re
from urllib.parse import quote

from core.application_emojis import prefix
from community.slurs import has_slur
from core.command_input import matching_choices
from core.command_ui import BriefUsageError, artwork_card, avatar_url, card, field, safe
from database.storage import get_record, update_record
from lastfm.listening import name_key
from lastfm.lastfm_client import LastFmError
from lastfm.profile_cards import (
    artist_art,
    chart_period,
    report_start,
    readable_count,
    music_links,
    number,
    clean_summary,
    choose_art,
    glyph,
    link_text,
    track_cover,
    time_label,
    collage_cover,
    chart_image,
    MusicDetailView,
    optional_data,
    PERIOD_PAGES,
    period_scrobbles,
    optional_period,
)
from lastfm.history_commands import register_history
from lastfm.wrapped_card import cover_strip, receipt


async def own_names(service, user_id):
    if getattr(service, "index", None) is None:
        return [], []
    return await asyncio.to_thread(service.index.recent_names, user_id)


def register_artist(register, service):
    async def suggest(interaction, current):
        return matching_choices((await own_names(service, interaction.user.id))[0], current)

    @register(
        "artist", "Explore an artist, your scrobbles and their top releases.",
        aliases=("fmartist",), slash=True, slash_name="fmartist",
    )
    @app_commands.describe(artist="An artist's name. Leave it empty for what you're playing")
    @app_commands.autocomplete(artist=suggest)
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
            raise LastFmError("Last.fm doesn't know that artist. Check the spelling.")
        personal = number(stats.get("userplaycount"))
        if personal:
            (cover, colour), profile = await asyncio.gather(
                artist_art(service, name, info.get("image")),
                optional_data(service, "user.getInfo", user=username),
            )
        else:
            cover, colour = await artist_art(service, name, info.get("image"))
            profile = {}
        selected_colour = service.embed_colour(service.settings(ctx.author.id), colour)
        bio = clean_summary((info.get("bio") or {}).get("summary"))
        embed = artwork_card(
            glyph("lastfm_top") + safe(name, 180),
            bio or None,
            selected_colour,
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


def register_album(register, service):
    async def suggest(interaction, current):
        albums = (await own_names(service, interaction.user.id))[1]
        return matching_choices([f"{artist} | {album}" for artist, album in albums], current)

    @register(
        "fmalbum",
        "Look up an album with artist | album, or use your latest album.",
        aliases=("album",), slash=True,
    )
    @app_commands.describe(query="artist | album. Leave it empty for your latest album")
    @app_commands.autocomplete(query=suggest)
    async def fmalbum(ctx, *, query: str = None):
        from lastfm.account_views import objects, text_value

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
            raise LastFmError("Type the artist, then `|`, then the album.")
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
            raise LastFmError("Last.fm doesn't know that album. Check the spelling.")
        artist = text_value(album.get("artist"), artist)
        now = datetime.now(timezone.utc)
        start = now - timedelta(days=30)
        (cover, colour), profile, recent = await asyncio.gather(
            choose_art(service, album.get("image"), name, artist),
            optional_data(service, "user.getInfo", user=username),
            optional_period(service, username, start, now, pages=2),
        )
        description = clean_summary((album.get("wiki") or {}).get("summary"))
        selected_colour = service.embed_colour(service.settings(ctx.author.id), colour)
        embed = artwork_card(
            glyph("lastfm_scrobble") + safe(name, 180),
            f"Album by **{safe(artist,160)}**"
            + ("\n\n" + description if description else ""),
            selected_colour,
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
            field(embed, "Listen on", music_links(artist, name), inline=False)
            await asyncio.wait_for(ctx.send(embed=embed, view=view), timeout=10)


def register_report(register, service):
    @register(
        "fmreport",
        "Show your Last.fm scrobbles for day, week, month, year or lifetime.",
        slash=True,
    )
    @app_commands.describe(period="How far back to look. A week if you leave it empty")
    @app_commands.choices(period=[
        app_commands.Choice(name=name, value=value)
        for name, value in (("Today", "day"), ("Last 7 days", "week"), ("This month", "month"),
                            ("This year", "year"), ("Lifetime", "lifetime"))
    ])
    async def fmreport(ctx, period: str = "week"):
        username = service.account(ctx.author.id)
        generation = service.generation(ctx.author.id)
        now = datetime.now(timezone.utc)
        period = period.casefold()
        start = report_start(now, period)
        rows, total = await period_scrobbles(
            service, username, start, now, pages=PERIOD_PAGES if start else 1
        )
        label = (
            "Lifetime"
            if start is None
            else f"<t:{int(start.timestamp())}:d> to <t:{int(now.timestamp())}:d>"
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
                    "Daily average",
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
            from lastfm.account_views import objects

            for (category, _), response in zip(charts, top_sections):
                key = category.lower()
                entries = objects(response.get("top" + key, {}).get(key[:-1]))
                values = [
                    f"{safe(entry.get('name'),100)} · {readable_count(entry.get('playcount'))}"
                    for entry in entries[:3]
                ]
                if values:
                    field(
                        embed, f"Top {key}", "\n".join(values), inline=False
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
                "Recent days",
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
                    f"{time_label(seconds)} across {measured:,} plays of your top tracks",
                    inline=False,
                )
            if total is None or len(rows) < total:
                embed.set_footer(text=f"Based on your latest {len(rows):,} scrobbles")
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)


def register_compare(register, service):
    @register("fmcompare", "Compare music taste with a public Last.fm username or an opted-in Discord member.")
    async def fmcompare(ctx, username: str, period: str = "month"):
        from lastfm.lastfm_features import PERIODS
        from lastfm.account_views import objects, username_value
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
                raise LastFmError("That member hasn't turned on comparisons. They can with `.fmshare on`.")
            other = service.account(target)
            if privacy["compare"] != other.casefold():
                raise LastFmError("That member has changed Last.fm account. They need to run `.fmshare on` again.")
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

            ranks = [{key: 25 - position for position, key in enumerate(chart)}
                     for chart in (a, b)]
            compatibility = sum(min(ranks[0][key], ranks[1][key]) for key in shared)
            compatibility /= sum(max(ranks[0].get(key, 0), ranks[1].get(key, 0)) for key in union)
            cells = round(10 * compatibility)
            summary = (
                f"**{compatibility:.0%} compatibility**  `{'▰' * cells}{'▱' * (10 - cells)}`"
                f"\n-# {len(shared)} shared artist{'s' * (len(shared) != 1)}"
            )
            if not shared:
                summary += "\nNo shared artists in your top 25."
        period_label = {"7day": "Past week", "1month": "Past month", "3month": "Past 3 months",
                        "6month": "Past 6 months", "12month": "Past year", "overall": "Lifetime"}[window]
        embed = card(
            f"{safe(current,65)} × {safe(other,65)}",
            f"-# {period_label}\n\n{summary}",
            colour=service.embed_colour(service.settings(ctx.author.id)),
        )

        for label, chart, keys in (
            ("Shared artists", a, shared),
            (f"Only in {safe(current,40)}’s chart", a, a.keys() - b.keys()),
            (f"Only in {safe(other,40)}’s chart", b, b.keys() - a.keys()),
        ):
            names = [safe(chart[k], 60) for k in chart if k in keys][:5]
            if names:
                label = prefix("lastfm_scrobble", label) if chart is a and keys is shared else label
                field(embed, label, " · ".join(names), inline=keys is not shared)

        service.require_generation(ctx.author.id, generation)
        if target is not None:
            privacy = await asyncio.to_thread(get_record, path, target)
            if (privacy or {}).get("compare") != other.casefold() or ctx.guild.get_member(target) is None:
                raise LastFmError("That member has turned comparisons off.")
            service.require_generation(target, target_generation)
            service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)


def register_collage(register, service):
    @register(
        "fmcollage",
        "Make an album or artist artwork grid. Example: .fmcollage album month 3 art",
    )
    async def fmcollage(
        ctx,
        kind: str = "album",
        period: str = "month",
        size: int = 3,
        layout: str = "labelled",
    ):
        from lastfm.lastfm_features import PERIODS
        from lastfm.account_views import objects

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
        async def cover_of(item):
            cover = await collage_cover(service.artwork_colours, item.get("image"))
            if cover is None and kind == "artist":
                picture, _ = await artist_art(service, str(item.get("name") or ""), [])
                cover = await service.artwork_colours.download(picture) if picture else None
            return cover

        covers = []
        for offset in range(0, len(items), 3):
            covers.extend(
                await asyncio.gather(
                    *(
                        cover_of(item)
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


BIO_LIMIT = 190
A_LINK = re.compile(r"https?:|www\.|discord(?:app)?\s*\.\s*(?:gg|com)|\b[\w-]+\.(?:com|net|org|gg|io|me|tv|xyz|link)\b", re.I)


def clean_bio(text):
    text = " ".join(text.split())
    if len(text) > BIO_LIMIT:
        raise BriefUsageError(f"Keep your bio to {BIO_LIMIT} characters. That one has {len(text)}.")
    if A_LINK.search(text):
        raise BriefUsageError("A bio can't have links in it.")
    if has_slur(text):
        raise BriefUsageError("I can't use that as a bio.")
    return text


async def set_bio(ctx, service, text):
    text = "" if text.casefold() in {"off", "remove", "clear"} else clean_bio(text)

    def change(current):
        current = dict(current or {})
        current.pop("fm_bio", None)
        return {**current, **({"fm_bio": text} if text else {})} or None
    await asyncio.to_thread(update_record, service.root / "passport.json", ctx.author.id, change)
    await ctx.send(f"✅ Your bio is saved. See it with `{ctx.clean_prefix}fmprofile`." if text else "✅ Your bio is gone.")


def top_lines(entries, *, artist=False):
    from lastfm.account_views import text_value

    lines = []
    for place, item in enumerate(entries[:5], 1):
        line = f"`{place}` **{safe(text_value(item.get('name'), 'Unknown'), 32)}** · {readable_count(item.get('playcount'))}"
        lines.append(line + (f"\n-# {safe(text_value(item.get('artist'), 'Unknown'), 36)}" if artist else ""))
    return "\n".join(lines)


def listening_summary(user, now):
    total, registered = number(user.get("playcount")) or 0, user.get("registered")
    joined = number(registered.get("unixtime")) if isinstance(registered, dict) else None
    lines = [f"**{total:,}** scrobbles"]
    if joined and joined <= now:
        lines[0] += f" since <t:{joined}:D>"
        lines.append(f"**{total / max(1, (now - joined) / 86400):,.1f}** a day")
    found = [(number(user.get(f"{kind}_count")), kind) for kind in ("artist", "album", "track")]
    lines.append(" · ".join(f"**{count:,}** {kind}{'s' * (count != 1)}" for count, kind in found if count))
    return "\n".join(line for line in lines if line)


def register_profile(register, service):
    @register("fmprofile", "See your Last.fm profile: totals, top artists and songs, and loved songs.",
              aliases=("fmp", "lastfmprofile"))
    async def fmprofile(ctx, *, bio: str = None):
        from lastfm.account_views import objects, text_value

        if bio:
            words = re.sub(r"^bio\b\s*", "", bio.strip(), flags=re.I)
            if getattr(ctx, "interaction", None) is None and words == bio.strip() or not words:
                raise BriefUsageError(f"This shows your own profile. To add a bio, use `{ctx.clean_prefix}fmprofile bio [text]`.")
            await set_bio(ctx, service, words)
            return
        username, generation = service.account(ctx.author.id), service.generation(ctx.author.id)
        body, artists, tracks, albums, loved, saved = await asyncio.gather(
            service.request("user.getInfo", user=username),
            *(optional_data(service, f"user.getTop{kind}", user=username, period="overall", limit=5)
              for kind in ("Artists", "Tracks", "Albums")),
            optional_data(service, "user.getLovedTracks", user=username, limit=5),
            asyncio.to_thread(get_record, service.root / "passport.json", ctx.author.id))
        user = body.get("user") or {}
        records = objects((albums.get("topalbums") or {}).get("album"))[:5]
        (picture, colour), covers = await asyncio.gather(
            choose_art(service, user.get("image")),
            asyncio.gather(*(collage_cover(service.artwork_colours, item.get("image")) for item in records)))
        if colour is None and records:
            _, colour = await choose_art(service, records[0].get("image"))
        bio = (saved or {}).get("fm_bio")
        summary = listening_summary(user, int(datetime.now(timezone.utc).timestamp()))
        embed = artwork_card(glyph("lastfm_brand") + safe(username, 60), (f"*{safe(bio, 400)}*\n\n" if bio else "") + summary,
                             service.embed_colour(service.settings(ctx.author.id), colour))
        embed.url = "https://www.last.fm/user/" + quote(username, safe="")
        embed.set_author(name=safe(ctx.author.display_name, 80), icon_url=avatar_url(ctx.author))
        embed.set_thumbnail(url=picture or avatar_url(ctx.author))
        if lines := top_lines(objects((artists.get("topartists") or {}).get("artist"))):
            field(embed, glyph("lastfm_top") + "Top artists", lines)
        if lines := top_lines(objects((tracks.get("toptracks") or {}).get("track")), artist=True):
            field(embed, glyph("lastfm_scrobble") + "Most played songs", lines)
        section = loved.get("lovedtracks") or {}
        if hearts := objects(section.get("track"))[:5]:
            count = number((section.get("@attr") or {}).get("total"))
            names = [(text_value(item.get("name"), "Unknown"), text_value(item.get("artist"), "Unknown")) for item in hearts]
            field(embed, glyph("lastfm_loved") + "Loved songs" + (f" · {count:,}" if count else ""),
                  "\n".join(f"**{safe(song, 60)}** by {safe(artist, 50)}" for song, artist in names), inline=False)
        strip = await asyncio.to_thread(cover_strip, [data for data in covers if data])
        files = [discord.File(strip, "albums.png")] if strip else []
        if strip:
            embed.set_image(url="attachment://albums.png")
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed, files=files)


YEARS_BACK = 10


def days_like(now, first):
    for year in range(now.year - 1, max(first, now.year - YEARS_BACK) - 1, -1):
        try:
            start = now.replace(year=year, hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            continue
        yield start, (start + timedelta(days=1)).astimezone(timezone.utc) - timedelta(seconds=1)


def day_text(rows, total):
    songs, artists = Counter((artist, song) for _, artist, _, song in rows), Counter(row[1] for row in rows)
    (artist, song), plays = songs.most_common(1)[0]
    count = max(total or 0, len(rows))
    text = f"**{count:,}** play{'s' * (count != 1)} · **{len(artists):,}** artist{'s' * (len(artists) != 1)}\n"
    if plays == 1:
        latest = rows[0]
        return text + f"You ended the day with **{safe(latest[3], 80)}** by {safe(latest[1], 60)}"
    text += f"Most played: **{safe(song, 80)}** by {safe(artist, 60)}, {plays:,} times"
    name, most = artists.most_common(1)[0]
    return text + (f"\nTop artist: **{safe(name, 60)}**, {most:,} plays" if name != artist and most > plays else "")


def register_memories(register, service):
    @register("onthisday", "See what you were listening to on this date in earlier years.",
              aliases=("fmonthisday", "otd"))
    async def onthisday(ctx):
        from community.listening_card import local

        username, generation = service.account(ctx.author.id), service.generation(ctx.author.id)
        stats = getattr(getattr(service, "bot", None), "stats_fm", None)
        zone = await stats.zone(ctx.author.id) if stats is not None else None
        now = datetime.now(local(zone))
        registered = ((await service.request("user.getInfo", user=username)).get("user") or {}).get("registered")
        joined = number(registered.get("unixtime")) if isinstance(registered, dict) else None
        first = datetime.fromtimestamp(joined, timezone.utc).year if joined else now.year - YEARS_BACK
        days = list(days_like(now, first))
        found = await asyncio.gather(*(optional_period(service, username, start, end, pages=1) for start, end in days))
        played = [(start, rows, total) for (start, _), (rows, total) in zip(days, found) if rows]
        date = f"{now.day} {now:%B}"
        if not played:
            failed = days and all(total is None for _, total in found)
            raise LastFmError("Last.fm didn't answer. Try again in a moment." if failed else
                              f"Nothing from {date} in earlier years. Come back tomorrow.")
        _, rows, _ = played[0]
        (artist, album, song), _ = Counter(row[1:] for row in rows).most_common(1)[0]
        cover, colour = await track_cover(service, artist, song, album, [])
        embed = artwork_card(f"📅 {date}, over the years", None, service.embed_colour(service.settings(ctx.author.id), colour))
        for start, rows, total in played:
            ago = now.year - start.year
            field(embed, f"{start.year} · {ago} year{'s' * (ago != 1)} ago", day_text(rows, total), inline=False)
        if cover:
            embed.set_thumbnail(url=cover)
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)


def register_receipt(register, service):
    @register("receipt", "Print your top songs as a receipt.", aliases=("fmreceipt",))
    async def receipt_command(ctx, period: str = "month"):
        from lastfm.account_views import objects, text_value
        from lastfm.lastfm_features import PERIOD_LABELS

        window = chart_period(period)
        if window not in PERIOD_LABELS:
            raise LastFmError("Choose week, month, quarter, 6months, year or lifetime.")
        username, generation = service.account(ctx.author.id), service.generation(ctx.author.id)
        body = await service.request("user.getTopTracks", user=username, period=window, limit=10)
        entries = objects((body.get("toptracks") or {}).get("track"))[:10]
        items = [(text_value(item.get("name"), "Unknown"), text_value(item.get("artist"), "Unknown"),
                  number(item.get("playcount")) or 0) for item in entries]
        if not items:
            raise LastFmError("Nothing played in that time. Try a longer period.")
        now = datetime.now(timezone.utc)
        days = {"7day": 7, "1month": 30, "3month": 90, "6month": 180, "12month": 365}.get(window)
        if days:
            recent = await optional_data(service, "user.getRecentTracks", user=username, limit=1,
                                         **{"from": int((now - timedelta(days=days)).timestamp())})
            total = number(((recent.get("recenttracks") or {}).get("@attr") or {}).get("total"))
        else:
            total = number(((await optional_data(service, "user.getInfo", user=username)).get("user") or {}).get("playcount"))
        if total is not None and total < sum(item[2] for item in items):
            total = None
        picture, unprinted = await asyncio.to_thread(receipt, items, PERIOD_LABELS[window], username, total, now)
        cover = objects(entries[0].get("image"))
        _, colour = await track_cover(service, items[0][1], items[0][0], None, cover)
        embed = artwork_card(None, "\n".join(f"-# Song {place:02}: **{link_text(items[place - 1][0], 80)}** by "
                                             f"{link_text(items[place - 1][1], 60)}" for place in unprinted) or None,
                             service.embed_colour(service.settings(ctx.author.id), colour))
        embed.set_image(url="attachment://receipt.png")
        service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed, file=discord.File(picture, "receipt.png"))


def register_profiles(register, service):
    register_profile(register, service)
    register_memories(register, service)
    register_receipt(register, service)
    register_history(register, service)
    register_artist(register, service)
    register_album(register, service)
    register_report(register, service)
    register_compare(register, service)
    register_collage(register, service)
