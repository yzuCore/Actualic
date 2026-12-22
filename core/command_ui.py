from core import application_emojis as icons
from copy import deepcopy
import re
from time import perf_counter
import discord
from discord.ext import commands
from core.theme import ERROR, PRIMARY, SUCCESS, WARNING as WARNING
from core import metrics
from core.command_examples import EXAMPLES, SIGNATURES
from core.permissions import has_permission
from core.help_catalogue import DESCRIPTIONS, add_to_category as add_to_category


class UsageError(commands.BadArgument):
    """An intentionally public explanation written by a command author."""


class BriefUsageError(UsageError):
    """The message already contains the guidance needed to recover."""


def with_prefix(prefix, text):
    """Update command examples in trusted help text."""
    if not isinstance(prefix, str):
        prefix = "?"
    return re.sub(
        r"(?<![\w?/:=&])\?(?=[a-z][a-z0-9_-]*(?:[\s`.,;:!()\[\]|/]|$))",
        lambda _: prefix,
        text,
    )


def usage_text(ctx, text):
    return with_prefix(getattr(ctx, "clean_prefix", "?"), text)


def command_usage(ctx):
    command = ctx.command
    if command is None:
        return usage_text(ctx, "Run `?help` to browse commands.")
    name = command.qualified_name
    usage = f"?{name} {SIGNATURES.get(name, command.signature)}".rstrip()
    message = f"Usage: `{usage}`"
    if example := EXAMPLES.get(name):
        message += f"\nExample: `?{example}`"
    return message.replace("`?", "`" + (getattr(ctx, "clean_prefix", None) or "?"))


MENTION = re.compile(r"@(?=everyone|here)|(?<=<)@(?=[!&0-9])")


def no_pings(text):
    """The same words, with every mention broken by an invisible character so it can't notify anyone.

    Discord's text blocks (Components V2) treat mentions as real, unlike embeds.
    """
    return MENTION.sub("@\u200b", text)


def clipped(value, limit=1024):
    value = str("Not available" if value is None or value == "" else value)
    return value if len(value) <= limit else value[: limit - 1] + "…"


def safe(value, limit=1024):
    return clipped(discord.utils.escape_markdown(str("Not available" if value is None or value == "" else value)), limit)


def avatar_url(user):
    avatar = (
        getattr(user, "display_avatar", None)
        or getattr(user, "avatar", None)
        or getattr(user, "default_avatar", None)
    )
    return str(avatar.url) if avatar else None


def card(title, description=None, *, ctx=None, colour=PRIMARY):
    return discord.Embed(
        title=None if title is None else clipped(title, 256),
        description=clipped(description, 4096) if description else None,
        colour=colour,
    )


def field(embed, name, value, *, inline=True):
    embed.add_field(name=clipped(name, 256), value=clipped(value), inline=inline)
    return embed


def date(value):
    return (
        discord.utils.format_dt(value, "D") + "\n" + discord.utils.format_dt(value, "R")
        if value
        else "Unknown"
    )


READABLE_TITLES = {
    "activityretention": "Activity retention",
    "snipecapture": "Snipe capture",
    "snipepolicy": "Snipe settings",
    "snipeaccess": "Snipe access",
    "forgetprofile": "Delete profile",
    "ticketpanel": "Ticket panel",
    "rolepanel": "Role panel",
    "modstats": "Moderation statistics",
    "timeoutlist": "Active timeouts",
    "serverinfo": "Server information",
    "channelinfo": "Channel information",
    "roleinfo": "Role information",
    "userinfo": "Member information",
    "fmlogin": "Connect Last.fm",
    "fmlogout": "Disconnect Last.fm",
    "fmsettings": "Last.fm settings",
    "levelcooldown": "XP cooldown",
    "levelmessage": "Level-up message",
    "levelreward": "Level reward",
    "levelrewards": "XP roles",
    "levelbackfill": "XP role backfill",
    "nowplaying": "Now playing",
    "eventlog": "Server logging",
    "appealstatus": "Appeal status",
    "stickymessage": "Sticky message",
}


def response_title(name):
    return " ".join(
        READABLE_TITLES.get(word, word.capitalize())
        for word in name.replace("_", " ").split()
    )


