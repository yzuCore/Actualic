import asyncio
import io
import math
import re

import discord
from PIL import Image, ImageDraw

from core import theme
from core.access import require_music
from core.command_ui import OwnedView, UsageError, card, safe

BANDS = (25, 40, 63, 100, 160, 250, 400, 630, 1000, 1600, 2500, 4000, 6300, 10000, 16000)
RANGES = {"bass": range(0, 5), "mids": range(5, 11), "treble": range(11, 15), "all": range(15)}
RANGE_WORDS = {"low": "bass", "lows": "bass", "mid": "mids", "middle": "mids", "high": "treble", "highs": "treble", "everything": "all"}
RANGE_NAMES = {"bass": "Bass", "mids": "Mids", "treble": "Treble", "all": "Everything"}
LOUDEST = 12
SAVED, NAME = 10, 24
SECTION = "music_eqs"
NUMBER = re.compile(r"([+-]?)(\d{1,2}(?:\.\d+)?)(?:db)?", re.IGNORECASE)
HERTZ = re.compile(r"(\d{1,5}(?:\.\d+)?)(k?)(?:hz)?", re.IGNORECASE)

SOUNDS = {
    "flat": ("Flat", (0,) * 15),
    "bass": ("Bass booster", (6, 6, 5, 4, 3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0)),
    "bigbass": ("Big bass", (10, 10, 9, 7, 4, 1, -1, -1, 0, 0, 0, 0, 1, 1, 1)),
    "deep": ("Deep", (5, 5, 4, 3, 3, 2, 2, 1, 0, -1, -2, -3, -4, -5, -5)),
    "lessbass": ("Bass reducer", (-8, -7, -6, -5, -3, -1, 0, 0, 0, 0, 0, 0, 0, 0, 0)),
    "treble": ("Treble booster", (0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 6)),
    "lesstreble": ("Treble reducer", (0, 0, 0, 0, 0, 0, 0, 0, -1, -2, -3, -5, -6, -7, -8)),
    "vocals": ("Vocal booster", (-3, -3, -2, -2, -1, 1, 3, 4, 5, 4, 3, 2, 0, -1, -2)),
    "speech": ("Spoken word", (-8, -7, -5, -2, 0, 1, 2, 3, 4, 5, 4, 3, 1, -1, -3)),
    "loudness": ("Loudness", (6, 5, 4, 2, 0, -1, -2, -2, -1, 0, 1, 3, 4, 5, 4)),
    "warm": ("Warm", (2, 2, 3, 3, 3, 2, 1, 1, 0, 0, -1, -2, -2, -3, -3)),
    "bright": ("Bright", (-1, -1, -1, 0, 0, 0, 0, 0, 1, 2, 3, 4, 4, 5, 5)),
    "smallspeakers": ("Small speakers", (-6, -4, 1, 4, 5, 4, 2, 1, 0, 0, 1, 2, 2, 1, 0)),
    "latenight": ("Late night", (-7, -6, -5, -3, -1, 0, 1, 2, 2, 2, 1, 0, -1, -2, -3)),
    "oldradio": ("Old radio", (-12, -12, -12, -9, -4, 0, 3, 5, 5, 4, 1, -5, -10, -12, -12)),
}
GENRES = {
    "acoustic": ("Acoustic", (3, 4, 4, 3, 2, 1, 1, 1, 2, 2, 3, 3, 3, 3, 2)),
    "classical": ("Classical", (3, 3, 3, 2, 2, 1, 0, -1, -1, 0, 1, 2, 3, 3, 3)),
    "dance": ("Dance", (4, 6, 6, 4, 1, 0, 1, 2, 3, 3, 3, 3, 3, 3, 1)),
    "drumandbass": ("Drum & bass", (6, 7, 6, 4, 1, -1, -2, -1, 0, 1, 2, 3, 4, 4, 3)),
    "electronic": ("Electronic", (4, 5, 4, 2, 0, -1, -2, 0, 1, 1, 1, 2, 4, 5, 5)),
    "hiphop": ("Hip-hop", (5, 5, 4, 3, 2, -1, -1, -1, 0, 1, 1, 0, 1, 2, 3)),
    "indie": ("Indie", (2, 2, 2, 1, 1, 0, 1, 2, 2, 2, 2, 3, 3, 2, 2)),
    "jazz": ("Jazz", (4, 4, 3, 2, 2, -1, -2, -2, 0, 1, 2, 2, 3, 3, 4)),
    "latin": ("Latin", (4, 4, 3, 1, 0, 0, -1, -1, -1, -1, 0, 1, 3, 4, 5)),
    "lofi": ("Lo-fi", (3, 4, 4, 3, 3, 2, 2, 1, 0, -1, -2, -4, -6, -8, -9)),
    "lounge": ("Lounge", (-3, -2, -1, 0, 1, 3, 4, 3, 2, 0, -1, -1, 1, 2, 1)),
    "metal": ("Metal", (4, 5, 5, 4, 1, -2, -3, -2, 0, 2, 4, 5, 5, 4, 3)),
    "piano": ("Piano", (3, 2, 1, 1, 2, 2, 1, 1, 2, 3, 3, 3, 4, 3, 3)),
    "pop": ("Pop", (-2, -1, 0, 1, 2, 3, 4, 4, 4, 3, 2, 0, -1, -1, -1)),
    "reggae": ("Reggae", (5, 5, 5, 3, 1, -1, -2, 0, 1, 2, 3, 3, 2, 2, 1)),
    "rnb": ("R&B", (3, 6, 6, 5, 3, 0, -2, -2, -1, 1, 2, 2, 3, 3, 4)),
    "rock": ("Rock", (5, 5, 4, 3, 2, 0, -1, -1, 0, 1, 2, 3, 4, 4, 4)),
}
PRESETS = {**SOUNDS, **GENRES}
QUICK = tuple(key for key in PRESETS if key not in {
    "deep", "warm", "bright", "oldradio", "latenight", "indie", "drumandbass", "reggae"})
