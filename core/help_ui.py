"""The help menu: categories, search and the page for each command."""

import discord
from discord.ext import commands

from core import application_emojis as icons
from core.command_ui import (
    usage_text,
    command_usage,
    clipped,
    no_pings,
    card,
    field,
    OwnedView,
    public_command,
    command_description,
    PagesView,
)
from core.command_input import matching_choices
from core.help_catalogue import CATEGORIES, HELP_STYLE
from core.theme import BRAND


def command_detail(ctx, command):
    prefix = getattr(ctx, "clean_prefix", None) or "?"
    embed = card(prefix + command.qualified_name, command_description(ctx, command))
    use = type("CommandExample", (), {"command": command, "clean_prefix": prefix})()
    field(embed, "How to run it", command_usage(use), inline=False)
    if command.aliases:
        names = [
            f"{command.parent.qualified_name} {alias}" if command.parent else alias
            for alias in command.aliases
        ]
        field(
            embed,
            "Also works",
            " · ".join(f"`{prefix}{name}`" for name in names),
            inline=False,
        )
    if isinstance(command, commands.Group):
        children = sorted(
            (child for child in command.commands if public_command(child)),
            key=lambda child: child.name,
        )
        if children:
            field(
                embed,
                "Subcommands",
                "\n".join(
                    f"`{child.name}` · {command_description(ctx,child)[:72]}"
                    for child in children[:12]
                ),
                inline=False,
            )
    embed.timestamp = None
    embed.set_footer(text="Actualic command guide")
    return embed


def argument_legend(prefix):
    return (
        f"`<argument>` is required. `[argument]` is optional. Don’t type the brackets.\n"
        f"Example: `{prefix}roll [dice]` → `{prefix}roll 2d6` or just `{prefix}roll`."
    )


def search_text(command, description):
    """What help searches: every name, the description, and the exact terms in the command's own help."""
    return " ".join((command.qualified_name, *command.aliases, description, command.help or "")).casefold()


def search_help_pages(ctx, bot, query):
    prefix = getattr(ctx, "clean_prefix", None) or "?"
    typed = query.strip().casefold()
    if typed.startswith(prefix.casefold()):
        typed = typed[len(prefix):]
    else:
        typed = typed.removeprefix("/")
    query = " ".join(typed.split())
    exact = bot.get_command(query)
    if exact and public_command(exact):
        return [command_detail(ctx, exact)]
    words = query.split()
    matches = []
    if words:
        for command in bot.walk_commands():
            if not public_command(command):
                continue
            names = " ".join((command.qualified_name, *command.aliases)).casefold()
            description = command_description(ctx, command)
            body = search_text(command, description)
            if all(word in body for word in words):
                rank = (
                    0
                    if command.qualified_name.casefold().startswith(query)
                    else 1 if query in names else 2
                )
                matches.append((rank, command.qualified_name, description))
    if len(matches) == 1:
        return [command_detail(ctx, bot.get_command(matches[0][1]))]
    if not matches:
        return [
            card(
                "No matches",
                "Try part of a command name or a keyword such as music or timeout.",
            )
        ]
    results = sorted(matches)
    pages = []
    for start in range(0, len(results), 8):
        embed = card(
            "Matching commands",
            "\n\n".join(
                f"`{prefix}{name}`\n{clipped(description,145)}"
                for _, name, description in results[start : start + 8]
            ),
        )
        embed.timestamp = None
        embed.set_footer(
            text=f"{len(results)} matches · {prefix}help <command> for details"
        )
        pages.append(embed)
    return pages


# Shown in /help before anything is typed.
GOOD_STARTS = ("autosetup", "play", "fm", "remind", "poll", "download", "afk", "ticketpanel", "voice", "mydata", "about")


def help_suggestions(bot, typed, prefix="?"):
    """Commands matching what's typed into /help, by name first and then by what they do."""
    if typed.strip():
        found = sorted((c for c in bot.walk_commands() if public_command(c)), key=lambda c: c.qualified_name)
    else:
        found = [c for name in GOOD_STARTS if (c := bot.get_command(name)) and public_command(c)]
    use = type("CommandHelp", (), {"clean_prefix": prefix})()
    typed = typed.strip().removeprefix(prefix).removeprefix("/")
    shown = {c: (f"{c.qualified_name} · {command_description(use, c)}", c.qualified_name) for c in found}
    choices = matching_choices(shown.values(), typed)
    listed = {choice.value for choice in choices}
    # Then commands that only match by another name or their exact terms.
    others = [option for c, option in shown.items()
              if option[1] not in listed and typed.casefold() in search_text(c, "")]
    return (choices + matching_choices(others, ""))[:25]


