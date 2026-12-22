"""Personas: the server owner picks a look for Actualic in their server.

A persona sets the bot's own per-server nickname, name style, avatar, banner and bio
(Discord's Modify Current Member). Nothing changes globally or in other servers.
The artwork is original and drawn from Actualic's mark (community/persona_art.py),
except "Now playing" (beta only), which uses the server's top album cover, and "Custom",
which the owner makes (community/persona_custom.py).
Nameplates are left alone: Discord refuses ones the bot doesn't own, and bots can't buy them.
"""

import asyncio
import io
import logging
import time
from datetime import datetime, timezone

import discord
from discord.ext import commands, tasks

from community import persona_custom
from core.command_input import require_server_owner
from core.command_ui import OwnedView, UsageError, card, field, safe
from core.paths import RUNTIME

log = logging.getLogger(__name__)
CONFIG = "persona"
# Seconds between changes in one server; avatar uploads are rate limited.
# Five minutes everywhere; 30 s on the development (beta) application for testing.
COOLDOWN = 300
PICTURE_THRESHOLD = 0.85  # The image check's usual level (security/image_safety.py).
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
    "custom": dict(
        label="Custom", nick=None, bio=None, colour=0xB9A6FF,
        blurb="Your own name, name style, picture, banner and bio.",
    ),
    "cute": dict(
        style=dict(font=3, effect=2, colours=[0xFF9CCB, 0xC9A7FF]),
        label="Cute", nick="actualic ♡", colour=0xFFB3D4,
        bio="soft beats & sweet scrobbles ♡ here to keep this server cosy",
        blurb="Pastel pinks, hearts and sparkles.",
    ),
    "dark": dict(
        style=dict(font=14, effect=3, colours=[0x8F66FF]),
        label="Dark", nick="Actualic", colour=0x7C4DFF,
        bio="Quiet nights, loud playlists. Keeping watch over this server after dark.",
        blurb="Midnight purple with a soft neon glow.",
    ),
    "y2k": dict(
        style=dict(font=14, effect=2, colours=[0x9FDCFF, 0xE7B6FF]),
        label="Y2K", nick="✦ actualic ✦", colour=0x9FDCFF,
        bio="chrome beats & dial-up dreams ✦ your server’s favourite bot since 2000-ish",
        blurb="Chrome logo, iridescent sky and a retro grid.",
    ),
    "christmas": dict(
        style=dict(font=3, effect=2, colours=[0xE5484D, 0x46A758]),
        label="Christmas", nick="❄ Actualic ❄", colour=0xD63A48,
        bio="Snow on the roof, carols in the queue. Merry Christmas from Actualic ❄",
        blurb="Snowy night, red glow and a golden star.",
    ),
    "halloween": dict(
        style=dict(font=15, effect=3, colours=[0xF07818]),
        label="Halloween", nick="Actualic ☾", colour=0xF07818,
        bio="Spooky playlists and a full moon. Watching this server from the shadows ☾",
        blurb="Pumpkin orange under a full moon, with bats.",
    ),
    "newyear": dict(
        style=dict(font=12, effect=2, colours=[0xF0C45C, 0xFFF1C2]),
        label="New Year", nick="★ Actualic ★", colour=0xF0C45C,
        bio="Counting down with fireworks. Happy New Year from Actualic ★",
        blurb="Gold star and fireworks on a midnight sky.",
    ),
    "aprilfools": dict(
        style=dict(font=13, effect=2, colours=[0x50AAFF, 0xFF6FB5]),
        label="April Fools", nick="ɔılɐnʇɔ∀", colour=0x50AAFF,
        bio="ʎɐp sꞁooɟ ꞁıɹdɐ ʎddɐɥ. Everything is fine. Nothing is upside down.",
        blurb="Upside down on rainbow stripes. For 1 April.",
    ),
    "nowplaying": dict(
        style=dict(font=6, effect=1, colours=[0x1DB954]),
        label="Now playing", nick="Actualic ♪", colour=0x1DB954, beta=True,
        bio=None,  # Set from the album.
        blurb="Beta: the cover of this server’s top album this week, from opted-in listening.",
    ),
}
ALIASES = {
    "normal": "default", "reset": "default", "off": "default", "2000s": "y2k", "y2k2000": "y2k",
    "xmas": "christmas", "spooky": "halloween", "nye": "newyear", "newyears": "newyear",
    "own": "custom", "aprilfool": "aprilfools", "fools": "aprilfools", "album": "nowplaying", "np": "nowplaying",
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


def forget_member(db, member):
    """Looks belong to a server and hold nothing about a member."""


def forget_guild(root, guild):
    persona_custom.forget_guild(root, guild)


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
    def __init__(self, bot, root=RUNTIME):
        self.bot = bot
        self.root = root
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

    async def look(self, guild_id):
        """The owner's own look for this server, or None."""
        return await asyncio.to_thread(persona_custom.load, self.root, guild_id)

    def prefix(self, guild):
        return getattr(self.bot.community, "guild_prefix", lambda _: "?")(guild.id)

    async def picture(self, raw, kind):
        """An uploaded picture at Discord's size, once it's fit to be Actualic's face."""
        from security.image_classifier import ImageSafetyUnavailable, verdict

        fitted = await asyncio.to_thread(persona_custom.fit, raw, kind)
        safety = getattr(self.bot, "get_cog", lambda _: None)("Image moderation")
        if safety is not None and safety.classifier.available():
            try:
                scores = await asyncio.to_thread(safety.classifier.classify, fitted)
            except (ImageSafetyUnavailable, ValueError, OSError, RuntimeError):
                log.warning("A persona picture couldn't be checked.")
                raise UsageError("Actualic couldn't check that picture just now. Try again shortly.") from None
            if verdict(scores, PICTURE_THRESHOLD):
                raise UsageError("That picture looks unsuitable for a bot everyone here can see. Choose another one.")
        return fitted

    async def update_look(self, guild, actor_id, *, pictures=None, **text):
        """Save parts of the owner's own look. Shared by the form and the dashboard. Nothing is applied."""
        require_server_owner(guild, guild.get_member(actor_id) or await guild.fetch_member(actor_id))
        fields = {}
        if "nick" in text:
            fields["nick"] = persona_custom.clean_text(text["nick"], persona_custom.NAME_LIMIT, "name")
        if "style" in text:
            fields["style"] = persona_custom.clean_style(*text["style"])
        if "bio" in text:
            fields["bio"] = persona_custom.clean_text(text["bio"], persona_custom.BIO_LIMIT, "bio", lines=True)
        for kind, raw in (pictures or {}).items():
            fields[kind] = await self.picture(raw, kind)
        if guild.owner_id != actor_id:  # Recheck after the waits.
            raise UsageError("Only the server owner can change these settings.")
        return await asyncio.to_thread(persona_custom.change, self.root, guild.id, fields)

    async def delete_look(self, guild, actor_id):
        require_server_owner(guild, guild.get_member(actor_id) or await guild.fetch_member(actor_id))
        state = self.current(guild.id)
        if state.get("name") == "custom":
            raise UsageError("Your look is in use. Switch to another one first, then delete it.")
        if guild.owner_id != actor_id:
            raise UsageError("Only the server owner can change these settings.")
        if "custom" in (state.get("base"), state.get("revert")):
            for key in ("base", "revert"):
                if state.get(key) == "custom":
                    state[key] = "default"
            await self.save(guild.id, state)
        await asyncio.to_thread(persona_custom.forget_guild, self.root, guild.id)

    async def apply(self, guild, actor_id, name):
        """Set a persona. Rechecks ownership after every wait. Returns notes for the reply."""
        member = guild.get_member(actor_id) or await guild.fetch_member(actor_id)
        require_server_owner(guild, member)
        name = lookup(name, beta=self.beta())
        state = self.current(guild.id)
        same = state.get("name", "default") == name
        if same and name == "custom":  # An edited look can be applied again.
            look = await self.look(guild.id)
            same = look is None or look["updated"] == state.get("custom")
        elif same and name != "default" and not state.get("styled"):
            same = False  # Put on before looks had name styles, or Discord refused the style last time.
        if same:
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
        extra, style = {}, persona.get("style")
        if name == "default":
            avatar = banner = bio = None
        elif name == "nowplaying":
            avatar, banner, bio, extra = await self.album_profile(guild)
        elif name == "custom":
            look = await self.look(guild.id)
            if look is None:
                raise UsageError(f"Make your own look first with `{self.prefix(guild)}persona custom`.")
            # Anything left empty stays as Actualic's usual one.
            avatar, banner, bio, extra = look["avatar"], look["banner"], look["bio"], {"custom": look["updated"]}
            style = look["style"]
        else:
            from community.persona_art import render

            avatar, banner = await asyncio.to_thread(render, name)
            bio = persona["bio"]
        notes = []
        edits = dict(avatar=avatar, banner=banner, bio=bio)
        if me.guild_permissions.change_nickname:
            if name == "default":
                edits["nick"] = state.get("previous_nick")  # Whatever the owner had before.
            elif name == "custom":
                before = me.nick if state.get("name", "default") == "default" else state.get("previous_nick")
                edits["nick"] = look["nick"] or before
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
            # Album changes keep the same style, and a plain name needs no request.
            kept = state.get("styled") and name == state.get("name") and name != "custom"
            if kept or not (style or state.get("styled")) or await self.style_name(guild, style, persona["label"]):
                if name != "default":
                    extra["styled"] = True
            else:
                notes.append("Discord didn’t accept the name style, so the name’s font and colours haven’t changed.")
        if name == "nowplaying":
            self.album_art[guild.id] = banner
        return notes, extra

    async def style_name(self, guild, style, label):
        """Set or clear the name's font, effect and colours here. The rest of the look stands if Discord refuses.

        discord.py has no option for this, and Discord's documentation doesn't list it.
        """
        fields = dict(display_name_font_id=style and style["font"], display_name_effect_id=style and style["effect"],
                      display_name_colors=style and style["colours"])
        try:
            async with asyncio.timeout(EDIT_TIMEOUT):
                await self.bot.http.edit_my_member(guild.id, reason=f"Persona: {label}", **fields)
        except (discord.HTTPException, TimeoutError, OSError) as error:
            log.warning("Persona name style failed (%s).", getattr(error, "status", type(error).__name__))
            return False
        return True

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
            field(embed, "Name style", persona_custom.style_text(persona["style"]))
            if bio:
                field(embed, "Bio" if persona["bio"] else "Album", bio, inline=False)
            embed.set_image(url="attachment://persona.png")
        embed.set_footer(text="Only changes Actualic in this server · the owner can switch any time")
        return embed

    def look_card(self, guild, look, notes=()):
        """The owner's own look as a card, with its pictures attached."""
        state = self.current(guild.id)
        if look is None:
            status = "Make your own look for Actualic in this server. **Edit** takes a name, a bio, a picture and a banner. **Name style** adds a font and colours."
        elif state.get("name") != "custom":
            status = "Saved, but not in use yet. **Use this look** puts it on Actualic in this server."
        elif state.get("custom") != look["updated"]:
            status = "You've changed this since you put it on. **Use this look** updates Actualic."
        else:
            status = "Actualic is wearing this look here."
        embed = card("Persona · Custom", status + ("\n\n" + "\n".join(notes) if notes else ""),
                     colour=PERSONAS["custom"]["colour"])
        embed.timestamp = None
        files = []
        if look:
            usual = "Actualic's usual one"
            field(embed, "Name", safe(look["nick"], 32) if look["nick"] else usual)
            field(embed, "Name style", persona_custom.style_text(look["style"]) if look["style"] else "Plain")
            field(embed, "Bio", safe(look["bio"], 400) if look["bio"] else usual, inline=False)
            missing = [label for key, label in (("avatar", "picture"), ("banner", "banner")) if not look[key]]
            if missing:
                field(embed, "Not set", f"The {' and '.join(missing)} will be Actualic's usual one"
                      + ("s." if len(missing) > 1 else "."), inline=False)
            for kind, show in (("avatar", embed.set_thumbnail), ("banner", embed.set_image)):
                if look[kind]:
                    name = f"{kind}.{'png' if persona_custom.picture_type(look[kind]) == 'image/png' else 'jpg'}"
                    files.append(discord.File(io.BytesIO(look[kind]), name))
                    show(url=f"attachment://{name}")
        embed.set_footer(text="Only changes Actualic in this server · animated pictures keep their first frame")
        return embed, files

    async def reply(self, send, guild, name, notes=()):
        if name == "custom":
            look = await self.look(guild.id)
            if look is None:
                raise UsageError(f"Make your own look first with `{self.prefix(guild)}persona custom`.")
            embed, files = self.look_card(guild, look, notes)
            return await send(embed=embed, files=files)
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

    @persona.command(name="custom", help="Server owner: give Actualic your own name, name style, picture, banner and bio here.")
    async def custom(self, ctx):
        require_server_owner(ctx.guild, ctx.author)
        look = await self.look(ctx.guild.id)
        embed, files = self.look_card(ctx.guild, look)
        view = CustomLook(ctx, self, look)
        view.message = await ctx.send(embed=embed, files=files, view=view)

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

    async def details(self, guild):
        """overview() with the owner's own look filled in, for the dashboard. Pictures are fetched separately."""
        result, look = self.overview(guild), await self.look(guild.id)
        result["custom"] = look and {
            "nick": look["nick"], "bio": look["bio"], "style": look["style"], "version": look["updated"],
            "avatar": bool(look["avatar"]), "banner": bool(look["banner"]),
            "changed": look["updated"] != self.current(guild.id).get("custom"),
        }
        result["fonts"], result["effects"] = (
            [{"id": key, "name": name} for key, name in names.items()]
            for names in (persona_custom.FONTS, persona_custom.EFFECTS))
        result["limits"] = {"nick": persona_custom.NAME_LIMIT, "bio": persona_custom.BIO_LIMIT}
        return result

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
                 "style": PERSONAS[key].get("style"),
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


class CustomLook(OwnedView):
    """The owner's own look: edit it, put it on, or delete it."""

    def __init__(self, ctx, cog, look):
        super().__init__(ctx)
        self.cog = cog
        self.refresh(look)

    def refresh(self, look):
        state = self.cog.current(self.ctx.guild.id)
        wearing = state.get("name") == "custom"
        self.look = look
        self.use.disabled = look is None or (wearing and state.get("custom") == look["updated"])
        self.delete.disabled = look is None or wearing

    async def redraw(self, interaction, notes=()):
        """Show the saved look again after the interaction has been deferred."""
        look = await self.cog.look(self.ctx.guild.id)
        self.refresh(look)
        embed, files = self.cog.look_card(self.ctx.guild, look, notes)
        await interaction.edit_original_response(embed=embed, attachments=files, view=self)

    @discord.ui.button(label="Edit", style=discord.ButtonStyle.primary)
    async def edit(self, interaction, button):
        await interaction.response.send_modal(CustomLookForm(self))

    @discord.ui.button(label="Name style", style=discord.ButtonStyle.secondary)
    async def restyle(self, interaction, button):
        await interaction.response.send_modal(NameStyleForm(self))

    @discord.ui.button(label="Use this look", style=discord.ButtonStyle.success)
    async def use(self, interaction, button):
        await interaction.response.defer()
        try:
            _, notes = await self.cog.apply(self.ctx.guild, interaction.user.id, "custom")
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await self.redraw(interaction, notes)

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger)
    async def delete(self, interaction, button):
        await interaction.response.defer()
        try:
            await self.cog.delete_look(self.ctx.guild, interaction.user.id)
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await self.redraw(interaction, ["Your look and its pictures are deleted."])


