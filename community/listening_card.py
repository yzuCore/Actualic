import asyncio
from datetime import datetime, timezone
from io import BytesIO
import math
import time
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import discord
from discord.ext import commands
from PIL import Image, ImageDraw, ImageFont

from community.music_ui import covers
from community.song_clock import FAILED
from community.stats_fm import ADDRESS, GREEN, LinkPanel
from core import application_emojis as icons
from core.command_ui import OwnedView, UsageError, card, safe, usage_text
from core.modules import Module
from lastfm.artwork import MUSIC_HOSTS, trusted_artwork

PERIODS = {"today": "Today", "week": "Last 7 days", "month": "Last 30 days", "life": "All time"}
DAYS = {"week": 7, "month": 30}
ZONES = {
    "Pacific/Honolulu": "Hawaii", "America/Anchorage": "Alaska", "America/Los_Angeles": "Los Angeles, Vancouver",
    "America/Denver": "Denver, Calgary", "America/Phoenix": "Arizona", "America/Chicago": "Chicago, Texas",
    "America/Mexico_City": "Mexico City", "America/New_York": "New York, Toronto", "America/Bogota": "Colombia, Peru",
    "America/Halifax": "Atlantic Canada", "America/Sao_Paulo": "Brazil, Argentina", "Europe/London": "UK, Ireland, Portugal",
    "Europe/Paris": "Central Europe", "Africa/Lagos": "West Africa", "Europe/Athens": "Greece, Finland, Romania",
    "Africa/Johannesburg": "South Africa", "Europe/Istanbul": "Turkey, Saudi Arabia, Moscow", "Asia/Dubai": "UAE",
    "Asia/Karachi": "Pakistan", "Asia/Kolkata": "India", "Asia/Bangkok": "Thailand, Vietnam, Jakarta",
    "Asia/Singapore": "Singapore, Philippines, China", "Asia/Tokyo": "Japan, Korea", "Australia/Sydney": "Sydney, Melbourne",
    "Pacific/Auckland": "New Zealand",
}


def local(zone):
    try:
        return ZoneInfo(zone) if zone else timezone.utc
    except ZoneInfoNotFoundError:
        return timezone.utc


def window(period, zone, now):
    if period == "life":
        return {"range": "lifetime"}
    if period == "today":
        start = datetime.fromtimestamp(now, local(zone)).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    else:
        start = now - DAYS[period] * 86400
    return {"after": int(start * 1000), "before": int(now * 1000)}


