"""Tiered server word filter and private administration panel."""

import asyncio
import logging
import re
import sqlite3
import unicodedata
from collections import deque
from datetime import timedelta

import discord
from discord.ext import commands
from core.command_input import TextChannelReference, duration_label, duration_seconds, is_server_owner
from core.command_ui import UsageError, card, field, safe
from core.paths import RUNTIME
from core.permissions import has_permission
from core.theme import SECURITY, SUCCESS
from security.word_import import FORMAT, ImportWords, word_file
from database.data_manager import (
    abandon_intent,
    add_case,
    confirm_intent,
    prepare_intent,
)

log = logging.getLogger(__name__)
TIERS = ("priority", "normal")
ACTIONS = {"alert", "delete", "warn", "timeout"}
DEFAULT = dict(
    words=[],
    roles=[],
    channels=[],
    action="alert",
    seconds=600,
    whole=True,
    substitutions=False,
)
TABLE = str.maketrans(
    {"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s"}
)


def normalise(value, substitutions=False):
    value = "".join(
        c
        for c in unicodedata.normalize("NFKC", value).casefold()
        if unicodedata.category(c) != "Cf"
    )
    return " ".join((value.translate(TABLE) if substitutions else value).split())


def rules(config, tier):
    return dict(DEFAULT, **config.get(tier, {}))


def find_match(config, text, role_ids=(), channel_ids=()):
    for tier in TIERS:
        rule = rules(config, tier)
        if set(role_ids).intersection(rule["roles"]) or set(channel_ids).intersection(
            rule["channels"]
        ):
            continue
        candidate = normalise(text[:4000], rule["substitutions"])
        for word in rule["words"]:
            term = normalise(word, rule["substitutions"])
            if term and (
                re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", candidate)
                if rule["whole"]
                else term in candidate
            ):
                return tier
    return None


def edit_words(rule, *words, replace=None, remove=False):
    entries = rule["words"].copy()
    old = normalise(words[0])
    if not old or len(old) > 60 or any(ord(char) < 32 for char in old):
        raise UsageError("Enter a word or phrase of up to 60 characters.")
    if replace is not None or remove:
        if old not in entries:
            raise UsageError("That phrase isn’t listed in this tier.")
        entries.remove(old)
    new = normalise(replace) if replace is not None else old
    if not remove:
        if not new or len(new) > 60:
            raise UsageError("Enter a replacement of up to 60 characters.")
        if new in entries:
            raise UsageError("That phrase is already listed.")
        if len(entries) >= 100:
            raise UsageError("Each tier holds up to 100 phrases.")
        entries.append(new)
    rule["words"] = entries


