from core import application_emojis as icons
from copy import deepcopy
from time import perf_counter
import discord
from discord.ext import commands
from core.theme import BRAND, ERROR, PRIMARY, SUCCESS, WARNING as WARNING
from core import metrics


class UsageError(commands.BadArgument):
    """An intentionally public explanation written by a command author."""


class BriefUsageError(UsageError):
    """The message already contains the guidance needed to recover."""


def coded(code, message):
    return f"{message}\n-# `ACT-{code}`"


def with_prefix(prefix, text):
    """Update command examples in trusted help text."""
    import re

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
    examples = {
        "fmindex": ("<on|off|sync|status>", "fmindex status"),
        "fmcollage": (
            "[album|artist] [period] [2|3] [labelled|art]",
            "fmcollage album month 3 art",
        ),
        "fmalbum": ("[artist | album]", "fmalbum Che | REST IN BASS: ENCORE"),
        "fmcompare": ("<Last.fm username> [period]", "fmcompare rj month"),
        "purge": ("<count>", "purge 20"),
        "staff purge": (
            "<member ID> <DELETE>",
            "staff purge 123456789012345678 DELETE",
        ),
        "automation remove": ("<rule ID or number>", "automation remove 1"),
        "mute": (
            "<member> <duration> [reason]",
            'mute @Member "1 hour 30 minutes" Repeated spam',
        ),
        "ban": (
            "<member mention, ID or exact name> [reason]",
            "ban @Member Repeated harassment",
        ),
        "nickname": ("<member> <new nickname|reset>", "nick @Member New nickname"),
        "role add": ("<member> <role>", "role add @Member @Events"),
        "role remove": ("<member> <role>", "role remove @Member @Events"),
        "fortnite skin": ("<cosmetic name>", "fortnite skin Peely"),
        "fortnite stats": ("<Epic display name>", "fortnite stats PlayerName"),
        "panic set": ("<lock|invites|raid|slow|duration> <value>", "panic set duration 15m"),
        "panic exempt": ("<add|remove> <channel>", "panic exempt add #staff"),
        "kick": ("<member> [reason]", "kick @Member Repeated spam"),
        "warn": ("<member> [reason]", "warn @Member Follow the channel rules"),
        "ticketpanel": (
            "<category name or ID> <@staff role> <message>",
            'ticketpanel "Support Tickets" @Support Open a private ticket below.',
        ),
        "ticket": ("<action> [@member ...]", "ticket access @Member1 @Member2"),
        "modules": ("[feature on|off]", "modules tickets on"),
        "music": ("[action] [song title by artist]", "music play Stay by Rihanna"),
        "play": ("<song title> [by artist]", "play Stay by Rihanna"),
        "staff note": (
            "<@member> <note>",
            "staff note @Member Confirmed account recovery",
        ),
        "staff infraction": (
            "<@member> <reason>",
            "staff infraction @Member Missed assigned review",
        ),
        "staff grant": (
            "<@role> [scope ...]",
            "staff grant @Moderators staff_read staff_write",
        ),
        "appeals review": (
            "<appeal ID> <approve|deny> <reason>",
            "appeals review 42 deny Review complete",
        ),
        "verification setup": (
            "<days> <@role> <#gate> [#gate ...]",
            "verification setup 7 @Verified #members",
        ),
        "scam mode": ("<alert|delete>", "scam mode alert"),
        "scam trust": ("<add|remove> <hostname>", "scam trust add example.com"),
        "scam block": ("<url|domain> <link or domain>", "scam block url https://scam.example.test/login"),
        "scam unblock": ("<url|domain> <link or domain>", "scam unblock domain scam.example.test"),
        "scam allow": ("<url|domain> <link or domain>", "scam allow domain partner.example.test"),
        "scam disallow": ("<url|domain> <link or domain>", "scam disallow domain partner.example.test"),
        "scam report": ("<link>", "scam report https://scam.example.test/gift"),
        "scam approve": ("<report number> [url|domain]", "scam approve 3 url"),
        "scam reject": ("<report number>", "scam reject 3"),
        "automation reply": (
            "<command name> <reply>",
            "automation reply rules Read the rules before posting.",
        ),
        "automation keyword": (
            "<keyword> <reply>",
            'automation keyword "server rules" See the rules channel.',
        ),
        "rolepanel": (
            "<button|dropdown|reaction> <roles or emoji and role>",
            "rolepanel button @Events",
        ),
        "eventlog": ("<#private-channel> <events>", "eventlog #staff-log edit delete"),
        "starboard": ("<#channel> <emoji> <count>", "starboard #highlights ⭐ 3"),
        "honeypot": ("[setup|status|off]", "honeypot status"),
        "antinuke": ("[status|off|alerts|quarantine]", "antinuke quarantine"),
        "automod": ("[status|off|alerts|delete]", "automod delete"),
        "protection": ("", "protection alerts #mod-alerts"),
        "protection alerts": ("<#channel>", "protection alerts #mod-alerts"),
        "protection exempt": (
            "<add|remove> <@Role or @Member>",
            "protection exempt add @TrustedRole",
        ),
        "protection staff": (
            "<add|remove> <@Role>",
            "protection staff add @Moderators",
        ),
        "protection threshold": ("<actions> <seconds>", "protection threshold 3 15"),
        "protection spam": ("<mentions> <repeats> <seconds>", "protection spam 6 4 8"),
        "quarantine": ("<@member> <reason>", "q @member repeated role deletions"),
        "quarantine release": ("<@member, name or ID>", "q release @Member"),
        "quarantine retention": ("[days|off]", "q retention 90"),
        "protection recovery": (
            "[off|approval|auto|status]",
            "protection recovery approval",
        ),
        "protection restore": ("<old ID>", "protection restore 123456789012345678"),
    }
    signature, example = examples.get(name, (command.signature, None))
    usage = f"?{name} {signature}".rstrip()
    message = f"Usage: `{usage}`"
    if example:
        message += f"\nExample: `?{example}`"
    return message.replace("`?", "`" + (getattr(ctx, "clean_prefix", None) or "?"))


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
    embed = discord.Embed(
        title=clipped(title, 256),
        description=clipped(description, 4096) if description else None,
        colour=colour,
        timestamp=discord.utils.utcnow(),
    )
    embed.set_footer(text="Actualic")
    return embed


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
    async def send(self, content=None, **kwargs):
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
                and member is not None
                and getattr(member.guild_permissions, self.permission, False)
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
                coded("004", "Use the command yourself to open your own controls."),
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
        text = coded("007", "This control could not update. Run the command again.")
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
        embed = card(
            clipped(getattr(member, "display_name", member.name), 220) + " • Profile",
            description=self.badges or None,
            ctx=self.ctx,
        )
        embed.remove_footer()
        embed.timestamp = None
        embed.set_thumbnail(url=avatar_url(member))
        field(
            embed,
            "Username",
            (
                member.name
                if member.discriminator == "0"
                else f"{member.name}#{member.discriminator}"
            ),
        )
        field(embed, "User ID", f"`{member.id}`")
        field(embed, "Account", "Bot" if getattr(member, "bot", False) else "Member")
        field(embed, "Account Created", date(member.created_at))
        field(embed, "Joined Server", date(member.joined_at))
        field(
            embed,
            "Status",
            (
                {
                    "online": "🟢 Online",
                    "idle": "🟡 Idle",
                    "dnd": "🔴 Do not disturb",
                    "offline": "⚫ Offline / Invisible",
                }.get(str(getattr(member, "status", "offline")), "Unknown")
                if self.presences
                else "Unavailable"
            ),
        )
        roles = [role for role in member.roles if role != self.ctx.guild.default_role]
        field(
            embed,
            "Top Role",
            (
                member.top_role.mention
                if member.top_role != self.ctx.guild.default_role
                else "No assigned role"
            ),
        )
        field(
            embed, "Roles", f"{len(roles)} assigned • select Roles below", inline=False
        )
        if self.xp is not None:
            level = self.xp // 100
            field(embed, "Server level", f"{level} · {self.xp:,} XP")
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


