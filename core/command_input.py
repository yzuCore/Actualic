import difflib
import math
import re

import discord
from discord import app_commands
from discord.ext import commands
from discord.ext.commands.view import StringView

from core import application_emojis, theme
from core.diagnostic_events import incident_message
from core.own_commands import as_owner
from core.permissions import has_permission

from core.command_ui import (
    BriefUsageError,
    UsageError,
    public_command,
)
from core.clear_errors import OPTION_NAMES, missing_option, problem_embed


UNKNOWN_USER_ID = "I couldn’t find a Discord account with that ID. Copy the user’s ID again or use a mention."
NO_ACCESS = "You don’t have access to this command here. If you think you should, ask this server’s staff."


class AmbiguousTarget(commands.BadArgument):
    def __init__(self, targets):
        self.targets = targets


class TargetPicker(discord.ui.View):
    def __init__(self, ctx, targets, *, resolve=False):
        super().__init__(timeout=60)
        self.owner = ctx.author.id
        self.selected = None
        select = discord.ui.Select(
            placeholder="Choose the reference you meant",
            options=[
                discord.SelectOption(
                    label=str(getattr(target, "display_name", None) or target.name)[
                        :75
                    ],
                    description=f"ID {target.id}",
                    value=str(target.id),
                )
                for target in targets[:25]
            ],
        )

        async def identify(interaction):
            if resolve:
                self.selected = int(select.values[0])
                await interaction.response.defer()
                self.stop()
                return
            await interaction.response.send_message(
                f"Use ID `{select.values[0]}` in the command and run it again. No action was taken.",
                ephemeral=True,
            )

        select.callback = identify
        self.add_item(select)

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner:
            return True
        await interaction.response.send_message(
            "This selection belongs to the requester.", ephemeral=True
        )
        return False


async def select_member_id(ctx, argument):
    try:
        return await MemberIDReference().convert(ctx, argument)
    except AmbiguousTarget as error:
        picker = TargetPicker(ctx, error.targets, resolve=True)
        msg = await ctx.send("Choose the member to look up.", view=picker)
        try:
            if await picker.wait():
                raise BriefUsageError(
                    "Member selection expired. Try again with a mention or ID."
                )
            return picker.selected
        finally:
            try:
                await msg.edit(view=None)
            except discord.HTTPException:
                pass


def reference_text(argument):
    value = argument.strip()
    if len(value) > 1 and (value[0], value[-1]) in {('"', '"'), ("“", "”")}:
        return value[1:-1]
    return value


def matching_choices(options, typed):
    typed = typed.strip().casefold()
    found = {}
    for option in options:
        shown, value = option if isinstance(option, tuple) else (option, option)
        if typed in shown.casefold() and len(str(value)) <= 100:
            found.setdefault(value, shown)
    best = sorted(found.items(), key=lambda item: not item[1].casefold().startswith(typed))
    return [app_commands.Choice(name=shown if len(shown) <= 100 else shown[:99] + "…", value=value)
            for value, shown in best[:25]]


def list_suggestions(names, typed, words=()):
    if typed.count('"') % 2:
        start = typed.rfind('"')
    else:
        start = len(typed) if typed.endswith('"') else typed.rfind(" ") + 1
    before, current = typed[:start].rstrip(), typed[start:].strip('"# ').casefold()
    used, view = set(), StringView(before)
    while not view.eof:
        view.skip_ws()
        if view.eof:
            break
        try:
            used.add(view.get_quoted_word().removeprefix("#").casefold())
        except commands.ArgumentParsingError:
            return []
    reserved = {word.casefold() for word in words}
    options = [] if before else [word for word in words if current in word.casefold()]
    for name in names:
        plain = name.removeprefix("#")
        if '"' in name or plain.casefold() in used or current not in plain.casefold():
            continue
        quoted = f'"{name}"' if " " in name or name.casefold() in reserved else name
        options.append(f"{before} {quoted}".strip())
    return matching_choices(options, "")


async def picked_channel(value):
    return value.resolve() or await value.fetch()


