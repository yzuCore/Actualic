import asyncio
import re

import discord
from discord.ext import commands
from core.theme import COMMUNITY
from core.theme import BRAND
from core.command_input import OwnerSettingsRequired, TextChannelReference, require_server_owner
from core.command_ui import BriefUsageError, OwnedView, UsageError, card, field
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
    "invitelinks",
)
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
}
TOKEN = re.compile(r"\{([^{}]*)\}")


def validate(text):
    if len(text) > 1600 or any(v not in VARIABLES for v in TOKEN.findall(text)):
        raise UsageError(
            "Use up to 1,600 characters. The only words in brackets that work are {user}, {server}, {count}, {level}, {command}, {result}, {target} and {reason}."
        )
    return text


def render(text, member, *, level="", command="", result="", target="", reason=""):
    values = dict(
        user=member.display_name,
        server=member.guild.name,
        count=member.guild.member_count or 0,
        level=level,
        command=command,
        result=result,
        target=target,
        reason=reason,
    )
    return TOKEN.sub(lambda match: str(values[match.group(1)]), text)[:2000]


def render_mention(text, member, clean=str, **values):
    return member.mention.join(clean(render(part, member, **values)) for part in text.split("{user}"))[:2000]


def owner(ctx):
    return ctx.guild is not None and ctx.author.id == ctx.guild.owner_id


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
        return self.config(guild_id).get("modules", {}).get(module, module == "prefix")

    def module_status(self, guild_id):
        return {key: self.enabled(guild_id, key) for key in MODULES}

    def guild_prefix(self, guild_id):
        return (
            self.config(guild_id).get("prefix", "?")
            if guild_id is not None and self.enabled(guild_id, "prefix")
            else "?"
        )

    def prefixes(self, bot, message):
        prefix = self.guild_prefix(message.guild.id if message.guild else None)
        return commands.when_mentioned_or(prefix)(bot, message)

    async def greeting(self, member, event):
        cfg = self.config(member.guild.id).get(event)
        if not cfg or not self.enabled(member.guild.id, event):
            return
        channel = member.guild.get_channel(cfg["channel"])
        if isinstance(channel, discord.TextChannel):
            joining = event == "welcome"
            text = (render_mention if joining else render)(cfg["text"], member)
            if cfg.get("studio"):
                from dashboard.studio import message_payload

                payload = message_payload(cfg["studio"], member, mention=joining)
            else:
                payload = (
                {"content": text}
                if cfg["style"] == "text"
                    else {"embed": card(event.title(), text, colour=COMMUNITY)}
                )
            permissions = channel.permissions_for(member.guild.me)
            if not permissions.view_channel or not permissions.send_messages:
                return
            if "embed" in payload and not permissions.embed_links:
                payload = {"content": text}
            await channel.send(
                **payload,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, roles=False, replied_user=False, users=[member] if joining else False
                ),
            )


EXAMPLES = {
    "prefix": "prefix !",
    "responses": "response warn text Warned {target} for {reason}",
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
    "invitelinks": "invitelinks allow #partners",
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
            result.colour = BRAND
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
                result, "Active prefix", f"`{cfg.get('prefix','?') if active else '?'}`"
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
                raise UsageError("Choose a feature from `?modules`, then `on` or `off`.")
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
            if not service.enabled(ctx.guild.id, "prefix"):
                raise UsageError("Changing the prefix is turned off in this server. An administrator can turn it on with `?modules prefix on`.")
            if not re.fullmatch(r"[^\s@<>]{1,8}", value) or not value.isprintable():
                raise UsageError(
                    "Choose a prefix of 1 to 8 characters, without spaces, @mentions, < or >."
                )
            await asyncio.to_thread(service.change, ctx.guild.id, prefix=value)
        current = discord.utils.escape_markdown(service.prefixes(bot, ctx.message)[-1])
        await ctx.send(f"✅ The prefix is now **{current}**" if value is not None else f"The prefix here is **{current}**")

    @bot.command(
        help="Server owner: ?greeting welcome|goodbye #channel text|embed Your message with {user} and {server}."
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
        await ctx.send(f"✅ Saved. Use {ctx.clean_prefix}modules {event} on to enable.")

    async def join(member):
        await service.greeting(member, "welcome")

    async def leave(member):
        await service.greeting(member, "goodbye")

    bot.add_listener(join, "on_member_join")
    bot.add_listener(leave, "on_member_remove")

    @bot.command(
        help="Server owner: ?response COMMAND text|embed|title|colour|reaction|emoji VALUE. For moderation receipts use fields all, none or a comma-separated list, or ?response COMMAND reset. Use {user}, {server}, {command}."
    )
    @commands.guild_only()
    @commands.check(owner)
    async def response(ctx, command: str, style: str, *, value: str = ""):
        command, style = command.casefold(), style.casefold()
        allowed = MOD_RECEIPTS | COMMON_TITLES.keys()
        if command not in allowed:
            raise UsageError("You can change the reply for these commands: " + ", ".join(sorted(allowed)))

        if style == "reset":
            setting = None
        elif (
            style in ("text", "embed", "reaction", "title", "colour", "fields", "emoji")
            and value
        ):
            setting = {}
            if style == "fields":
                if command not in MOD_RECEIPTS:
                    raise UsageError("`fields` only works for moderation commands, such as ban or mute.")
                setting["fields"] = receipt_fields(value.strip())
            elif style == "emoji":
                if not single_emoji(value.strip()):
                    raise UsageError("Choose one emoji.")
                setting.update(style="emoji", text=value.strip())
            elif style == "reaction":
                if not single_emoji(value.strip()):
                    raise UsageError("Choose one emoji.")
                setting["reaction"] = value.strip()
            elif style == "title":
                setting["title"] = validate(value)[:256]
            elif style == "colour":
                if not re.fullmatch("#?[0-9a-fA-F]{6}", value):
                    raise UsageError("Use a colour code such as `#5865F2`.")
                setting["colour"] = int(value.lstrip("#"), 16)
            else:
                setting.update(style=style, text=validate(value))
        else:
            raise UsageError(
                "Choose embed, text, fields, title, colour, emoji, reaction or reset."
            )

        def update(current):
            current = current or {}
            responses = current.setdefault("responses", {})
            if setting is None:
                responses.pop(command, None)
            else:
                responses.setdefault(command, {}).update(setting)
            return current

        await asyncio.to_thread(service.state.mutate, ctx.guild.id, update)
        await ctx.send("✅ Response settings saved.")
