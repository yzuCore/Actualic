import re
import time
from urllib.parse import urlencode, urlsplit

import discord

from core import application_emojis as icons
from lastfm.lastfm_client import LastFmError, valid_auth_value


def objects(value):
    if isinstance(value, dict):
        return [value]
    return (
        [item for item in value if isinstance(item, dict)]
        if isinstance(value, list)
        else []
    )


def text_value(value, fallback="Unknown"):
    if isinstance(value, dict):
        value = value.get("#text") or value.get("name")
    return str(value) if value else fallback


def public_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value)
        return value if parsed.scheme in {"https", "http"} and parsed.hostname else None
    except ValueError:
        return None


def count(value):
    try:
        return max(0, int(value))
    except ValueError, TypeError:
        return 0


def username_value(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,15}", value or ""):
        raise LastFmError(
            "Use a Last.fm username containing 1-15 letters, numbers, underscores or hyphens."
        )
    return value


def track_query(value):
    parts = [part.strip() for part in (value or "").split("|", 1)]
    if len(parts) != 2 or not all(parts) or any(len(part) > 300 for part in parts):
        raise LastFmError(
            "Use `artist | track`, or leave it blank to use your latest track."
        )
    return parts


class AccountGeneration:
    pass


class PersonalView(discord.ui.View):
    def __init__(self, owner_id, *, timeout=180):
        super().__init__(timeout=timeout)
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "These controls belong to the person who requested them.",
                ephemeral=True,
            )
            return False
        if hasattr(self, "epoch") and self.epoch is not self.service.generation(
            self.owner_id
        ):
            await interaction.response.send_message(
                "That Last.fm panel expired. Open a new panel.", ephemeral=True
            )
            return False
        return True

    async def on_error(self, interaction, error, item):
        message = (
            str(error)
            if isinstance(error, LastFmError)
            else "That Last.fm action could not complete. Please try again."
        )
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)


