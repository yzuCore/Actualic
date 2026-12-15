"""Private, opt-in recap assembled from the verified listening index."""

import asyncio
from io import BytesIO

import discord
from datetime import datetime, timedelta, timezone

from core.command_ui import OwnedView, card, field, safe
from database.storage import _connection
from lastfm.lastfm_client import LastFmError
from lastfm.listening import display_names, prepare
from lastfm.profile_cards import art_urls, optional_data, report_start


def summarize(root, member, start, end):
    with _connection(root) as db:
        prepare(db)
        db.execute("BEGIN")
        row = db.execute(
            """SELECT p.generation,p.partial,p.refreshed FROM fm_participants p
            JOIN fm_reconciled r ON p.member=r.member AND p.generation=r.generation
            WHERE p.member=?""",
            (str(member),),
        ).fetchone()
        if not row:
            return None
        args = (str(member), start, end)
        base = " FROM fm_listens WHERE member=? AND stamp BETWEEN ? AND ?"
        charts = []
        for names in ("artist", "artist,album", "artist,track"):
            condition = " AND album<>''" if names.endswith("album") else ""
            charts.append(
                db.execute(
                    f"SELECT {names},sum(copies){base}{condition} GROUP BY {names} "
                    "ORDER BY sum(copies) DESC,1,2 LIMIT 3",
                    args,
                ).fetchall()
            )
        daily = db.execute(
            f"SELECT stamp/86400,sum(copies){base} GROUP BY stamp/86400 ORDER BY sum(copies) DESC,1 LIMIT 1",
            args,
        ).fetchone()
        total = db.execute(f"SELECT coalesce(sum(copies),0){base}", args).fetchone()[0]
        discoveries = [
            artist
            for artist, _ in charts[0]
            if db.execute(
                "SELECT min(stamp) FROM fm_listens WHERE member=? AND artist=?",
                (str(member), artist),
            ).fetchone()[0]
            >= start
        ]
        width = max(1, (end - start + 7) // 7)
        buckets = db.execute(
            f"SELECT (stamp-?)/?,sum(copies){base} GROUP BY 1 ORDER BY 1",
            (start, width, *args),
        ).fetchall()
        return row, charts, daily, total, discoveries, buckets


PERIODS = {
    "week": "week", "weekly": "week", "month": "month", "monthly": "month",
    "year": "year", "yearly": "year", "all": "all", "alltime": "all",
    "all-time": "all", "lifetime": "all", "overall": "all",
}
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
TOP = 10


def timeline_keys(period, start, end):
    """Every bucket in the period, so quiet days still show as gaps."""
    first = datetime.fromtimestamp(start, timezone.utc)
    last = datetime.fromtimestamp(end, timezone.utc)
    if period in ("week", "month"):
        days = (last.date() - first.date()).days + 1
        dates = [first.date() + timedelta(days=offset) for offset in range(days)]
        label = (lambda day: day.strftime("%a")) if period == "week" else (lambda day: str(day.day))
        return "%Y-%m-%d", [(day.isoformat(), label(day)) for day in dates]
    if period == "year":
        return "%Y-%m", [(f"{first.year}-{month:02d}", MONTHS[month - 1]) for month in range(1, last.month + 1)]
    years = range(max(first.year, last.year - 19), last.year + 1)
    return "%Y", [(str(year), str(year)) for year in years]


def recap(root, member, start, end, period):
    """Everything Wrapped shows, read in one snapshot of the verified index."""
    member = str(member)
    with _connection(root) as db:
        prepare(db)
        db.execute("BEGIN")
        row = db.execute(
            """SELECT p.generation,p.partial,p.refreshed FROM fm_participants p
            JOIN fm_reconciled r ON p.member=r.member AND p.generation=r.generation
            WHERE p.member=?""",
            (member,),
        ).fetchone()
        if not row:
            return None
        if period == "all":
            start = db.execute(
                "SELECT coalesce(min(stamp),?) FROM fm_listens WHERE member=?", (end, member)
            ).fetchone()[0]
        args = (member, start, end)
        where = " FROM fm_listens WHERE member=? AND stamp BETWEEN ? AND ?"
        total = db.execute(f"SELECT coalesce(sum(copies),0){where}", args).fetchone()[0]
        unique = dict(zip(("artists", "albums", "tracks"), db.execute(
            "SELECT count(DISTINCT artist),"
            " count(DISTINCT CASE WHEN album<>'' THEN artist||char(31)||album END),"
            f" count(DISTINCT artist||char(31)||track){where}",
            args,
        ).fetchone()))
        tops = {}
        for kind, columns, condition in (
            ("artists", "artist", ""), ("albums", "artist,album", " AND album<>''"),
            ("tracks", "artist,track", ""),
        ):
            tops[kind] = db.execute(
                f"SELECT {columns},sum(copies){where}{condition} GROUP BY {columns} "
                f"ORDER BY sum(copies) DESC,{columns} LIMIT {TOP}",
                args,
            ).fetchall()
        artists = display_names(db, member, "artist", [
            item[0] for rows in tops.values() for item in rows
        ])
        albums = display_names(db, member, "album", [item[1] for item in tops["albums"]])
        tracks = display_names(db, member, "track", [item[1] for item in tops["tracks"]])
        tops = {
            "artists": [(artists[a], plays) for a, plays in tops["artists"]],
            "albums": [(artists[a], albums[b], plays) for a, b, plays in tops["albums"]],
            "tracks": [(artists[a], tracks[b], plays) for a, b, plays in tops["tracks"]],
        }
        fmt, keys = timeline_keys(period, start, end)
        counts = dict(db.execute(
            f"SELECT strftime('{fmt}',stamp,'unixepoch'),sum(copies){where} GROUP BY 1", args
        ).fetchall())
        weekdays, hours = [0] * 7, [0] * 24
        for day, plays in db.execute(
            f"SELECT CAST(strftime('%w',stamp,'unixepoch') AS INTEGER),sum(copies){where} GROUP BY 1", args
        ):
            weekdays[(day + 6) % 7] = plays  # Monday first.
        for hour, plays in db.execute(
            f"SELECT CAST(strftime('%H',stamp,'unixepoch') AS INTEGER),sum(copies){where} GROUP BY 1", args
        ):
            hours[hour] = plays
        busiest = db.execute(
            f"SELECT stamp/86400,sum(copies){where} GROUP BY 1 ORDER BY 2 DESC,1 LIMIT 1", args
        ).fetchone()
        discoveries = None
        if period != "all" and not row[1]:
            # First listens anywhere in a complete history, so "new" really means new.
            firsts = " FROM fm_listens WHERE member=? GROUP BY {} HAVING min(stamp) BETWEEN ? AND ?"
            new_artists = db.execute(
                "SELECT artist,sum(copies)" + firsts.format("artist") + " ORDER BY 2 DESC,1", args
            ).fetchall()
            discoveries = {
                "artists": len(new_artists),
                "tracks": db.execute(
                    "SELECT count(*) FROM (SELECT 1" + firsts.format("artist,track") + ")", args
                ).fetchone()[0],
                "plays": sum(plays for _, plays in new_artists),
                "top": [
                    (display_names(db, member, "artist", [a])[a], plays)
                    for a, plays in new_artists[:5]
                ],
            }
    days = max(1, -(-(end - start) // 86400))  # Whole or part days covered.
    return {
        "generation": row[0], "partial": bool(row[1]), "refreshed": row[2],
        "start": start, "end": end, "period": period, "total": total, "unique": unique,
        "top": tops, "weekdays": weekdays, "hours": hours, "busiest": busiest,
        "timeline": [(label, counts.get(key, 0)) for key, label in keys],
        "daily_average": total / days, "discoveries": discoveries,
    }


def period_label(data):
    start = datetime.fromtimestamp(data["start"], timezone.utc)
    end = datetime.fromtimestamp(data["end"], timezone.utc)
    if data["period"] == "all":
        return f"All time · since {start:%B %Y}"
    return f"{data['period'].title()} · {start.day} {start:%b %Y} to {end.day} {end:%b %Y} · UTC"


def ranked(items, total):
    lines = []
    for rank, item in enumerate(items, 1):
        *names, plays = item
        name = " · ".join(safe(part, 90) for part in names)
        share = f" · {plays / total:.0%}" if total else ""
        lines.append(f"`{rank:>2}.` **{name}** · {plays:,} plays{share}")
    return "\n".join(lines) or "Nothing indexed for this period yet."


PAGES = (
    ("overview", "Overview", "Totals, timeline and top albums"),
    ("artists", "Top artists", "Your ten most played artists"),
    ("albums", "Top albums", "Your ten most played albums"),
    ("tracks", "Top tracks", "Your ten most played tracks"),
    ("patterns", "Listening patterns", "Weekdays and hours"),
    ("discoveries", "Discoveries", "Artists you heard for the first time"),
)


class WrappedView(OwnedView):
    """Page selector for a private Wrapped recap. Rechecks participation on every press."""

    def __init__(self, ctx, service, data, colour, covers, generation, artwork_colour=None):
        super().__init__(ctx)
        self.service, self.data, self.colour, self.covers = service, data, colour, covers
        self.generation, self.artwork_colour = generation, artwork_colour
        self.images = {}
        self.lock = asyncio.Lock()
        pages = [page for page in PAGES if page[0] != "discoveries" or data["period"] != "all"]
        self.picker = discord.ui.Select(
            placeholder="Choose a page",
            options=[
                discord.SelectOption(label=label, value=value, description=text, default=value == "overview")
                for value, label, text in pages
            ],
        )
        self.picker.callback = self.choose
        self.add_item(self.picker)

    async def image(self, page):
        from lastfm import wrapped_card

        if page not in self.images:
            if page == "overview":
                self.images[page] = await asyncio.to_thread(
                    wrapped_card.overview, {**self.data, "label": period_label(self.data)}, self.colour, self.covers
                )
            else:
                self.images[page] = await asyncio.to_thread(
                    wrapped_card.patterns, {**self.data, "label": period_label(self.data)}, self.colour
                )
        self.images[page].seek(0)
        return discord.File(BytesIO(self.images[page].read()), filename=f"wrapped-{page}.png")

    def embed(self, page):
        data, user = self.data, self.ctx.author.id
        title = f"Actualic Wrapped · {'All time' if data['period'] == 'all' else data['period'].title()}"
        when = (
            f"Since <t:{data['start']}:D>" if data["period"] == "all"
            else f"<t:{data['start']}:d> to <t:{data['end']}:d> · UTC"
        )
        embed = card(title, when, colour=self.service.embed_colour(self.service.settings(user), self.artwork_colour))
        embed.timestamp = None
        total = data["total"]
        if page == "overview":
            for name, key in (("Top artist", "artists"), ("Top album", "albums"), ("Top track", "tracks")):
                if data["top"][key]:
                    *names, plays = data["top"][key][0]
                    field(embed, name, f"{' · '.join(safe(n, 100) for n in names)}\n{plays:,} plays")
            if data["busiest"]:
                day = datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(days=data["busiest"][0])
                field(embed, "Busiest day", f"{day:%d %b %Y} · {data['busiest'][1]:,} plays")
            field(embed, "Daily average", f"{data['daily_average']:,.1f} plays")
            embed.set_image(url="attachment://wrapped-overview.png")
        elif page in ("artists", "albums", "tracks"):
            embed.description += "\n\n" + ranked(data["top"][page], total)
        elif page == "patterns":
            weekday = max(range(7), key=data["weekdays"].__getitem__)
            hour = max(range(24), key=data["hours"].__getitem__)
            if total:
                from lastfm.wrapped_card import WEEKDAYS

                field(embed, "Favourite day", WEEKDAYS[weekday])
                field(embed, "Favourite hour", f"{hour:02d}:00 to {(hour + 1) % 24:02d}:00 UTC")
            embed.set_image(url="attachment://wrapped-patterns.png")
        else:
            found = data["discoveries"]
            if found is None:
                embed.description += "\n\nDiscoveries appear once your history import is complete, so new really means new."
            else:
                share = f" · {found['plays'] / total:.0%} of your listening" if total else ""
                embed.description += (
                    f"\n\n**{found['artists']:,}** new artists · **{found['tracks']:,}** new tracks{share}\n\n"
                    + ranked(found["top"], total)
                )
        footer = "Indexed listening only"
        if data["partial"]:
            footer += " · History import incomplete"
        if data["refreshed"]:
            footer += " · Last checked " + datetime.fromtimestamp(data["refreshed"], timezone.utc).strftime("%d %b %H:%M UTC")
        embed.set_footer(text=footer)
        return embed

    async def page(self, page):
        files = [await self.image(page)] if page in ("overview", "patterns") else []
        return self.embed(page), files

    async def still_valid(self):
        self.service.require_generation(self.ctx.author.id, self.generation)
        participant = await asyncio.to_thread(self.service.index.read_participant, self.ctx.author.id)
        if not participant or participant[4] != self.data["generation"]:
            raise LastFmError("Your listening history settings changed while this was open. Run `?wrapped` again.")

    async def choose(self, interaction):
        page = self.picker.values[0]
        async with self.lock:
            try:
                await self.still_valid()
            except LastFmError as error:
                self.stop()
                await interaction.response.send_message(str(error), ephemeral=True)
                return
            for option in self.picker.options:
                option.default = option.value == page
            embed, files = await self.page(page)
            await interaction.response.edit_message(embed=embed, attachments=files, view=self)


async def album_covers(service, albums, *, timeout=6):
    """Artwork for up to four top albums, best effort and bounded in time."""

    async def cover(artist, album):
        info = await optional_data(service, "album.getInfo", artist=artist, album=album, autocorrect=1)
        urls = art_urls((info.get("album") or {}).get("image"))
        if not urls:
            return None, None
        data = await service.artwork_colours.download(urls[0])
        return (urls[0], data) if data else (None, None)

    try:
        found = await asyncio.wait_for(
            asyncio.gather(*(cover(artist, album) for artist, album, _ in albums[:4])), timeout
        )
    except TimeoutError:
        return None, []
    found = [item for item in found if item[1]]
    return (found[0][0] if found else None), [data for _, data in found]


def register_wrapped(register, service):
    @register("wrapped", "Get a private Last.fm recap for a week, month, year or all time.")
    async def wrapped(ctx, period: str = "week"):
        period = PERIODS.get(period.casefold())
        if period is None:
            raise LastFmError("Choose week, month, year or all.")
        user = ctx.author.id
        service.account(user)
        generation = service.generation(user)
        now = datetime.now(timezone.utc)
        start = report_start(now, period)
        data = await asyncio.to_thread(
            recap, service.root, user, int(start.timestamp()) if start else 0, int(now.timestamp()), period,
        )
        if data is None:
            raise LastFmError(
                f"Opt in with `{ctx.clean_prefix}fmindex on` and wait for your first completed sync."
            )
        cover_url, covers = await album_covers(service, data["top"]["albums"])
        artwork_colour = await service.artwork_colours.get(cover_url) if cover_url else None
        colour = service.embed_colour(service.settings(user), artwork_colour)
        view = WrappedView(ctx, service, data, colour, covers, generation, artwork_colour)
        embed, files = await view.page("overview")
        # Synchronise with opt-out/unlink before handing the card to Discord.
        async with service.write_lock:
            try:
                await view.still_valid()
            except LastFmError:
                view.stop()
                raise
            try:
                view.message = await asyncio.wait_for(
                    ctx.author.send(
                        embed=embed, files=files, view=view,
                        allowed_mentions=discord.AllowedMentions.none(),
                    ),
                    timeout=8,
                )
            except (discord.Forbidden, TimeoutError):
                view.stop()
                raise LastFmError("Allow DMs to receive your recap.") from None
        await ctx.send("Sent your Wrapped recap by DM.")