def embed_limits(embed, budget=6000):
    original = embed.to_dict()
    data = deepcopy(original)

    def take(obj, key, maximum):
        nonlocal budget
        value = obj.get(key)
        if value is None:
            return
        count = min(maximum, budget)
        if count:
            obj[key] = clipped(value, count)
            budget -= len(obj[key])
        else:
            obj.pop(key, None)

    take(data, "title", 256)
    take(data, "description", 4096)
    take(data.get("author", {}), "name", 256)
    take(data.get("footer", {}), "text", 2048)
    for key, required in (("author", "name"), ("footer", "text")):
        if required not in data.get(key, {}):
            data.pop(key, None)
    fields = []
    for item in data.get("fields", ())[:25]:
        if budget < 2:
            break
        take(item, "name", min(256, budget - 1))
        take(item, "value", 1024)
        if "name" in item and "value" in item:
            fields.append(item)
    if "fields" in data:
        data["fields"] = fields
    return embed if data == original else discord.Embed.from_dict(data)


def embed_text(embed):
    parts = [embed.title, embed.description]
    parts.extend(f"**{item.name}**\n{item.value}" for item in embed.fields)
    if embed.footer.text:
        parts.append(embed.footer.text)
    return clipped("\n\n".join(part for part in parts if part), 2000)


