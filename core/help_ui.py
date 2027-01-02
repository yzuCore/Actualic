from copy import copy
import re

import discord
from discord.ext import commands

from core import application_emojis as icons, slash_commands
from core.access import summary
from core.aliases import find, names_here, other_names
from core.command_examples import EXAMPLES, SIGNATURES
from core.command_input import matching_choices, owner_only
from core.command_ui import OwnedView, clipped, command_description, no_pings, public_command, safe
from core.help_search import named, search
from core.help_catalogue import CATEGORIES, HELP_STYLE, OWNER, RUNNABLE, TOPICS
from core.theme import BRAND

HOME, EVERYTHING = "Getting started", "All commands"
PICK = 25
GOOD_STARTS = ("autosetup", "play", "fm", "balance", "remind", "poll", "download", "afk", "ticketpanel", "voice", "mydata", "about")
FRONT_PAGE = {
    "fm": "Show what you're listening to",
    "play": "Play a song in voice",
    "lyrics": "Follow the words as it plays",
    "balance": "See your money",
    "gameboy": "Snake, Blocks, 2048 and more",
    "quote": "Turn a message into a picture",
    "remind": "Get a reminder later",
    "download": "Save a TikTok, Instagram or X post",
}
STAFF_PAGE = {
    "autosetup": "Set everything up in a few clicks",
    "antinuke": "Stop someone wrecking the server",
    "automod": "Deal with spam and mass mentions",
    "verification": "Check new members before they join in",
    "rolepanel": "Let members pick their own roles",
    "ticketpanel": "Let members open support tickets",
    "eventlog": "Log what happens in the server",
    "purge": "Delete lots of messages at once",
}
RELATED = 4


def runs_server(ctx):
    allowed = getattr(getattr(ctx, "author", None), "guild_permissions", None)
    return getattr(allowed, "manage_guild", False) is True


def related(command):
    root = command.root_parent or command
    for names in TOPICS.get(category_of(command), {}).values():
        if root.name in names:
            at = names.index(root.name)
            near = sorted((number for number in range(len(names)) if number != at), key=lambda number: abs(number - at))
            return [names[number] for number in sorted(near[:RELATED])]
    return []


def owner_note():
    return f"-# {icons.icon('mod_warn', '⚠️')} Owner only"


def prefix_of(ctx):
    return getattr(ctx, "clean_prefix", None) or "."


def category_of(command):
    name = (command.root_parent or command).name
    return next((category for category, names in CATEGORIES.items() if name in names), None)


def subcommands(command):
    children = command.commands if isinstance(command, commands.Group) else ()
    return sorted((child for child in children if public_command(child)), key=lambda child: child.name)


def total_commands(bot):
    return sum(map(public_command, bot.walk_commands()))


def first_sentence(text, limit=88):
    text = re.split(r"(?<=[\w)`])[.:] (?=[A-Z?`])", text, maxsplit=1)[0].rstrip(".:")
    return clipped(text, limit)


def listed(ctx, command):
    line = f"`{prefix_of(ctx)}{command.qualified_name}` {first_sentence(command_description(ctx, command))}"
    if owner_only(command):
        line += f"\n{owner_note()}"
    names = [child.name for child in subcommands(command)]
    if names:
        shown = names[:6]
        line += "\n-# " + " · ".join(shown) + (f" · +{len(names) - len(shown)}" if len(names) > len(shown) else "")
    return line


def usage(command, prefix):
    name = command.qualified_name
    return f"{prefix}{name} {SIGNATURES.get(name, command.signature)}".rstrip()


def argument_lines(command):
    options = getattr(getattr(command, "app_command", None), "parameters", None) or ()
    return [f"`{option.display_name}` {option.description}" for option in options
            if option.description and option.description != "…"]


def ctx_command(ctx, name):
    return getattr(ctx, "bot", None) and ctx.bot.get_command(name)