FLAT = {"key": "flat", "title": "Flat", "bands": [0] * 15}


def plain(text):
    return re.sub(r"[^a-z0-9]", "", text.casefold().replace("&", "and"))


NAMES = {**{plain(title): key for key, (title, _) in PRESETS.items()}, **{key: key for key in PRESETS},
         "off": "flat", "reset": "flat", "normal": "flat", "bassboost": "bass", "dnb": "drumandbass", "edm": "electronic",
         "rap": "hiphop", "podcast": "speech", "vocal": "vocals"}


def current(player):
    fetch = getattr(player, "fetch", None)
    state = fetch("eq") if fetch else None
    return state if isinstance(state, dict) else FLAT


def gains(bands):
    room = min(6, max(0, *bands) / 2)
    return [round(max(-0.25, min(1.0, (10 ** ((level - room) / 20) - 1) / 4)), 4) for level in bands]


async def set_levels(player, bands, key="custom", title="Custom"):
    from lavalink import Equalizer

    bands = [round(max(-LOUDEST, min(LOUDEST, level)), 1) for level in bands]
    if any(bands):
        await player.set_filter(Equalizer(gains(bands)))
    else:
        await player.remove_filter(Equalizer)
        key, title = ("flat", "Flat") if key == "custom" else (key, title)
    player.store("eq", {"key": key, "title": title, "bands": bands})


def saved_presets(bot, guild_id):
    community = getattr(bot, "community", None)
    saved = community.config(guild_id).get(SECTION) if community is not None and hasattr(community, "config") else None
    return saved if isinstance(saved, dict) else {}


def find(text, saved=None):
    text = str(text).strip()
    wanted = text.removeprefix("saved:").casefold()
    if not text.startswith("saved:") and (key := NAMES.get(plain(text))):
        return key, *PRESETS[key]
    for name, bands in (saved or {}).items():
        if name.casefold() == wanted:
            return f"saved:{name}", name, bands
    return None


def level(text):
    found = NUMBER.fullmatch(text.replace("\u2212", "-"))
    if found is None:
        return None
    value = float(found[2]) * (-1 if found[1] == "-" else 1)
    if abs(value) > LOUDEST:
        raise UsageError(f"Levels go from -{LOUDEST} to {LOUDEST}.")
    return value


def bands_for(text):
    text = text.casefold()
    if (name := RANGE_WORDS.get(text, text)) in RANGES:
        return RANGES[name]
    found = HERTZ.fullmatch(text)
    hertz = float(found[1]) * (1000 if found[2] else 1) if found else 0
    if not 15 <= hertz <= 22000:
        return None
    return (min(range(15), key=lambda band: abs(math.log(BANDS[band] / hertz))),)


