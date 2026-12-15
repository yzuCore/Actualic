"""Commands that read someone's listening history: milestones, first and last listens, and discoveries."""

import asyncio
import re
from datetime import datetime, timezone

import discord

from core.command_ui import card, safe
from lastfm.lastfm_client import LastFmError
from lastfm.listening import name_key
from lastfm.profile_cards import number, glyph, milestone_card, track_cover, MilestoneView


def register_history(register, service):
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
        from lastfm.account_views import objects, text_value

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
            raise LastFmError("Choose a scrobble number of 1 or more.")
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