class ActualicContext(commands.Context):
    @property
    def clean_prefix(self):
        """The prefix to show in replies.

        Discord.py says "/" for slash commands, but most commands have no slash version. Replies name the server's own
        prefix wherever Actualic can read messages, and keep "/" where it can't, such as servers it hasn't joined.
        """
        interaction = getattr(self, "interaction", None)
        if interaction is None:
            return super().clean_prefix
        reads_here = interaction.context.dm_channel or (self.guild and self.bot.get_guild(self.guild.id))
        community = getattr(self.bot, "community", None)
        if not reads_here or community is None:
            return super().clean_prefix
        return community.guild_prefix(self.guild.id if self.guild else None)

    async def send(self, content=None, *, classic=None, **kwargs):
        """classic is a plain version of the embed, for servers whose custom text fills in {result}."""
        can_embed = True
        if getattr(self, "interaction", None) is not None:
            can_embed = self.interaction.app_permissions.embed_links
        elif self.guild and self.guild.me:
            can_embed = self.channel.permissions_for(self.guild.me).embed_links
        if content is not None and not any(
            kwargs.get(key) for key in ("embed", "embeds", "file", "files")
        ):
            text = str(content)
            if len(text) > (4096 if can_embed else 2000):
                kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
                remaining = text
                while len(remaining) > 2000:
                    end = remaining.rfind("\n", 1000, 2000)
                    end = end + 1 if end >= 0 else 2000
                    await super().send(remaining[:end], allowed_mentions=kwargs["allowed_mentions"],
                                       ephemeral=kwargs.get("ephemeral", False))
                    remaining = remaining[end:]
                return await super().send(remaining, **kwargs)
            if len(text) > 2000 and can_embed:
                kwargs["embed"] = discord.Embed(description=clipped(text, 4096), colour=PRIMARY)
                content = None
            else:
                content = icons.replace_leading(clipped(text, 2000), limit=2000)
            kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
        if kwargs.get("embed") is not None and not (
            self.command
            and (self.command.extras.get("lastfm") or self.command.name == "fm")
        ):
            embed = discord.Embed.from_dict(deepcopy(kwargs["embed"].to_dict()))
            if embed.colour is None:
                embed.colour = PRIMARY
            if not embed.title:
                embed.title = response_title(
                    self.command.qualified_name if self.command else "Notice"
                )
            for index, item in enumerate(embed.fields):
                if not item.name:
                    embed.set_field_at(
                        index, name="Details", value=item.value, inline=item.inline
                    )
            kwargs["embed"] = embed
        service = (
            getattr(getattr(self, "bot", None), "community", None)
            if self.guild
            else None
        )
        embed = kwargs.get("embed")
        reaction = None
        from community.settings import COMMON_TITLES, MOD_RECEIPTS, render

        name = getattr(self.command, "name", None)
        receipt = (
            name in MOD_RECEIPTS
            and embed is not None
            and any(f.name == "Member notification" for f in embed.fields)
        )
        recovery_notice = receipt and any(
            f.name == "Case recording" for f in embed.fields
        )
        cfg = {}
        if (
            service
            and embed
            and not recovery_notice
            and (
                receipt
                or (name in COMMON_TITLES and COMMON_TITLES[name] == embed.title)
                or (name == "nickname" and embed.title == "Nickname reset")
            )
            and service.enabled(self.guild.id, "responses")
        ):
            cfg = service.config(self.guild.id).get("responses", {}).get(name, {})
            if classic is not None and "text" in cfg:
                colour = embed.colour
                embed = kwargs["embed"] = classic.copy()
                embed.colour = colour
            if cfg:
                variables = {f.name: f.value for f in embed.fields}
                context = dict(
                    command=name,
                    result=embed.description or "",
                    target=variables.get("Member ID", ""),
                    reason=variables.get("Reason", ""),
                )
                if receipt and "fields" in cfg:
                    original = {item.name: item for item in embed.fields}
                    embed.clear_fields()
                    for label in cfg["fields"]:
                        if label in original:
                            item = original[label]
                            embed.add_field(
                                name=label, value=item.value, inline=item.inline
                            )
                if "title" in cfg:
                    embed.title = render(cfg["title"], self.author, **context)[:256]
                if "colour" in cfg:
                    embed.colour = cfg["colour"]
                reaction = cfg.get("reaction")
                if "text" in cfg:
                    message = render(cfg["text"], self.author, **context)
                    if cfg["style"] == "emoji":
                        content = cfg["text"]
                        kwargs.pop("embed")
                        reaction = None
                    elif cfg["style"] == "embed":
                        embed.description = message
                    else:
                        content = message
                        kwargs.pop("embed")
                        if receipt:
                            details = "\n".join(
                                f"**{f.name}:** {f.value}" for f in embed.fields
                            )
                            content = (
                                message[: max(0, 1999 - len(details))]
                                + "\n"
                                + details[:1999]
                            )
        if (receipt or (name == "nickname" and embed and embed.title in {
            "Nickname updated", "Nickname reset",
        })) and not cfg:
            for index in reversed(range(len(embed.fields))):
                removable = (
                    embed.fields[index].name not in {"Duration", "Case recording"}
                    if receipt else embed.fields[index].name == "Case"
                )
                if removable:
                    embed.remove_field(index)
            embed.remove_footer()
            embed.timestamp = None
            if recovery_notice:
                embed.colour = WARNING
        # Apply decoration after response templates have read the original fields.
        display = kwargs.get("embed")
        if display is not None:
            if not cfg and not (
                self.command and (self.command.extras.get("lastfm") or name == "fm")
            ):
                root = getattr(getattr(self.command, "root_parent", None), "name", None) or name
                display = kwargs["embed"] = icons.decorate_embed(display, root)
            title = icons.replace_leading(display.title, limit=256)
            desc = icons.replace_leading(display.description)
            if title != display.title or desc != display.description:
                display = display.copy()
                display.title, display.description = title, desc
                kwargs["embed"] = display
        if kwargs.get("embed") is not None:
            kwargs["embed"] = embed_limits(kwargs["embed"])
        if kwargs.get("embeds"):
            remaining = 6000
            compact = []
            for item in kwargs["embeds"][:10]:
                if remaining <= 0:
                    break
                item = embed_limits(item, remaining)
                remaining -= len(item)
                compact.append(item)
            kwargs["embeds"] = compact
        if not can_embed and kwargs.get("embeds"):
            items = kwargs.pop("embeds")
            content = clipped("\n\n".join(filter(None, [content, *(embed_text(e) for e in items)])), 2000)
        if not can_embed and kwargs.get("embed") is not None:
            fallback = kwargs.pop("embed")
            parts = [content, fallback.title, fallback.description]
            parts.extend(f"**{item.name}**\n{item.value}" for item in fallback.fields)
            if fallback.footer.text and fallback.footer.text.startswith("ACT-"):
                parts.append(f"-# `{fallback.footer.text}`")
            content = clipped("\n\n".join(part for part in parts if part), 2000)
            kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
        if content is not None:
            kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
        sent = await super().send(content, **kwargs)
        started = getattr(self, "first_reply_started", None)
        if started is not None:
            self.first_reply_started = None
            metrics.observe("first_reply", perf_counter() - started)
        if reaction:
            try:
                await sent.add_reaction(reaction)
            except discord.HTTPException:
                pass
        return sent


class RestrictedView(discord.ui.View):
    def __init__(self, ctx, *, permission=None, owner_only=False, timeout=180):
        super().__init__(timeout=timeout)
        self.ctx, self.permission, self.owner_only = ctx, permission, owner_only

    async def interaction_check(self, interaction):
        allowed = interaction.user.id == self.ctx.author.id
        if self.owner_only:
            allowed = allowed and await self.ctx.bot.is_owner(interaction.user)
        if self.permission:
            member = (
                self.ctx.guild.get_member(interaction.user.id)
                if self.ctx.guild
                else None
            )
            allowed = (
                allowed
                and has_permission(member, self.permission)
            )
        if not allowed:
            await interaction.response.send_message(
                "You cannot use this control.", ephemeral=True
            )
        return allowed


