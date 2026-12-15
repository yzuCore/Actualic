"""Personas: the server owner picks a look for Actualic in their server.

A persona sets the bot's own per-server nickname, avatar, banner and bio
(Discord's Modify Current Member). Nothing changes globally or in other servers.
The artwork is original and drawn from Actualic's mark (community/persona_art.py),
except "Now playing" (beta only), which uses the server's top album cover.
Nameplates can't be set by bots, so personas don't touch them.
"""

import asyncio
import io
import logging
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

from core.command_input import require_server_owner
from core.command_ui import OwnedView, UsageError, card, field

log = logging.getLogger(__name__)
CONFIG = "persona"
# Seconds between changes in one server; avatar uploads are rate limited.
# Five minutes everywhere; 30 s on the development (beta) application for testing.
COOLDOWN = 300
TEST_COOLDOWN = 30
DEVELOPMENT_APP = 1575483811410616351
EDIT_TIMEOUT = 30
AUTO_PER_RUN = 5  # Automatic changes per 10-minute run, so a season start doesn't burst uploads.
ALBUM_REFRESH = 86400
ALBUM_WEEK = 7 * 86400

PERSONAS = {
    "default": dict(
        label="Default", nick=None, bio=None, colour=0xB9A6FF,
        blurb="Actualic’s usual look: the global avatar, banner and name.",
    ),
    "cute": dict(
        label="Cute", nick="actualic ♡", colour=0xFFB3D4,
        bio="soft beats & sweet scrobbles ♡ here to keep this server cosy",
        blurb="Pastel pinks, hearts and sparkles.",
    ),
    "dark": dict(
        label="Dark", nick="Actualic", colour=0x7C4DFF,
        bio="Quiet nights, loud playlists. Keeping watch over this server after dark.",
        blurb="Midnight purple with a soft neon glow.",
    ),
    "y2k": dict(
        label="Y2K", nick="✦ actualic ✦", colour=0x9FDCFF,
        bio="chrome beats & dial-up dreams ✦ your server’s favourite bot since 2000-ish",
        blurb="Chrome logo, iridescent sky and a retro grid.",
    ),
    "christmas": dict(
        label="Christmas", nick="❄ Actualic ❄", colour=0xD63A48,
        bio="Snow on the roof, carols in the queue. Merry Christmas from Actualic ❄",
        blurb="Snowy night, red glow and a golden star.",
    ),
    "halloween": dict(
        label="Halloween", nick="Actualic ☾", colour=0xF07818,
        bio="Spooky playlists and a full moon. Watching this server from the shadows ☾",
        blurb="Pumpkin orange under a full moon, with bats.",
    ),
    "newyear": dict(
        label="New Year", nick="★ Actualic ★", colour=0xF0C45C,
        bio="Counting down with fireworks. Happy New Year from Actualic ★",
        blurb="Gold star and fireworks on a midnight sky.",
    ),
    "aprilfools": dict(
        label="April Fools", nick="ɔılɐnʇɔ∀", colour=0x50AAFF,
        bio="ʎɐp sꞁooɟ ꞁıɹdɐ ʎddɐɥ. Everything is fine. Nothing is upside down.",
        blurb="Upside down on rainbow stripes. For 1 April.",
    ),
    "nowplaying": dict(
        label="Now playing", nick="Actualic ♪", colour=0x1DB954, beta=True,
        bio=None,  # Set from the album.
        blurb="Beta: the cover of this server’s top album this week, from opted-in listening.",
    ),
}
ALIASES = {
    "normal": "default", "reset": "default", "off": "default", "2000s": "y2k", "y2k2000": "y2k",
    "xmas": "christmas", "spooky": "halloween", "nye": "newyear", "newyears": "newyear",
    "aprilfool": "aprilfools", "fools": "aprilfools", "album": "nowplaying", "np": "nowplaying",
}
# (start month, day) to (end month, day), inclusive, in UTC. New Year runs across the year end.
SEASONS = {
    "halloween": ((10, 24), (10, 31)),
    "christmas": ((12, 1), (12, 26)),
    "newyear": ((12, 31), (1, 1)),
    "aprilfools": ((4, 1), (4, 1)),
}


