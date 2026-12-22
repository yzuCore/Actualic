"""?inspirations: the bots whose ideas shaped Actualic, and what it is built on.

Other bots are named only, never with their branding, and only the idea is credited.
"""

from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_ui import card, field, send_pages

AEGIS_EXORION = "[Aegis / Exorion](https://exorion.xyz)"

# (area, icon, [(idea, inspired by)])
AREAS = [
    ("Security", "security_panic", [
        ("Anti-nuke and raid protection", "Wick, Security Bot and " + AEGIS_EXORION),
        ("Quarantine", AEGIS_EXORION),
        ("Server backups", "Xenon"),
        ("Verification", "Beemo and Captcha.bot"),
    ]),
    ("Moderation", "mod_warn", [
        ("Cases, warnings and logs", "Dyno, Carl-bot and YAGPDB"),
        ("Staff infractions", AEGIS_EXORION),
        ("Automod", "Dyno"),
    ]),
    ("Music", "lastfm_scrobble", [
        ("Last.fm stats and Who Knows", ".fmbot and Chuu"),
        ("Queues and playback", "Rythm and Green-bot"),
        ("Yearly recap", "Spotify Wrapped"),
    ]),
    ("Community", "starboard_star", [
        ("Levels", "Tatsu and Arcane"),
        ("Voice rooms", "TempVoice"),
        ("Tickets and giveaways", "Ticket Tool and GiveawayBot"),
        ("Personas", "Greed"),
        ("Everything in one bot", "Bleed and Rival"),
    ]),
]

BUILT_WITH = [
    ("discord.py", "MIT"),
    ("Lavalink and Lavalink.py", "MIT"),
    ("DizzyBot (john-9474), adapted for SoundCloud", "GPL-3.0"),
    ("aiohttp", "Apache-2.0"),
    ("Pillow", "MIT-CMU"),
    ("cryptography", "Apache-2.0 or BSD"),
    ("Rich, psutil and python-dotenv", "MIT, BSD-3"),
    ("Cloudflare Turnstile", "Service"),
]


def inspirations_page():
    embed = card(prefix("reply_info", "Inspirations", limit=256), colour=theme.PRIMARY)
    for area, emoji, ideas in AREAS:
        field(embed, prefix(emoji, area, limit=256), "\n".join(f"**{idea}** · {source}" for idea, source in ideas),
              inline=False)
    return embed


def built_with():
    return card(prefix("diag_server", "Built with", limit=256),
                "\n".join(f"**{name}** · {licence}" for name, licence in BUILT_WITH), colour=theme.NEUTRAL)


def pages():
    return [inspirations_page(), built_with()]


class Inspirations(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="inspirations", aliases=["credits"],
                             description="See which bots inspired Actualic and what it's built with.")
    async def inspirations(self, ctx):
        await send_pages(ctx, pages())