def unique_named(argument, candidates, labels):
    name = argument.casefold()
    matches = [
        item
        for item in candidates
        if any(name == label.casefold() for label in labels(item) if label)
    ]
    if len(matches) > 1:
        raise AmbiguousTarget(matches)
    return next(iter(matches), None)


class MemberReference(commands.MemberConverter, app_commands.Transformer):
    @property
    def type(self):
        return discord.AppCommandOptionType.user

    async def transform(self, interaction, value):
        if not isinstance(value, discord.Member):
            raise commands.MemberNotFound(str(value))
        return value

    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if re.fullmatch(r"(?:[0-9]{15,20}|<@!?[0-9]{15,20}>)", argument):
            return await super().convert(ctx, argument)
        if not ctx.guild or not ctx.guild.chunked:
            raise UsageError(
                "Actualic is still loading this server's members, so names don't work yet. @mention them or use their ID."
            )
        member = unique_named(
            argument,
            ctx.guild.members,
            lambda m: (m.name, str(m), m.display_name, m.global_name),
        )
        if member is None:
            raise commands.MemberNotFound(argument)
        return member


class MemberIDReference(commands.Converter):
    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        match = re.fullmatch(r"(?:<@!?(\d{15,20})>|([0-9]{1,20}))", argument)
        if match:
            value = int(match[1] or match[2])
            if not 0 < value < 2**64:
                raise UsageError("That isn't a Discord user ID. @mention the member, or right-click them and choose Copy User ID.")
            return value
        return (await MemberReference().convert(ctx, argument)).id


class RoleReference(commands.RoleConverter):
    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if not ctx.guild or re.fullmatch(
            r"(?:[0-9]{15,20}|<@&[0-9]{15,20}>)", argument
        ):
            return await super().convert(ctx, argument)
        role = unique_named(argument, ctx.guild.roles, lambda role: (role.name,))
        if role is None:
            raise commands.RoleNotFound(argument)
        return role


class MemberOrRoleReference(commands.Converter):
    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if argument.startswith("<@&"):
            return await RoleReference().convert(ctx, argument)
        if argument.startswith("<@"):
            return await MemberReference().convert(ctx, argument)
        if argument.isascii() and argument.isdecimal():
            if ctx.guild and (role := ctx.guild.get_role(int(argument))):
                return role
            return await MemberReference().convert(ctx, argument)
        matches = []
        for converter in (MemberReference(), RoleReference()):
            try:
                matches.append(await converter.convert(ctx, argument))
            except AmbiguousTarget as error:
                matches.extend(error.targets)
            except (commands.MemberNotFound, commands.RoleNotFound):
                continue
        if len(matches) > 1:
            raise AmbiguousTarget(matches)
        if not matches:
            raise UsageError("I couldn't find that member or role. @mention it, or put its exact name in quotes.")
        return matches[0]


class CategoryReference(commands.CategoryChannelConverter, app_commands.Transformer):
    @property
    def type(self):
        return discord.AppCommandOptionType.channel

    @property
    def channel_types(self):
        return [discord.ChannelType.category]

    async def transform(self, interaction, value):
        return await picked_channel(value)

    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if not ctx.guild or re.fullmatch(r"(?:[0-9]{15,20}|<#[0-9]{15,20}>)", argument):
            return await super().convert(ctx, argument)
        category = unique_named(
            argument,
            (
                c
                for c in ctx.guild.categories
                if c.permissions_for(ctx.author).view_channel
            ),
            lambda category: (category.name,),
        )
        if category is None:
            raise commands.ChannelNotFound(argument)
        return category


