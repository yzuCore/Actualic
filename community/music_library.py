"""Private personal voice-music library stored in one record per user."""

import asyncio
import re
from time import time

import discord
from discord.ext import commands

from core.theme import MUSIC
from core.command_ui import OwnedView, UsageError, card, safe
from database.storage import get_record, update_record

LIBRARY = "music_library.json"
MAX_TRACKS = 20


def playlist_name(value):
    key = value.strip().casefold()
    if key == "favourites":
        raise UsageError(
            "That name is already used for your favourite tracks. Choose another one."
        )
    if not re.fullmatch(r"[a-z0-9][a-z0-9 _-]{0,29}", key):
        raise UsageError(
            "Use a playlist name with 1–30 letters, numbers, spaces, dashes or underscores."
        )
    return key


def soundcloud_track(track):
    return getattr(track, "source_name", None) == "soundcloud"


def packed(track):
    if not soundcloud_track(track):
        return None
    encoded = getattr(track, "track", None)
    if isinstance(encoded, str) and 1 <= len(encoded) <= 4096:
        return (encoded, str(track.title)[:120])
    return None


def save_queue(path, user, name, tracks):
    def change(current):
        current = current or {}
        queues = current.setdefault("queues", {})
        if name in queues:
            raise UsageError(
                "That playlist already exists. Choose a new name or delete the old playlist first."
            )
        if len(queues) >= 8:
            raise UsageError(
                "You can save up to 8 playlists. Delete one before adding another."
            )
        queues[name] = tracks
        return current

    update_record(path, user, change)


def add_favourite(path, user, track):
    def change(current):
        current = current or {}
        items = current.setdefault("favourites", [])
        if not any(entry[0] == track[0] for entry in items):
            if len(items) >= MAX_TRACKS:
                raise UsageError(
                    "Your favourites are full. Clear them before adding another track."
                )
            items.append(track)
        return current

    update_record(path, user, change)


def record_play(path, user, title):
    def change(current):
        if not current or not current.get("keep_history"):
            return current
        current["history"] = [
            [int(time()), title[:120]],
            *current.get("history", [])[:19],
        ]
        return current

    # An opt-in check avoids a write transaction on the common disabled path.
    if (get_record(path, user) or {}).get("keep_history"):
        update_record(path, user, change)


def edit_playlist(path, user, name, *, rename=None, position=None):
    def change(current):
        queues = (current or {}).get("queues", {})
        if name not in queues:
            raise UsageError("You don't have a playlist with that name. `?library` lists yours.")
        if rename is not None:
            if rename in queues:
                raise UsageError("That playlist name is already in use.")
            queues[rename] = queues.pop(name)
        elif position is not None:
            tracks = queues[name]
            if not 1 <= position <= len(tracks):
                raise UsageError("Choose a track number shown in the playlist.")
            tracks.pop(position - 1)
        return current

    update_record(path, user, change)