def command_parts(ctx, command):
    prefix = prefix_of(ctx)
    heading = f"## {prefix}{command.qualified_name}\n{command_description(ctx, command)}"
    if owner_only(command):
        heading += f"\n{owner_note()}"
    typed = usage(command, prefix)
    lines = [f"```\n{typed}\n```", *argument_lines(command)]
    if example := EXAMPLES.get(command.qualified_name):
        lines.append(f"**Example** `{prefix}{example}`")
    notes = []
    if "<" in typed or "[" in typed:
        notes.append("`<needed>` `[optional]`")
    if names := other_names(command):
        notes.append("Also " + " ".join(f"`{prefix}{name}`" for name in names))
    if path := slash_commands.PATHS.get(command.qualified_name):
        notes.append(f"Slash `/{path}`")
    guild = getattr(ctx, "guild", None)
    if guild is not None and (names := names_here(ctx.bot, guild.id, command)):
        notes.append("In this server " + " ".join(f"`{prefix}{name}`" for name in names))
    if guild is not None and (limits := summary(ctx.bot, guild, command.qualified_name)):
        notes.append(f"Limited here to {limits}")
    if notes:
        lines.append("-# " + " · ".join(notes))
    if near := [name for name in related(command) if (other := ctx_command(ctx, name)) and public_command(other)]:
        lines.append("-# Related " + " ".join(f"`{prefix}{name}`" for name in near))
    parts = [heading, "\n".join(lines)]
    if children := subcommands(command):
        lines = [f"`{child.name}` {first_sentence(command_description(ctx, child), 72)}"
                 + (f"\n{owner_note()}" if owner_only(child) and not owner_only(command) else "") for child in children[:PICK]]
        parts.append("\n".join(lines))
    return parts


def search_text(command, description):
    return " ".join((command.qualified_name, *other_names(command), description, command.help or "")).casefold()


def cleaned(ctx, query):
    prefix, typed = prefix_of(ctx).casefold(), query.strip().casefold()
    typed = typed[len(prefix):] if typed.startswith(prefix) else typed.removeprefix("/")
    return " ".join(typed.split())


def search_commands(ctx, bot, query):
    query = cleaned(ctx, query)
    guild = getattr(ctx, "guild", None)
    command = named(bot, guild.id if guild else None, query)
    return [command] if command and public_command(command) else search(bot, query)


def help_suggestions(bot, typed, prefix="."):
    if typed.strip():
        found = sorted((c for c in bot.walk_commands() if public_command(c)), key=lambda c: c.qualified_name)
    else:
        found = [c for name in GOOD_STARTS if (c := bot.get_command(name)) and public_command(c)]
    use = type("CommandHelp", (), {"clean_prefix": prefix})()
    typed = typed.strip().removeprefix(prefix).removeprefix("?").removeprefix("/")
    shown = {c: (f"{c.qualified_name} · {'Owner only · ' if owner_only(c) else ''}{command_description(use, c)}",
                 c.qualified_name) for c in found}
    choices = matching_choices(shown.values(), typed)
    chosen = {choice.value for choice in choices}
    others = [option for c, option in shown.items()
              if option[1] not in chosen and typed.casefold() in search_text(c, "")]
    choices += matching_choices(others, "")
    if len(choices) < 5 and len(typed) >= 3:
        known = {choice.value for choice in choices}
        choices += matching_choices([shown[c] for c in search(bot, typed) if c in shown and shown[c][1] not in known], "")
    return choices[:25]


def help_glyph(category):
    emoji = icons.icon(HELP_STYLE.get(category, ("",))[0])
    return f"{emoji} " if emoji is not None else ""


def help_options(selected):
    return [
        discord.SelectOption(
            label=name,
            description=HELP_STYLE.get(name, ("", None))[1],
            emoji=icons.icon(HELP_STYLE.get(name, ("",))[0]),
            default=name == selected,
        )
        for name in (HOME, EVERYTHING, *CATEGORIES, OWNER)
    ]


def in_category(bot, category):
    return sorted((c for c in bot.walk_commands() if public_command(c)
                   and (category == EVERYTHING or (category == OWNER and owner_only(c)) or category_of(c) == category)),
                  key=lambda c: c.qualified_name)


def pages_of(bot, category):
    found = in_category(bot, category)
    names = {command.qualified_name for command in found}
    found = [c for c in found if c.parent is None or (category == OWNER and c.parent.qualified_name not in names)]
    pages = []
    for topic, wanted in TOPICS.get(category, {}).items():
        by_name = {command.name: command for command in found}
        if chosen := [by_name[name] for name in wanted if name in by_name]:
            pages.append((topic, chosen))
            found = [command for command in found if command not in chosen]
    if pages and found and len(pages[-1][1]) + len(found) <= PICK:
        pages[-1][1].extend(found)
        found = []
    size = 15 if len(found) > PICK else PICK
    pages += [(None, found[start:start + size]) for start in range(0, len(found), size)]
    return pages or [(None, [])]


def can_run(ctx, command):
    return (command.qualified_name in RUNNABLE and getattr(ctx, "message", None) is not None
            and getattr(ctx, "interaction", None) is None and not any(p.required for p in command.clean_params.values()))


