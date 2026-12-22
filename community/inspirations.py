"""?inspirations: the bots whose ideas shaped Actualic, and what it is built on.

Other bots are named only, never with their branding, and only the idea is credited.
"""

from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_ui import card, field, send_pages

AEGIS_EXORION = "[Aegis / Exorion](https://exorion.xyz)"

FOOTER = "Ideas borrowed, nothing copied"

# (area, icon, line, [(idea, inspired by)])
AREAS = [
    ("Security", "security_panic", "Protection that can put things back.", [
        ("Anti-nuke and raid protection", "Wick, Security Bot and " + AEGIS_EXORION),
        ("Quarantine", AEGIS_EXORION),
        ("Server backups", "Xenon"),
        ("Verification", "Beemo and Captcha.bot"),
    ]),
    ("Moderation", "mod_warn", "For staff teams, with every decision recorded.", [
        ("Cases, warnings and logs", "Dyno, Carl-bot and YAGPDB"),
        ("Staff infractions", AEGIS_EXORION),
        ("Automod", "Dyno"),
    ]),
    ("Music", "lastfm_scrobble", "Your listening, with a bit of personality.", [
        ("Last.fm stats and Who Knows", ".fmbot and Chuu"),
        ("Queues and playback", "Rythm and Green-bot"),
        ("Yearly recap", "Spotify Wrapped"),
    ]),
    ("Community", "starboard_star", "Everyday server life, all free.", [
        ("Levels", "Tatsu and Arcane"),
        ("Voice rooms", "TempVoice"),
        ("Tickets and giveaways", "Ticket Tool and GiveawayBot"),
        ("Personas", "Greed"),
        ("Everything in one bot", "Bleed and Rival"),
    ]),
]

BUILT_WITH = [
    ("discord.py", "MIT", "The Discord library everything runs on"),
    ("Lavalink and Lavalink.py", "MIT", "Plays the music"),
    ("DizzyBot (john-9474)", "GPL-3.0", "The SoundCloud plugin is adapted from it"),
    ("aiohttp", "Apache-2.0", "Web requests and the dashboard"),
    ("Pillow", "MIT-CMU", "Cards, collages and artwork colours"),
    ("cryptography", "Apache-2.0 or BSD", "Encrypted chat backups"),
    ("Rich, psutil and python-dotenv", "MIT, BSD-3", "Behind the scenes"),
    ("Cloudflare Turnstile", "Service", "Checks people are people"),
]


def inspirations_page():
    embed = card(prefix("reply_info", "Actualic's inspirations", limit=256),
                 "Actualic is built from scratch, but plenty of good ideas came from other bots. Credit where it's due.",
                 colour=theme.PRIMARY)
    for area, emoji, line, ideas in AREAS:
        field(embed, prefix(emoji, area, limit=256),
              f"*{line}*\n" + "\n".join(f"**{idea}** · {source}" for idea, source in ideas), inline=False)
    embed.set_footer(text=FOOTER)
    return embed


def built_with():
    embed = card(prefix("diag_server", "Built with", limit=256),
                 "Actualic stands on these projects. Thank you to everyone who maintains them.", colour=theme.COMMUNITY)
    for name, licence, use in BUILT_WITH:
        field(embed, name, f"{use}\n`{licence}`")
    return embed


def pages():
    return [inspirations_page(), built_with()]


class Inspirations(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="inspirations", aliases=["credits"],
                             description="See which bots inspired Actualic and what it's built with.")
    async def inspirations(self, ctx):
        await send_pages(ctx, pages())
