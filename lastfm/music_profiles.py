"""Public music stats built on Actualic's existing Last.fm client."""

import asyncio
from collections import Counter

import discord
from discord import app_commands
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from core.application_emojis import prefix
from core.command_input import matching_choices
from core.command_ui import card, field, safe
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


async def own_names(service, user_id):
    """What someone played lately, from their own index. Nothing unless they've joined it."""
    if getattr(service, "index", None) is None:
        return [], []
    return await asyncio.to_thread(service.index.recent_names, user_id)


def register_artist(register, service):
    """One artist's card."""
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


def register_album(register, service):
    """One album's card."""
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
            field(embed, "Listen on", music_links(artist, name), inline=False)
            await asyncio.wait_for(ctx.send(embed=embed, view=view), timeout=10)


def register_report(register, service):
    """The listening report."""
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


def register_compare(register, service):
    """Compare two members' listening."""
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
                raise LastFmError("That member hasn't turned on comparisons. They can with `?fmshare on`.")
            other = service.account(target)
            if privacy["compare"] != other.casefold():
                raise LastFmError("That member has changed Last.fm account. They need to run `?fmshare on` again.")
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
                raise LastFmError("That member has turned comparisons off.")
            service.require_generation(target, target_generation)
            service.require_generation(ctx.author.id, generation)
        await ctx.send(embed=embed)


def register_collage(register, service):
    """The album cover collage."""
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


def register_profiles(register, service):
    register_history(register, service)
    register_artist(register, service)
    register_album(register, service)
    register_report(register, service)
    register_compare(register, service)
    register_collage(register, service)