def add_to_category(category, names):
    """Modules file their commands here when they load (core/modules.py)."""
    if category not in CATEGORIES:
        raise ValueError(f"Unknown help category {category!r}. Use one of: {', '.join(CATEGORIES)}.")
    CATEGORIES[category].update(names)


# Commands of features that aren't modules yet. Modules add theirs through add_to_category.
CATEGORIES = {
    "Music": {
        "music",
        "play",
        "mixtape",
        "mixtapeclear",
        "queue",
        "nowplaying",
        "library",
        "seek",
        "volume",
        "shuffle",
        "musicdj",
        "remove",
        "clearqueue",
        "movequeue",
        "musicfilter",
        "skip",
        "voteskip",
        "pause",
        "resume",
        "loop",
        "disconnect",
        "join",
    },
    "Last.fm": {
        "milestone",
        "discoverydate",
        "lastlistened",
        "discoveries",
        "discover",
        "milestonealerts",
        "crowns",
        "artistmilestone",
        "setfm",
        "verifyfm",
        "fm",
        "gwk",
        "wkt",
        "gwkt",
        "wka",
        "gwka",
        "fmindex",
        "weeklyartists",
        "globalartist",
        "topalbums",
        "wk",
        "fmsettings",
        "outofsync",
        "fmcolour",
        "artist",
        "fmartist",
        "fmalbum",
        "fmreport",
        "wrapped",
        "fmcompare",
        "fmshare",
        "fmcollage",
        "fmlogin",
        "fmlogout",
        "love",
        "unlove",
        "recent",
        "loved",
        "topartists",
        "toptracks",
        "track",
        "shazam",
    },
    "Moderation": {
        "role",
        "ban",
        "unban",
        "nickname",
        "kick",
        "mute",
        "unmute",
        "warn",
        "mw",
        "cases",
        "casefind",
        "casehistory",
        "casereason",
        "timeoutlist",
        "modstats",
        "ms",
        "purge",
        "nuke",
        "archivenuke",
        "honeypot",
        "security",
        "protection",
        "incidents",
        "incidentreview",
        "modreconcile",
        "doctor",
        "permissiondoctor",
        "emoji",
        "autorole",
        "antinuke",
        "panic",
        "automod",
        "badwords",
        "imagescan",
        "quarantine",
    },
    "Staff & safety": {
        "applications",
        "ops",
        "staff",
        "appeals",
        "appeal",
        "appealstatus",
        "scam",
        "verify",
        "verification",
        "automation",
    },
    "Community": {
        "giveaway",
        "birthday",
        "confessions",
        "social",
        "serveractivity",
        "serverwrapped",
        "insights",
        "modules",
        "prefix",
        "response",
        "greeting",
        "levelcooldown",
        "levelmessage",
        "levelreward",
        "levelrewards",
        "levelbackfill",
        "rank",
        "leaderboard",
        "starboard",
        "ticketpanel",
        "tickettypes",
        "ticket",
        "rolepanel",
        "eventlog",
        "voice",
    },
    "Server tools": {
        "about",
        "autosetup",
        "persona",
        "recovermessages",
        "setup",
        "snipe",
        "s",
        "stickymessage",
        "snipecapture",
        "snipepolicy",
        "activityretention",
        "forgetprofile",
        "wl",
        "setup-antinuke",
        "antinuke-status",
        "setguild-antinuke",
        "panel",
        "serverinfo",
        "channelinfo",
        "permissions",
        "roleinfo",
        "lock",
        "unlock",
        "maintenance",
    },
    "Fun": {
        "fortnite",
        "randomwiki",
        "uwuify",
        "brainrot",
        "mock",
        "quote",
        "achievement",
        "deepfry",
        "pixelate",
        "invert",
        "caption",
        "coinflip",
        "fact",
        "dog",
        "memory",
        "joke",
        "trivia",
        "roll",
        "wouldyourather",
        "riddle",
        "quiz",
        "musicguess",
        "scramble",
        "higherlower",
        "hangman",
        "rps",
        "tictactoe",
        "connectfour",
        "eightball",
        "cat",
        "newyear",
        "poll",
        "choose",
    },
    "Utilities": {
        "download",
        "mydata",
        "ui",
        "userinfo",
        "passportmusic",
        "avatar",
        "search",
        "bible",
        "quran",
        "afk",
        "ping",
        "updates",
        "help",
        "timestamp",
        "uptime",
        "inspirations",
    },
}


