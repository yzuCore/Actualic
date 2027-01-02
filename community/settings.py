import asyncio
from datetime import datetime, timezone
import re

import discord
from discord.ext import commands
from core.theme import COMMUNITY
from core.command_input import OwnerSettingsRequired, TextChannelReference, is_server_owner, require_server_owner
from core.command_ui import MAIN_PREFIX, OLD_PREFIX, OwnedView, UsageError, card, field
from security.protection_common import StateFile

COMMON_TITLES = {
    "ping": "Connection status",
    "nickname": "Nickname updated",
    "roll": "Dice roll",
    "avatar": "Member avatar",
    "joke": "Joke",
    "trivia": "Trivia",
    "cat": "A cat for your day",
    "eightball": "Magic 8-ball",
    "serverinfo": "Server overview",
    "channelinfo": "Channel information",
    "roleinfo": "Role information",
    "choose": "Decision made",
    "timestamp": "Discord timestamp",
    "uptime": "Bot uptime",
    "search": "Web search",
}
MOD_RECEIPTS = {"ban", "kick", "warn", "mute", "unmute", "unban", "mw"}
RECEIPT_FIELDS = (
    "Member ID",
    "Moderator",
    "Case",
    "Reason",
    "Duration",
    "Member notification",
)


def receipt_fields(value):
    if value.casefold() == "all":
        return list(RECEIPT_FIELDS)
    if value.casefold() == "none":
        return []
    labels = {label.casefold(): label for label in RECEIPT_FIELDS}
    keys = [item.strip().replace("_", " ").casefold() for item in value.split(",")]
    if not all(key in labels for key in keys):
        raise UsageError(
            "Choose all, none, or comma-separated fields: " + ", ".join(RECEIPT_FIELDS)
        )
    return list(dict.fromkeys(labels[key] for key in keys))


def single_emoji(value):
    symbol = r"[\U0001F300-\U0001FAFF\u2190-\u27BF\u2B00-\u2BFF©®™‼⁉〰〽㊗㊙]\ufe0f?[\U0001F3FB-\U0001F3FF]?"
    return len(value) <= 100 and re.fullmatch(
        rf"<a?:\w{{2,32}}:\d{{15,20}}>|[\U0001F1E6-\U0001F1FF]{{2}}|[#*0-9]\ufe0f?\u20e3|{symbol}(?:\u200d{symbol})*",
        value,
    )


MODULES = (
    "prefix",
    "responses",
    "welcome",
    "goodbye",
    "levels",
    "reactionroles",
    "tickets",
    "starboard",
    "clownboard",
    "logging",
    "music",
    "voicerooms",
    "downloads",
    "screenshots",
    "nonsense",
    "invitelinks",
    "economy",
    "ask",
    "calls",
)
ON_BY_DEFAULT = {"prefix", "economy"}
TITLES = {"invitelinks": "Invite Links"}
VARIABLES = {
    "user",
    "server",
    "count",
    "level",
    "command",
    "result",
    "target",
    "reason",
    "channel",
    "member",
    "member_count",
    "date",
    "moderator",
    "duration",
    "case",
}
PLACEHOLDERS = ("user", "server", "channel", "member_count", "date", "member", "moderator", "reason", "duration", "case", "level", "result")
TOKEN = re.compile(r"\{([^{}]*)\}")


def validate(text):
    if len(text) > 1600 or any(v not in VARIABLES for v in TOKEN.findall(text)):
        raise UsageError(
            "Use up to 1,600 characters. The words in brackets that work are " + ", ".join(f"{{{name}}}" for name in PLACEHOLDERS) + "."
        )
    return text


def today():
    now = datetime.now(timezone.utc)
    return f"{now.day} {now:%B %Y}"


def render(text, member, /, **known):
    values = dict.fromkeys(VARIABLES, "") | dict(
        user=member.display_name,
        server=member.guild.name,
        count=getattr(member.guild, "member_count", None) or 0,
        moderator=getattr(member, "mention", ""),
        date=today(),
    ) | known
    values["member_count"] = f"{values['count']:,}"
    return TOKEN.sub(lambda match: str(values[match.group(1)]), text)[:2000]