class TextChannelReference(commands.TextChannelConverter, app_commands.Transformer):
    @property
    def type(self):
        return discord.AppCommandOptionType.channel

    @property
    def channel_types(self):
        return [discord.ChannelType.text, discord.ChannelType.news]

    async def transform(self, interaction, value):
        return await picked_channel(value)

    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if not ctx.guild or re.fullmatch(r"(?:[0-9]{15,20}|<#[0-9]{15,20}>)", argument):
            return await super().convert(ctx, argument)
        channel = unique_named(
            argument.removeprefix("#"),
            (
                c
                for c in ctx.guild.text_channels
                if c.permissions_for(ctx.author).view_channel
            ),
            lambda channel: (channel.name,),
        )
        if channel is None:
            raise commands.ChannelNotFound(argument)
        return channel


class ChannelReference(commands.GuildChannelConverter):
    async def convert(self, ctx, argument):
        argument = reference_text(argument)
        if not ctx.guild or re.fullmatch(r"(?:[0-9]{15,20}|<#[0-9]{15,20}>)", argument):
            return await super().convert(ctx, argument)
        channel = unique_named(argument.removeprefix("#"), (c for c in ctx.guild.channels if c.permissions_for(ctx.author).view_channel),
                               lambda channel: (channel.name,))
        if channel is None:
            raise commands.ChannelNotFound(argument)
        return channel


def duration_seconds(value, *, maximum):
    value = value.casefold().strip()
    unit = r"seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|wks?|w"
    part = rf"([0-9]+)\s*({unit})"
    if len(value) > 64 or not re.fullmatch(rf"{part}(?:\s*{part})*", value):
        return None
    scale = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    seconds = sum(
        int(number) * scale[name[0]] for number, name in re.findall(part, value)
    )
    return seconds if 0 < seconds <= maximum else None


def retention_days(value, *, maximum, inherit=False):
    text = str(value).strip().casefold()
    if inherit and text in {"-1", "inherit"}:
        return -1
    if text in {"0", "off", "exclude"}:
        return 0
    if text.isascii() and text.isdecimal() and len(text) <= 4:
        text += "d"
    seconds = duration_seconds(text, maximum=maximum * 86400)
    if seconds is None:
        raise UsageError(f"Use a duration up to {maximum}d, such as 30s, 5m or 2h.")
    return seconds / 86400 if seconds % 86400 else seconds // 86400


