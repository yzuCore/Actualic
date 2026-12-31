import asyncio

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from core.command_ui import UsageError
from lastfm import track_lookup
from lastfm.account_views import username_value


RECOLOUR = (3, 60)


def fm_reply_is_private(ctx, interaction):
    if interaction.guild_id is None:
        return False
    if not interaction.permissions.use_external_apps:
        return True
    channel = getattr(interaction, "channel", None)
    if isinstance(channel, discord.Thread):
        channel = channel.parent
    guild = getattr(ctx, "guild", None)
    overwrites_for = getattr(channel, "overwrites_for", None)
    return bool(guild and overwrites_for and
                overwrites_for(guild.default_role).use_external_apps is False)


class NowPlaying:
    def __init__(self, features, request, users):
        self.features = features
        self.request = request
        self.users = users
        self.late = set()

    async def current(self, lastfm_username, *, include_recent=False, fresh=False):
        return await track_lookup.current_track(
            self.request, lastfm_username, include_recent=include_recent, fresh=fresh
        )

    async def artist_total(self, username, artist):
        return await track_lookup.artist_total(self.request, username, artist)

    async def track_total(self, username, artist, track):
        return await track_lookup.track_total(self.request, username, artist, track)

    async def send(self, ctx, *, fresh=False):
        record = self.users().get(str(ctx.author.id))
        interaction = getattr(ctx, "interaction", None)
        if not record or not record.get("verified"):
            login = "/fmlogin" if interaction else f"{ctx.clean_prefix}fmlogin"
            await ctx.send(f"Use `{login}` to link your Last.fm account.", ephemeral=bool(interaction))
            return
        private = False
        if interaction:
            private = fm_reply_is_private(ctx, interaction)
            if not interaction.response.is_done():
                await interaction.response.defer(ephemeral=private, thinking=True)
        username = record["lastfm_username"]
        try:
            track = await self.current(username, include_recent=True, fresh=fresh)
            if track is None:
                await ctx.send(
                    "Last.fm returned no recent tracks. If a song is playing, check that your music app is scrobbling."
                )
                return
        except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
            raise UsageError(
                "Last.fm isn't responding right now. Try again in a minute."
            ) from None
        embed, view = await self.card(ctx.author, username, track)
        message = await ctx.send(embed=embed, view=view)
        settings = self.features.settings(ctx.author.id)
        if settings["bar"] and track.get("now_playing") and (bars := getattr(self.features.bot, "song_bars", None)):
            bars.follow(ctx, message, view, track["song"], track["artist"])
        if embed.colour is None and track.get("cover") and settings["color"] == "auto":
            late = asyncio.create_task(self.recolour(ctx.author.id, message, view, track))
            self.late.add(late)
            late.add_done_callback(self.late.discard)
        if interaction is None or (not private and interaction.is_guild_integration() and ctx.guild and ctx.guild.me):
            await self.features.react(ctx.author.id, message)

    async def recolour(self, user_id, message, view, track):
        for wait in RECOLOUR:
            await asyncio.sleep(wait)
            if (colour := await self.features.artwork_colours.get(track["cover"])) is not None:
                break
        else:
            return
        if getattr(getattr(view, "lyrics", None), "words", None) is not None:
            return
        bars = getattr(self.features.bot, "song_bars", None)
        bar = bars.cards.get(user_id, (None,))[0] if bars else None
        embed = message.embeds[0].copy()
        embed.colour = colour
        if bar is not None and bar.message.id == message.id:
            bar.plain = embed
            if bar.shown:
                return
        try:
            await message.edit(embed=embed)
        except discord.HTTPException:
            pass

    async def card(self, member, username, track):
        generation = self.features.generation(member.id)

        async def track_details():
            try:
                return await self.features.track_metadata(
                    username, track["artist"], track["song"]
                )
            except aiohttp.ClientError, asyncio.TimeoutError, ValueError:
                return None, None

        async def artist_total():
            return (
                await self.artist_total(username, track["artist"])
                if settings["scrobbles"]
                else None
            )

        settings = self.features.settings(member.id)
        artwork_colour, scrobbles, (track_scrobbles, loved) = await asyncio.gather(
            self.features.track_colour(member.id, track),
            artist_total(),
            (
                track_details()
                if settings["scrobbles"] or settings["buttons"]
                else asyncio.sleep(0, result=(None, None))
            ),
        )
        if generation is not self.features.generation(member.id):
            raise UsageError(
                "Your Last.fm account changed while loading the track. Run the command again."
            )
        embed = self.features.render_track(
            member.id,
            username,
            track,
            scrobbles,
            member.display_avatar.url,
            artwork_colour=artwork_colour,
            track_scrobbles=track_scrobbles,
            display_name=getattr(member, "display_name", None),
        )
        return embed, self.features.track_view(member.id, track, loved)


@commands.command(
    name="setfm",
    help="Link your Last.fm account through Last.fm.",
)
@commands.cooldown(2, 60, commands.BucketType.user)
async def setfm(ctx, lastfm_username):
    try:
        await ctx.bot.lastfm_features.login(ctx, expected=username_value(lastfm_username))
    except ValueError as error:
        raise UsageError(str(error)) from None


@commands.command(
    name="verifyfm", help="Prove you own the account by approving Actualic on Last.fm."
)
@commands.cooldown(2, 60, commands.BucketType.user)
async def verifyfm(ctx):
    record = ctx.bot.now_playing.users().get(str(ctx.author.id), {})
    try:
        await ctx.bot.lastfm_features.login(ctx, expected=record.get("lastfm_username"))
    except ValueError as error:
        raise UsageError(str(error)) from None


@commands.hybrid_command(
    name="fm",
    help="Share your current track, album artwork and personal scrobble counts.",
)
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@commands.cooldown(3, 5, commands.BucketType.user)
@commands.max_concurrency(4, per=commands.BucketType.default, wait=False)
async def fm(ctx):
    await ctx.bot.now_playing.send(ctx)


@commands.command(
    aliases=["fmrefresh"],
    help="Check Last.fm directly and show your latest track if playback looks out of sync.",
)
@commands.cooldown(1, 10, commands.BucketType.user)
@commands.max_concurrency(2, per=commands.BucketType.default, wait=False)
async def outofsync(ctx):
    await ctx.bot.now_playing.send(ctx, fresh=True)


def install(bot):
    for command in (setfm, verifyfm, fm, outofsync):
        bot.add_command(command)
