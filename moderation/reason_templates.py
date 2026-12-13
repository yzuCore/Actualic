"""Saved moderation reasons: ?warn @member +spam posted 30 invites."""

import re

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import prefix
from core.command_ui import UsageError, card, field, safe
from core.modules import Module

SECTION = "reason_templates"
LIMIT = 25
TEXT_LENGTH = 300
NAME = re.compile(r"[a-z][a-z0-9-]{1,23}")
TOKEN = re.compile(r"\+([A-Za-z][A-Za-z0-9-]{1,23})(?=\s|$)")


def templates(bot, guild_id):
    return dict(bot.community.config(guild_id).get(SECTION, {}))


def expand_reason(bot, guild, reason):
    """Swap a leading +name for its saved text and keep anything written after it."""
    if guild is None or not isinstance(reason, str):
        return reason
    guild_id = guild.id
    match = TOKEN.match(reason.strip())
    if not match:
        return reason
    name = match.group(1).casefold()
    text = templates(bot, guild_id).get(name)
    if text is None:
        raise UsageError(f"There's no saved reason called `{name}`. See them with the `reasons` command.")
    extra = reason.strip()[match.end():].strip()
    return f"{text} · {extra}" if extra else text


def can_moderate(member):
    perms = member.guild_permissions
    return any((perms.manage_guild, perms.ban_members, perms.kick_members, perms.moderate_members,
                perms.manage_messages))


class ReasonTemplates(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def listing(self, ctx, heading, colour=theme.WARNING):
        saved = templates(self.bot, ctx.guild.id)
        p = ctx.clean_prefix
        example = f"`{p}warn @member +{next(iter(sorted(saved)), 'spam')} posted 30 invites`"
        intro = ("Start a reason with `+name` and Actualic fills in the saved text. "
                 "Anything after it is kept as extra detail." if saved else "No saved reasons yet.")
        embed = card(prefix("mod_warn", heading, limit=256), f"{intro}\n**Use one:** {example}", colour=colour)
        # One field per reason, so LIMIT must stay within Discord's 25 fields, and 25 of these
        # previews within its 6,000 characters per embed.
        for name, text in sorted(saved.items()):
            field(embed, f"+{name}", safe(text, 150), inline=False)
        embed.set_footer(text=f"{len(saved)}/{LIMIT} saved · {p}reasons add <name> <text> · {p}reasons remove <name>")
        return embed

    @commands.group(name="reasons", aliases=["reasontemplates"], invoke_without_command=True)
    @commands.guild_only()
    async def reasons(self, ctx):
        """Saved moderation reasons for warn, kick, ban and timeout."""
        if not (ctx.author.id == ctx.guild.owner_id or can_moderate(ctx.author)):
            raise commands.MissingPermissions(["moderate_members"])
        await ctx.send(embed=self.listing(ctx, "Saved reasons"))

    @reasons.command(name="add", aliases=["set", "edit"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def add(self, ctx, name: str, *, text: str):
        """Save or replace a reason: ?reasons add spam Spam or flooding."""
        name, text = name.casefold().lstrip("+"), " ".join(text.split())
        if not NAME.fullmatch(name):
            raise UsageError("Name it with 2 to 24 letters, numbers or dashes, starting with a letter.")
        if not 3 <= len(text) <= TEXT_LENGTH:
            raise UsageError(f"Write the reason in 3 to {TEXT_LENGTH} characters.")
        saved = templates(self.bot, ctx.guild.id)
        if name not in saved and len(saved) >= LIMIT:
            raise UsageError(f"This server already has {LIMIT} saved reasons. Remove one first.")
        replaced = name in saved
        await self.bot.community.change_entries(ctx.guild.id, SECTION, set_values={name: text})
        await ctx.send(embed=self.listing(ctx, f"Reason +{name} {'updated' if replaced else 'saved'}",
                                          theme.SUCCESS),
                       allowed_mentions=discord.AllowedMentions.none())

    @reasons.command(name="remove", aliases=["delete", "rm"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def remove(self, ctx, name: str):
        """Delete a saved reason. Past cases keep the text they were given."""
        name = name.casefold().lstrip("+")
        if name not in templates(self.bot, ctx.guild.id):
            raise UsageError(f"There's no saved reason called `{safe(name, 24)}`.")
        await self.bot.community.change_entries(ctx.guild.id, SECTION, remove=(name,))
        await ctx.send(embed=self.listing(ctx, f"Reason +{name} removed", theme.NEUTRAL))


def previews():
    from types import SimpleNamespace as NS

    def listing(saved, heading, colour=theme.WARNING):
        bot = NS(community=NS(config=lambda guild: {SECTION: saved}))
        return ReasonTemplates(bot).listing(NS(guild=NS(id=0), clean_prefix="?"), heading, colour)

    sample = {"spam": "Spam or flooding", "ads": "Advertising without permission",
              "nsfw": "Explicit content outside age-restricted channels"}
    full = {f"r{n:02d}" + "x" * 21: "w " * (TEXT_LENGTH // 2) for n in range(LIMIT)}
    return [
        ("Saved reasons", listing(sample, "Saved reasons")),
        ("A reason just saved", listing(sample, "Reason +spam saved", theme.SUCCESS)),
        ("None saved yet", listing({}, "Saved reasons")),
        ("Full: 25 reasons, longest names and text", listing(full, "Saved reasons")),
    ]


# Saved reasons live in the server's community settings, which go when Actualic leaves the
# server, and hold no member data, so the module needs no forget hooks.
MODULE = Module(
    name="saved-reasons",
    title="Saved moderation reasons",
    summary="Staff save reasons once and use them with +name in warn, kick, ban and timeout.",
    category="Moderation",
    cogs=(lambda ctx: ReasonTemplates(ctx.bot),),
    files=("moderation/reason_templates.py", "tests/test_reason_templates.py"),
    previews=previews,
)