def duration_label(seconds):
    seconds = round(seconds)
    if not seconds:
        return "0s"
    parts = []
    for size, suffix in ((604800, "w"), (86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
        amount, seconds = divmod(seconds, size)
        if amount:
            parts.append(f"{amount}{suffix}")
    return " ".join(parts)


def suggestions(bot, entered):
    if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}", entered.casefold()):
        return []
    names = {
        alias: command.name
        for command in bot.commands
        if public_command(command)
        for alias in (command.name, *command.aliases)
    }
    from core.aliases import SHORTCUTS

    names |= SHORTCUTS
    return list(
        dict.fromkeys(
            names[alias]
            for alias in difflib.get_close_matches(
                entered.casefold(), names, n=5, cutoff=0.62
            )
        )
    )[:3]


def permission_error_embed(permissions, *, bot_missing=False):
    labels = {"timeout_members": "Moderate Members", "moderate_members": "Moderate Members"}
    missing = ", ".join(labels.get(name, name.replace("_", " ").title()) for name in permissions)
    if bot_missing:
        title = "Actualic needs permission"
        message = (f"Actualic can’t do that here without **{missing}**.\n"
                   "-# Ask staff to check Actualic’s role, and its permissions in this channel.")
    else:
        title = "Permission needed"
        message = f"You need **{missing}** to run this here."
    return discord.Embed(
        title=application_emojis.prefix("reply_error", title, limit=256),
        description=message, colour=theme.ERROR,
    )


def fault_embed(command, error, stage, **options):
    return discord.Embed(
        title=application_emojis.prefix("reply_error", "Something went wrong", limit=256),
        description=incident_message(command, error, stage, **options), colour=theme.ERROR,
    )


async def send_slash_error(interaction, error):
    error = getattr(error, "original", error)
    command = getattr(interaction, "command", None)
    if isinstance(error, (app_commands.MissingPermissions, app_commands.BotMissingPermissions)):
        embed = permission_error_embed(
            error.missing_permissions, bot_missing=isinstance(error, app_commands.BotMissingPermissions)
        )
    elif isinstance(error, app_commands.CommandOnCooldown):
        embed = problem_embed("Slow down a moment", f"Try again in {seconds_text(error.retry_after)}.")
    elif isinstance(error, app_commands.NoPrivateMessage):
        embed = problem_embed("Use this in a server", "This command doesn’t work in DMs. Run it in a server channel.")
    elif isinstance(error, (app_commands.CheckFailure, commands.CheckFailure)):
        embed = problem_embed("You can’t use this here", access_text(error))
    elif isinstance(error, UsageError):
        embed = problem_embed("That didn’t work", str(error), example=False)
    elif isinstance(error, app_commands.TransformerError):
        embed = problem_embed(
            "Check the options", "One of the options isn’t something Discord recognises. Pick it from the list as you type.",
            example=False,
        )
    elif isinstance(error, discord.NotFound) and error.code == 10013:
        embed = problem_embed("I couldn’t find them", UNKNOWN_USER_ID, example=False)
    elif isinstance(error, discord.HTTPException):
        embed = fault_embed(command, error, "discord", surface="slash")
    else:
        embed = fault_embed(command, error, "service" if isinstance(error, ServiceError) else "execute", surface="slash")
    destination = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await destination(embed=embed, ephemeral=True)


OWNER_SETTINGS = {
    "modules", "prefix", "eventlog", "antinuke", "setup-antinuke",
    "antinuke-status", "setguild-antinuke", "wl", "protection", "security", "automod",
    "badwords", "panic set", "panic exempt",
    "voice setup", "voice template", "voice disable",
    "imagescan", "persona", "autosetup", "fakepermissions",
    "economy set", "economy item", "economy payall", "economy cooldown", "economy wait", "economy ready",
}


def owner_settings_only(command):
    parent = getattr(command, "root_parent", None)
    name = getattr(command, "qualified_name", command.name)
    if name in {"protection restore", "protection dismiss", "protection quarantinecheck"}:
        return False
    return name in OWNER_SETTINGS or (
        parent is not None and parent.name in OWNER_SETTINGS
    )


def owner_only(command):
    from core.help_catalogue import DESCRIPTIONS, OWNER_WORDING

    said = DESCRIPTIONS.get(command.qualified_name) or command.short_doc or ""
    return owner_settings_only(command) or bool(OWNER_WORDING.search(said)) or any(
        getattr(check, "__module__", "") == "community.settings" and getattr(check, "__name__", "") == "owner"
        for check in command.checks)


def is_server_owner(guild, actor):
    return guild is not None and (actor.id == guild.owner_id or as_owner(actor))


class OwnerSettingsRequired(commands.CheckFailure):
    pass


def require_server_owner(guild, actor):
    if not is_server_owner(guild, actor):
        raise OwnerSettingsRequired("Only the server owner can change these settings.")


class ServiceError(commands.CommandError):
    pass


def seconds_text(seconds):
    seconds = max(1, math.ceil(seconds))
    return f"{seconds} second" + ("" if seconds == 1 else "s")


def typing_problem(ctx, error):
    if isinstance(error, commands.MissingRequiredArgument):
        return "Something’s missing", missing_option(ctx.command, error.param.name)
    if isinstance(error, commands.MemberNotFound):
        return "I couldn’t find them", "I couldn’t find that member here. @mention them, or use their ID."
    if isinstance(error, commands.RoleNotFound):
        return "I couldn’t find that role", "I couldn’t find that role. @mention it, or put its exact name in quotes."
    if isinstance(error, commands.ChannelNotFound):
        wants_category = getattr(ctx.command, "name", "") == "ticketpanel"
        return "I couldn’t find that channel", (
            "I couldn’t find that category. Put its exact name in quotes, or use its ID." if wants_category
            else "I couldn’t find that channel. Type # and pick it from the list, or use its ID.")
    if isinstance(error, commands.ArgumentParsingError):
        return "Check the quotation marks", 'Put a name with spaces in "double quotes", with one at each end.'
    if isinstance(error, commands.TooManyArguments):
        return "That’s a bit too much", "There was more after the command than it can use."
    if isinstance(error, commands.RangeError):
        return "That number is out of range", f"Choose a number from {error.minimum} to {error.maximum}."
    option = getattr(ctx, "current_parameter", None)
    label = OPTION_NAMES.get(getattr(option, "name", None), str(getattr(option, "name", "")).replace("_", " "))
    kind = getattr(option, "annotation", None)
    if label and int in (kind, getattr(kind, "annotation", None)):
        return "That needs a number", f"The **{label}** has to be a whole number, such as 5."
    if isinstance(error, commands.BadBoolArgument):
        return "Choose on or off", "That has to be `on` or `off`."
    return "Check how that’s typed", "Part of that isn’t something this command understands. Compare it with the example."


def access_text(error):
    from core.access import AccessDenied

    return str(error) if isinstance(error, AccessDenied) else NO_ACCESS


async def send_command_error(ctx, error):
    error = getattr(error, "original", error)
    use = getattr(ctx, "command", None)

    def problem(title, message, example=False):
        return problem_embed(title, message, command=use, prefix=getattr(ctx, "clean_prefix", "."), example=example)

    if isinstance(error, AmbiguousTarget):
        few = len(error.targets) <= 25
        await ctx.send(
            embed=problem("Which one did you mean?", "More than one name matches. Choose one below, or @mention them."
                          if few else "Too many names match to list here. @mention them, or use their ID."),
            **({"view": TargetPicker(ctx, error.targets)} if few else {}),
        )
        return
    if isinstance(error, (commands.BotMissingPermissions, commands.MissingPermissions)):
        embed = permission_error_embed(
            error.missing_permissions, bot_missing=isinstance(error, commands.BotMissingPermissions)
        )
    elif isinstance(error, commands.CommandOnCooldown):
        embed = problem("Slow down a moment", f"Try again in {seconds_text(error.retry_after)}.")
    elif isinstance(error, commands.MaxConcurrencyReached):
        embed = problem("Still running", "This command is already running. Try again when it finishes.")
    elif isinstance(error, commands.NoPrivateMessage):
        embed = problem("Use this in a server", "This command doesn’t work in DMs. Run it in a server channel.")
    elif isinstance(error, commands.PrivateMessageOnly):
        embed = problem("Use this in a DM", "This one is private. Send it to Actualic in a direct message.", True)
    elif isinstance(error, commands.NotOwner):
        embed = problem("You can’t use this", "Only the person who runs Actualic can use this command.")
    elif isinstance(error, OwnerSettingsRequired):
        if not has_permission(ctx.author, "administrator"):
            return
        embed = problem("You can’t use this here", str(error))
    elif isinstance(error, ServiceError):
        embed = fault_embed(use, error, "service", detail=str(error))
    elif isinstance(error, commands.CheckFailure):
        if getattr(error, "quiet", False):
            return
        embed = problem("You can’t use this here", access_text(error))
    elif isinstance(error, discord.Forbidden):
        embed = fault_embed(use, error, "discord", detail=
                            "Discord didn’t let Actualic do that. Check its permissions, and that its role is high enough.")
    elif isinstance(error, discord.NotFound) and error.code == 10013:
        embed = problem("I couldn’t find them", UNKNOWN_USER_ID, True)
    elif isinstance(error, discord.NotFound):
        embed = problem("That’s gone", "It was deleted, or Actualic can’t see it any more. Check it’s still there, then try again.")
    elif isinstance(error, discord.HTTPException):
        embed = fault_embed(use, error, "discord")
    elif isinstance(error, UsageError):
        embed = problem("That didn’t work", str(error), False if isinstance(error, BriefUsageError) else None)
    elif isinstance(error, commands.UserInputError):
        embed = problem(*typing_problem(ctx, error), True)
    else:
        embed = fault_embed(use, error, "execute")
    await ctx.send(embed=embed)
