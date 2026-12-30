import asyncio
import re

import discord
from discord.ext import commands
from discord.ext.commands.view import StringView

from core import theme
from core.aliases import approved, find
from core.command_input import owner_settings_only
from core.command_ui import BriefUsageError, OwnedView, UsageError, card, field, safe
from core.help_catalogue import CATEGORIES, TOPICS
from core.modules import Module
from core.permissions import has_permission

SECTION = "access"
MOST_RULES, MOST_PLACES = 60, 15
OPEN = {"access", "help", "mydata", "forgetprofile", "privacy"}
MUSIC = {"toggle": "pause", "filter": "musicfilter", "preset": "musicfilter", "up": "movequeue"}
MENUS = {"Quote message": "quote", "Download media": "download", "Save for channel recovery": "recovermessages"}


class AccessDenied(commands.CheckFailure):
    pass


def plain(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def modules():
    found = {plain(category): (category, frozenset(names)) for category, names in CATEGORIES.items()}
    topics = [(topic, frozenset(names)) for pages in TOPICS.values() for topic, names in pages.items()]
    titles = [plain(topic) for topic, _ in topics]
    for topic, names in topics:
        key = plain(topic)
        if titles.count(key) == 1:
            found.setdefault(key, (topic, names))
    return found


def rules_of(bot, guild_id):
    community = getattr(bot, "community", None)
    saved = community.config(guild_id).get(SECTION) if community is not None and guild_id is not None else None
    return saved if isinstance(saved, dict) else {}


def covering(rules, name):
    words = name.split()
    keys = {"command " + " ".join(words[:end]) for end in range(1, len(words) + 1)}
    chosen = [rule for key, rule in rules.items() if key in keys]
    if any(key.startswith("module ") for key in rules):
        chosen += [rules[key] for short, (_, names) in modules().items() if words[0] in names and (key := f"module {short}") in rules]
    return [rule for rule in chosen if isinstance(rule, dict)]


def limited(bot, name):
    command = bot.get_command(name)
    return bool(command) and approved(command) and not owner_settings_only(command) and name.split()[0] not in OPEN


def places(channel):
    parent = getattr(channel, "parent", None)
    return {getattr(channel, "id", None), getattr(channel, "parent_id", None), getattr(channel, "category_id", None),
            getattr(parent, "category_id", None)} - {None}


def can_reach(member, channel):
    allowed = channel.permissions_for(member)
    return allowed.view_channel and allowed.send_messages


def any_of(mentions):
    return mentions[0] if len(mentions) == 1 else ", ".join(mentions[:-1]) + " or " + mentions[-1]


def problem(bot, guild, member, channel, name):
    if guild is None or member is None or has_permission(member, "administrator"):
        return None
    rules = rules_of(bot, guild.id)
    if not rules or not limited(bot, name):
        return None
    mine = {role.id for role in getattr(member, "roles", ())}
    for rule in covering(rules, name):
        roles, channels = rule.get("roles") or (), rule.get("channels") or ()
        if roles and not mine.intersection(roles):
            known = [role.mention for role_id in roles if (role := guild.get_role(role_id))]
            return (f"In this server you need {any_of(known)} to use it." if known else
                    "The role it needs has been deleted. Ask an administrator to update it.")
        if not channels:
            continue
        known = [found for channel_id in channels if (found := guild.get_channel(channel_id))]
        if channel is None and any(can_reach(member, found) for found in known):
            continue
        if channel is None or not places(channel).intersection(channels):
            return (f"In this server it only works in {any_of([found.mention for found in known])}." if known else
                    "The channel it works in has been deleted. Ask an administrator to update it.")
    return None


def require(bot, guild, member, channel, name):
    if reason := problem(bot, guild, member, channel, name):
        raise UsageError(f"`{name}` is limited here. {reason}")


def require_music(bot, guild, member, channel, action):
    require(bot, guild, member, channel, MUSIC.get(action.partition(":")[0], action.partition(":")[0]))


def summary(bot, guild, name):
    if guild is None or not limited(bot, name):
        return ""
    return " · ".join(described(guild, rule) for rule in covering(rules_of(bot, guild.id), name))


def described(guild, rule):
    roles = [role.mention if (role := guild.get_role(number)) else "a deleted role" for number in rule.get("roles") or ()]
    channels = [found.mention if (found := guild.get_channel(number)) else "a deleted channel"
                for number in rule.get("channels") or ()]
    return " ".join(part for part in (any_of(roles) if roles else "", f"in {any_of(channels)}" if channels else "") if part)


def words_of(text):
    view, words = StringView(text), []
    while not view.eof:
        view.skip_ws()
        if not view.eof:
            words.append(view.get_quoted_word())
    return words


def place_of(guild, word):
    if match := re.fullmatch(r"<(@&|#)(\d{1,20})>", word):
        return guild.get_role(int(match[2])) if match[1] == "@&" else guild.get_channel(int(match[2]))
    if re.fullmatch(r"\d{15,20}", word):
        return guild.get_role(int(word)) or guild.get_channel(int(word))
    name = word.casefold()
    found = [] if name.startswith("#") else [role for role in guild.roles if role.name.casefold() == name.removeprefix("@")]
    if not name.startswith("@"):
        found += [channel for channel in guild.channels if channel.name.casefold() == name.removeprefix("#")]
    if len(found) > 1:
        raise UsageError(f"More than one role or channel is called **{safe(word, 80)}**. @mention the role, or pick the channel after typing #.")
    return found[0] if found else None


class ResetAll(OwnedView):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog

    @discord.ui.button(label="Remove every limit", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        self.stop()
        if not has_permission(interaction.user, "administrator"):
            await interaction.response.send_message("Only administrators can change this.", ephemeral=True)
            return
        await interaction.response.defer()
        await asyncio.to_thread(self.cog.bot.community.change, self.ctx.guild.id, **{SECTION: {}})
        await interaction.edit_original_response(
            embed=card(None, "✅ Every limit is gone. Commands work as they normally do.", colour=theme.SUCCESS), view=None)


class Access(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.told = commands.CooldownMapping.from_cooldown(1, 10, lambda ctx: (ctx.guild.id, ctx.author.id))

    async def bot_check(self, ctx):
        reason = ctx.guild and problem(self.bot, ctx.guild, ctx.author, ctx.channel, ctx.command.qualified_name)
        if reason:
            error = AccessDenied(reason)
            error.quiet = getattr(ctx, "interaction", None) is None and bool(self.told.update_rate_limit(ctx))
            raise error
        return True

    def title(self, key):
        kind, _, name = key.partition(" ")
        return f"`{name}`" if kind == "command" else f"**{modules().get(name, (name.title(),))[0]}**"

    def thing(self, guild, words, *, kinds=("module", "command")):
        for end in range(min(len(words), 4), 0, -1):
            text = " ".join(words[:end])
            if "module" in kinds and plain(text) in modules():
                return f"module {plain(text)}", end
            command = find(self.bot, guild.id, text.removeprefix(".").removeprefix("?")) if "command" in kinds else None
            if command and len(command.qualified_name.split()) >= end:
                return self.command_key(command), end
        if kinds == ("module",):
            raise UsageError("Choose one of these: " + ", ".join(sorted(title for title, _ in modules().values())) + ".")
        raise UsageError(f"There's nothing called **{safe(words[0], 60)}** to limit.")

    def command_key(self, command):
        if not limited(self.bot, command.qualified_name):
            why = "Only the server owner can use it already." if owner_settings_only(command) else "It has to stay open to everyone."
            raise BriefUsageError(f"`{command.qualified_name}` can't be limited. {why}")
        return f"command {command.qualified_name}"

    async def save(self, guild, keys, places_added):
        def change(current):
            current = current or {}
            rules = current.setdefault(SECTION, {})
            for key in keys:
                rule = rules.setdefault(key, {"roles": [], "channels": []})
                for place in places_added:
                    chosen = rule["roles" if guild.get_role(place.id) else "channels"]
                    if place.id not in chosen:
                        chosen.append(place.id)
                if max(len(rule["roles"]), len(rule["channels"])) > MOST_PLACES:
                    raise UsageError(f"Choose up to {MOST_PLACES} roles and {MOST_PLACES} channels.")
            if len(rules) > MOST_RULES:
                raise UsageError(f"This server already limits {MOST_RULES} commands and modules. Remove one first.")
            return current

        await asyncio.to_thread(self.bot.community.state.mutate, guild.id, change)

    async def show(self, ctx, keys):
        rules = rules_of(self.bot, ctx.guild.id)
        lines = [f"{self.title(key)} · {described(ctx.guild, rules[key])}" for key in keys if key in rules]
        text = "\n".join(lines) if lines else f"{self.title(keys[0])} isn't limited. Anyone who can normally use it can."
        embed = card(None, f"🔒 {text}" if lines else text)
        if lines:
            embed.set_footer(text=f"Administrators can always use everything. Undo: {ctx.clean_prefix}access reset {keys[0].partition(' ')[2]}")
        await ctx.send(embed=embed)

    async def limit(self, ctx, text, kind):
        words = words_of(text)
        if not words:
            raise UsageError("Say what to limit first.")
        key, size = self.thing(ctx.guild, words, kinds=(kind,))
        chosen = [self.place(ctx.guild, word) for word in words[size:]]
        if chosen:
            await self.save(ctx.guild, [key], chosen)
        await self.show(ctx, [key])

    def place(self, guild, word):
        found = place_of(guild, word)
        if found is None:
            raise UsageError(f"There's no role or channel called **{safe(word, 80)}** here. @mention the role, or type # and pick the channel.")
        if found.id == guild.id:
            raise UsageError("Everyone can already use it unless you choose a role. To remove a limit, use `access reset`.")
        return found

    async def limit_to(self, ctx, place, text):
        keys, words = [], words_of(text)
        if not words:
            rules = rules_of(self.bot, ctx.guild.id)
            part = "roles" if ctx.guild.get_role(place.id) else "channels"
            names = [self.title(key) for key, rule in sorted(rules.items()) if place.id in (rule.get(part) or ())]
            await ctx.send(embed=card(None, f"{place.mention} · {', '.join(names)}" if names else f"Nothing is limited to {place.mention}."))
            return
        while words:
            key, size = self.thing(ctx.guild, words)
            keys.append(key)
            words = words[size:]
        await self.save(ctx.guild, keys, [place])
        await self.show(ctx, list(dict.fromkeys(keys)))

    @commands.group(name="access", invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access(self, ctx):
        """Choose which roles can use a command or module, and in which channels."""
        await self.listing(ctx)

    @access.command(name="command")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_command(self, ctx, *, command: str):
        """Limit a command to some roles or channels."""
        await self.limit(ctx, command, "command")

    @access.command(name="module")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_module(self, ctx, *, module: str):
        """Limit a whole module, such as Music or Games, to some roles or channels."""
        await self.limit(ctx, module, "module")

    @access.command(name="role")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_role(self, ctx, role: str, *, commands: str = ""):
        """Limit several commands to one role, or see what's limited to it."""
        found = self.place(ctx.guild, role)
        if not ctx.guild.get_role(found.id):
            raise UsageError("That's a channel. Use `access channel` for it.")
        await self.limit_to(ctx, found, commands)

    @access.command(name="channel")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_channel(self, ctx, channel: str, *, commands: str = ""):
        """Limit several commands to one channel or category, or see what's limited to it."""
        found = self.place(ctx.guild, channel)
        if ctx.guild.get_role(found.id):
            raise UsageError("That's a role. Use `access role` for it.")
        await self.limit_to(ctx, found, commands)

    @access.command(name="list")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_list(self, ctx):
        """See everything that's limited in this server."""
        await self.listing(ctx)

    async def listing(self, ctx):
        rules, p = rules_of(self.bot, ctx.guild.id), ctx.clean_prefix
        if not rules:
            await ctx.send(embed=card("🔒 Command access", f"Nothing is limited here.\n\n`{p}access command play @DJ #music`\n"
                                      f"`{p}access module games #bot-games`\n-# Administrators can always use everything."))
            return
        embed = card("🔒 Command access")
        for kind, title in (("module", "Modules"), ("command", "Commands")):
            lines = [f"{self.title(key)} · {described(ctx.guild, rule)}" for key, rule in sorted(rules.items()) if key.startswith(kind)]
            text, part = "", 0
            for line in lines:
                if len(text) + len(line) > 1000:
                    field(embed, title if not part else "\u200b", text, inline=False)
                    text, part = "", part + 1
                text += line + "\n"
            if text:
                field(embed, title if not part else "\u200b", text, inline=False)
        embed.set_footer(text="Administrators can always use everything")
        await ctx.send(embed=embed)

    @access.command(name="reset")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def access_reset(self, ctx, *, name: str):
        """Remove the limit on a command or module, or on everything."""
        rules = rules_of(self.bot, ctx.guild.id)
        if name.casefold().strip() in {"all", "everything"}:
            if not rules:
                raise BriefUsageError("Nothing is limited here.")
            view = ResetAll(ctx, self)
            view.message = await ctx.send(embed=card("⚠️ Remove every limit?", f"{len(rules)} commands and modules go back to normal.",
                                                     colour=theme.WARNING), view=view)
            return
        text = " ".join(name.casefold().split())
        key = next((key for key in (f"command {text}", f"module {plain(text)}") if key in rules), None)
        key = key or self.thing(ctx.guild, words_of(name))[0]
        if key not in rules:
            raise BriefUsageError(f"{self.title(key)} isn't limited here.")
        await self.bot.community.change_entries(ctx.guild.id, SECTION, remove=(key,))
        await ctx.send(embed=card(None, f"✅ {self.title(key)} isn't limited any more.", colour=theme.SUCCESS))


MODULE = Module(
    name="command-access",
    title="Command access",
    summary="Administrators choose who can use each command, and where.",
    category="Server tools",
    cogs=(lambda ctx: Access(ctx.bot),),
    files=("core/access.py", "tests/test_access.py"),
    configurable=False,
)