class ColourModal(discord.ui.Modal, title="Last.fm embed colour"):
    colour = discord.ui.TextInput(
        label="Auto or hex colour, e.g. #9B59B6", max_length=7, min_length=4
    )

    def __init__(self, service, owner_id, epoch=None):
        super().__init__()
        self.service, self.owner_id = service, owner_id
        self.epoch = service.generation(owner_id) if epoch is None else epoch

    async def on_submit(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message(
                "This setting is not yours.", ephemeral=True
            )
            return
        try:
            await self.service.update_from_view(
                self.epoch, self.owner_id, "color", str(self.colour)
            )
        except LastFmError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(
            "Embed colour saved.",
            embed=self.service.preview(self.owner_id),
            ephemeral=True,
        )

    async def on_error(self, interaction, error):
        await interaction.response.send_message(
            "The colour could not be saved. Please try again.", ephemeral=True
        )


class SettingsView(PersonalView):
    def __init__(self, service, owner_id):
        super().__init__(owner_id)
        self.service = service
        self.epoch = service.generation(owner_id)

    @discord.ui.select(
        placeholder="Choose embed layout",
        options=[
            discord.SelectOption(label=label.title(), value=label)
            for label in ("detailed", "compact", "minimal")
        ],
    )
    async def layout(self, interaction, select):
        await self.service.update_from_view(
            self.epoch, self.owner_id, "layout", select.values[0]
        )
        await interaction.response.edit_message(
            embeds=self.service.settings_embeds(self.owner_id), view=self
        )

    @discord.ui.select(
        placeholder="Album artwork",
        options=[
            discord.SelectOption(label=label.title(), value=label)
            for label in ("thumbnail", "large", "off")
        ],
    )
    async def artwork(self, interaction, select):
        await self.service.update_from_view(
            self.epoch, self.owner_id, "artwork", select.values[0]
        )
        await interaction.response.edit_message(
            embeds=self.service.settings_embeds(self.owner_id), view=self
        )

    @discord.ui.select(
        placeholder="Toggle an option / cycle reactions",
        options=[
            discord.SelectOption(label=label, value=value)
            for label, value in (
                ("Show album", "album"),
                ("Show personal scrobbles", "scrobbles"),
                ("Show track controls", "buttons"),
                ("Show song bar", "bar"),
                ("Cycle reactions: off / heart / thumbs", "reactions"),
            )
        ],
    )
    async def toggle(self, interaction, select):
        key = select.values[0]
        settings = self.service.settings(self.owner_id)
        if key == "reactions":
            values = ("off", "heart", "thumbs")
            value = values[(values.index(settings[key]) + 1) % len(values)]
        else:
            value = "off" if settings[key] else "on"
        await self.service.update_from_view(self.epoch, self.owner_id, key, value)
        await interaction.response.edit_message(
            embeds=self.service.settings_embeds(self.owner_id), view=self
        )

    @discord.ui.button(label="Colour", style=discord.ButtonStyle.primary, row=3)
    async def colour(self, interaction, button):
        await interaction.response.send_modal(
            ColourModal(self.service, self.owner_id, self.epoch)
        )

    @discord.ui.button(label="Reset", style=discord.ButtonStyle.secondary, row=3)
    async def reset(self, interaction, button):
        await self.service.update_from_view(self.epoch, self.owner_id, "reset", None)
        await interaction.response.edit_message(
            embeds=self.service.settings_embeds(self.owner_id), view=self
        )


class TrackView(PersonalView):
    def __init__(self, service, owner_id, artist, track, loved=None):
        super().__init__(owner_id)
        self.service, self.artist, self.track = service, artist, track
        self.epoch = service.generation(owner_id)
        self.busy = False
        self.last_action = 0.0
        self.show_status(loved)
        self.words.emoji = icons.icon("music_lyrics")
        self.lyrics = None
        self.plain = None

    def show_status(self, loved):
        self.toggle_love.label = (
            "Loved" if loved is True else "Love" if loved is False else "Check love"
        )
        self.toggle_love.emoji = (
            icons.icon("lastfm_loved", "❤️") if loved is True else "🤍"
        )
        self.toggle_love.style = (
            discord.ButtonStyle.primary
            if loved is True
            else discord.ButtonStyle.secondary
        )
        self.loved_status = loved

    @discord.ui.button(label="Love", style=discord.ButtonStyle.secondary)
    async def toggle_love(self, interaction, button):
        self.service.require_generation(self.owner_id, self.epoch)
        if self.busy or time.monotonic() - self.last_action < 3:
            await interaction.response.send_message(
                "Please wait a moment before changing this track again.", ephemeral=True
            )
            return
        self.busy = True
        try:
            await interaction.response.defer()
            loved, changed = await self.service.toggle_love(
                self.owner_id,
                self.artist,
                self.track,
                self.loved_status,
                epoch=self.epoch,
            )
            self.service.require_generation(self.owner_id, self.epoch)
            self.show_status(loved)
            self.last_action = time.monotonic()
            await interaction.edit_original_response(view=self)
            if not changed:
                await interaction.followup.send(
                    "Love status refreshed. Press the button again to change it.",
                    ephemeral=True,
                )
        finally:
            self.busy = False

    @discord.ui.button(label="Lyrics", style=discord.ButtonStyle.secondary)
    async def words(self, interaction, button):
        from community.lyrics_command import CardLyrics

        self.service.require_generation(self.owner_id, self.epoch)
        if self.busy:
            await interaction.response.send_message("One moment, still finding the words.", ephemeral=True)
            return
        self.busy = True
        try:
            self.lyrics = self.lyrics or CardLyrics(self, self.service.bot, self.owner_id, self.artist, self.track)
            await self.lyrics.toggle(interaction)
        finally:
            self.busy = False

    async def on_timeout(self):
        if self.lyrics is not None:
            await self.lyrics.close()


class LoginView(PersonalView):
    def __init__(self, service, owner_id, token, nonce, expected=None):
        super().__init__(owner_id, timeout=600)
        self.service, self.token, self.nonce = service, token, nonce
        self.busy = False
        self.expected = expected
        url = "https://www.last.fm/api/auth/?" + urlencode(
            {"api_key": service.client.api_key, "token": token}
        )
        finish_button = self.finish
        self.clear_items()
        self.add_item(discord.ui.Button(label="1. Authorise on Last.fm", url=url))
        self.add_item(finish_button)

    @discord.ui.button(label="2. Finish linking", style=discord.ButtonStyle.success)
    async def finish(self, interaction, button):
        if self.busy or self.token is None:
            await interaction.response.send_message(
                "This authorisation is already being processed or has expired.",
                ephemeral=True,
            )
            return
        if self.service.pending.get(self.owner_id) != self.nonce:
            await interaction.response.send_message(
                "A newer login or account change replaced this request. Run ?fmlogin again.",
                ephemeral=True,
            )
            return
        self.busy = True
        await interaction.response.defer(ephemeral=True)
        try:
            result = await self.service.request(
                "auth.getSession", _signed=True, token=self.token
            )
            session = result.get("session", {})
            username, key = session.get("name"), session.get("key")
            if not valid_auth_value(key):
                raise LastFmError(
                    "Last.fm didn't finish signing you in. Run ?fmlogin again."
                )
            username_value(username)
            async with self.service.write_lock:
                if self.service.pending.get(self.owner_id) != self.nonce:
                    raise LastFmError(
                        "This login was cancelled or replaced. Run ?fmlogin again."
                    )
                if self.expected and username.casefold() != self.expected.casefold():
                    self.service.pending.pop(self.owner_id, None)
                    self.token = None
                    self.stop()
                    raise LastFmError(
                        "Last.fm authorised a different account. Start a new link with the correct account."
                    )
                await self.service.link(self.owner_id, username, key)
                self.service.pending.pop(self.owner_id, None)
            self.token = None
            self.stop()
            await interaction.edit_original_response(
                content=f"Linked **{discord.utils.escape_markdown(username)}**. You can now use Love and Unlove.",
                view=None,
            )
        finally:
            self.busy = False

    async def on_timeout(self):
        if self.service.pending.get(self.owner_id) == self.nonce:
            self.service.pending.pop(self.owner_id, None)
        self.token = None


def settings_card(settings, colour):
    def switch(on):
        return "**On**" if on else "Off"

    tint = "From the artwork" if settings["color"] == "auto" else f"`{settings['color'].upper()}`"
    embed = discord.Embed(title=icons.prefix("lastfm_brand", "Your Last.fm settings", limit=256), colour=colour)
    embed.add_field(name="Look", value=(
        f"Layout · **{settings['layout'].title()}**\n"
        f"Artwork · **{settings['artwork'].title()}**\n"
        f"Colour · {tint}"))
    embed.add_field(name="Shows", value=(
        f"Album · {switch(settings['album'])}\n"
        f"Your scrobbles · {switch(settings['scrobbles'])}\n"
        f"Track controls · {switch(settings['buttons'])}\n"
        f"Song bar · {switch(settings['bar'])}\n"
        f"Reactions · {switch(False) if settings['reactions'] == 'off' else '**' + settings['reactions'].title() + '**'}"))

    return embed