class LibraryView(OwnedView):
    def __init__(self, ctx, path, names):
        super().__init__(ctx)
        self.path = path
        chooser = discord.ui.Select(
            placeholder="Choose a playlist",
            options=[
                discord.SelectOption(label=name, value=name) for name in names[:8]
            ],
        )
        chooser.callback = self.show
        self.add_item(chooser)

    async def show(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        name = self.children[0].values[0]
        state = (
            await asyncio.to_thread(get_record, self.path, interaction.user.id) or {}
        )
        tracks = state.get("queues", {}).get(name)
        if tracks is None:
            await interaction.followup.send(
                "That playlist was removed or renamed.", ephemeral=True
            )
            return
        rows = [
            f"`{index}.` {safe(title, 120)}"
            for index, (_, title) in enumerate(tracks, 1)
        ]
        await interaction.followup.send(
            embed=card(name, "\n".join(rows) or "No tracks.", colour=MUSIC),
            ephemeral=True,
        )


async def private_send(ctx, embed, *, view=None):
    try:
        message = await ctx.author.send(
            embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
        )
        if view:
            view.message = message
    except discord.Forbidden:
        raise UsageError("Turn on DMs to open your music library.") from None
    if ctx.guild:
        await ctx.send("📬 Sent your music library by DM.")


def install_library(bot, path, voice_action):
    @bot.group(
        invoke_without_command=True,
        case_insensitive=True,
        help="Review personal playlists, favourites and playback history.",
    )
    @commands.cooldown(5, 10, commands.BucketType.user)
    async def library(ctx):
        state = await asyncio.to_thread(get_record, path, ctx.author.id) or {}
        queues = state.get("queues", {})
        rows = [
            f"`{name}` · {len(items)} tracks"
            for name, items in list(queues.items())[:10]
        ]
        p = ctx.clean_prefix
        count = len(state.get("favourites", []))
        embed = card("Music library", f"**{len(queues)}** saved playlists · **{count}** favourite tracks", colour=MUSIC)
        if rows:
            if len(queues) > len(rows):
                rows.append("-# Use the menu to browse your other playlists.")
            embed.add_field(name="Your playlists", value="\n".join(rows), inline=False)
        else:
            embed.add_field(name="Save your first playlist", value=f"Play a track, then use `{p}library save NAME`.", inline=False)
        embed.add_field(name="Favourites", value=f"`{p}library {'play favourites' if count else 'favourite'}`", inline=False)
        embed.timestamp = None
        embed.remove_footer()
        names = list(queues)
        await private_send(
            ctx, embed, view=LibraryView(ctx, path, names) if names else None
        )

    @library.command(
        help="Save the current track and queued tracks as a private playlist."
    )
    @commands.guild_only()
    @commands.cooldown(2, 10, commands.BucketType.member)
    async def save(ctx, *, name: str):
        await voice_action(ctx, "save", playlist_name(name))

    @library.command(
        help="Add a private playlist or favourites to the current voice queue."
    )
    @commands.guild_only()
    @commands.cooldown(2, 10, commands.BucketType.member)
    async def play(ctx, *, name: str):
        name = name.strip().casefold()
        await voice_action(
            ctx, "play", name if name == "favourites" else playlist_name(name)
        )

    @library.command(help="Save the current track to your private favourites.")
    @commands.guild_only()
    async def favourite(ctx):
        await voice_action(ctx, "favourite", "")

    @library.command(
        help="Remove a personal playlist, or use favourites to clear that list."
    )
    async def delete(ctx, *, name: str):
        name = name.strip().casefold()
        name = name if name == "favourites" else playlist_name(name)

        def change(current):
            if not current:
                return None
            if name == "favourites":
                current.pop("favourites", None)
            else:
                current.get("queues", {}).pop(name, None)
            return current

        await asyncio.to_thread(update_record, path, ctx.author.id, change)
        await ctx.send("That entry is no longer in your library.")

    @library.command(help="Rename a private playlist. Quote names containing spaces.")
    async def rename(ctx, name: str, *, new_name: str):
        from core.command_input import reference_text

        await asyncio.to_thread(
            edit_playlist,
            path,
            ctx.author.id,
            playlist_name(name),
            rename=playlist_name(reference_text(new_name)),
        )
        await ctx.send("✅ Playlist renamed.")

    @library.command(
        name="remove", help="Remove one track by its number in your playlist."
    )
    async def remove_track(ctx, position: int, *, name: str):
        await asyncio.to_thread(
            edit_playlist, path, ctx.author.id, playlist_name(name), position=position
        )
        await ctx.send("✅ Track removed.")

    @library.command(
        help="View private playback history, turn it on, or turn it off and erase it."
    )
    async def history(ctx, mode: str = "status"):
        mode = mode.casefold()
        if mode in {"on", "off"}:

            def privacy(current):
                current = current or {}
                current["keep_history"] = mode == "on"
                if mode == "off":
                    current.pop("history", None)
                return current

            await asyncio.to_thread(update_record, path, ctx.author.id, privacy)
            await ctx.send(
                "Playback history enabled."
                if mode == "on"
                else "Playback history disabled and cleared."
            )
            return
        if mode != "status":
            raise UsageError("Choose on, off or status.")
        state = await asyncio.to_thread(get_record, path, ctx.author.id) or {}
        rows = [
            f"{safe(title, 120)} · <t:{stamp}:R>"
            for stamp, title in state.get("history", [])
        ]
        await private_send(
            ctx,
            card(
                "Tracks you queued that started playing",
                "\n".join(rows)
                or (
                    "No playback recorded yet."
                    if state.get("keep_history")
                    else "Playback history is off."
                ),
            ),
        )