DESCRIPTIONS = {
    "ui": "View a member’s server profile, roles and avatar.",
    "recovermessages save": "Save your own replied-to message for recovery after channel deletion.",
    "snipecapture": "Enable or disable deleted-message capture for this server.",
    "snipepolicy": "Set message capture retention and excluded channels.",
    "activityretention": "Set how long inactive XP is kept.",
    "forgetprofile": "Delete your linked Last.fm profile, preferences and XP.",
    "fm": "Share your current Last.fm track and personal play counts.",
    "wk": "Rank opted-in members by indexed plays for an artist in this server.",
    "gwk": "Rank opted-in listeners across Actualic by indexed plays for an artist.",
    "music": "Play SoundCloud tracks in voice. Use shortcuts like ?play or ?queue.",
    "ticket": "Manage a ticket from inside its channel.",
    "kick": "Remove a member from the server and attempt to DM the reason.",
    "mute": "Apply a timeout (for example 10m or 1h30m) and notify the member.",
    "unmute": "Remove a member's timeout and notify them.",
    "warn": "Record a warning and DM the reason to the member.",
    "mw": "Apply a severity warning: low 15m, med 25m, high 60m; severe bans. Requires the matching moderation permissions.",
    "wl": "Manage the legacy user/role whitelist, respected by opt-in protection modes.",
    "stickymessage": "Manage sticky messages. Use the set or clear subcommand.",
    "stickymessage set": "Save a sticky message in the specified channel.",
    "stickymessage clear": "Remove the saved sticky message for a channel.",
    "panel": "Open the bot owner's controls. Owner access only.",
    "nuke": "After confirmation, delete and recreate this channel. The existing message history is lost.",
}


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


