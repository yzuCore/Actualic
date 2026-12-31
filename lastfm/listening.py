import asyncio
from collections import Counter
import time
import re
import unicodedata
from urllib.parse import quote
from uuid import uuid4

import discord

from core.command_ui import artwork_card, safe
from database.storage import _connection
from lastfm.lastfm_client import LastFmError
from lastfm.artwork import MUSIC_HOSTS, placeholder_artwork, trusted_artwork
from lastfm.profile_cards import artist_art, genres_of, sharper_cover
from lastfm.sync_checkpoints import (
    PAGE_SIZES, UNIT, SyncCheckpoints, lane_position, prepare_cursors, request_page,
)

MAX_PAGES = 4
PAGE_SIZE = UNIT
FRESH_SECONDS = 86400


def name_key(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fm_participants(
        member TEXT PRIMARY KEY, username TEXT UNIQUE NOT NULL,
        through INTEGER NOT NULL DEFAULT 0, refreshed INTEGER NOT NULL DEFAULT 0,
        partial INTEGER NOT NULL DEFAULT 1,generation TEXT NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS fm_listens(
        member TEXT NOT NULL, stamp INTEGER NOT NULL, artist TEXT NOT NULL,
        track TEXT NOT NULL, album TEXT NOT NULL, copies INTEGER NOT NULL,
        PRIMARY KEY(member,stamp,artist,track,album)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS fm_artist ON fm_listens(artist,member)")
    prepare_cursors(db)


def clear_index(db, user_id):
    from lastfm.crowns import forget_member

    forget_member(db, user_id)
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='fm_whosong'").fetchone():
        db.execute("DELETE FROM fm_whosong WHERE member=?", (str(user_id),))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='fm_milestone_members'").fetchone():
        for table in ("fm_milestone_members", "fm_milestone_marks", "fm_milestone_seen",
                      "fm_milestone_outbox", "fm_milestone_backoff"):
            if db.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                db.execute(f"DELETE FROM {table} WHERE member=?", (str(user_id),))
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='fm_participants'"
    ).fetchone():
        db.execute("DELETE FROM fm_listens WHERE member=?", (str(user_id),))
        db.execute("DELETE FROM fm_participants WHERE member=?", (str(user_id),))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='fm_sync'").fetchone():
            db.execute("DELETE FROM fm_sync WHERE member=?", (str(user_id),))
            for table in (
                "fm_reconciled",
                "fm_scan_pages",
                "fm_scan_rows",
                "fm_review",
                "fm_names",
            ):
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name=?", (table,)
                ).fetchone():
                    db.execute(f"DELETE FROM {table} WHERE member=?", (str(user_id),))


def text(item):
    return (
        item
        if isinstance(item, str)
        else item.get("#text", item.get("name", "")) if isinstance(item, dict) else ""
    )


def display_names(db, member, kind, keys):
    keys = list(dict.fromkeys(keys))
    found = {}
    for offset in range(0, len(keys), 500):
        chunk = keys[offset : offset + 500]
        found.update(db.execute(
            f"SELECT key,display FROM fm_names WHERE member=? AND kind=? AND key IN ({','.join('?' * len(chunk))})",
            (str(member), kind, *chunk),
        ).fetchall())
    return {key: found.get(key, key) for key in keys}


def reported_size(result):
    try:
        value = int(result["recenttracks"]["@attr"]["perPage"])
    except (KeyError, ValueError, TypeError):
        return None
    return value if value > 0 else None


def reported_total(result):
    try:
        value = int(result["recenttracks"]["@attr"]["total"])
    except (KeyError, ValueError, TypeError):
        return None
    return value if value >= 0 else None


def parse_page(result, page, start, end, *, strict=False, size=PAGE_SIZE, names=None):
    data = result.get("recenttracks")
    if not isinstance(data, dict) or not isinstance(data.get("@attr"), dict):
        raise LastFmError("Last.fm didn't share your listening history. Check it isn't hidden in your Last.fm privacy settings.")
    try:
        attrs = data["@attr"]
        total = int(attrs["totalPages"])
        actual_page = int(data["@attr"].get("page", page))
        raw = data["track"] if strict else data.get("track", [])
        expected = None
        if strict:
            expected = int(attrs["total"])
            if (
                int(attrs["page"]) != page
                or int(attrs["perPage"]) != size
                or expected < 0
                or (expected == 0 and (page != 1 or total not in (0, 1)))
                or (expected > 0 and (total != (expected + size - 1) // size or page > total))
            ):
                raise ValueError
        if (
            actual_page != page
            or not isinstance(raw, list)
            or total < 0
            or (page < total and not raw)
        ):
            raise ValueError
        counts = Counter()
        for item in raw:
            stamp = int(item.get("date", {}).get("uts", 0) or 0)
            artist, track, album = (
                name_key(text(item.get(key))) for key in ("artist", "name", "album")
            )
            if strict and not (stamp and artist and track):
                if item.get("@attr", {}).get("nowplaying") == "true":
                    continue
                raise ValueError
            if strict and stamp and not start <= stamp <= end:
                raise ValueError
            if stamp and start <= stamp <= end and artist and track:
                counts[(stamp, artist, track, album)] += 1
                if names is not None:
                    for kind, key, field in (
                        ("artist", artist, "artist"), ("track", track, "name"), ("album", album, "album"),
                    ):
                        original = " ".join(text(item.get(field)).split())[:500]
                        if key and original:
                            names[(kind, key)] = original
        if strict and sum(counts.values()) != min(size, expected - (page - 1) * size):
            raise ValueError
    except (KeyError, ValueError, TypeError, AttributeError) as error:
        raise LastFmError(
            "Last.fm sent back broken history pages. Your progress so far is saved, so try again later."
        ) from error
    return counts, page < total, expected


def duration_label(seconds):
    minutes = max(1, round(seconds / 60))
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min" if minutes and hours < 10 else f"{hours} h"


def lane_summary(progress, now):
    total, downloaded, checked = progress["total"], progress["downloaded"], progress["checked"]
    if progress["phase"] == "verifying":
        line = f"Verifying · {checked:,} of {total:,} checked"
    elif total:
        line = f"Downloading · {min(downloaded, total):,} of {total:,} scrobbles"
    else:
        return "Starting"
    done, work = min(downloaded, total) + checked, 2 * total
    if work:
        line += f" ({min(99, 100 * done // work)}%)"
    elapsed = now - progress["started"]
    if progress["started"] and elapsed >= 60 and 0 < done < work:
        line += f" · about {duration_label((work - done) * elapsed / done)} left"
    return line


def genre_label(name):
    if not name.islower():
        return name
    return re.sub(r"\b(?:Uk|Us|Edm|Idm|Ebm|Dnb)\b", lambda found: found[0].upper(), name.title())


def board_totals(rows):
    if not rows:
        return ""
    plays = sum(row[2] for row in rows)
    text = f"{len(rows):,} listener{'s' * (len(rows) != 1)} · {plays:,} play{'s' * (plays != 1)}"
    return text + f" · {plays / len(rows):,.0f} average" if len(rows) > 1 else text


class ListeningIndex:
    def __init__(self, service):
        self.service = service
        self.slots = asyncio.Semaphore(2)
        self.running = set()
        self.checkpoints = SyncCheckpoints(service.root)
        self.retry_until = 0

    def read_participant(self, user):
        with _connection(self.service.root) as db:
            prepare(db)
            return db.execute(
                "SELECT username,through,refreshed,partial,generation FROM fm_participants WHERE member=?",
                (str(user),),
            ).fetchone()

    async def participation(self, user, enabled, *, prefix="."):
        async with self.service.write_lock:
            record = self.service.users().get(str(user), {})
            if enabled and not record.get("authenticated"):
                restore = getattr(self.service, "restore_legacy_authorization", None)
                if restore:
                    record = await restore(user, record)
                if not record.get("authenticated"):
                    raise LastFmError(
                        f"No authorised Last.fm session is saved on this bot. Complete `{prefix}fmlogin`, then retry."
                    )

            def change():
                with _connection(self.service.root) as db:
                    db.execute("BEGIN IMMEDIATE")
                    prepare(db)
                    if not enabled:
                        clear_index(db, user)
                        return
                    username = name_key(record["lastfm_username"])
                    if db.execute(
                        "SELECT 1 FROM fm_participants WHERE username=? AND member<>?",
                        (username, str(user)),
                    ).fetchone():
                        raise LastFmError(
                            "That Last.fm account is already being used by another Discord account."
                        )
                    db.execute(
                        "INSERT OR IGNORE INTO fm_participants(member,username,generation) VALUES(?,?,?)",
                        (str(user), username, uuid4().hex),
                    )

            await asyncio.to_thread(change)

    async def sync(self, user, *, pages=MAX_PAGES):
        if user in self.running or self.slots.locked():
            raise LastFmError("Listening sync is busy. Try again shortly.")
        self.running.add(user)
        try:
            async with self.slots:
                return await self._sync(user, pages)
        finally:
            self.running.discard(user)

    async def _sync(self, user, pages):
        if self.retry_until > time.time():
            raise LastFmError("Last.fm asked Actualic to slow down, so your history update is paused for now. It carries on by itself.")
        record = self.service.users().get(str(user), {})
        state = await asyncio.to_thread(self.read_participant, user)
        if not record.get("authenticated") or not state:
            raise LastFmError("Turn on your listening history first with `.fmindex on`.")
        username = record["lastfm_username"]
        now = int(time.time()) - 1
        checkpoint = await asyncio.to_thread(
            self.checkpoints.begin, str(user), state[4], now
        )
        indexed = 0
        reviewed = False
        for step in range(pages):
            if (
                not reviewed
                and checkpoint["review"]
                and (step or not checkpoint["recent_end"])
            ):
                lane = "review"
                start, end, page = checkpoint["review"]
                reviewed = True
            elif checkpoint["history_page"] and (step or not checkpoint["recent_end"]):
                lane, start, end, page = (
                    "history",
                    0,
                    checkpoint["history_end"],
                    checkpoint["history_page"],
                )
            elif checkpoint["recent_end"]:
                lane, start, end, page = (
                    "recent",
                    checkpoint["recent_through"] + 1,
                    checkpoint["recent_end"],
                    checkpoint["recent_page"],
                )
            else:
                break
            names = {}
            try:
                _, size = lane_position(checkpoint, lane)
                number = request_page(page, size)
                result = await self.service.request(
                    "user.getRecentTracks",
                    _fresh=True,
                    user=username,
                    limit=size,
                    page=number,
                    **{"from": max(0, start - 1), "to": end + 1},
                )
                reported = reported_size(result)
                if reported != size and number == 1 and (reported is not None or size != UNIT):
                    usable = reported in PAGE_SIZES or (
                        reported is not None and reported % UNIT == 0 and UNIT <= reported <= PAGE_SIZES[0]
                    )
                    async with self.service.write_lock:
                        if self.service.users().get(str(user)) is not record:
                            raise LastFmError(
                                "You linked a different Last.fm account while this was running. Start it again."
                            )
                        resized = await asyncio.to_thread(
                            self.checkpoints.resize_lane, checkpoint, lane,
                            reported if usable else UNIT, now,
                        )
                    if resized is None:
                        raise LastFmError(
                            "Last.fm sent back broken history pages. Your progress so far is saved, so try again later."
                        )
                    checkpoint = resized
                    if not usable:
                        continue
                    size = reported
                elif reported is not None and reported != size:
                    raise LastFmError(
                        "Last.fm sent back broken history pages. Your progress so far is saved, so try again later."
                    )
                counts, more, expected = parse_page(
                    result, number, start, end, strict=lane == "review", size=size, names=names
                )
            except LastFmError as error:
                due = await asyncio.to_thread(
                    self.checkpoints.failed,
                    str(user),
                    state[4],
                    error.code in (6, 7, 17),
                    error.code == 29,
                )
                if error.code == 29:
                    self.retry_until = max(self.retry_until, due)
                raise
            async with self.service.write_lock:
                if self.service.users().get(str(user)) is not record:
                    raise LastFmError(
                        "You linked a different Last.fm account while this was running. Start it again."
                    )
                checkpoint, published = await asyncio.to_thread(
                    self.checkpoints.commit_page,
                    checkpoint,
                    lane,
                    counts,
                    more,
                    now,
                    expected,
                    total=reported_total(result),
                    names=names,
                )
            if lane != "review":
                indexed += published
        return indexed, bool(checkpoint["history_page"] or checkpoint["recent_end"])

    def coverage(self):
        with _connection(self.service.root) as db:
            prepare(db)
            return db.execute(
                "SELECT p.member, CASE WHEN v.member IS NULL THEN 1 ELSE p.partial END,p.refreshed,p.generation,p.username FROM fm_participants p LEFT JOIN fm_reconciled v ON v.member=p.member AND v.generation=p.generation"
            ).fetchall()

    def recent_names(self, member, limit=1500):
        with _connection(self.service.root) as db:
            prepare(db)
            rows = db.execute("SELECT artist,album FROM fm_listens WHERE member=? ORDER BY stamp DESC LIMIT ?",
                              (str(member), limit)).fetchall()
            artists = display_names(db, member, "artist", [artist for artist, _ in rows])
            albums = display_names(db, member, "album", [album for _, album in rows if album])
        return (list(artists.values()),
                [(artists[artist], albums[album]) for artist, album in dict.fromkeys(rows) if album])

    def top_album(self, members, since):
        if not members:
            return None
        marks = ",".join("?" * len(members))
        with _connection(self.service.root) as db:
            prepare(db)
            row = db.execute(
                f"""SELECT l.artist,l.album,sum(l.copies) total FROM fm_listens l
                JOIN fm_participants p ON l.member=p.member
                JOIN fm_reconciled v ON v.member=p.member AND v.generation=p.generation
                WHERE l.member IN ({marks}) AND l.stamp>=? AND l.album!=''
                GROUP BY l.artist,l.album HAVING count(DISTINCT l.member)>=2
                ORDER BY total DESC,l.artist,l.album LIMIT 1""",
                (*members, since),
            ).fetchone()
            if row is None:
                return None
            who = db.execute(
                f"SELECT member FROM fm_listens WHERE artist=? AND album=? AND member IN ({marks}) LIMIT 1",
                (row[0], row[1], *members),
            ).fetchone()[0]
            return (display_names(db, who, "artist", [row[0]])[row[0]],
                    display_names(db, who, "album", [row[1]])[row[1]])

    def plays_since(self, since):
        with _connection(self.service.root) as db:
            prepare(db)
            plays, people = db.execute(
                """SELECT sum(l.copies),count(DISTINCT l.member) FROM fm_participants p
                JOIN fm_listens l ON l.member=p.member AND l.stamp>=?""", (since,)).fetchone()
        return plays if people >= 2 else None

    def totals(self, artist, title, kind, aliases=None):
        filters = {"artist": "", "track": " AND l.track=?", "album": " AND l.album=?"}
        artist_names = sorted(
            {name_key(artist), name_key(aliases[0])} if aliases else {name_key(artist)}
        )
        args = (*artist_names, int(time.time()) - FRESH_SECONDS)
        if kind != "artist":
            title_names = sorted(
                {name_key(title), name_key(aliases[1])}
                if aliases
                else {name_key(title)}
            )
            args += tuple(title_names)
            filters[kind] = filters[kind].replace(
                "=?", " IN (" + ",".join("?" for _ in title_names) + ")"
            )
        with _connection(self.service.root) as db:
            prepare(db)
            return db.execute(
                """SELECT l.member,p.username,sum(l.copies),p.partial,p.generation
                FROM fm_listens l JOIN fm_participants p ON l.member=p.member
                JOIN fm_reconciled v ON v.member=p.member AND v.generation=p.generation
                WHERE l.artist IN ("""
                + ",".join("?" for _ in artist_names)
                + ") AND p.refreshed>=?"
                + filters[kind]
                + " GROUP BY l.member ORDER BY sum(l.copies) DESC,l.member",
                args,
            ).fetchall()

    async def report(self, ctx, kind, global_scope, query):
        if not global_scope and not ctx.guild:
            raise LastFmError("Run the server leaderboard in a server.")
        if not global_scope and not ctx.guild.chunked:
            raise LastFmError("Server membership is still loading. Try again shortly.")
        requester = self.service.generation(ctx.author.id)
        cover = None
        artist, title = "", ""
        if query:
            artist, _, title = query.partition("|")
            artist, title = artist.strip(), title.strip()
        else:
            history = await self.service.request(
                "user.getRecentTracks",
                user=self.service.account(ctx.author.id),
                limit=1,
            )
            tracks = history.get("recenttracks", {}).get("track", [])
            if not tracks:
                raise LastFmError("No recent public scrobble was found.")
            latest = tracks[0]
            artist = text(latest.get("artist"))
            title = text(latest.get("album" if kind == "album" else "name"))
            if kind != "artist":
                cover = next(
                    (
                        text(item)
                        for item in reversed(latest.get("image", []))
                        if text(item)
                    ),
                    None,
                )
        if not artist or kind != "artist" and not title:
            raise LastFmError(
                "Type an artist, or `artist | title` for a track or album."
            )
        request = {"artist": artist, "autocorrect": 1}
        if kind != "artist":
            request[kind] = title
        submitted = (artist, title)
        info_data = await self.service.request(f"{kind}.getInfo", **request)
        info = info_data.get(kind, {})
        artist = text(info.get("artist")) or (
            info.get("name") if kind == "artist" else artist
        )
        title = info.get("name", title) if kind != "artist" else ""
        images = info.get("image", []) or (info.get("album") or {}).get("image", [])
        cover = next(
            (
                url
                for item in reversed(images)
                if trusted_artwork(url := text(item)) and not placeholder_artwork(url)
            ),
            cover,
        )
        if not trusted_artwork(cover) or placeholder_artwork(cover):
            cover = None
        if not artist or not info.get("name"):
            raise LastFmError("Last.fm doesn't know that artist, track or album. Check the spelling.")
        if cover is None and kind == "artist":
            cover, _ = await artist_art(self.service, artist, [])
        album = title if kind == "album" else (info.get("album") or {}).get("title") if kind == "track" else None
        cover = await sharper_cover(self.service, cover, album, artist)
        colour = await self.service.artwork_colours.get(cover)
        genres = await genres_of(self.service, artist, title, info)
        snapshot = await asyncio.to_thread(self.totals, artist, title, kind, submitted)
        async with self.service.write_lock:
            self.service.require_generation(ctx.author.id, requester)
            rows, incomplete = await self.visible_rows(
                ctx.guild,
                global_scope,
                artist,
                title,
                kind,
                submitted,
                snapshot=snapshot,
            )
            crown = None
            if not global_scope:
                from lastfm import crowns

                crown = await asyncio.to_thread(
                    crowns.claim, self.service.root, ctx.guild.id, kind,
                    crowns.crown_key(kind, name_key(artist), name_key(title)),
                    crowns.crown_name(kind, artist, title), rows,
                )
            await self.send_report(
                ctx, kind, global_scope, artist, title, cover, colour, rows, incomplete, crown=crown, genres=genres
            )

    async def visible_rows(
        self, guild, global_scope, artist, title, kind, submitted=None, *, snapshot=None
    ):
        if not global_scope and (guild is None or not guild.chunked):
            return [], True
        rows = (
            snapshot
            if snapshot is not None
            else await asyncio.to_thread(self.totals, artist, title, kind, submitted)
        )
        valid = await self.listeners(guild, global_scope)
        cutoff = int(time.time()) - FRESH_SECONDS
        rows = [
            row
            for row in rows
            if row[0] in valid
            and valid[row[0]][1] >= cutoff
            and row[4] == valid[row[0]][2]
            and row[1] == name_key(self.service.users()[row[0]].get("lastfm_username", ""))
        ]
        incomplete = sum(
            bool(partial or refreshed < cutoff)
            for partial, refreshed, _ in valid.values()
        )
        return rows, incomplete

    async def listeners(self, guild, global_scope):
        coverage = await asyncio.to_thread(self.coverage)
        profiles = self.service.users()
        return {
            uid: (partial, refreshed, generation)
            for uid, partial, refreshed, generation, username in coverage
            if (global_scope or guild.get_member(int(uid)))
            and profiles.get(uid, {}).get("authenticated")
            and username == name_key(profiles[uid].get("lastfm_username", ""))
        }

    def artist_rankings(self, members, minimum, artists=None):
        found = {}
        members = [str(member) for member in members]
        wanted = [name_key(artist) for artist in artists] if artists is not None else []
        if not members or (artists is not None and not wanted):
            return found
        only = f" AND l.artist IN ({','.join('?' * len(wanted))})" if wanted else ""
        with _connection(self.service.root) as db:
            prepare(db)
            rows = db.execute(
                f"""WITH plays AS (
                    SELECT l.artist,l.member,p.username,sum(l.copies) total FROM fm_listens l
                    JOIN fm_participants p ON l.member=p.member
                    JOIN fm_reconciled v ON v.member=p.member AND v.generation=p.generation
                    WHERE l.member IN ({','.join('?' * len(members))}) AND p.refreshed>=?{only}
                    GROUP BY l.artist,l.member)
                SELECT artist,member,username,total FROM plays
                WHERE artist IN (SELECT artist FROM plays WHERE total>=?) ORDER BY artist,total DESC,member""",
                (*members, int(time.time()) - FRESH_SECONDS, *wanted, minimum)).fetchall()
        for artist, *row in rows:
            found.setdefault(artist, []).append(tuple(row))
        return found

    async def top_spots(self, member, guild, artists):
        from lastfm import crowns

        async with self.service.write_lock:
            everyone = await self.listeners(None, True)
            if str(member) not in everyone:
                return set(), set(), None
            ranked = await asyncio.to_thread(self.artist_rankings, everyone, crowns.DEFAULT_MINIMUM, artists)
            here = {uid for uid in everyone if guild.get_member(int(uid))} if guild is not None and guild.chunked else set()

        def led(people):
            leading = set()
            for artist, rows in ranked.items():
                rows = [row for row in rows if row[0] in people]
                if (rows and rows[0][0] == str(member) and rows[0][2] >= crowns.DEFAULT_MINIMUM
                        and (len(rows) < 2 or rows[1][2] < rows[0][2])):
                    leading.add(artist)
            return leading

        held = None
        if here and await crowns.settle_server(self, guild):
            held = len(await asyncio.to_thread(crowns.held_by, self.service.root, guild.id, member))
        return led(here), led(everyone), held

    async def send_report(
        self, ctx, kind, global_scope, artist, title, cover, colour, rows, incomplete, *, crown=None, genres=()
    ):
        def listener(uid, username):
            member = None if global_scope else ctx.guild.get_member(int(uid))
            shown = safe(member.display_name if member else username, 65).replace("[", "\\[").replace("]", "\\]")
            return f"[{shown}](https://www.last.fm/user/{quote(username, safe='')})"

        def line(rank, row):
            own = row[0] == str(ctx.author.id)
            plays = f"{row[2]:,}" if own else f"**{row[2]:,}**"
            text = f"{rank}\\.\u2002{listener(row[0], row[1])} - {plays} play{'s' * (row[2] != 1)}"
            return f"**{text}**" if own else text

        lines = [line(rank, row) for rank, row in enumerate(rows[:10], 1)]
        prefix = getattr(ctx, "clean_prefix", ".")
        if rows:
            body = "\n".join(lines)
            rank = next((i for i, row in enumerate(rows, 1) if row[0] == str(ctx.author.id)), None)
            if rank and rank > len(lines):
                body += "\n" + line(rank, rows[rank - 1])
        else:
            body = f"No recently synced listeners. Use `{prefix}fmindex on` to join."
            if incomplete:
                body += f" Already joined? Check `{prefix}fmindex status`."
        if crown is not None:
            from lastfm.crowns import crown_line

            def name_of(uid):
                member = ctx.guild.get_member(int(uid))
                return safe(member.display_name, 60) if member else "a former member"

            body += "\n\n" + crown_line(crown, name_of)
        if title and kind in {"album", "track"}:
            body = f"By **{safe(artist, 130)}**\n\n{body}"
        embed = artwork_card(
            f"{safe(title or artist, 180)} {'globally' if global_scope else f'in {safe(ctx.guild.name, 60)}'}",
            body,
            self.service.embed_colour(self.service.settings(ctx.author.id), colour),
        )
        page = {"album": (artist, title), "track": (artist, "_", title)}.get(kind, (artist,)) if title else (artist,)
        embed.url = "https://www.last.fm/music/" + "/".join(quote(part.replace(" ", "+"), safe="+") for part in page)
        if cover:
            if trusted_artwork(cover, hosts=MUSIC_HOSTS) and not placeholder_artwork(cover):
                embed.set_thumbnail(url=cover)
        embed.timestamp = None
        footer = [" · ".join(map(genre_label, genres)), board_totals(rows),
                  "Some members are still syncing" if incomplete else ""]
        embed.set_footer(text="\n".join(line for line in footer if line) or None)
        await asyncio.wait_for(
            ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none()),
            timeout=10,
        )