def lasted(ms):
    minutes = int(ms // 60000)
    return f"{minutes // 60:,}h {minutes % 60}m" if minutes >= 60 else f"{minutes}m"


def hour_name(hour):
    return f"{hour % 12 or 12}{'am' if hour < 12 else 'pm'}"


def count(number, word):
    return f"{number:,} {word}{'' if number == 1 else 's'}"


async def optional(request):
    try:
        return await request
    except FAILED:
        return None


async def collect(stats, profile, period, zone):
    now = time.time()
    root, when = f"{ADDRESS}users/{quote(profile, safe='')}/", window(period, zone, now)

    async def items(path, **params):
        answer, _ = await stats.ask(root + path, **params)
        return answer["items"] if answer else None

    async def before():
        if period not in DAYS:
            return None
        span = DAYS[period] * 86400000
        return await items("streams/stats", after=when["after"] - span, before=when["after"])

    async def hours():
        return await items("streams/stats/dates", timeZone=zone, **when) if zone else None

    try:
        async with asyncio.TaskGroup() as group:
            total = group.create_task(items("streams/stats", **when))
            rest = [group.create_task(optional(request)) for request in (
                before(), hours(), items("top/artists", limit=1, **when), items("top/genres", limit=1, **when))]
    except* aiohttp.ClientResponseError as errors:
        if any(error.status == 403 for error in errors.exceptions):
            raise UsageError("Your listening stats are private. In stats.fm's privacy settings, make your streams and stats "
                             "public, then try again.") from None
        raise UsageError("stats.fm isn't responding right now. Try again in a minute.") from None
    except* FAILED:
        raise UsageError("stats.fm isn't responding right now. Try again in a minute.") from None
    if total.result() is None:
        raise UsageError("stats.fm can't find your profile any more. Connect it again with `.statsfm`.")
    return (total.result(), *(task.result() for task in rest))


def amounts(rows, first, last):
    return [((rows or {}).get(str(number)) or {}).get("durationMs", 0) for number in range(first, last + 1)]


def blend(colour, back, share):
    return tuple(round(back[i] + (colour[i] - back[i]) * share) for i in range(3))


def draw_clock(hours, days, colour):
    scale, back, faint = 2, (24, 25, 30), (150, 153, 163)
    size = width, height = 900 * scale, 400 * scale
    colour = ((colour >> 16) & 255, (colour >> 8) & 255, colour & 255)
    if max(colour) < 150:
        colour = blend((255, 255, 255), colour, 0.45)
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    pen = ImageDraw.Draw(image)
    pen.rounded_rectangle((0, 0, width - 1, height - 1), 28 * scale, fill=back)
    label, big = ImageFont.load_default(19 * scale), ImageFont.load_default(40 * scale)
    middle = (225 if days else 450) * scale, height // 2
    inner, outer = 74 * scale, 160 * scale
    most, peak = max(hours), hours.index(max(hours))
    for hour, amount in enumerate(hours):
        share, start = amount / most, hour * 15 - 90
        for reach, fill in ((outer, blend(colour, back, 0.1)),
                            (inner + (outer - inner) * max(share, 0.06), blend(colour, back, 1 if hour == peak else 0.3 + share * 0.4))):
            if amount or reach == outer:
                pen.pieslice((middle[0] - reach, middle[1] - reach, middle[0] + reach, middle[1] + reach), start + 1.2, start + 13.8, fill=fill)
    hole = inner - 5 * scale
    pen.ellipse((middle[0] - hole, middle[1] - hole, middle[0] + hole, middle[1] + hole), fill=back)
    for hour in (0, 6, 12, 18):
        angle, away = math.radians(hour * 15 - 90), outer + (17 if hour % 12 == 0 else 32) * scale
        pen.text((middle[0] + math.cos(angle) * away, middle[1] + math.sin(angle) * away), hour_name(hour), faint, label, "mm")
    pen.text((middle[0], middle[1] - 8 * scale), hour_name(peak), (255, 255, 255), big, "mm")
    pen.text((middle[0], middle[1] + 26 * scale), "busiest", faint, label, "mm")
    if days:
        left, floor, tall, most = 480 * scale, 322 * scale, 236 * scale, max(days)
        for number, amount in enumerate(days):
            x, share = left + number * 54 * scale, amount / most
            box = x, floor - max(tall * share, 6 * scale), x + 36 * scale, floor
            pen.rounded_rectangle(box, 6 * scale, fill=blend(colour, back, 1 if share == 1 else 0.3 + share * 0.4 if amount else 0.1))
            pen.text((x + 18 * scale, floor + 24 * scale), "MTWTFSS"[number], faint, label, "mm")
    output = BytesIO()
    image.resize((900, 400), Image.Resampling.LANCZOS).save(output, "PNG")
    return output.getvalue()


async def picture_of(stats, artist):
    image = artist.get("image")
    if not image and artist.get("id"):
        answer, _ = await stats.ask(f"{ADDRESS}artists/{int(artist['id'])}/albums", limit=10)
        image = next((row["image"] for row in (answer or {}).get("items") or () if row.get("image")), None)
    return image if trusted_artwork(image, hosts=MUSIC_HOSTS) else None


async def make_page(stats, member, profile, period, zone):
    total, previous, when, artists, genres = await collect(stats, profile, period, zone)
    title = icons.prefix("statsfm_logo", f"{safe(member.display_name, 80)}'s listening · {PERIODS[period]}", limit=256)
    if not total["count"]:
        return card(title, "Nothing played yet." if period == "today" else "Nothing played in this time.", colour=GREEN), None
    kinds = total["cardinality"]
    lines = [f"## {lasted(total['durationMs'])}",
             " · ".join((count(total["count"], "play"), count(kinds["tracks"], "song"), count(kinds["artists"], "artist")))]
    if previous and previous["count"]:
        change = total["durationMs"] - previous["durationMs"]
        lines.append(f"-# {lasted(abs(change))} {'more' if change > 0 else 'less'} than the {DAYS[period]} days before"
                     if abs(change) >= 60000 else f"-# The same as the {DAYS[period]} days before")
    embed = card(title, "\n".join(lines), colour=GREEN)
    colour = None
    if artists:
        top, artist = artists[0], artists[0]["artist"]
        detail = lasted(top["playedMs"]) if top.get("playedMs") else count(top["streams"], "play") if top.get("streams") else ""
        embed.add_field(name="Top artist", value=f"**{safe(artist['name'], 200)}**" + (f"\n{detail}" if detail else ""))
        if image := await optional(picture_of(stats, artist)):
            embed.set_thumbnail(url=image)
            colour = await optional(covers.get(image))
    if genres:
        embed.add_field(name="Top genre", value=f"**{safe(genres[0]['genre']['tag'], 200).capitalize()}**")
    if colour is not None:
        embed.colour = colour
    if not zone:
        embed.set_footer(text="Pick your time zone to see when you listen.")
        return embed, None
    hours, days = amounts((when or {}).get("hours"), 0, 23), amounts((when or {}).get("weekDays"), 1, 7)
    if not any(hours):
        return embed, None
    embed.set_image(url="attachment://listening.png")
    return embed, await asyncio.to_thread(draw_clock, hours, days if period != "today" else None, embed.colour.value)


class ZonePicker(discord.ui.View):
    def __init__(self, panel):
        super().__init__(timeout=180)
        self.panel = panel
        now = datetime.now(timezone.utc)
        self.pick.options = [discord.SelectOption(
            label=label, value=zone, default=zone == panel.zone,
            description=f"{now.astimezone(local(zone)):%H:%M} now" if local(zone) is not timezone.utc else None)
            for zone, label in ZONES.items()]

    @discord.ui.select(placeholder="Where are you?", options=[discord.SelectOption(label="Loading")])
    async def pick(self, interaction, select):
        await interaction.response.defer()
        zone = select.values[0]
        if not await self.panel.stats.set_zone(interaction.user.id, zone):
            await interaction.edit_original_response(content="stats.fm isn't connected any more, so there was nothing to save.", view=None)
            return
        await interaction.edit_original_response(content=f"✅ Your time zone is **{ZONES[zone]}**.", view=None)
        await self.panel.use_zone(zone)

    async def on_error(self, interaction, error, item):
        await self.panel.on_error(interaction, error, item)


class ListeningView(OwnedView):
    def __init__(self, ctx, stats, profile, zone):
        super().__init__(ctx)
        self.stats, self.profile, self.zone = stats, profile, zone
        self.period, self.pages = "week", {}
        self.arrange()

    def arrange(self):
        for period, button in (("today", self.today), ("week", self.week), ("month", self.month), ("life", self.life)):
            button.disabled = period == self.period
            button.style = discord.ButtonStyle.primary if button.disabled else discord.ButtonStyle.secondary
        self.place.style = discord.ButtonStyle.secondary if self.zone else discord.ButtonStyle.success

    async def page(self, period):
        key = period, self.zone
        if key not in self.pages:
            self.pages[key] = await make_page(self.stats, self.ctx.author, self.profile, period, self.zone)
        return self.pages[key]

    @staticmethod
    def files(picture):
        return [discord.File(BytesIO(picture), "listening.png")] if picture else []

    async def turn(self, interaction, period):
        await interaction.response.defer()
        previous, self.period = self.period, period
        try:
            embed, picture = await self.page(period)
        except UsageError as error:
            if self.period == period:
                self.period = previous
            await interaction.followup.send(usage_text(self.ctx, str(error)), ephemeral=True)
            return
        if self.period == period:
            self.arrange()
            await interaction.edit_original_response(embed=embed, attachments=self.files(picture), view=self)

    async def use_zone(self, zone):
        self.zone, period = zone, self.period
        embed, picture = await self.page(period)
        if self.message and (self.zone, self.period) == (zone, period):
            self.arrange()
            await self.message.edit(embed=embed, attachments=self.files(picture), view=self)

    @discord.ui.button(label="Today")
    async def today(self, interaction, button):
        await self.turn(interaction, "today")

    @discord.ui.button(label="7 days")
    async def week(self, interaction, button):
        await self.turn(interaction, "week")

    @discord.ui.button(label="30 days")
    async def month(self, interaction, button):
        await self.turn(interaction, "month")

    @discord.ui.button(label="All time")
    async def life(self, interaction, button):
        await self.turn(interaction, "life")

    @discord.ui.button(label="Time zone")
    async def place(self, interaction, button):
        await interaction.response.send_message("Pick the place that shares your time.", view=ZonePicker(self), ephemeral=True)


class ListeningCard(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(aliases=["listeningtime"])
    @commands.cooldown(3, 30, commands.BucketType.user)
    async def listening(self, ctx):
        """See how long you've listened, your top artist and genre, and when you listen most."""
        stats = self.bot.stats_fm
        profile, zone = await stats.linked(ctx.author.id), await stats.zone(ctx.author.id)
        if profile is None:
            view = LinkPanel(ctx, stats, False, then=f"Use `{ctx.clean_prefix}listening` again to see your card.")
            view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)
            return
        view = ListeningView(ctx, stats, profile, zone)
        async with ctx.typing():
            embed, picture = await view.page(view.period)
        view.message = await ctx.send(embed=embed, files=view.files(picture), view=view, as_written=True)


MODULE = Module(
    name="listening-card",
    title="Listening card",
    summary="See how long you've listened and when, through stats.fm.",
    category="Music",
    cogs=(lambda ctx: ListeningCard(ctx.bot),),
    files=("community/listening_card.py",),
    configurable=False,
)