def fill(text, member, channel):
    guild = member.guild
    values = {"user": member.mention, "server": guild.name, "channel": getattr(channel, "mention", ""),
              "member_count": f"{guild.member_count or 0:,}", "date": today()}
    return TOKEN.sub(lambda match: str(values.get(match[1], match[0])), text)[:2000]


def render_mention(text, member, clean=str, /, **values):
    return member.mention.join(clean(render(part, member, **values)) for part in text.split("{user}"))[:2000]


def owner(ctx):
    return is_server_owner(ctx.guild, ctx.author)


def require_module_access(guild, member, feature=None):
    require_server_owner(guild, member)


class Community:
    def __init__(self, root):
        self.state = StateFile(root / "community_settings.json")

    def config(self, guild_id):
        return self.state.data.get(str(guild_id), {})

    def change(self, guild_id, **updates):
        self.state.patch(guild_id, updates)

    async def change_entries(self, guild_id, section, *, set_values=None, remove=()):
        def change(current):
            current = current or {}
            entries = current.setdefault(section, {})
            for key in remove:
                entries.pop(str(key), None)
            entries.update(set_values or {})
            return current

        await asyncio.to_thread(self.state.mutate, guild_id, change)

    def set_module(self, guild_id, feature, enabled):
        if feature not in MODULES or type(enabled) is not bool:
            raise ValueError("Invalid module setting")

        def change(current):
            current = current or {}
            current.setdefault("modules", {})[feature] = enabled
            return current

        self.state.mutate(guild_id, change)

    def enabled(self, guild_id, module):
        return self.config(guild_id).get("modules", {}).get(module, module in ON_BY_DEFAULT)

    def module_status(self, guild_id):
        return {key: self.enabled(guild_id, key) for key in MODULES}

    def guild_prefix(self, guild_id):
        return (
            self.config(guild_id).get("prefix", MAIN_PREFIX)
            if guild_id is not None and self.enabled(guild_id, "prefix")
            else MAIN_PREFIX
        )

    def chose_prefix(self, guild_id):
        return guild_id is not None and self.enabled(guild_id, "prefix") and "prefix" in self.config(guild_id)

    def prefixes(self, bot, message):
        guild_id = message.guild.id if message.guild else None
        old = () if self.chose_prefix(guild_id) else (OLD_PREFIX,)
        return commands.when_mentioned_or(*old, self.guild_prefix(guild_id))(bot, message)

    def greeting_text(self, cfg, member, event):
        channel = member.guild.get_channel(cfg.get("channel"))
        return (render_mention if event == "welcome" else render)(cfg.get("text", ""), member, channel=getattr(channel, "mention", ""))

    def greeting_payload(self, cfg, member, event):
        if cfg.get("studio"):
            from dashboard.studio import message_payload

            return message_payload(cfg["studio"], member, mention=event == "welcome")
        text = self.greeting_text(cfg, member, event)
        return {"content": text} if cfg.get("style") == "text" else {"embed": card(event.title(), text, colour=COMMUNITY)}

    async def greeting(self, member, event):
        cfg = self.config(member.guild.id).get(event)
        if not cfg or not self.enabled(member.guild.id, event):
            return
        channel = member.guild.get_channel(cfg["channel"])
        if isinstance(channel, discord.TextChannel):
            joining = event == "welcome"
            payload = self.greeting_payload(cfg, member, event)
            permissions = channel.permissions_for(member.guild.me)
            if not permissions.view_channel or not permissions.send_messages:
                return
            if "embed" in payload and not permissions.embed_links:
                payload = {"content": self.greeting_text(cfg, member, event)}
            await channel.send(
                **payload,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, replied_user=False, users=[member] if joining else False
                ),
            )


EXAMPLES = {
    "prefix": "prefix !",
    "responses": "response warn embed Warned {member} for {reason}",
    "welcome": "greeting welcome #arrivals embed Welcome {user}!",
    "goodbye": "greeting goodbye #arrivals text Goodbye {user}.",
    "levels": "levelreward 5 @Regular",
    "reactionroles": "rolepanel button @Events @Games",
    "tickets": 'ticketpanel "Support Tickets" @Support Open a private ticket.',
    "starboard": "starboard #highlights ⭐ 3",
    "clownboard": "clownboard #clownboard 🤡 3",
    "logging": "eventlog #staff-log edit delete",
    "music": "play Stay by Rihanna",
    "voicerooms": "voice setup #voice-controls",
    "downloads": "download https://www.tiktok.com/@creator/video/7300000000000000000",
    "screenshots": "screenshot example.com",
    "nonsense": "nonsense add #general",
    "invitelinks": "invitelinks allow #partners",
    "economy": "economy",
    "ask": "ask how much is the universe?",
    "calls": "call channel #phone",
}