class OwnedView(discord.ui.View):
    def __init__(self, ctx):
        super().__init__(timeout=180)
        self.ctx = ctx
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message(
                "Use the command yourself to open your own controls.",
                ephemeral=True,
            )
            return False
        return True

    async def on_timeout(self):
        for item in self.children:
            if not (isinstance(item, discord.ui.Button) and item.url):
                item.disabled = True
        if self.message:
            try:
                await self.message.edit(view=self)
            except discord.HTTPException:
                pass

    async def on_error(self, interaction, error, item):
        from core.diagnostic_events import incident_message

        stage = "discord" if isinstance(error, discord.HTTPException) else "execute"
        text = incident_message(getattr(self.ctx, "command", None), error, stage, surface="control",
                                detail="This control couldn’t update. Open the command again for fresh controls.")
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)


class ProfileView(OwnedView):
    def __init__(self, ctx, member, *, presences=False, badges="", music=None, xp=None):
        super().__init__(ctx)
        self.member, self.presences = member, presences
        self.badges = badges
        self.music = music or {}
        self.xp = xp

    def activate(self, selected):
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.style = (
                    discord.ButtonStyle.primary
                    if item is selected
                    else discord.ButtonStyle.secondary
                )

    def overview(self):
        member = self.member
        username = member.name if member.discriminator == "0" else f"{member.name}#{member.discriminator}"
        description = f"**{safe(username, 100)}** · {'Bot' if getattr(member, 'bot', False) else 'Member'}"
        if self.badges:
            description += f"\n{self.badges}"
        description += f"\n-# User ID `{member.id}`"
        embed = card(safe(getattr(member, "display_name", member.name), 220),
                     description, colour=PRIMARY)
        embed.set_author(name="Server profile")
        if avatar := avatar_url(member):
            embed.set_thumbnail(url=avatar)
        joined = discord.utils.format_dt(member.joined_at, "D") if member.joined_at else "Unknown"
        field(embed, "Server join", joined)
        field(embed, "Discord account", discord.utils.format_dt(member.created_at, "D"))
        if self.presences:
            status = {
                "online": "🟢 Online", "idle": "🌙 Idle", "dnd": "🔴 Do not disturb",
                "offline": "⚫ Offline / Invisible",
            }.get(str(getattr(member, "status", "offline")), "Unknown")
            field(embed, "Status", status)
        roles = [role for role in member.roles if role != self.ctx.guild.default_role]
        field(embed, "Server roles",
              f"{member.top_role.mention} · `{len(roles)}` assigned" if roles else "No assigned roles",
              inline=False)
        if self.xp is not None:
            level = self.xp // 100
            field(embed, "Server level", f"`{level}` · `{self.xp:,} XP`")
        if self.music.get("artist"):
            favourite = safe(self.music["artist"], 120)
            if self.music.get("album"):
                favourite += " · " + safe(self.music["album"], 120)
            field(embed, "Favourite music", favourite, inline=False)
        activity = getattr(member, "activity", None)
        if self.presences and activity:
            field(
                embed,
                "Activity",
                safe(getattr(activity, "name", "Custom status")),
                inline=False,
            )
        return embed

    @discord.ui.button(label="Overview", style=discord.ButtonStyle.primary)
    async def overview_button(self, interaction, button):
        self.activate(button)
        await interaction.response.edit_message(embed=self.overview(), view=self)

    @discord.ui.button(label="Roles", style=discord.ButtonStyle.secondary)
    async def roles_button(self, interaction, button):
        self.activate(button)
        roles = [
            r for r in reversed(self.member.roles) if r != self.ctx.guild.default_role
        ]
        text = "\n".join(role.mention for role in roles[:60]) or "No roles assigned."
        if len(roles) > 60:
            text += f"\n…and {len(roles)-60} more roles."
        await interaction.response.edit_message(
            embed=card(f"Roles • {len(roles)}", text, ctx=self.ctx), view=self
        )

    @discord.ui.button(label="Avatar", style=discord.ButtonStyle.secondary)
    async def avatar_button(self, interaction, button):
        self.activate(button)
        embed = card("Profile avatar", ctx=self.ctx)
        embed.set_image(url=avatar_url(self.member))
        await interaction.response.edit_message(embed=embed, view=self)


def public_command(command):
    return not command.hidden and all(not parent.hidden for parent in command.parents)


def command_description(ctx, command):
    return usage_text(
        ctx,
        DESCRIPTIONS.get(command.qualified_name)
        or command.short_doc
        or getattr(getattr(command, "app_command", None), "description", "").removesuffix("…")
        or "Select the command to see its arguments.",
    )


