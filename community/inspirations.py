"""?inspirations: the bots and projects whose ideas shaped Actualic, and what it is built on.

Other bots are named only, never with their branding, and only the idea is credited.
"""

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import icon, prefix
from core.command_ui import OwnedView, card, embed_limits, embed_text, field

FOOTER = "Ideas borrowed, nothing copied: every feature was built from scratch"

# (key, menu label, icon, colour, title, intro, [(inspired by, idea, Actualic's take)])
AEGIS_EXORION = '[Aegis / Exorion](https://exorion.xyz)'

AREAS = [
    ("security", "Security and recovery", "security_panic", theme.SECURITY, "Security and recovery",
     "Protection that explains itself and recovers what it can.",
     [("Wick, Security Bot and " + AEGIS_EXORION, "Anti-nuke and raid protection",
       "Off until you choose a preset, with quarantine and staff exemptions you control."),
      (AEGIS_EXORION, "Quarantine",
       "Containment that records changes for authorised staff to review and release."),
      ("Xenon", "Server backups",
       "Deleted channels are rebuilt from Actualic's own records, and chat backups check who could see a channel "
       "before anything is reposted."),
      ("Beemo and Captcha.bot", "Verification gates",
       "Web verification with Turnstile, without collecting IP addresses or device fingerprints.")]),
    ("moderation", "Moderation and staff", "mod_warn", theme.INFORMATION, "Moderation and staff",
     "Tools for staff teams, with every decision recorded.",
     [("Dyno, Carl-bot and YAGPDB", "Cases, warnings and logs",
       "Numbered cases with severity, appeals and receipts members can actually read."),
      (AEGIS_EXORION, "Staff infractions",
       "Private, numbered records that distinguish the action, reason, staff member and issuing moderator."),
      ("Dyno", "Automod",
       "Word filters with per-server rules, plus scam-link and image checks."),
      ("Original", "Permission doctor",
       "Finds risky permissions, explains them and re-plans before every change it makes.")]),
    ("music", "Music and Last.fm", "lastfm_scrobble", theme.MUSIC, "Music and Last.fm",
     "Listening stats and playback with a bit of personality.",
     [(".fmbot and Chuu", "Last.fm stats, charts and Who Knows",
       "An opt-in listening index, artwork-coloured cards, milestones and discovery dates."),
      ("Rythm and Green-bot", "Queues and playback controls",
       "SoundCloud playback with personal libraries and shared mixtapes."),
      ("Spotify Wrapped", "A yearly recap",
       "Actualic Wrapped, built from your own opted-in listening.")]),
    ("community", "Community", "starboard_star", theme.COMMUNITY, "Community",
     "Everyday server life, all free.",
     [("Tatsu and Arcane", "Levels and rewards",
       "Text XP and role rewards with no paid tier, and server Wrapped for the year."),
      ("TempVoice", "Temporary voice rooms",
       "Rooms the bot manages with checked actions, so owners never get broad server permissions."),
      ("Ticket Tool and GiveawayBot", "Tickets and giveaways",
       "Ticket panels, giveaways, role panels, starboard, birthdays and confessions.")]),
    ("identity", "Identity", "starboard_featured", theme.PRIMARY, "Identity",
     "The parts that make Actualic feel like Actualic.",
     [("Bleed and Rival", "Doing a lot in one bot",
       "One bot for security, moderation, music and community, with one look across all of it."),
      ("Greed", "Personas",
       "Per-server looks for Actualic's name, avatar and banner, including seasonal themes."),
      ("Original", "The control centre",
       "A terminal console for running Actualic, with an animated eye that shows how the bots are doing.")]),
]

BUILT_WITH = [
    ("discord.py", "MIT", "The Discord library everything runs on"),
    ("Lavalink and Lavalink.py", "MIT", "The audio server and its Python client"),
    ("DizzyBot (john-9474)", "GPL-3.0", "The SoundCloud plugin is adapted from its source"),
    ("aiohttp", "Apache-2.0", "Web requests and the dashboard server"),
    ("Pillow", "MIT-CMU", "Cards, collages and artwork colours"),
    ("cryptography", "Apache-2.0 or BSD", "Encrypted chat backups"),
    ("Rich, psutil and python-dotenv", "MIT, BSD-3", "Console output, process stats and configuration"),
    ("Cloudflare Turnstile", "Service", "Bot checks on the verification website"),
]


def titled(name, text):
    return prefix(name, text, limit=256)


def cover():
    embed = card(titled("reply_info", "Actualic's inspirations"),
                 "Actualic is built from scratch, but plenty of good ideas came from elsewhere. "
                 "These pages credit the bots that inspired each area, say what Actualic does its own way, "
                 "and list the open-source projects it runs on.", colour=theme.PRIMARY)
    for _, label, emoji, _, _, intro, _ in AREAS:
        field(embed, prefix(emoji, label, limit=256), intro, inline=False)
    field(embed, prefix("diag_server", "Built with", limit=256), "The libraries and services behind it.", inline=False)
    field(embed, "Browse", "Use the menu or the arrows below.", inline=False)
    embed.set_footer(text=FOOTER)
    return embed


def area_page(area):
    _, _, emoji, colour, title, intro, entries = area
    embed = card(titled(emoji, title), intro, colour=colour)
    for source, idea, take in entries:
        field(embed, idea, f"**Inspired by** {source}\n**Actualic's take** {take}", inline=False)
    embed.set_footer(text=FOOTER)
    return embed


def built_with():
    embed = card(titled("diag_server", "Built with"),
                 "Actualic stands on these projects. Thank you to everyone who maintains them.",
                 colour=theme.NEUTRAL)
    for name, licence, use in BUILT_WITH:
        field(embed, name, f"{use}\n`{licence}`")
    embed.set_footer(text="Licences are listed as published by each project")
    return embed


def pages():
    return [cover(), *(area_page(area) for area in AREAS), built_with()]


LABELS = ["Overview", *(area[1] for area in AREAS), "Built with"]
ICONS = ["reply_info", *(area[2] for area in AREAS), "diag_server"]


class InspirationsView(OwnedView):
    def __init__(self, ctx, pages):
        super().__init__(ctx)
        self.pages, self.page = pages, 0
        self.jump = discord.ui.Select(placeholder="Jump to a page", row=0, options=[
            discord.SelectOption(label=label, value=str(index), emoji=icon(ICONS[index]))
            for index, label in enumerate(LABELS)])
        self.jump.callback = self.jumped
        self.add_item(self.jump)
        self.refresh()

    def refresh(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1
        for option in self.jump.options:
            option.default = option.value == str(self.page)

    def embed(self):
        embed = self.pages[self.page].copy()
        embed.set_footer(text=f"{embed.footer.text} · Page {self.page + 1}/{len(self.pages)}")
        return embed_limits(embed)

    async def show(self, interaction):
        self.refresh()
        me = getattr(interaction.guild, "me", None)
        channel = interaction.channel
        if me is not None and channel is not None and not channel.permissions_for(me).embed_links:
            await interaction.response.edit_message(content=embed_text(self.embed()), embed=None, view=self)
        else:
            await interaction.response.edit_message(content=None, embed=self.embed(), view=self)

    async def jumped(self, interaction):
        self.page = int(self.jump.values[0])
        await self.show(interaction)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        await self.show(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction, button):
        self.page = min(len(self.pages) - 1, self.page + 1)
        await self.show(interaction)


class Inspirations(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="inspirations", aliases=["credits"],
                             description="See which bots inspired Actualic and what it's built with.")
    async def inspirations(self, ctx):
        view = InspirationsView(ctx, pages())
        view.message = await ctx.send(embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none())
