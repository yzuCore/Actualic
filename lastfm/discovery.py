"""?discover: artists similar to what someone plays, minus ones they already know."""

import asyncio
from urllib.parse import quote

import discord

from core.command_ui import card, safe
from lastfm.lastfm_client import LastFmError
from lastfm.music_profiles import optional_data

SEEDS = 6  # Top artists used as starting points; each costs one artist.getSimilar request.
SIMILAR = 30
KNOWN = 1000  # Library artists checked, in one request.
SHOWN = 10
PERIODS = {"week": "7day", "month": "1month", "year": "12month", "all": "overall", "": "6month"}


def artist_names(body, key="topartists"):
    rows = (body or {}).get(key, {}).get("artist", [])
    if isinstance(rows, dict):
        rows = [rows]
    return [row.get("name", "") for row in rows if isinstance(row, dict) and row.get("name")]


def rank(seeds, similar, known):
    """Score unfamiliar artists by how strongly they match the seeds. Returns [(name, [seed, ...])]."""
    known = {name.casefold() for name in known} | {name.casefold() for name in seeds}
    scores, reasons, spelling = {}, {}, {}
    for weight, (seed, rows) in zip(range(len(seeds), 0, -1), zip(seeds, similar)):
        for row in rows:
            name = row.get("name", "")
            key = name.casefold()
            if not name or key in known:
                continue
            try:
                match = float(row.get("match", 0))
            except (TypeError, ValueError):
                match = 0.0
            scores[key] = scores.get(key, 0) + match * (1 + weight / len(seeds))
            reasons.setdefault(key, []).append(seed)
            spelling.setdefault(key, name)
    ordered = sorted(scores, key=lambda key: (-scores[key], key))
    return [(spelling[key], reasons[key]) for key in ordered[:SHOWN]]


def register_discovery(register, service):
    @register("discover", "Find artists you haven't played yet, based on your listening: ?discover [week|month|year|all]",
              ("fmdiscover",))
    async def discover(ctx, period: str = ""):
        period_key = PERIODS.get(period.casefold())
        if period_key is None:
            raise LastFmError("Choose week, month, year or all, or leave it out for the last six months.")
        username = service.account(ctx.author.id)
        top, library = await asyncio.gather(
            service.request("user.getTopArtists", user=username, period=period_key, limit=SEEDS),
            optional_data(service, "user.getTopArtists", user=username, period="overall", limit=KNOWN),
        )
        seeds = artist_names(top)
        if not seeds:
            raise LastFmError("Scrobble some music first, then try again.")
        similar = await asyncio.gather(*(
            optional_data(service, "artist.getSimilar", artist=seed, limit=SIMILAR, autocorrect=1) for seed in seeds))
        rows = [(body or {}).get("similarartists", {}).get("artist", []) for body in similar]
        picks = rank(seeds, [r if isinstance(r, list) else [] for r in rows], artist_names(library))
        if not picks:
            raise LastFmError("Last.fm didn't suggest anything new. Try another period, such as `all`.")
        lines = []
        for number, (name, because) in enumerate(picks, 1):
            link = f"https://www.last.fm/music/{quote(name.replace(' ', '+'), safe='+')}"
            lines.append(f"**{number}.** [{safe(name, 80).replace(']', ')')}]({link}) · because you play "
                         + ", ".join(safe(b, 60) for b in because[:2]))
        embed = card(f"New artists for {safe(username, 60)}", "\n".join(lines),
                     colour=service.embed_colour(service.settings(ctx.author.id), None))
        embed.set_footer(text="From Last.fm's similar artists · artists already in your library are left out")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