class PagesView(OwnedView):
    def __init__(self, ctx, pages):
        super().__init__(ctx)
        self.pages, self.page = pages, 0
        self.refresh_buttons()

    def refresh_buttons(self):
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page >= len(self.pages) - 1

    def embed(self):
        embed = self.pages[self.page].copy()
        command = getattr(self.ctx, "command", None)
        if command and not command.extras.get("lastfm") and command.name != "fm":
            embed = icons.decorate_embed(embed, command.name)
        label = f"Page {self.page+1}/{len(self.pages)}"
        if embed.footer.text:
            label = f"{embed.footer.text} · {label}"
        embed.set_footer(text=clipped(label, 2048), icon_url=embed.footer.icon_url)
        return embed

    async def edit_page(self, interaction):
        embed = embed_limits(self.embed())
        me = getattr(getattr(interaction, "guild", None), "me", None)
        channel = getattr(interaction, "channel", None)
        if me is not None and channel and not channel.permissions_for(me).embed_links:
            await interaction.response.edit_message(content=embed_text(embed), embed=None, view=self)
        else:
            await interaction.response.edit_message(content=None, embed=embed, view=self)

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction, button):
        self.page = max(0, self.page - 1)
        self.refresh_buttons()
        await self.edit_page(interaction)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction, button):
        self.page = min(len(self.pages) - 1, self.page + 1)
        self.refresh_buttons()
        await self.edit_page(interaction)


async def send_pages(ctx, pages):
    if len(pages) == 1:
        return await ctx.send(embed=pages[0])
    view = PagesView(ctx, pages)
    view.message = await ctx.send(embed=view.embed(), view=view)
    return view.message


def record_pages(ctx, embed):
    """Keep record pages below Discord's field and aggregate text limits."""

    def new_page():
        page = discord.Embed.from_dict(deepcopy(embed.to_dict()))
        page.clear_fields()
        page.title = clipped(embed.title or "Records", 128)
        if page.description:
            page.description = clipped(page.description, 512)
        if page.footer.text:
            page.set_footer(
                text=clipped(page.footer.text, 512), icon_url=page.footer.icon_url
            )
        return page

    pages = []
    page = new_page()
    for item in embed.fields:
        name, value = clipped(item.name, 256), clipped(item.value, 1024)
        if len(page.fields) >= 5 or len(page) + len(name) + len(value) > 5800:
            pages.append(page)
            page = new_page()
        field(page, name, value, inline=False)
    pages.append(page)
    return pages


async def send_embed_pages(ctx, embed):
    fields = list(embed.fields)
    if len(fields) <= 5:
        await ctx.send(embed=embed)
        return
    for offset in range(0, len(fields), 5):
        template = embed.to_dict()
        template.pop("fields", None)
        page = discord.Embed.from_dict(template)
        for entry in fields[offset : offset + 5]:
            page.add_field(
                name=entry.name[:256], value=entry.value[:1024], inline=entry.inline
            )
        await ctx.send(embed=page)


async def send_record_pages(ctx, embed):
    return await send_pages(ctx, record_pages(ctx, embed))


EXPIRED_GRACE = 1.5  # Seconds a menu that closed itself gets to answer first.


def component_handled(store, interaction):
    """Whether discord.py has a live menu (or persistent item) for this click."""
    data = interaction.data or {}
    custom_id, kind = data.get("custom_id"), data.get("component_type")
    if not custom_id or kind is None:
        return True  # Not a click we can judge: leave it alone.
    views = getattr(store, "_views", None)
    if views is None:
        return True
    key = (kind, custom_id)
    message = getattr(interaction, "message", None)
    if message is not None and key in views.get(message.id, {}):
        return True
    if key in views.get(None, {}):
        return True
    return any(pattern.fullmatch(custom_id) for pattern in getattr(store, "_dynamic_items", {}))


async def explain_expired_panel(interaction, *, grace=EXPIRED_GRACE):
    """Reply to clicks on menus that stopped (a timeout or a restart) instead of Discord's
    "didn't respond" error. Waits briefly so a menu that is still answering wins."""
    import asyncio

    if interaction.type is not discord.InteractionType.component:
        return False
    store = getattr(getattr(interaction.client, "_connection", None), "_view_store", None)
    if store is None or component_handled(store, interaction):
        return False
    await asyncio.sleep(grace)
    if interaction.response.is_done():
        return False
    try:
        await interaction.response.send_message(
            "This menu has expired, usually because Actualic restarted. Run the command again.",
            ephemeral=True,
        )
    except (discord.HTTPException, discord.InteractionResponded):
        return False
    return True
