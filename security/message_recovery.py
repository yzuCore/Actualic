"""Author-controlled text snapshots for explicitly enabled recovery channels."""

import asyncio
import logging
import io
import sqlite3
from threading import Event
from uuid import uuid4
from weakref import WeakValueDictionary
from time import time

import discord
from discord.ext import commands, tasks
from discord import app_commands

from core import metrics
from core.command_input import CategoryReference, TextChannelReference
from core.command_ui import UsageError, card, safe
from core.permissions import confirm_permission, has_permission
from security.recovery_store import (
    CHANNEL_LIMIT,
    RECOVERY_CHOICES,
    GUILD_MESSAGE_LIMIT,
    GUILD_BYTE_LIMIT,
    finish_capture_io,
    recovery_retention,
    retention_text,
    configure,
    scope_policy,
    consent,
    remember,
    read_saved,
    confirm_channel_loss,
    recovery_status,
    scope_status,
    forget,
    expire,
    recording_details,
    seal_saved,
)
from security.recovery_views import RecoveryStatusView

log = logging.getLogger(__name__)


class MessageRecovery(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.root = root
        self.guild_guards = WeakValueDictionary()
        self.automatic_pending = {}
        self.epoch = uuid4().hex
        self.menu_limits = commands.CooldownMapping.from_cooldown(
            3, 15, lambda interaction: interaction.user.id
        )
        self.save_menu = app_commands.ContextMenu(
            name="Save for channel recovery", callback=self.save_message_menu
        )

    def guild_guard(self, guild_id):
        lock = self.guild_guards.get(guild_id)
        if lock is None:
            lock = self.guild_guards[guild_id] = asyncio.Lock()
        return lock

    async def cog_load(self):
        self.bot.tree.add_command(self.save_menu)
        try:
            if changed := await asyncio.to_thread(seal_saved, self.root):
                log.info("Encrypted %s message-recovery copies from an earlier release.", changed)
        except (sqlite3.Error, OSError):
            log.warning("Earlier message-recovery copies couldn't be encrypted.")
        self.prune.start()

    async def set_backup(self, guild_id, author_id, allowed):
        """Keep a member out of the server's chat backup, or let them back in. Returns copies deleted there."""
        backup = getattr(self.bot, "get_cog", lambda _: None)("ChatBackup")
        return await backup.opt_out(guild_id, author_id, not allowed) if backup else 0

    async def erase_member(self, guild_id, author_id):
        async with self.guild_guard(guild_id):
            await asyncio.to_thread(forget, self.root, guild_id, author=author_id)

    async def set_auto(self, guild_id, author_id, on):
        """Turn automatic saving on or off for one member.

        Off erases their copies, here and in chat backup. On leaves an earlier chat backup opt-out alone:
        agreeing to keep your own copies isn't agreeing to the server keeping some.
        """
        async with self.guild_guard(guild_id):
            await asyncio.to_thread(consent, self.root, guild_id, author_id, on, int(time()))
        if not on:
            await self.set_backup(guild_id, author_id, False)

    async def cog_unload(self):
        self.prune.cancel()
        self.bot.tree.remove_command(
            self.save_menu.name, type=discord.AppCommandType.message
        )

    @tasks.loop(minutes=15)
    async def prune(self):
        try:
            await asyncio.to_thread(expire, self.root, int(time()), self.epoch)
        except (sqlite3.Error, OSError):
            metrics.event("message_recovery_error")
            log.warning("Message-recovery retention sweep failed.")
        else:
            metrics.event("message_recovery_success")

    @commands.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def recovermessages(self, ctx):
        """Save your own selected messages for private recovery after a channel is restored."""
        await self.show_status(ctx)

    @recovermessages.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def configure(self, ctx, channel: TextChannelReference, days: str):
        """Set channel retention, forever, inherit or exclude."""
        days = recovery_retention(days, inherit=True)
        if days not in {-1, 0} and channel.is_nsfw():
            raise UsageError("Choose a text channel that isn't age-restricted.")
        await confirm_permission(ctx.guild, ctx.author.id, "administrator",
                                 UsageError("You need Administrator to change saved message settings."))
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                configure, self.root, ctx.guild.id, channel.id, days
            )
        await ctx.send(
            "Channel now inherits its recovery policy."
            if days == -1
            else (
                "Channel retention updated."
                if days
                else "Channel excluded and saved copies cleared."
            )
        )

    @recovermessages.command(name="availability")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def set_availability(self, ctx, mode: str):
        """Keep recovery available indefinitely, or pause new saves."""
        mode = mode.casefold()
        if mode not in {"on", "off", "indefinite"}:
            raise UsageError("Choose on, off, or indefinite.")
        await self.change_availability(ctx.guild, await ctx.guild.fetch_member(ctx.author.id), mode != "off")
        await ctx.send(
            "Recovery stays available until turned off."
            if mode != "off"
            else "New saves are paused. Existing copies still expire on schedule."
        )

    async def change_availability(self, guild, actor, enabled):
        if not has_permission(actor, "administrator"):
            raise UsageError("You need Administrator to do that.")
        async with self.guild_guard(guild.id):
            await asyncio.to_thread(scope_policy, self.root, guild.id, -1, int(enabled))

    @recovermessages.command(name="server")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def server_policy(self, ctx, days: str):
        """Set default retention for eligible channels. Zero disables inheritance."""
        await self.set_scope(ctx, 0, days)

    @recovermessages.command(name="category")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def category_policy(self, ctx, category: CategoryReference, days: str):
        """Override a category. Zero excludes it. Use -1 to inherit."""
        await self.set_scope(ctx, category.id, days)

    async def set_scope(self, ctx, scope, days):
        days = recovery_retention(days, inherit=scope != 0)
        await confirm_permission(ctx.guild, ctx.author.id, "administrator",
                                 UsageError("You need Administrator to do that."))
        async with self.guild_guard(ctx.guild.id):
            await asyncio.to_thread(
                scope_policy,
                self.root,
                ctx.guild.id,
                scope,
                None if days == -1 else days,
            )
        await ctx.send("✅ Recovery policy updated.")

    @recovermessages.command(name="auto")
    @commands.guild_only()
    async def automatic(self, ctx, mode: str):
        """Opt in to automatic saving of your own future text in eligible channels."""
        mode = mode.casefold()
        if mode not in {"on", "off"}:
            raise UsageError(
                "Type `on` to save your messages, or `off` to stop and delete your saved copies."
            )
        if mode == "on" and not self.bot.intents.message_content:
            raise UsageError(
                "This copy of Actualic isn't allowed to read messages, so it can't save them automatically."
            )
        await self.set_auto(ctx.guild.id, ctx.author.id, mode == "on")
        await ctx.send(
            "Your future messages can be saved in eligible channels in this server. Turn it off to erase your copies here. "
            "This doesn't change your chat backup choice."
            if mode == "on"
            else "Automatic saving is off, and your copies in this server were erased, including any in its chat backup."
        )

    @commands.Cog.listener()
    async def on_message(self, message):
        channel, guild = message.channel, message.guild
        if (
            not self.bot.intents.message_content
            or not guild
            or message.author.bot
            or message.webhook_id
            or not isinstance(channel, discord.TextChannel)
        ):
            return
        if (
            channel.is_nsfw()
            or not message.content.strip()
            or self.bot.protection.recovery.mode(guild) == "off"
        ):
            return
        if guild.me is None:
            return
        actualic = channel.permissions_for(guild.me)
        if not actualic.view_channel or not actualic.read_message_history:
            return
        key = (guild.id, channel.id, message.id)
        if key in self.automatic_pending or len(self.automatic_pending) >= 16:
            metrics.event("message_capture_busy")
            return
        epoch = self.epoch
        invalidated = self.automatic_pending[key] = Event()
        try:
            prefixes = await self.bot.get_prefix(message)
            if message.content.startswith(
                prefixes if isinstance(prefixes, str) else tuple(prefixes)
            ):
                return
            async with self.guild_guard(guild.id):
                if (
                    invalidated.is_set()
                    or epoch != self.epoch
                    or self.bot.protection.recovery.mode(guild) == "off"
                    or guild.me is None
                    or not channel.permissions_for(guild.me).view_channel
                    or not channel.permissions_for(guild.me).read_message_history
                ):
                    return
                interrupted = await finish_capture_io(asyncio.to_thread(
                    remember,
                    self.root,
                    guild.id,
                    channel.id,
                    message.id,
                    message.author.id,
                    message.content,
                    int(message.created_at.timestamp()),
                    epoch,
                    category=channel.category_id,
                    automatic=True,
                    invalidated=invalidated,
                ), invalidated)
                if invalidated.is_set():
                    interrupted |= await finish_capture_io(
                        asyncio.to_thread(forget, self.root, guild.id, channel.id, (message.id,)), invalidated
                    )
                if interrupted:
                    raise asyncio.CancelledError
        except (sqlite3.Error, OSError):
            log.warning("Automatic recovery capture failed.")
        finally:
            self.automatic_pending.pop(key, None)

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(3, 15, commands.BucketType.member)
    async def save(self, ctx):
        channel = ctx.channel
        ref = ctx.message.reference
        if (
            not isinstance(channel, discord.TextChannel)
            or channel.is_nsfw()
            or not ref
            or ref.channel_id != channel.id
            or not ref.message_id
        ):
            raise UsageError("Reply to one of your own messages in this text channel.")
        await self.save_personal(channel, ctx.guild, ctx.author.id, ref.message_id)
        await ctx.send("✅ Saved your message privately for channel recovery.")

    async def save_message_menu(
        self, interaction: discord.Interaction, message: discord.Message
    ):
        await interaction.response.defer(ephemeral=True, thinking=True)
        if (
            not interaction.guild
            or not isinstance(message.channel, discord.TextChannel)
            or message.channel.is_nsfw()
        ):
            await interaction.followup.send(
                "Choose a message with text, in a channel that saved messages cover.", ephemeral=True
            )
            return
        if (
            message.guild != interaction.guild
            or message.author.id != interaction.user.id
        ):
            await interaction.followup.send(
                "You can save only your own messages.", ephemeral=True
            )
            return
        member = interaction.guild.get_member(interaction.user.id)
        if (
            member is None
            or not message.channel.permissions_for(member).read_message_history
        ):
            await interaction.followup.send(
                "You need access to that message.", ephemeral=True
            )
            return
        if self.bot.feature_state.data.get("maintenance"):
            await interaction.followup.send(
                "Actualic is undergoing maintenance.", ephemeral=True
            )
            return
        cooldown = self.menu_limits.get_bucket(interaction)
        if cooldown.update_rate_limit():
            await interaction.followup.send(
                "Try again in a few seconds.", ephemeral=True
            )
            return
        try:
            await self.save_personal(
                message.channel, interaction.guild, interaction.user.id, message.id
            )
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
        except (sqlite3.Error, OSError):
            await interaction.followup.send(
                "Saved messages can't be opened right now. Try again in a few minutes.", ephemeral=True
            )
        else:
            await interaction.followup.send(
                "Saved your message privately for channel recovery.", ephemeral=True
            )

    async def save_personal(self, channel, guild, author_id, message_id):
        async with self.guild_guard(guild.id):
            epoch = self.epoch
            try:
                original = await channel.fetch_message(message_id)
            except (discord.NotFound, discord.Forbidden):
                raise UsageError("That message is no longer accessible.") from None
            if (
                original.author.id != author_id
                or not original.content.strip()
                or original.webhook_id
            ):
                raise UsageError(
                    "Choose your own message with text. Attachments and embeds aren’t saved."
                )
            if self.bot.protection.recovery.mode(guild) == "off":
                raise UsageError("Channel recovery is disabled here.")
            saved = await asyncio.to_thread(
                remember,
                self.root,
                guild.id,
                channel.id,
                original.id,
                author_id,
                original.content,
                int(time()),
                epoch,
                category=channel.category_id,
            )
        if not saved:
            raise UsageError(
                "That wasn't saved. Saved messages don't cover this channel, or there's no space left."
            )

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.member)
    async def status(self, ctx):
        """Review your recoverable copies and, for administrators, channel settings."""
        await self.show_status(ctx)

    def recording_block(self, guild, channel, days):
        if self.bot.protection.recovery.mode(guild) == "off":
            return "Channel recovery is off. Turn on reviewed recovery from the Protection panel."
        if not self.bot.intents.message_content:
            return "Discord Message Content access is off. Members can still try saving their own messages manually."
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            return "Automatic capture needs a non-age-restricted text channel."
        if not days:
            return "This channel is excluded or its inherited policy is off."
        if guild.me is None:
            return "Actualic’s channel access is unavailable."
        permissions = channel.permissions_for(guild.me)
        missing = [label for flag, label in (("view_channel", "View Channel"), ("read_message_history", "Read Message History"))
                   if not getattr(permissions, flag)]
        return f"Actualic needs {' and '.join(missing)} here." if missing else None

    async def show_status(self, ctx, *, personal=None, message=None):
        now = int(time())
        policies, total, size, mine = await asyncio.to_thread(
            recovery_status, self.root, ctx.guild.id, ctx.author.id, now
        )
        scopes, auto_enabled = await asyncio.to_thread(
            scope_status, self.root, ctx.guild.id, ctx.author.id
        )
        recovery = self.bot.protection.recovery
        choices = []
        admin = not personal and has_permission(ctx.author, "administrator")
        configured = dict(scopes)
        available = bool(configured.get(-1, 1))
        days, people, latest = await asyncio.to_thread(
            recording_details, self.root, ctx.guild.id, None if admin else ctx.author.id,
            now, ctx.channel.id, getattr(ctx.channel, "category_id", None),
        )
        reason = self.recording_block(ctx.guild, ctx.channel, days)
        if admin and not people:
            reason = reason or "Nobody has opted into auto-save. Members can opt in under My saved messages."
        if not admin and not auto_enabled:
            reason = reason or "Your auto-save is off. You can save individual messages or opt in."
        state = "Disabled" if not available else "Enabled but not recording" if reason else "Enabled"
        lines = [
            f"**{state}**",
            "New saves are paused for this server." if not available else
            reason or "Automatic saving is active for eligible messages in this channel.",
            f"Latest saved capture · <t:{latest}:R>" if latest else "Latest saved capture · None yet",
        ]
        backup = getattr(self.bot, "get_cog", lambda _: None)("ChatBackup")
        if backup:
            covered = backup.covered(ctx.channel) if ctx.channel else False
            lines.append("Chat backup here · " + ("On" if covered else "Off")
                         + f" · `{ctx.clean_prefix}chatbackup` shows more")
        if personal:
            lines.append(f"Your auto-save · {'On' if auto_enabled else 'Off'}")
        if admin:
            lines.append(
                f"Default retention · {retention_text(configured.get(0, 3))}\n"
                f"Server storage · {total:,}/{GUILD_MESSAGE_LIMIT:,} copies · "
                f"{size / 1048576:.2f}/{GUILD_BYTE_LIMIT / 1048576:g} MiB · {people:,} opted in\n"
                f"Up to {CHANNEL_LIMIT} per channel. Oldest copies are replaced at capacity, "
                "including copies without a time limit. Messages may be skipped while capture is busy."
            )
            for scope, days in scopes:
                if scope < 0:
                    continue
                category = ctx.guild.get_channel(scope) if scope else None
                if not scope or (
                    category is not None
                    and category.permissions_for(ctx.guild.default_role).view_channel
                ):
                    label = safe(category.name, 50) if category else "Server default"
                    if scope:
                        lines.append(f"{label} · {retention_text(days)}")
            for channel_id, days in policies:
                channel = ctx.guild.get_channel(channel_id)
                if (
                    channel is not None
                    and channel.permissions_for(ctx.guild.default_role).view_channel
                ):
                    lines.append(f"{safe(channel.name, 60)} · {retention_text(days)}")
        if admin:
            lines.append("Use the channel picker for private overrides.")
        recoverable = 0
        sources = 0
        for original, count in (mine if personal else ()):
            replacement = recovery.replacement(ctx.guild, original)
            channel = ctx.guild.get_channel(replacement) if replacement else None
            if (
                channel and recovery.mode(ctx.guild) != "off"
                and channel.permissions_for(ctx.author).read_message_history
                and channel.permissions_for(ctx.author).view_channel
            ):
                recoverable += count
                sources += 1
                if len(choices) < RECOVERY_CHOICES:
                    choices.append(
                        discord.SelectOption(
                            label=channel.name[:80],
                            value=f"{original}:{channel.id}",
                            description=f"{count} saved messages",
                        )
                    )
        if personal:
            lines.append(f"Ready to recover · {recoverable:,} saved messages")
            if sources > RECOVERY_CHOICES:
                lines.append(
                    f"Showing {RECOVERY_CHOICES} of {sources} channels. In another restored channel, "
                    f"run `{ctx.clean_prefix}recovermessages read`."
                )
        view = RecoveryStatusView(ctx, self, choices, admin=admin, personal=bool(personal),
                                  available=available, auto=auto_enabled)
        headline, *details = lines[:24] or ["Open **My saved messages** to manage your copies and consent."]
        embed = card("Your saved messages" if personal else "Saved messages",
                     headline + ("\n\n" + "\n".join(details) if details else ""))
        embed.remove_footer()
        embed.timestamp = None
        if personal:
            await personal.followup.send(embed=embed, view=view, ephemeral=True)
        elif message:
            await message.edit(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
            view.message = message
        else:
            view.message = await ctx.send(
                embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none()
            )

    @recovermessages.command()
    @commands.guild_only()
    @commands.cooldown(2, 30, commands.BucketType.member)
    async def read(self, ctx, old_channel_id: str = None):
        """Send your latest saved text from a restored channel by DM."""
        if old_channel_id is None:
            recovery = self.bot.protection.recovery
            sources = [
                key
                for key, case in recovery.records(ctx.guild).items()
                if case.get("state") == "restored"
                and recovery.replacement(ctx.guild, int(key)) == ctx.channel.id
            ]
            if len(sources) != 1:
                raise UsageError(
                    "Run this in the restored channel, or add the old channel's ID from `?recovermessages status`."
                )
            old_channel_id = sources[0]
        if (
            not old_channel_id.isascii()
            or not old_channel_id.isdecimal()
            or len(old_channel_id) > 20
        ):
            raise UsageError("Use the deleted channel's ID. `?recovermessages status` shows it.")
        if not 0 < int(old_channel_id) < 2**63:
            raise UsageError("That isn't a channel ID. `?recovermessages status` shows the ones you can use.")
        recovery = self.bot.protection.recovery
        case = recovery.records(ctx.guild).get(
            str(int(old_channel_id)), {}
        )
        if case.get("state") != "restored" or recovery.replacement(ctx.guild, int(old_channel_id)) != ctx.channel.id:
            raise UsageError(
                "Run this in the channel that was restored."
            )
        member = await ctx.guild.fetch_member(ctx.author.id)
        channel = await ctx.guild.fetch_channel(ctx.channel.id)
        if not isinstance(channel, discord.TextChannel) or channel.is_nsfw():
            raise UsageError(
                "Saved messages only work in text channels that aren't age-restricted."
            )
        permissions = channel.permissions_for(member)
        if not permissions.view_channel or not permissions.read_message_history:
            raise UsageError(
                "You need access to the restored channel and its message history."
            )
        async with self.guild_guard(ctx.guild.id):
            case = recovery.records(ctx.guild).get(
                str(int(old_channel_id)), {}
            )
            if (
                case.get("state") != "restored"
                or recovery.replacement(ctx.guild, int(old_channel_id)) != channel.id
                or self.bot.protection.recovery.mode(ctx.guild) == "off"
            ):
                raise UsageError(
                    "Channel recovery is turned off, or this channel is no longer on its list."
                )
            rows = await asyncio.to_thread(
                read_saved,
                self.root,
                ctx.guild.id,
                int(old_channel_id),
                ctx.author.id,
                int(time()),
            )
            if not rows:
                await ctx.send("You have no unexpired copies for this channel.")
                return
            text = "\n\n".join(content for (content,) in reversed(rows))
            try:
                await asyncio.wait_for(
                    ctx.author.send(
                        "Your saved messages from the restored channel.",
                        file=discord.File(
                            io.BytesIO(text.encode("utf-8")),
                            filename="actualic-recovered-messages.txt",
                        ),
                        allowed_mentions=discord.AllowedMentions.none(),
                    ),
                    timeout=5,
                )
            except (discord.Forbidden, TimeoutError):
                raise UsageError("I couldn’t send your saved copies by DM.") from None
        await ctx.send("📬 Sent your saved copies by DM.")

    @recovermessages.command()
    @commands.guild_only()
    async def forget(self, ctx):
        """Delete your saved message copies from this server."""
        await self.erase_member(ctx.guild.id, ctx.author.id)
        await self.set_backup(ctx.guild.id, ctx.author.id, False)
        await ctx.send("✅ Your messages won't be saved here, and your copies in this server were erased.")

    async def discard(self, guild, channel, messages):
        if guild is not None:
            messages = tuple(messages)
            for message in messages:
                pending = self.automatic_pending.get((guild, channel, message))
                if pending is not None:
                    pending.set()
            async with self.guild_guard(guild):
                await asyncio.to_thread(forget, self.root, guild, channel, messages)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self.discard(payload.guild_id, payload.channel_id, (payload.message_id,))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self.discard(payload.guild_id, payload.channel_id, payload.message_ids)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if "content" in payload.data:
            await self.discard(
                payload.guild_id, payload.channel_id, (payload.message_id,)
            )

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.epoch = uuid4().hex
        for pending in self.automatic_pending.values():
            pending.set()

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        epoch = self.epoch
        if isinstance(channel, discord.TextChannel):
            for (guild_id, channel_id, _), pending in self.automatic_pending.items():
                if (guild_id, channel_id) == (channel.guild.id, channel.id):
                    pending.set()
            async with self.guild_guard(channel.guild.id):
                await asyncio.to_thread(
                    confirm_channel_loss, self.root, channel.guild.id, channel.id, epoch
                )

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for (guild_id, _, _), pending in self.automatic_pending.items():
            if guild_id == guild.id:
                pending.set()
        async with self.guild_guard(guild.id):
            await asyncio.to_thread(forget, self.root, guild.id)