def valid_levels(value):
    return (isinstance(value, list) and len(value) == 15
            and all(type(one) in (int, float) and -LOUDEST <= one <= LOUDEST for one in value))


def label(hertz):
    return f"{hertz / 1000:g}k" if hertz >= 1000 else str(hertz)


def groups(saved):
    made = [["Your server's", [[f"saved:{name}", name] for name in saved]]] if saved else []
    return made + [["Sound", [[key, title] for key, (title, _) in SOUNDS.items()]],
                   ["Genre", [[key, title] for key, (title, _) in GENRES.items()]]]


def curve(bands, steps):
    points = []
    for index in range(steps):
        at = index / (steps - 1) * 14
        left = min(13, int(at))
        part = (1 - math.cos((at - left) * math.pi)) / 2
        points.append(bands[left] * (1 - part) + bands[left + 1] * part)
    return points


def draw(state):
    from lastfm.wrapped_card import BACKGROUND, BORDER, MUTED, SECONDARY, TEXT, font, rgb

    size, scale = (900, 400), 2
    width, height = (side * scale for side in size)
    image = Image.new("RGB", (width, height), BACKGROUND)
    pen = ImageDraw.Draw(image)
    left, right, top, bottom = 70 * scale, width - 30 * scale, 76 * scale, height - 48 * scale
    middle = (top + bottom) / 2

    def across(band):
        return left + (right - left) * band / 14

    def down(value):
        return middle - value / LOUDEST * (bottom - top) / 2

    pen.text((28 * scale, 22 * scale), str(state["title"]), font=font(28 * scale, True), fill=TEXT)
    for value in (12, 6, 0, -6, -12):
        pen.line((left, down(value), right, down(value)), fill=BORDER, width=scale * (2 if value == 0 else 1))
        pen.text((left - 12 * scale, down(value)), f"{value:+d}" if value else "0", font=font(14 * scale), fill=MUTED, anchor="rm")
    bands, colour = state["bands"], rgb(theme.BRAND)
    line = [(left + (right - left) * n / 279, down(value)) for n, value in enumerate(curve(bands, 280))]
    shade = Image.new("L", image.size, 0)
    ImageDraw.Draw(shade).polygon([(left, bottom), *line, (right, bottom)], fill=70)
    image.paste(colour, mask=shade)
    pen.line(line, fill=colour, width=5 * scale, joint="curve")
    for band, value in enumerate(bands):
        x, y, r = across(band), down(value), 7 * scale
        pen.ellipse((x - r, y - r, x + r, y + r), fill=TEXT, outline=colour, width=3 * scale)
        pen.text((x, bottom + 14 * scale), label(BANDS[band]), font=font(14 * scale), fill=SECONDARY, anchor="mt")
    output = io.BytesIO()
    image.resize(size, Image.Resampling.LANCZOS).save(output, "PNG")
    output.seek(0)
    return output


def levels_text(bands):
    return "\n".join(" · ".join(f"**{label(BANDS[band])}** {bands[band]:+g}" for band in RANGES[name]) for name in ("bass", "mids", "treble"))


async def panel_page(state, pictures):
    embed = card("Equaliser", None if pictures else f"**{safe(state['title'], 40)}**\n{levels_text(state['bands'])}", colour=theme.BRAND)
    if not pictures:
        return embed, []
    embed.set_image(url="attachment://eq.png")
    return embed, [discord.File(await asyncio.to_thread(draw, state), "eq.png", description=f"{state['title']}: " + ", ".join(
        f"{label(hertz)}Hz {value:+g}" for hertz, value in zip(BANDS, state["bands"])))]


class SaveName(discord.ui.Modal, title="Save this sound"):
    name = discord.ui.TextInput(label="Name", max_length=NAME)

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    async def on_submit(self, interaction):
        await self.panel.press(interaction, lambda player: self.panel.eq.save(self.panel.ctx.guild, player, str(self.name)))