def season_on(day):
    """(persona, season id) for a date, or (None, None). The id names one year's run of a season."""
    md = (day.month, day.day)
    for name, (start, end) in SEASONS.items():
        if start <= end and start <= md <= end:
            return name, f"{name}-{day.year}"
        if start > end and (md >= start or md <= end):
            return name, f"{name}-{day.year if md >= start else day.year - 1}"
    return None, None


def upcoming(day):
    """Each season's current or next run as (persona, start, end), soonest first."""
    from datetime import date

    runs = []
    for name, ((sm, sd), (em, ed)) in SEASONS.items():
        for year in (day.year - 1, day.year, day.year + 1):
            start = date(year, sm, sd)
            end = date(year + (1 if (em, ed) < (sm, sd) else 0), em, ed)
            if end >= day:
                runs.append((name, start, end))
                break
    return sorted(runs, key=lambda run: run[1])


def wait_text(seconds):
    if seconds < 60:
        return f"{seconds} second{'s' if seconds != 1 else ''}"
    minutes = -(-seconds // 60)
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def lookup(name, *, beta=False):
    key = (name or "").strip().casefold().replace("-", "").replace(" ", "").replace("'", "")
    key = ALIASES.get(key, key)
    if key not in PERSONAS or (PERSONAS[key].get("beta") and not beta):
        raise UsageError("Choose " + ", ".join(f"`{k}`" for k in available(beta)) + ".")
    return key


def available(beta):
    return [key for key, p in PERSONAS.items() if beta or not p.get("beta")]


class Personas(commands.Cog, name="Personas"):
    def __init__(self, bot):
        self.bot = bot
        self.upload = asyncio.Lock()  # One profile upload at a time across servers.
        self.recent = {}  # guild id -> monotonic time of the last change.
        self.album_art = {}  # guild id -> banner PNG of the current album persona, for replies.

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.rotate.is_running():
            self.rotate.start()

    async def cog_unload(self):
        self.rotate.cancel()

    def beta(self):
        return getattr(self.bot, "application_id", None) == DEVELOPMENT_APP

    def current(self, guild_id):
        return dict(self.bot.community.config(guild_id).get(CONFIG) or {})

    async def save(self, guild_id, value):
        await asyncio.to_thread(self.bot.community.change, guild_id, **{CONFIG: value})

    def cooldown(self):
        return TEST_COOLDOWN if self.beta() else COOLDOWN

    def wait_left(self, guild_id):
        last = self.recent.get(guild_id)
        return 0 if last is None else max(0, int(self.cooldown() - (time.monotonic() - last)))

    async def apply(self, guild, actor_id, name):
        """Set a persona. Rechecks ownership after every wait. Returns notes for the reply."""
        member = guild.get_member(actor_id) or await guild.fetch_member(actor_id)
        require_server_owner(guild, member)
        name = lookup(name, beta=self.beta())
        state = self.current(guild.id)
        if state.get("name", "default") == name:
            raise UsageError(f"Actualic is already using the {PERSONAS[name]['label']} persona here.")
        left = self.wait_left(guild.id)
        if left:
            raise UsageError(f"Discord limits profile changes. Try again in {wait_text(left)}.")

        def still_owner():
            if guild.owner_id != actor_id:
                raise UsageError("Only the server owner can change these settings.")

        notes, extra = await self.change(guild, name, state, still_owner)
        settings = {}
        if state.get("seasonal"):
            # A manual pick becomes the look outside seasons, and holds for the rest of a running season.
            settings = {"seasonal": True, "base": name}
            _, season = season_on(datetime.now(timezone.utc).date())
            if season:
                settings["hold"] = season
        await self.save(guild.id, self.record(state, name, actor_id, settings, extra))
        return name, notes

    def record(self, state, name, by, settings, extra):
        value = dict(settings)
        if name != "default":
            was_default = state.get("name", "default") == "default"
            value.update(name=name, by=by, at=int(time.time()),
                         previous_nick=state.get("current_nick") if was_default
                         else state.get("previous_nick", state.get("current_nick")))
            value.update(extra)
        return value

    async def change(self, guild, name, state, recheck):
        """Upload a persona's profile. recheck() runs after the upload wait and may raise."""
        me = guild.me
        if me is None:
            raise UsageError("Actualic is still loading this server. Try again shortly.")
        state["current_nick"] = me.nick
        persona = PERSONAS[name]
        extra = {}
        if name == "default":
            avatar = banner = bio = None
        elif name == "nowplaying":
            avatar, banner, bio, extra = await self.album_profile(guild)
        else:
            from community.persona_art import render

            avatar, banner = await asyncio.to_thread(render, name)
            bio = persona["bio"]
        notes = []
        edits = dict(avatar=avatar, banner=banner, bio=bio)
        if me.guild_permissions.change_nickname:
            if name == "default":
                edits["nick"] = state.get("previous_nick")  # Whatever the owner had before.
            else:
                edits["nick"] = persona["nick"]
        else:
            notes.append("Give Actualic **Change Nickname** to let personas set its name.")
        async with self.upload:
            recheck()
            self.recent[guild.id] = time.monotonic()
            try:
                async with asyncio.timeout(EDIT_TIMEOUT):
                    try:
                        await me.edit(**edits, reason=f"Persona: {persona['label']}")
                    except discord.HTTPException as error:
                        if error.status in (401, 403, 429) or "banner" not in edits:
                            raise
                        edits.pop("banner")  # Some apps can't set a server banner yet.
                        await me.edit(**edits, reason=f"Persona: {persona['label']}")
                        notes.append("Discord didn’t accept the banner, so only the avatar, name and bio changed.")
            except TimeoutError:
                raise UsageError("Discord took too long to update the profile. Try again later.") from None
            except discord.Forbidden:
                raise UsageError("Discord didn’t let Actualic change its profile in this server.") from None
            except discord.HTTPException as error:
                if error.status == 429:
                    raise UsageError("Discord is limiting profile changes right now. Try again later.") from None
                log.warning("Persona change failed (HTTP %s).", error.status)
                raise UsageError("Discord didn’t accept the profile change. Try again later.") from None
        if name == "nowplaying":
            self.album_art[guild.id] = banner
        return notes, extra

    async def top_album(self, guild):
        """(artist, album) for this server's week, from members who opted in to the listening index."""
        from lastfm.listening import FRESH_SECONDS, name_key

        service = getattr(self.bot, "lastfm_service", None)
        if service is None or not getattr(guild, "chunked", False):
            return None
        coverage = await asyncio.to_thread(service.index.coverage)
        profiles = service.users()
        cutoff = int(time.time()) - FRESH_SECONDS
        members = [
            uid for uid, _partial, refreshed, _generation, username in coverage
            if refreshed >= cutoff and guild.get_member(int(uid))
            and profiles.get(uid, {}).get("authenticated")
            and username == name_key(profiles[uid].get("lastfm_username", ""))
        ]
        return await asyncio.to_thread(service.index.top_album, members, int(time.time()) - ALBUM_WEEK)

    async def album_profile(self, guild):
        from community.persona_art import render_album
        from lastfm.profile_cards import art_urls, optional_data

        found = await self.top_album(guild)
        if found is None:
            raise UsageError("No album has been played by at least two members here this week. Members can join "
                             "with the listening leaderboard opt-in.")
        artist, album = found
        service = self.bot.lastfm_service
        info = await optional_data(service, "album.getInfo", artist=artist, album=album, autocorrect=1)
        urls = art_urls((info.get("album") or {}).get("image"))
        cover = await service.artwork_colours.download(urls[0]) if urls else None
        if not cover:
            raise UsageError(f"Last.fm has no cover for {album} by {artist}, so the persona can’t use it.")
        avatar, banner = await asyncio.to_thread(render_album, cover, album, artist)
        bio = f"Top album here this week: {album[:60]} by {artist[:40]}. Cover art via Last.fm."
        return avatar, banner, bio[:190], {"album": f"{artist}\n{album}", "refreshed": int(time.time())}

    @tasks.loop(minutes=10)
    async def rotate(self):
        """Seasonal switches and the daily album refresh, a few servers per run."""
        today = datetime.now(timezone.utc).date()
        season, season_id = season_on(today)
        done = 0
        for guild in list(self.bot.guilds):
            if done >= AUTO_PER_RUN:
                break
            state = self.current(guild.id)
            name = state.get("name", "default")
            target = name
            if state.get("revert") == name:
                state.pop("revert")
                await self.save(guild.id, state)
                continue
            if state.get("revert"):
                target = state["revert"]  # Seasonal looks were turned off during a season.
            elif state.get("seasonal"):
                target = season if season and state.get("hold") != season_id else state.get("base", "default")
            if target == "nowplaying" and not self.beta():
                target = "default"
            due = (target == name == "nowplaying"
                   and time.time() - state.get("refreshed", 0) >= ALBUM_REFRESH)
            if (target == name and not due) or self.wait_left(guild.id):
                continue
            if due:
                try:
                    found = await self.top_album(guild)
                except Exception:  # noqa: BLE001 - one server's data must not stop the run.
                    log.exception("Album persona lookup failed.")
                    continue
                if found is None or "\n".join(found) == state.get("album"):
                    state["refreshed"] = int(time.time())
                    await self.save(guild.id, {k: v for k, v in state.items() if k != "current_nick"})
                    continue
            done += 1

            def unchanged(guild=guild, before=dict(state)):
                if self.current(guild.id) != before:  # The owner changed something while this waited.
                    raise UsageError("The persona changed while this was open. Run `?persona` again.")

            try:
                _, extra = await self.change(guild, target, state, unchanged)
            except UsageError as error:
                log.info("Automatic persona change skipped: %s", error)
                self.recent[guild.id] = time.monotonic()  # Back off before trying this server again.
                continue
            settings = {k: state[k] for k in ("seasonal", "base", "hold") if k in state}
            if settings.get("hold") and settings["hold"] != season_id:
                settings.pop("hold")  # That season has ended.
            await self.save(guild.id, self.record(state, target, state.get("by", 0), settings, extra))

    @rotate.before_loop
    async def before_rotate(self):
        await self.bot.wait_until_ready()

    def embed(self, guild, name, notes=()):
        persona = PERSONAS[name]
        bio = persona["bio"] or self.current(guild.id).get("album", "").replace("\n", " · ")
        embed = card(
            f"Persona · {persona['label']}",
            persona["blurb"] + ("\n\n" + "\n".join(notes) if notes else ""),
            colour=persona["colour"],
        )
        embed.timestamp = None
        if name != "default":
            field(embed, "Name", f"`{persona['nick']}`")
            if bio:
                field(embed, "Bio" if persona["bio"] else "Album", bio, inline=False)
            embed.set_image(url="attachment://persona.png")
        embed.set_footer(text="Only changes Actualic in this server · the owner can switch any time")
        return embed

    async def reply(self, send, guild, name, notes=()):
        embed = self.embed(guild, name, notes)
        if name == "default":
            return await send(embed=embed)
        if name == "nowplaying":
            banner = self.album_art.get(guild.id)
            if banner is None:
                _, banner, _, _ = await self.album_profile(guild)
        else:
            from community.persona_art import render

            _, banner = await asyncio.to_thread(render, name)
        return await send(embed=embed, file=discord.File(io.BytesIO(banner), "persona.png"))

    @commands.group(
        name="persona", invoke_without_command=True, case_insensitive=True,
        help="Server owner: give Actualic a different look in this server.",
    )
    @commands.guild_only()
    async def persona(self, ctx, *, name: str = ""):
        require_server_owner(ctx.guild, ctx.author)
        if name:
            chosen, notes = await self.apply(ctx.guild, ctx.author.id, name)
            await self.reply(ctx.send, ctx.guild, chosen, notes)
            return
        state = self.current(ctx.guild.id)
        current = state.get("name", "default")
        seasonal = ("Seasonal looks are **on**: Christmas, Halloween, New Year and April Fools switch "
                    "in by themselves." if state.get("seasonal") else
                    f"Turn on seasonal looks with `{ctx.clean_prefix}persona seasonal on`.")
        embed = card(
            f"Persona · {PERSONAS[current]['label']}",
            "Pick a look for Actualic in this server. It changes the bot’s name, avatar, banner and bio "
            "here only.\n\n" + "\n".join(
                f"{'**' if key == current else ''}`{key}` · {PERSONAS[key]['label']}{'**' if key == current else ''}"
                f" — {PERSONAS[key]['blurb']}"
                for key in available(self.beta())
            ) + "\n\n" + seasonal,
            colour=PERSONAS[current]["colour"],
        )
        embed.timestamp = None
        embed.set_footer(text=f"{ctx.clean_prefix}persona <name> · one change every {wait_text(self.cooldown())}")
        view = PersonaPicker(ctx, self, current)
        view.message = await ctx.send(embed=embed, view=view)

    @persona.command(name="preview", help="Server owner: see a persona's artwork without applying it.")
    async def preview(self, ctx, *, name: str):
        require_server_owner(ctx.guild, ctx.author)
        await self.reply(ctx.send, ctx.guild, lookup(name, beta=self.beta()))

    @persona.command(name="seasonal", help="Server owner: switch to Christmas, Halloween, New Year and April "
                                           "Fools looks on their dates, then back. Use on or off.")
    async def seasonal(self, ctx, setting: str = ""):
        require_server_owner(ctx.guild, ctx.author)
        setting = setting.casefold()
        if setting not in {"on", "off"}:
            raise UsageError(f"Use `{ctx.clean_prefix}persona seasonal on` or `off`.")
        reply = await self.set_seasonal(ctx.guild, ctx.author.id, setting == "on")
        await ctx.send(embed=card("Persona · Seasonal", reply, colour=PERSONAS["christmas"]["colour"]))

    async def set_seasonal(self, guild, actor_id, enabled):
        """Turn seasonal looks on or off. Shared by the command and the dashboard."""
        member = guild.get_member(actor_id) or await guild.fetch_member(actor_id)
        require_server_owner(guild, member)
        state = self.current(guild.id)
        if enabled:
            if state.get("seasonal"):
                raise UsageError("Seasonal looks are already on here.")
            name = state.get("name", "default")
            state.pop("revert", None)
            state.update(seasonal=True, base="default" if name in SEASONS else name)
            reply = ("Seasonal looks are on. Actualic switches in a seasonal look on its dates (UTC) and back "
                     "to the current one afterwards, usually within an hour.")
        else:
            if not state.get("seasonal"):
                raise UsageError("Seasonal looks are already off here.")
            base = state.get("base", "default")
            for key in ("seasonal", "base", "hold"):
                state.pop(key, None)
            if state.get("name", "default") in SEASONS:
                state["revert"] = base  # rotate() switches back, then forgets it.
                reply = "Seasonal looks are off. Actualic switches back to its previous look within an hour."
            else:
                reply = "Seasonal looks are off."
        if guild.owner_id != actor_id:  # Recheck after the member fetch.
            raise UsageError("Only the server owner can change these settings.")
        await self.save(guild.id, state)
        return reply

    def overview(self, guild):
        """What the dashboard's Persona page shows."""
        state = self.current(guild.id)
        today = datetime.now(timezone.utc).date()
        me = guild.me
        return {
            "current": state.get("name", "default"),
            "seasonal": bool(state.get("seasonal")),
            "wait": self.wait_left(guild.id),
            "cooldown": self.cooldown(),
            "nickname": bool(me and me.guild_permissions.change_nickname),
            "album": state.get("album", "").replace("\n", " · ") or None,
            "upcoming": [
                {"name": name, "label": PERSONAS[name]["label"], "start": start.isoformat(), "end": end.isoformat(),
                 "now": start <= today <= end}
                for name, start, end in upcoming(today)
            ],
            "personas": [
                {"key": key, "label": PERSONAS[key]["label"], "blurb": PERSONAS[key]["blurb"],
                 "nick": PERSONAS[key]["nick"], "bio": PERSONAS[key]["bio"],
                 "colour": f"#{PERSONAS[key]['colour']:06x}", "season": key in SEASONS}
                for key in available(self.beta())
            ],
        }


class PersonaPicker(OwnedView):
    def __init__(self, ctx, cog, current):
        super().__init__(ctx)
        self.cog = cog
        select = discord.ui.Select(
            placeholder="Choose a persona",
            options=[
                discord.SelectOption(label=PERSONAS[key]["label"], value=key,
                                     description=PERSONAS[key]["blurb"][:100], default=key == current)
                for key in available(cog.beta())
            ],
        )
        select.callback = self.choose
        self.add_item(select)
        self.select = select

    async def choose(self, interaction):
        guild = interaction.guild
        if guild is None or guild.id != self.ctx.guild.id:
            return
        await interaction.response.defer(thinking=True)
        try:
            name, notes = await self.cog.apply(guild, interaction.user.id, self.select.values[0])
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        self.stop()
        await self.cog.reply(interaction.followup.send, guild, name, notes)