class CustomLookForm(discord.ui.Modal, title="Your look for Actualic"):
    def __init__(self, panel):
        super().__init__(timeout=600)
        self.panel = panel
        look = panel.look or {}
        self.nick = discord.ui.TextInput(required=False, max_length=persona_custom.NAME_LIMIT,
                                         default=look.get("nick"), placeholder="Actualic")
        self.bio = discord.ui.TextInput(required=False, max_length=persona_custom.BIO_LIMIT, default=look.get("bio"),
                                        style=discord.TextStyle.paragraph)
        self.avatar = discord.ui.FileUpload(required=False, min_values=0, max_values=1)
        self.banner = discord.ui.FileUpload(required=False, min_values=0, max_values=1)
        kept = "Leave empty to keep the one you have. " if look else ""
        for text, item, about in (
            ("Name", self.nick, "Leave empty for the usual name."),
            ("Bio", self.bio, "Shown on Actualic's profile in this server."),
            ("Picture", self.avatar, kept + "PNG, JPEG, WebP or GIF, up to 8 MB."),
            ("Banner", self.banner, kept + "Wide pictures work best, such as 1360 × 480."),
        ):
            self.add_item(discord.ui.Label(text=text, description=about, component=item))

    async def on_submit(self, interaction):
        panel = self.panel
        guild = panel.ctx.guild
        if interaction.guild_id != guild.id or interaction.user.id != panel.ctx.author.id:
            return
        await interaction.response.defer()
        try:
            pictures = {}
            for kind, upload in (("avatar", self.avatar), ("banner", self.banner)):
                for attachment in upload.values[:1]:
                    if attachment.size > persona_custom.MAX_BYTES:
                        raise UsageError(f"{attachment.filename} is over 8 MB. Choose a smaller one.")
                    pictures[kind] = await asyncio.wait_for(attachment.read(), 20)
            await panel.cog.update_look(guild, interaction.user.id, nick=self.nick.value, bio=self.bio.value,
                                        pictures=pictures)
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(f"Nothing was saved. {error}", ephemeral=True)
            return
        except (TimeoutError, discord.HTTPException):
            await interaction.followup.send("Nothing was saved, because Discord didn't hand over the picture. Try again.",
                                            ephemeral=True)
            return
        await panel.redraw(interaction)