class ModuleView(OwnedView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service = service
        self.feature = None
        self.enable.disabled = self.disable.disabled = True

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if (
            self.is_finished()
            or interaction.guild_id != self.ctx.guild.id
        ):
            await interaction.response.send_message(
                "This panel is no longer available. Open it again in this server.", ephemeral=True
            )
            return False
        try:
            require_module_access(interaction.guild, interaction.user)
        except OwnerSettingsRequired:
            await interaction.response.send_message(
                "Only the server owner can use this panel.", ephemeral=True
            )
            return False
        return True

    def embed(self):
        guild_id = self.ctx.guild.id
        if not self.feature:
            result = card(
                "Community modules",
                "Choose a module to see its settings.",
                ctx=self.ctx,
            )
            result.remove_footer()
            result.timestamp = None
            flags = self.service.module_status(guild_id)
            for active, label in ((True, "Enabled"), (False, "Disabled")):
                names = [f"`{key}`" for key, value in flags.items() if value == active]
                field(result, label, " · ".join(names) or "None", inline=False)
            return result
        active = self.service.enabled(guild_id, self.feature)
        self.enable.disabled, self.disable.disabled = active, not active
        if not owner(self.ctx) and self.feature in {"prefix", "responses"}:
            self.enable.disabled = self.disable.disabled = True
        result = card(
            TITLES.get(self.feature, self.feature.title()),
            "**Enabled**" if active else "**Disabled**",
            ctx=self.ctx,
        )
        cfg = self.service.config(guild_id)
        configured = cfg.get(self.feature)
        if isinstance(configured, dict) and configured.get("channel"):
            field(result, "Destination", f"<#{configured['channel']}>")
        if self.feature == "prefix":
            field(
                result, "Active prefix", f"`{cfg.get('prefix', MAIN_PREFIX) if active else MAIN_PREFIX}`"
            )
        if self.feature in ("tickets", "reactionroles"):
            panels = cfg.get("panels", {}).values()
            count = sum(
                (item.get("kind") == "ticket") == (self.feature == "tickets")
                for item in panels
            )
            field(result, "Saved panels", str(count))
        field(
            result,
            "Try this",
            f"`{self.ctx.clean_prefix}{EXAMPLES[self.feature]}`",
            inline=False,
        )
        return result

    @discord.ui.select(
        placeholder="Choose a feature",
        options=[discord.SelectOption(label=TITLES.get(key, key.title()), value=key) for key in MODULES],
    )
    async def select(self, interaction, menu):
        self.feature = menu.values[0]
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def set_enabled(self, interaction, enabled):
        feature = self.feature
        if feature not in MODULES:
            await interaction.response.send_message("Choose a feature first.", ephemeral=True)
            return
        await interaction.response.defer()
        guild = interaction.guild
        try:
            actor = await guild.fetch_member(interaction.user.id)
            require_module_access(guild, actor, feature)
            if self.is_finished() or self.feature != feature:
                await interaction.followup.send("That changed while you were choosing. Choose the feature again.", ephemeral=True)
                return
        except (discord.HTTPException, OwnerSettingsRequired):
            await interaction.followup.send(
                "You don't have permission to change this feature.",
                ephemeral=True,
            )
            return
        await asyncio.to_thread(
            self.service.set_module, guild.id, feature, enabled
        )
        await interaction.edit_original_response(embed=self.embed(), view=self)

    @discord.ui.button(label="Enable", style=discord.ButtonStyle.success)
    async def enable(self, interaction, button):
        await self.set_enabled(interaction, True)

    @discord.ui.button(label="Disable", style=discord.ButtonStyle.secondary)
    async def disable(self, interaction, button):
        await self.set_enabled(interaction, False)


async def save_prefix(service, guild_id, value):
    if not service.enabled(guild_id, "prefix"):
        raise UsageError("Changing the prefix is turned off in this server. An administrator can turn it on with `.modules prefix on`.")
    if not re.fullmatch(r"[^\s@<>]{1,8}", value) or not value.isprintable():
        raise UsageError(
            "Choose a prefix of 1 to 8 characters, without spaces, @mentions, < or >."
        )
    await asyncio.to_thread(service.change, guild_id, prefix=value)


class PrefixForm(discord.ui.Modal, title="Change the prefix"):
    value = discord.ui.TextInput(label="New prefix", placeholder="Such as ! or b.", min_length=1, max_length=8)

    def __init__(self, view):
        super().__init__()
        self.view = view

    async def on_submit(self, interaction):
        if not await self.view.interaction_check(interaction):
            return
        value = self.value.value.strip()
        try:
            await save_prefix(self.view.service, interaction.guild.id, value)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.edit_message(
            content=f"✅ The prefix is now **{discord.utils.escape_markdown(value)}**", view=self.view
        )


class PrefixView(OwnedView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service = service

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        if interaction.guild_id != self.ctx.guild.id or interaction.user.id != interaction.guild.owner_id:
            await interaction.response.send_message("Only the server owner can change the prefix.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Change prefix", style=discord.ButtonStyle.primary)
    async def change(self, interaction, button):
        await interaction.response.send_modal(PrefixForm(self))


def install(bot, root):
    service = bot.community = Community(root)
    service.bot = bot
    bot.command_prefix = service.prefixes

    @bot.command(
        help="Server owner: browse modules or enable and disable an individual feature."
    )
    @commands.guild_only()
    async def modules(ctx, feature: str = "", mode: str = ""):
        require_module_access(ctx.guild, ctx.author)
        feature, mode = feature.casefold(), mode.casefold()
        if feature or mode:
            if feature not in MODULES or mode not in ("on", "off"):
                raise UsageError("Choose a feature from `.modules`, then `on` or `off`.")
            require_module_access(ctx.guild, await ctx.guild.fetch_member(ctx.author.id), feature)
            await asyncio.to_thread(
                service.set_module, ctx.guild.id, feature, mode == "on"
            )
        view = ModuleView(ctx, service)
        view.feature = feature or None
        view.message = await ctx.send(embed=view.embed(), view=view)

    @bot.command(
        help="Server owner: show or change the prefix. Mention Actualic if you forget it."
    )
    @commands.guild_only()
    @commands.check(owner)
    async def prefix(ctx, value: str = None):
        if value is not None:
            await save_prefix(service, ctx.guild.id, value)
        current = discord.utils.escape_markdown(service.prefixes(bot, ctx.message)[-1])
        if value is not None:
            await ctx.send(f"✅ The prefix is now **{current}**")
        elif not service.enabled(ctx.guild.id, "prefix"):
            await ctx.send(f"The prefix here is **{current}**")
        else:
            view = PrefixView(ctx, service)
            view.message = await ctx.send(f"The prefix here is **{current}**", view=view)

    @bot.command(
        help="Server owner: .greeting welcome|goodbye #channel text|embed Your message with {user} and {server}."
    )
    @commands.guild_only()
    @commands.check(owner)
    async def greeting(
        ctx, event: str, channel: TextChannelReference, style: str, *, message: str
    ):
        event, style = event.casefold(), style.casefold()
        if (
            channel.guild.id != ctx.guild.id
            or event not in ("welcome", "goodbye")
            or style not in ("text", "embed")
        ):
            raise UsageError(
                "Start with `welcome` or `goodbye`, then a channel in this server, then `text` or `embed`, then your message."
            )
        await asyncio.to_thread(
            service.change,
            ctx.guild.id,
            **{event: dict(channel=channel.id, style=style, text=validate(message))},
        )
        from community.responses import PreviewView, greeting_preview

        note = "" if service.enabled(ctx.guild.id, event) else f"\n-# It's off. Turn it on with `{ctx.clean_prefix}modules {event} on`."
        view = PreviewView(ctx, {"Preview": greeting_preview(service, event)})
        view.message = await ctx.send(f"✅ Your {event} message is saved.{note}", view=view)

    async def join(member):
        await service.greeting(member, "welcome")

    async def leave(member):
        await service.greeting(member, "goodbye")

    bot.add_listener(join, "on_member_join")
    bot.add_listener(leave, "on_member_remove")