def search_help_pages(ctx, bot, query):
    prefix = getattr(ctx, "clean_prefix", None) or "?"
    query = " ".join(query.strip().casefold().removeprefix(prefix.casefold()).split())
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
            body = names + " " + description.casefold()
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


def search_help(ctx, bot, query):
    return search_help_pages(ctx, bot, query)[0]


HELP_STYLE = {
    "Getting started": ("reply_help", "Start here: popular commands and how to read them"),
    "All commands": ("reply_info", "Every command, A to Z"),
    "Music": ("music_play", "Play, queue and control music in voice"),
    "Last.fm": ("lastfm_brand", "Now playing, charts, milestones and Wrapped"),
    "Moderation": ("mod_ban", "Warnings, timeouts, bans and cases"),
    "Staff & safety": ("security_panic", "Protection, scam links, appeals and staff tools"),
    "Community": ("starboard_star", "Levels, greetings, starboard and voice rooms"),
    "Server tools": ("diag_server", "Setup, logging, tickets, roles and personas"),
    "Fun": ("starboard_featured", "Games, polls and things to share"),
    "Utilities": ("diag_uptime", "Handy lookups, reminders and downloads"),
}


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
                        f"`{prefix}autosetup` · Safe starter setup in one click (server owner)",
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
            coded("007", "This menu has expired, usually because Actualic restarted. Run the command again."),
            ephemeral=True,
        )
    except (discord.HTTPException, discord.InteractionResponded):
        return False
    return True