class Panel(OwnedView):
    def __init__(self, ctx, eq, state):
        super().__init__(ctx)
        self.timeout = 900
        self.eq, self.part, self.busy = eq, "bass", False
        self.arrange(state)

    def arrange(self, state):
        def options(presets):
            return [discord.SelectOption(label=title, value=key, default=key == state["key"]) for key, title in presets]

        mine = [(f"saved:{name}", name) for name in saved_presets(self.eq.bot, self.ctx.guild.id)]
        self.sounds.options = options([(key, title) for key, (title, _) in SOUNDS.items()] + mine)
        self.genres.options = options((key, title) for key, (title, _) in GENRES.items())
        self.bands.options = [discord.SelectOption(label=f"Change: {name}", value=key, default=key == self.part) for key, name in (
            *RANGE_NAMES.items(), *((str(hertz), f"{label(hertz)}Hz") for hertz in BANDS))]

    async def press(self, interaction, run):
        await interaction.response.defer()
        if self.busy:
            return
        self.busy = True
        try:
            state = await self.eq.change(interaction.guild, interaction.user, interaction.channel, run)
            self.arrange(state)
            embed, files = await panel_page(state, self.eq.pictures(interaction.channel))
            await interaction.edit_original_response(embed=embed, view=self, attachments=files)
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        finally:
            self.busy = False

    async def choose(self, interaction, select):
        await self.press(interaction, lambda player: self.eq.use(self.ctx.guild, player, select.values[0]))

    @discord.ui.select(placeholder="Sound", row=0, options=[discord.SelectOption(label="Flat")])
    async def sounds(self, interaction, select):
        await self.choose(interaction, select)

    @discord.ui.select(placeholder="Genre", row=1, options=[discord.SelectOption(label="Rock")])
    async def genres(self, interaction, select):
        await self.choose(interaction, select)

    @discord.ui.select(placeholder="Band", row=2, options=[discord.SelectOption(label="Bass")])
    async def bands(self, interaction, select):
        self.part = select.values[0]
        for option in select.options:
            option.default = option.value == self.part
        await interaction.response.edit_message(view=self)

    async def step(self, interaction, amount):
        async def run(player):
            levels = list(current(player)["bands"])
            for band in bands_for(self.part):
                levels[band] += amount
            await set_levels(player, levels)

        await self.press(interaction, run)

    @discord.ui.button(label="−3", row=3)
    async def much_less(self, interaction, button):
        await self.step(interaction, -3)

    @discord.ui.button(label="−1", row=3)
    async def less(self, interaction, button):
        await self.step(interaction, -1)

    @discord.ui.button(label="+1", row=3)
    async def more(self, interaction, button):
        await self.step(interaction, 1)

    @discord.ui.button(label="+3", row=3)
    async def much_more(self, interaction, button):
        await self.step(interaction, 3)

    @discord.ui.button(label="Flat", row=3)
    async def reset(self, interaction, button):
        await self.press(interaction, lambda player: self.eq.use(self.ctx.guild, player, "flat"))

    @discord.ui.button(label="Save", style=discord.ButtonStyle.primary, row=4)
    async def keep(self, interaction, button):
        await interaction.response.send_modal(SaveName(self))


def require_eq(bot, guild, member, channel):
    for action in ("filter", "eq"):
        require_music(bot, guild, member, channel, action)