class NameStyleForm(discord.ui.Modal, title="Name style"):
    """A font, an effect and its colours for Actualic's name."""

    def __init__(self, panel):
        super().__init__(timeout=600)
        self.panel = panel
        style = (panel.look or {}).get("style") or {}

        def choices(names, chosen):
            return [discord.SelectOption(label=name, value=str(key), default=key == chosen) for key, name in names.items()]

        self.effect = discord.ui.Select(options=[
            discord.SelectOption(label="Plain", value="0", description="Discord's normal name", default=not style),
            *choices(persona_custom.EFFECTS, style.get("effect"))])
        self.font = discord.ui.Select(options=choices(persona_custom.FONTS, style.get("font", 11)))
        self.colours = discord.ui.TextInput(required=False, max_length=60, placeholder="#FFB3D4 #C9A7FF",
                                            default=" ".join(f"#{c:06X}" for c in style.get("colours", ())) or None)
        for text, item, about in (
            ("Effect", self.effect, None),
            ("Font", self.font, None),
            ("Colours", self.colours, "Two for a gradient, one for anything else."),
        ):
            self.add_item(discord.ui.Label(text=text, description=about, component=item))

    async def on_submit(self, interaction):
        panel = self.panel
        guild = panel.ctx.guild
        if interaction.guild_id != guild.id or interaction.user.id != panel.ctx.author.id:
            return
        await interaction.response.defer()
        effect = self.effect.values[0] if self.effect.values else "0"
        style = (self.font.values[0] if self.font.values else 11, int(effect), self.colours.value)
        try:
            await panel.cog.update_look(guild, interaction.user.id, style=style)
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(f"Nothing was saved. {error}", ephemeral=True)
            return
        await panel.redraw(interaction)