def search_help(ctx, bot, query):
    return search_help_pages(ctx, bot, query)[0]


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
        for name in ("Getting started", "All commands", *CATEGORIES)
    ]


class HelpView(OwnedView):
    def __init__(self, ctx, bot):
        super().__init__(ctx)
        self.bot, self.category, self.page = bot, "Getting started", 0
        self.search.emoji = icons.icon("reply_help")
        self.refresh_buttons()

    def commands(self):
        return sorted(
            (
                c
                for c in self.bot.walk_commands()
                if public_command(c)
                if self.category == "All commands"
                or c.root_parent
                and c.root_parent.name in CATEGORIES.get(self.category, set())
                or c.name in CATEGORIES.get(self.category, set())
            ),
            key=lambda c: c.qualified_name,
        )

    def refresh_buttons(self):
        total = max(1, (len(self.commands()) + 4) // 5)
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page >= total - 1

    def embed(self):
        items = self.commands()
        prefix = getattr(self.ctx, "clean_prefix", None) or "?"
        if self.category == "Getting started":
            embed = card(
                help_glyph("Getting started") + "Actualic help",
                "Music, Last.fm, moderation and server tools in one bot, and all of it free. "
                "Pick a category below or search for a command.",
            )
            field(
                embed,
                "Try a command",
                "\n".join(
                    (
                        f"`{prefix}fm` · Share what you’re listening to",
                        f"`{prefix}play Stay by Rihanna` · Search for a song in voice",
                        f"`{prefix}autosetup` · Set up the whole server in a few clicks (server owner)",
                        f"`{prefix}help mute` · See exactly how a command works",
                    )
                ),
                inline=False,
            )
            counts = {name: 0 for name in CATEGORIES}
            for command in self.bot.walk_commands():
                if public_command(command):
                    root = (command.root_parent or command).name
                    for name, members in CATEGORIES.items():
                        if root in members:
                            counts[name] += 1
            field(
                embed,
                "Categories",
                "\n".join(
                    f"{help_glyph(name)}**{name}** `{counts[name]}` · {HELP_STYLE.get(name, ('', ''))[1]}"
                    for name in CATEGORIES
                ),
                inline=False,
            )
            field(embed, "Reading command usage", argument_legend(prefix), inline=False)
            embed.timestamp = None
            return embed
        embed = card(
            help_glyph(self.category) + self.category,
            HELP_STYLE.get(self.category, ("", ""))[1] + ".\n-# `<argument>` is required · `[argument]` is optional",
        )
        embed.timestamp = None
        for command in items[self.page * 5 : self.page * 5 + 5]:
            usage = f"{prefix}{command.qualified_name}"
            source = type(
                "GuideUsage", (), {"command": command, "clean_prefix": prefix}
            )()
            syntax = command_usage(source).splitlines()[0].removeprefix("Usage: ")
            description = command_description(self.ctx, command)
            if command.name in {
                "setup-antinuke",
                "antinuke-status",
                "setguild-antinuke",
            }:
                description = "Show the opt-in protection setup and current status. New protections start off; legacy stored enable flags do not activate them."
            field(
                embed,
                usage,
                f"{usage_text(self.ctx, description)}\n-# `{syntax.replace('`', '')}`",
                inline=False,
            )
        embed.set_footer(
            text=f"Page {self.page+1}/{max(1,(len(items)+4)//5)} · {len(items)} commands · {prefix}help <command> for details"
        )
        return embed

    @discord.ui.select(
        placeholder="Browse command categories",
        options=help_options("Getting started"),
    )
    async def category_menu(self, interaction, select):
        self.category, self.page = select.values[0], 0
        select.placeholder = "Category: " + self.category
        for option in select.options:
            option.default = option.label == self.category
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Search", style=discord.ButtonStyle.primary, row=1)
    async def search(self, interaction, button):
        await interaction.response.send_modal(HelpSearch(self))

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary, row=1)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, row=1)
    async def next(self, interaction, button):
        self.page = min(max(0, (len(self.commands()) - 1) // 5), self.page + 1)
        self.refresh_buttons()
        await interaction.response.edit_message(embed=self.embed(), view=self)


class HelpLayout(discord.ui.LayoutView):
    """A Components V2 shell that reuses the existing guide and owner checks."""

    def __init__(self, ctx, bot):
        super().__init__(timeout=180)
        self.guide = HelpView(ctx, bot)
        self.rebuild()

    async def interaction_check(self, interaction):
        return await self.guide.interaction_check(interaction)

    def rebuild(self):
        self.clear_items()
        guide = self.guide
        embed = guide.embed()
        header = discord.ui.TextDisplay(f"## {embed.title}\n{embed.description}")
        # The server's own profile first, so a persona's avatar shows here too.
        me = (getattr(getattr(guide.ctx, "guild", None), "me", None)
              or getattr(getattr(guide.ctx, "bot", None), "user", None) or getattr(guide.bot, "user", None))
        avatar = getattr(getattr(me, "display_avatar", None), "url", None)
        parts = [
            discord.ui.Section(header, accessory=discord.ui.Thumbnail(avatar))
            if avatar and guide.category == "Getting started" else header
        ]
        if guide.category == "Getting started":
            for item in embed.fields:
                parts.append(discord.ui.Separator())
                parts.append(discord.ui.TextDisplay(f"### {item.name}\n{item.value}"))
        else:
            parts.append(discord.ui.Separator())
            parts.append(discord.ui.TextDisplay("\n\n".join(
                f"**`{item.name}`**\n{item.value}" for item in embed.fields
            ) or "No commands here."))
        if embed.footer.text:
            parts.append(discord.ui.Separator(visible=False))
            parts.append(discord.ui.TextDisplay(f"-# {embed.footer.text}"))

        category = discord.ui.Select(
            placeholder="Choose a command category",
            options=help_options(guide.category),
        )

        async def choose(interaction):
            guide.category, guide.page = category.values[0], 0
            await self.redraw(interaction)

        async def search(interaction):
            await interaction.response.send_modal(HelpSearch(guide))

        category.callback = choose
        search_button = discord.ui.Button(
            label="Search commands",
            style=discord.ButtonStyle.primary,
            emoji=icons.icon("reply_help"),
        )
        search_button.callback = search
        buttons = [search_button]
        if guide.category != "Getting started":
            guide.refresh_buttons()
            for label, delta, disabled in (
                ("Previous", -1, guide.previous.disabled),
                ("Next", 1, guide.next.disabled),
            ):
                button = discord.ui.Button(label=label, disabled=disabled)

                async def move(interaction, step=delta):
                    total_pages = max(1, (len(guide.commands()) + 4) // 5)
                    guide.page = max(0, min(total_pages - 1, guide.page + step))
                    await self.redraw(interaction)

                button.callback = move
                buttons.append(button)
        self.add_item(
            discord.ui.Container(
                *parts,
                discord.ui.ActionRow(category),
                discord.ui.ActionRow(*buttons),
                accent_colour=BRAND,
            )
        )
        for item in self.walk_children():
            if isinstance(item, discord.ui.TextDisplay):
                item.content = no_pings(item.content)

    async def redraw(self, interaction):
        self.rebuild()
        await interaction.response.edit_message(view=self)

    async def on_timeout(self):
        self.guide.stop()
        if getattr(self, "message", None):
            for item in self.walk_children():
                if isinstance(item, (discord.ui.Select, discord.ui.Button)):
                    item.disabled = True
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass


class HelpSearch(discord.ui.Modal, title="Find a command"):
    query = discord.ui.TextInput(
        label="Command name or keyword", max_length=70, placeholder="verification setup"
    )

    def __init__(self, guide):
        super().__init__(timeout=120)
        self.guide = guide

    async def on_submit(self, interaction):
        if not await self.guide.interaction_check(interaction):
            return
        pages = search_help_pages(self.guide.ctx, self.guide.bot, self.query.value)
        if len(pages) == 1:
            await interaction.response.send_message(embed=pages[0], ephemeral=True)
        else:
            view = PagesView(self.guide.ctx, pages)
            await interaction.response.send_message(
                embed=view.embed(), view=view, ephemeral=True
            )