class Equaliser:
    def __init__(self, bot, locks, validate_voice, require_dj):
        self.bot, self.locks, self.validate_voice, self.require_dj = bot, locks, validate_voice, require_dj

    @staticmethod
    def pictures(channel):
        return channel.permissions_for(channel.guild.me).attach_files

    def player(self, guild):
        audio = vars(self.bot).get("audio")
        player = audio.player_manager.get(guild.id) if audio else None
        if player is None or not player.is_connected:
            raise UsageError("Nothing is playing right now. Start a song with `.play`.")
        return player

    async def change(self, guild, member, channel, run):
        async with self.locks.setdefault(guild.id, asyncio.Lock()):
            if self.bot.feature_state.data.get("maintenance"):
                raise UsageError("Actualic is being worked on. Try again soon.")
            voice = member.voice.channel if member.voice else None
            if voice is None or not self.validate_voice(guild, member, voice):
                raise UsageError("Join the voice channel Actualic is in, then try again.")
            self.require_dj(guild, member)
            require_eq(self.bot, guild, member, channel)
            player = self.player(guild)
            await run(player)
            return current(player)

    async def use(self, guild, player, name):
        found = find(name, saved_presets(self.bot, guild.id))
        if found is None:
            raise UsageError("There's no preset called that. `.eq presets` lists them.")
        key, title, bands = found
        await set_levels(player, bands, key, title)

    async def save(self, guild, player, name):
        from community.slurs import has_slur

        name, saved = " ".join(name.split()), saved_presets(self.bot, guild.id)
        same = next((old for old in saved if old.casefold() == name.casefold()), None)
        if not 1 <= len(name) <= NAME or has_slur(name) or not re.search(r"\w", name):
            raise UsageError(f"Choose a different name, up to {NAME} characters.")
        if plain(name) in NAMES or name.casefold() in {*RANGES, *RANGE_WORDS, "presets", "list", "save", "delete"}:
            raise UsageError("That name is already used. Choose another.")
        if same is None and len(saved) >= SAVED:
            raise UsageError(f"This server has {SAVED} saved sounds. Delete one with `.eq delete <name>` first.")
        bands = list(current(player)["bands"])
        await self.bot.community.change_entries(guild.id, SECTION, set_values={name: bands},
                                                remove=(same,) if same and same != name else ())
        player.store("eq", {"key": f"saved:{name}", "title": name, "bands": bands})

    async def delete(self, guild, player, name):
        found = find(f"saved:{name}", saved_presets(self.bot, guild.id))
        if found is None:
            raise UsageError("This server has no saved sound called that.")
        await self.bot.community.change_entries(guild.id, SECTION, remove=(found[1],))
        if current(player)["key"] == found[0]:
            player.store("eq", {**current(player), "key": "custom", "title": "Custom"})

    def wanted(self, guild, query):
        words = query.split()
        first, rest = words[0].casefold(), " ".join(words[1:])
        if first in ("save", "delete") and rest:
            return lambda player: (self.save if first == "save" else self.delete)(guild, player, rest)
        if len(words) == 15 and all(NUMBER.fullmatch(word) for word in words):
            levels = [level(word) for word in words]
            return lambda player: set_levels(player, levels)
        amount = level(words[-1]) if len(words) == 2 else None
        if amount is not None:
            bands = bands_for(words[0])
            if bands is None:
                raise UsageError("Say which part to change: `bass`, `mids`, `treble`, or a frequency such as `100` or `4k`.")

            async def run(player):
                levels = list(current(player)["bands"])
                for band in bands:
                    levels[band] = amount
                await set_levels(player, levels)

            return run
        return lambda player: self.use(guild, player, query)

    def listing(self, guild, prefix):
        saved = saved_presets(self.bot, guild.id)
        lines = [f"**Sound**\n{' · '.join(title for title, _ in SOUNDS.values())}",
                 f"**Genre**\n{' · '.join(title for title, _ in GENRES.values())}"]
        if saved:
            lines.insert(0, f"**This server's**\n{' · '.join(safe(name, NAME) for name in saved)}")
        return card("Presets", "\n\n".join(lines) + f"\n\n-# `{prefix}eq rock` uses one. `{prefix}eq save <name>` keeps your own.",
                    colour=theme.BRAND)


def install(bot, locks, validate_voice, require_dj):
    from discord.ext import commands

    eq = Equaliser(bot, locks, validate_voice, require_dj)

    @bot.command(name="eq", aliases=["equaliser", "equalizer"],
                 help="Shape the sound with 15 bands and lots of presets: eq rock, eq bass 4, eq 100 -3, eq save <name>.")
    @commands.guild_only()
    async def eq_command(ctx, *, query: str = ""):
        if not bot.community.enabled(ctx.guild.id, "music"):
            raise UsageError("Music is turned off in this server. An administrator can turn it on with `.modules music on`.")
        query = query.strip()
        if query.casefold() in ("presets", "list"):
            await ctx.send(embed=eq.listing(ctx.guild, ctx.clean_prefix))
            return
        state = (await eq.change(ctx.guild, ctx.author, ctx.channel, eq.wanted(ctx.guild, query)) if query
                 else current(eq.player(ctx.guild)))
        embed, files = await panel_page(state, eq.pictures(ctx.channel))
        view = Panel(ctx, eq, state)
        view.message = await ctx.send(embed=embed, files=files, view=view)

    return eq_command