class FilterPrompt(discord.ui.Modal, title="Bad word filter"):
    value = discord.ui.TextInput(label="Value", max_length=200, required=False)
    extra = discord.ui.TextInput(
        label="Replacement (edit only)", max_length=60, required=False
    )

    def __init__(self, panel, operation):
        super().__init__(timeout=120)
        self.panel, self.operation, self.tier = panel, operation, panel.tier
        self.value.label = {
            "search": "Search phrase (blank shows first 15)",
            "test": "Text to test",
            "add": "Phrase to add",
            "remove": "Exact phrase to remove",
            "edit": "Exact phrase to replace",
            "action": "alert/delete/warn/timeout [time]",
            "matching": "whole/partial followed by plain/leet",
        }[operation]
        if operation != "edit":
            self.remove_item(self.extra)

    async def on_submit(self, interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        panel, operation, tier = self.panel, self.operation, self.tier
        try:
            guild = await panel.authorise(interaction)
            value = self.value.value.strip()
            cfg = panel.service.config(guild.id)
            if operation == "test":
                matched = find_match(cfg, value)
                result = (
                    f"Matches the {matched} tier. This test takes no action."
                    if matched
                    else "No match."
                )
            elif operation == "search":
                found = [
                    word
                    for word in rules(cfg, tier)["words"]
                    if normalise(value) in word
                ]
                result = f"{len(found)} matches. Showing up to 15.\n" + "\n".join(
                    safe(w, 65) for w in found[:15]
                )
            else:

                def update(rule):
                    if operation in {"add", "remove", "edit"}:
                        edit_words(
                            rule,
                            value,
                            replace=self.extra.value if operation == "edit" else None,
                            remove=operation == "remove",
                        )
                    elif operation == "action":
                        parts = value.casefold().split(maxsplit=1)
                        if (
                            not parts
                            or parts[0] not in ACTIONS
                            or len(parts) > 2
                            or (len(parts) == 2 and parts[0] != "timeout")
                        ):
                            raise UsageError(
                                "Choose alert, delete, warn, or timeout [10–3600 seconds]."
                            )
                        raw = parts[1] if len(parts) == 2 else "10m"
                        seconds = duration_seconds(
                            raw + "s" if raw.isascii() and raw.isdecimal() else raw,
                            maximum=3600,
                        )
                        if seconds is None or seconds < 10:
                            raise UsageError("Choose a timeout from 10s to 1h.")
                        rule.update(action=parts[0], seconds=seconds)

                    else:
                        parts = value.casefold().split()
                        if (
                            len(parts) != 2
                            or parts[0] not in {"whole", "partial"}
                            or parts[1] not in {"plain", "leet"}
                        ):
                            raise UsageError(
                                "Choose `whole` or `partial` words, then `plain` or `leet`. Leet also catches swaps such as h3llo."
                            )
                        rule.update(
                            whole=parts[0] == "whole", substitutions=parts[1] == "leet"
                        )

                await panel.service.change(guild.id, tier, update)
                result = "Saved. Reopen the filter to see updated settings."
        except (UsageError, discord.HTTPException, OSError, sqlite3.Error) as error:
            result = (
                str(error)
                if isinstance(error, UsageError)
                else "The filter could not complete that request."
            )
        await interaction.followup.send(
            result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )


class FilterPanel(discord.ui.View):
    def __init__(self, ctx, service, *, overview=False):
        super().__init__(timeout=180)
        self.ctx, self.service, self.tier = ctx, service, "normal"
        self.message = None
        self.overview = overview
        self.access_controls = {}
        if overview:
            self.remove_item(self.logging_channel)
            self.remove_item(self.recent)
            for label, callback, style in (
                ("Import words", self.import_words, discord.ButtonStyle.primary),
                ("Export", self.export_words, discord.ButtonStyle.secondary),
                ("Settings", self.settings, discord.ButtonStyle.secondary),
            ):
                button = discord.ui.Button(label=label, style=style, row=2)
                button.callback = callback
                self.add_item(button)
            return
        menu = discord.ui.Select(
            placeholder="Choose tier",
            row=0,
            options=[
                discord.SelectOption(label=t.title(), value=t) for t in reversed(TIERS)
            ],
        )

        async def select(interaction):
            self.tier = menu.values[0]
            self.populate_defaults()
            await interaction.response.edit_message(embed=self.embed(), view=self)

        menu.callback = select
        self.add_item(menu)
        for row, operations in enumerate(
            (("add", "edit", "remove", "search", "test"), ("action", "matching")), 1
        ):
            for operation in operations:
                button = discord.ui.Button(label=operation.title(), row=row)

                async def open_modal(interaction, op=operation):
                    await interaction.response.send_modal(FilterPrompt(self, op))

                button.callback = open_modal
                self.add_item(button)
        for cls, key, title, row in (
            (discord.ui.RoleSelect, "roles", "Set exempt roles", 3),
            (
                discord.ui.ChannelSelect,
                "channels",
                "Set excluded channels or categories",
                4,
            ),
        ):
            kwargs = dict(placeholder=title, row=row, min_values=0, max_values=15)
            if key == "channels":
                kwargs["channel_types"] = [
                    discord.ChannelType.text,
                    discord.ChannelType.news,
                    discord.ChannelType.category,
                    discord.ChannelType.forum,
                ]
            control = cls(**kwargs)
            self.access_controls[key] = control

            async def set_access(interaction, item=control, setting=key):
                tier = self.tier
                ids = [entry.id for entry in item.values]
                await interaction.response.defer(ephemeral=True, thinking=True)
                try:
                    guild = await self.authorise(interaction)
                    if any(
                        (
                            (guild.get_role(i) is None or i == guild.id)
                            if setting == "roles"
                            else guild.get_channel(i) is None
                        )
                        for i in ids
                    ):
                        raise UsageError(
                            "Choose roles or channels that still exist. @everyone can't be left out of the filter."
                        )
                    await self.service.change(
                        guild.id, tier, lambda rule: rule.update({setting: ids})
                    )
                except (
                    UsageError,
                    discord.HTTPException,
                    OSError,
                    sqlite3.Error,
                ) as error:
                    await interaction.followup.send(
                        (
                            str(error)
                            if isinstance(error, UsageError)
                            else "Could not save exemptions."
                        ),
                        ephemeral=True,
                    )
                else:
                    await interaction.followup.send(
                        f"Saved {tier} {setting}.", ephemeral=True
                    )

            control.callback = set_access
            self.add_item(control)

        self.populate_defaults()

    def populate_defaults(self):
        rule = rules(self.service.config(self.ctx.guild.id), self.tier)
        for key, control in self.access_controls.items():
            resolver = getattr(
                self.ctx.guild,
                "get_role" if key == "roles" else "get_channel",
                lambda _: None,
            )
            control.default_values = [
                resource
                for ident in rule[key]
                if (resource := resolver(ident)) is not None
            ][:15]

    async def private_action(self, interaction, action):
        if interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message(
                "Use this panel in its server.", ephemeral=True
            )
            return
        if action == "import":
            await interaction.response.send_modal(ImportWords(self))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            guild = await self.authorise(interaction)
        except (UsageError, discord.HTTPException):
            await interaction.followup.send(
                "Only the server owner can manage the word filter.", ephemeral=True
            )
            return
        if action == "export":
            await interaction.followup.send(
                "Your server’s word lists.",
                file=word_file(self.service.config(guild.id)),
                ephemeral=True,
            )
        else:
            view = FilterPanel(self.ctx, self.service)
            await interaction.followup.send(
                embed=view.embed(), view=view, ephemeral=True
            )

    async def import_words(self, interaction):
        await self.private_action(interaction, "import")

    async def export_words(self, interaction):
        await self.private_action(interaction, "export")

    async def settings(self, interaction):
        await self.private_action(interaction, "settings")

    async def authorise(self, interaction):
        guild = self.service.bot.get_guild(self.ctx.guild.id)
        if (
            self.is_finished()
            or not guild
            or interaction.guild_id != self.ctx.guild.id
            or interaction.user.id != self.ctx.author.id
            or self.service.bot.feature_state.data.get("maintenance")
        ):
            raise UsageError("This panel has expired. Open a new one with `?badwords`.")
        member = await guild.fetch_member(interaction.user.id)
        if not is_server_owner(guild, member):
            raise UsageError("Only the server owner can manage the word filter.")
        return guild

    async def interaction_check(self, interaction):
        if (
            self.is_finished()
            or interaction.guild_id != self.ctx.guild.id
            or interaction.user.id != self.ctx.author.id
        ):
            await interaction.response.send_message(
                "Run the command to open your own panel.", ephemeral=True
            )
            return False
        if not is_server_owner(getattr(interaction, "guild", None) or self.ctx.guild, interaction.user):
            await interaction.response.send_message(
                "Only the current server owner can use this filter panel.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(label="Enable / disable", row=2)
    async def toggle(self, interaction, button):
        await interaction.response.defer()
        try:
            guild = await self.authorise(interaction)
            if not self.service.config(guild.id).get("enabled"):
                self.service.bot.protection.validate_alert_channel(guild)
            await self.service.change(
                guild.id,
                None,
                lambda config: config.update(enabled=not config.get("enabled", False)),
            )
        except (UsageError, discord.HTTPException, OSError, sqlite3.Error) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not update the filter."
                ),
                ephemeral=True,
            )
        else:
            await interaction.edit_original_response(embed=self.embed(), view=self)

    @discord.ui.button(label="Log channel", row=2)
    async def logging_channel(self, interaction, button):
        view = discord.ui.View(timeout=90)
        select = discord.ui.ChannelSelect(
            placeholder="Choose a private staff channel",
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        )

        async def update(click):
            await click.response.defer(ephemeral=True, thinking=True)
            try:
                guild = await self.authorise(click)
                channel = await guild.fetch_channel(select.values[0].id)
                if not is_server_owner(guild, click.user):
                    raise UsageError("Only the server owner can set the shared protection log channel.")
                self.service.bot.protection.check_alert_permissions(guild, channel)
                await asyncio.to_thread(
                    self.service.bot.protection.update,
                    guild.id,
                    alert_channel=channel.id,
                )
            except (UsageError, discord.HTTPException, OSError, sqlite3.Error) as error:
                await click.followup.send(
                    (
                        str(error)
                        if isinstance(error, UsageError)
                        else "Could not set the alert channel."
                    ),
                    ephemeral=True,
                )
                return
            view.stop()
            await click.followup.send(
                "Private protection log channel saved.", ephemeral=True
            )

        select.callback = update
        view.add_item(select)
        await interaction.response.send_message(
            "Choose a channel. Protection alerts go there too.",
            view=view,
            ephemeral=True,
        )

    @discord.ui.button(label="Recent violations", row=2)
    async def recent(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            guild = await self.authorise(interaction)
        except (UsageError, discord.HTTPException):
            await interaction.followup.send(
                "Only the server owner can manage the word filter.", ephemeral=True
            )
            return
        rows = [
            f"{tier.title()} · {action} · member `{member}` · <t:{stamp}:R>"
            for gid, tier, action, member, stamp in reversed(self.service.recent)
            if gid == guild.id
        ][:12]
        await interaction.followup.send(
            "\n".join(rows) or "No recent violations in this process.", ephemeral=True
        )

    def embed(self):
        from core.application_emojis import icon

        cfg = self.service.config(self.ctx.guild.id)
        on = bool(cfg.get("enabled"))
        mark = icon("security_panic")
        state = "**Enabled** · matching messages are handled as below" if on else "**Disabled** · nothing is checked"
        if not self.overview:
            state += f"\nEditing the **{self.tier}** list"
        embed = card((f"{mark} " if mark else "") + "Bad word filter", state,
                     colour=SUCCESS if on else SECURITY)
        embed.timestamp = None
        for tier in reversed(TIERS):
            rule = rules(cfg, tier)
            action = (
                f"Delete + {duration_label(rule['seconds'])} timeout"
                if rule["action"] == "timeout"
                else (
                    "Delete + warn"
                    if rule["action"] == "warn"
                    else rule["action"].title()
                )
            )
            words = len(rule["words"])
            field(
                embed,
                tier.title(),
                f"`{words}` phrase{'s' * (words != 1)} · **{action}**\n"
                f"-# `{len(rule['roles'])}` exempt roles · `{len(rule['channels'])}` excluded channels",
            )
        if self.overview:
            field(embed, "Adding phrases", FORMAT, inline=False)
        embed.remove_footer()
        return embed

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass


class BadWords(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.recent = deque(maxlen=256)
        self.seen = deque(maxlen=1000)
        self.limit = commands.CooldownMapping.from_cooldown(
            1, 15, lambda m: (m.guild.id, m.author.id)
        )

    def config(self, guild_id):
        return self.bot.protection.config(guild_id).get("badwords", {})

    async def change(self, guild_id, tier, fn):
        def update(state):
            state = state or {}
            config = state.setdefault("badwords", {})
            if tier:
                rule = rules(config, tier)
                fn(rule)
                config[tier] = rule
            else:
                fn(config)
            return state

        await asyncio.to_thread(self.bot.protection.state.mutate, guild_id, update)

    @commands.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def badwords(self, ctx):
        """Manage the tiered word filter and test rules privately."""
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can manage the word filter.")
        panel = FilterPanel(ctx, self, overview=True)
        panel.message = await ctx.send(
            embed=panel.embed(),
            view=panel,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @badwords.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def mode(self, ctx, state: str):
        """Enable or disable the word filter."""
        state = state.casefold()
        if state not in {"on", "off"}:
            raise UsageError("Choose on or off.")
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not is_server_owner(ctx.guild, actor):
            raise UsageError("Only the server owner can enable or disable the word filter.")
        if state == "on":
            self.bot.protection.validate_alert_channel(ctx.guild)
        await self.change(
            ctx.guild.id, None, lambda cfg: cfg.update(enabled=state == "on")
        )
        await ctx.send(f"Word filtering is {state}.")

    @badwords.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def logging(self, ctx, channel: TextChannelReference):
        """Set the shared private protection alert destination."""
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not is_server_owner(ctx.guild, actor):
            raise UsageError("Only the server owner can set the shared protection log channel.")
        self.bot.protection.check_alert_permissions(ctx.guild, channel)
        await asyncio.to_thread(
            self.bot.protection.update, ctx.guild.id, alert_channel=channel.id
        )
        await ctx.send("Protection alerts now go to that private channel.")

    async def tell_off(self, channel, member):
        """Warn action: tell the member in the channel, without repeating the word. Removes itself."""
        if not channel.permissions_for(channel.guild.me).send_messages:
            return
        try:
            await channel.send(
                f"{member.mention} You can't say that word here! A warning has been recorded.",
                allowed_mentions=discord.AllowedMentions(users=[member], roles=False, everyone=False),
                delete_after=10,
            )
        except discord.HTTPException:
            pass

    async def enforce(self, message):
        guild, member = message.guild, message.author
        if (
            not guild
            or member.bot
            or message.webhook_id
            or not isinstance(member, discord.Member)
        ):
            return False
        cfg = self.config(guild.id)
        if not cfg.get("enabled") or message.id in self.seen or not message.content:
            return False
        channel = message.channel
        channel_ids = (
            channel.id,
            getattr(channel, "parent_id", None),
            getattr(channel, "category_id", None),
            getattr(getattr(channel, "parent", None), "category_id", None),
        )
        tier = find_match(
            cfg, message.content, [role.id for role in member.roles], channel_ids
        )
        if tier is None:
            return False
        self.seen.append(message.id)
        rule = rules(cfg, tier)
        action = rule["action"]
        reason = f"Restricted phrase matched the {tier} word filter."
        deleted = False
        outcome = "Alert only" if action == "alert" else "Bot lacks Manage Messages"
        if (
            action != "alert"
            and message.channel.permissions_for(guild.me).manage_messages
        ):
            try:
                await message.delete()
                deleted = True
                outcome = "Deleted"
            except discord.HTTPException:
                outcome = "Deletion unavailable"
        limits = self.limit.get_bucket(message)
        if deleted and action in {"warn", "timeout"} and not limits.update_rate_limit():
            try:
                current = await guild.fetch_member(member.id)
                valid = (
                    current.id != guild.owner_id
                    and current.top_role < guild.me.top_role
                    and not has_permission(current, "administrator")
                    and cfg == self.config(guild.id)
                    and tier
                    == find_match(
                        cfg,
                        message.content,
                        [role.id for role in current.roles],
                        channel_ids,
                    )
                )
                if valid and action == "warn":
                    await asyncio.to_thread(
                        add_case,
                        current.id,
                        "low",
                        reason,
                        guild.me.id,
                        guild_id=guild.id,
                        action="warn",
                    )
                    outcome = "Deleted + warning recorded"
                    await self.tell_off(message.channel, current)
                    try:
                        await asyncio.wait_for(
                            current.send(
                                f"You received a warning in {guild.name}. {reason}",
                                allowed_mentions=discord.AllowedMentions.none(),
                            ),
                            timeout=4,
                        )
                    except (discord.HTTPException, TimeoutError):
                        pass
                elif (
                    valid
                    and guild.me.guild_permissions.moderate_members
                    and not current.is_timed_out()
                ):
                    intent = await asyncio.to_thread(
                        prepare_intent,
                        RUNTIME,
                        guild_id=guild.id,
                        member=current.id,
                        moderator=guild.me.id,
                        severity="low",
                        action="mute",
                        reason=reason,
                        counters=("mutes",),
                    )
                    try:
                        await current.timeout(
                            discord.utils.utcnow() + timedelta(seconds=rule["seconds"]),
                            reason=reason
                            + (f" [Actualic:{intent.stem}]" if intent else ""),
                        )
                    except (discord.Forbidden, discord.NotFound):
                        await asyncio.to_thread(abandon_intent, intent)
                        raise
                    await asyncio.to_thread(confirm_intent, intent)
                    outcome = "Deleted + timed out"
                    from security.action_notices import post

                    await post(message.channel, current.id, "timeout", "Blocked word")
            except (discord.HTTPException, OSError, sqlite3.Error, RuntimeError):
                log.warning("Word filter action needs review.")
                outcome = "Deleted + moderation needs review"
        self.recent.append(
            (
                guild.id,
                tier,
                outcome,
                member.id,
                int(discord.utils.utcnow().timestamp()),
            )
        )
        try:
            await self.bot.protection.alert(
                guild,
                "Word filter violation",
                f"{tier.title()} · {outcome} · <#{channel.id}>",
                key=("word-filter", member.id),
                incident_context={"target": member.id},
            )
        except (discord.HTTPException, OSError, sqlite3.Error, RuntimeError):
            log.warning("Word filter alert unavailable.")
        return deleted

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.content != after.content:
            await self.enforce(after)