async def run_from_help(ctx, command):
    from core import own_commands

    message = copy(ctx.message)
    message.content, message.attachments, message.reference = f"{ctx.prefix}{command.qualified_name}", [], None
    if own_commands.as_owner(ctx.author):
        return await own_commands.run(ctx.bot, message)
    await ctx.bot.invoke(await ctx.bot.get_context(message))


class HelpLayout(discord.ui.LayoutView):
    def __init__(self, ctx, bot, *, query=None):
        super().__init__(timeout=180)
        self.ctx, self.bot, self.message = ctx, bot, None
        self.category, self.page, self.command, self.results, self.query = HOME, 0, None, None, ""
        if query:
            self.look_up(query)
        self.rebuild()

    async def interaction_check(self, interaction):
        return await OwnedView.interaction_check(self, interaction)

    async def on_error(self, interaction, error, item):
        await OwnedView.on_error(self, interaction, error, item)

    def look_up(self, query):
        self.query, self.results = query, search_commands(self.ctx, self.bot, query)
        self.page, self.command = 0, None
        if len(self.results) == 1:
            self.command, self.results = self.results[0], None
            self.category = category_of(self.command) or HOME
            root = (self.command.root_parent or self.command).name
            self.page = next((number for number, (_, found) in enumerate(pages_of(self.bot, self.category))
                              if any(command.name == root for command in found)), 0)

    def pages(self):
        if self.results is not None:
            return [(None, self.results[start:start + 15]) for start in range(0, len(self.results), 15)] or [(None, [])]
        return pages_of(self.bot, self.category)

    def front_page(self):
        prefix = prefix_of(self.ctx)
        counts = {name: len(in_category(self.bot, name)) for name in (*CATEGORIES, OWNER)}
        me = (getattr(getattr(self.ctx, "guild", None), "me", None)
              or getattr(getattr(self.ctx, "bot", None), "user", None) or getattr(self.bot, "user", None))
        avatar = getattr(getattr(me, "display_avatar", None), "url", None)
        heading = discord.ui.TextDisplay(
            f"## Actualic help\n**{total_commands(self.bot):,}** commands, all free.\n-# Pick a category, or search for what you want to do.")
        yield discord.ui.Section(heading, accessory=discord.ui.Thumbnail(avatar)) if avatar else heading
        yield discord.ui.TextDisplay("\n".join(f"{help_glyph(name)}**{name}** · {count}" for name, count in counts.items()))
        for title, found in self.starts():
            yield discord.ui.TextDisplay(f"### {title}\n" + "\n".join(
                f"`{prefix}{command.name}` {(STAFF_PAGE | FRONT_PAGE)[command.name]}" for command in found))

    def starts(self):
        staff = runs_server(self.ctx)
        lists = [("Run your server", STAFF_PAGE), ("For everyone", list(FRONT_PAGE)[:4])] if staff else [("Good places to start", FRONT_PAGE)]
        return [(title, found) for title, names in lists
                if (found := [c for name in names if (c := self.bot.get_command(name)) and public_command(c)])]

    def list_page(self, topic, found):
        if self.results is not None:
            title, about = "Search", f"{len(self.results)} matches for **{safe(self.query, 70)}**, best first" if found else (
                f"Nothing matches **{safe(self.query, 70)}**. Say what you want to do, such as `stop spam`, or choose a category.")
        else:
            title = help_glyph(self.category) + self.category
            about = f"{HELP_STYLE.get(self.category, ('', ''))[1]} · {len(in_category(self.bot, self.category))} commands"
        yield discord.ui.TextDisplay(f"## {title}\n-# {about}" if found else f"## {title}\n{about}")
        if found:
            heading = f"### {topic}\n" if topic else ""
            yield discord.ui.TextDisplay(heading + "\n".join(listed(self.ctx, command) for command in found))
            yield discord.ui.TextDisplay(f"-# Pick a command below, or use `{prefix_of(self.ctx)}help <command>`")

    def picker(self, found, placeholder):
        menu = discord.ui.Select(placeholder=placeholder, options=[
            discord.SelectOption(label=clipped(prefix_of(self.ctx) + command.qualified_name, 100), value=command.qualified_name,
                                 description=first_sentence(command_description(self.ctx, command), 95)) for command in found[:PICK]])

        async def choose(interaction):
            self.command = self.bot.get_command(menu.values[0]) or self.command
            await self.redraw(interaction)

        menu.callback = choose
        return menu

    def categories(self):
        menu = discord.ui.Select(placeholder="Choose a category", options=help_options(
            None if self.results is not None else self.category))

        async def choose(interaction):
            self.category, self.page, self.command, self.results = menu.values[0], 0, None, None
            await self.redraw(interaction)

        menu.callback = choose
        return menu

    def button(self, label, action, *, style=discord.ButtonStyle.secondary, emoji=None, disabled=False):
        button = discord.ui.Button(label=clipped(label, 80), style=style, emoji=emoji, disabled=disabled)

        async def press(interaction):
            action()
            await self.redraw(interaction)

        button.callback = press
        return button

    def turn_to(self, page):
        self.page = page

    def show(self, command):
        self.command = command

    def search_button(self):
        button = discord.ui.Button(label="Search", style=discord.ButtonStyle.primary, emoji=icons.icon("reply_help"))

        async def search(interaction):
            await interaction.response.send_modal(HelpSearch(self))

        button.callback = search
        return button

    def topic_buttons(self, pages):
        if len(pages) < 2:
            return []
        if all(topic for topic, _ in pages):
            return [self.button(topic, lambda number=number: self.turn_to(number), disabled=number == self.page)
                    for number, (topic, _) in enumerate(pages[:5])]
        return [self.button("Previous", lambda: self.turn_to(self.page - 1), disabled=self.page == 0),
                discord.ui.Button(label=f"{self.page + 1} of {len(pages)}", disabled=True),
                self.button("Next", lambda: self.turn_to(self.page + 1), disabled=self.page >= len(pages) - 1)]

    def command_buttons(self):
        buttons = []
        if can_run(self.ctx, self.command):
            run = discord.ui.Button(label=clipped(f"Run {prefix_of(self.ctx)}{self.command.qualified_name}", 80),
                                    style=discord.ButtonStyle.success)

            async def start(interaction):
                await interaction.response.defer()
                await run_from_help(self.ctx, self.command)

            run.callback = start
            buttons.append(run)
        if parent := self.command.parent:
            buttons.append(self.button(prefix_of(self.ctx) + parent.qualified_name, lambda: self.show(parent)))
        place = "results" if self.results is not None else self.category
        if place != HOME:
            buttons.append(self.button(f"Back to {place}", lambda: self.show(None)))
        return buttons

    def colour(self):
        if self.command is None and (self.category == HOME or self.results is not None):
            return BRAND
        return icons.ACCENTS.get(HELP_STYLE.get(self.category, ("",))[0], BRAND)

    def rebuild(self):
        self.clear_items()
        rows = []
        if self.command is not None:
            parts = [discord.ui.TextDisplay(text) for text in command_parts(self.ctx, self.command)]
            if children := subcommands(self.command):
                rows.append([self.picker(children, "Pick a subcommand")])
            rows.append([*self.command_buttons(), self.search_button()])
        elif self.category == HOME and self.results is None:
            parts = list(self.front_page())
            rows += [[self.search_button()], [self.categories()]]
            if starts := [command for _, found in self.starts() for command in found]:
                rows.append([self.picker(starts, "Pick a command to open")])
        else:
            pages = self.pages()
            self.page = max(0, min(self.page, len(pages) - 1))
            topic, found = pages[self.page]
            parts = list(self.list_page(topic, found))
            if found:
                rows.append([self.picker(found, "Pick a command")])
            if buttons := self.topic_buttons(pages):
                rows.append(buttons)
            rows.append([self.search_button()])
        if self.command is not None or self.category != HOME or self.results is not None:
            rows.append([self.categories()])
        items = [parts[0]]
        for part in parts[1:]:
            items += [discord.ui.Separator(), part]
        self.add_item(discord.ui.Container(*items, discord.ui.Separator(), *(discord.ui.ActionRow(*row) for row in rows),
                                           accent_colour=self.colour()))
        for item in self.walk_children():
            if isinstance(item, discord.ui.TextDisplay):
                item.content = no_pings(item.content)

    async def redraw(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def on_timeout(self):
        if self.message:
            for item in self.walk_children():
                if isinstance(item, (discord.ui.Select, discord.ui.Button)):
                    item.disabled = True
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class HelpSearch(discord.ui.Modal, title="Find a command"):
    query = discord.ui.TextInput(
        label="What do you want to do?", max_length=70, placeholder="stop people spamming"
    )

    def __init__(self, menu):
        super().__init__(timeout=120)
        self.menu = menu

    async def on_submit(self, interaction):
        if await self.menu.interaction_check(interaction):
            self.menu.look_up(self.query.value)
            await self.menu.redraw(interaction)
