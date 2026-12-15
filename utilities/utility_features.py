from core import application_emojis as icons, theme
from core.theme import WARNING
import asyncio
from contextlib import suppress
import random
import re
import time
import sqlite3
from types import SimpleNamespace
from weakref import WeakValueDictionary
from datetime import datetime, timezone
import discord
from discord.ext import commands, tasks
from discord.ui import Button
from core.command_input import MemberReference, RoleReference, TextChannelReference, duration_seconds
from core.command_ui import OwnedView, PagesView, RestrictedView, card, field, safe
from core.permissions import has_permission
from database.configuration import Configuration
from database.storage import load_json, save_json, update_record
from management.maintenance import LABELS as MAINTENANCE_LABELS


MAINTENANCE_TEXT = {
    "update": "Actualic is updating and will be back in a minute or two.",
    "work": "Actualic is being worked on, so commands are paused for now. Try again in a little while.",
}


def maintenance_notice(reason=None):
    return discord.Embed(
        title=icons.replace_leading("⚠️ Maintenance mode", limit=256),
        description=MAINTENANCE_TEXT.get(
            reason, "Actualic is undergoing maintenance. Please try again later."
        ),
        color=WARNING,
    )


class FeatureState:
    def __init__(self, root):
        self.path = root / "feature_state.json"
        self.data = load_json(self.path)
        self.guard = asyncio.Lock()
        self.started = time.monotonic()

    @property
    def maintenance_reason(self):
        if not self.data.get("maintenance"):
            return None
        return self.data.get("maintenance_reason") or "manual"

    async def maintenance_check(self, ctx):
        if not self.data.get("maintenance"):
            return True
        if ctx.command.name in ("panel", "maintenance") and await ctx.bot.is_owner(
            ctx.author
        ):
            return True
        await ctx.send(embed=maintenance_notice(self.maintenance_reason))
        return False

    async def set_maintenance(self, enabled=None, reason="manual", only_if=None):
        """Switch maintenance and record why. With only_if, change nothing unless it is on for that reason."""
        async with self.guard:
            if only_if is not None and self.maintenance_reason != only_if:
                return bool(self.data.get("maintenance"))

            def change(current):
                return not bool(current) if enabled is None else enabled

            def save():
                value = update_record(self.path, "maintenance", change)
                why = update_record(
                    self.path, "maintenance_reason", lambda _: reason if value else None
                )
                return value, why

            def committed(result):
                value, why = result
                self.data = dict(self.data, maintenance=value)
                if why is None:
                    self.data.pop("maintenance_reason", None)
                else:
                    self.data["maintenance_reason"] = why
                return value

            work = asyncio.create_task(asyncio.to_thread(save))
            try:
                return committed(await asyncio.shield(work))
            except asyncio.CancelledError:
                committed(await work)
                raise

    async def channel_lock(self, ctx, channel, *, unlock=False):
        if (
            ctx.guild is None
            or not isinstance(channel, discord.TextChannel)
            or channel.guild.id != ctx.guild.id
        ):
            raise commands.BadArgument("Choose a text channel in this server.")
        async with self.guard:
            if isinstance(ctx.guild, discord.Guild):
                channel = await ctx.guild.fetch_channel(channel.id)
                if not isinstance(channel, discord.TextChannel):
                    raise commands.BadArgument("Choose a text channel in this server.")
            actor = ctx.guild.get_member(ctx.author.id)
            if actor is None:
                raise commands.CheckFailure("The requester is no longer in the server.")
            for actor, bot_actor in ((actor, False), (ctx.guild.me, True)):
                permissions = channel.permissions_for(actor)
                missing = [
                    p
                    for p in ("view_channel", "manage_channels", "manage_roles")
                    if not getattr(permissions, p)
                ]
                if missing:
                    error = (
                        commands.BotMissingPermissions
                        if bot_actor
                        else commands.MissingPermissions
                    )
                    raise error(missing)
            key = f"{ctx.guild.id}:{channel.id}"
            locks = dict(self.data.get("locks", {}))
            saved = locks.get(key)
            overwrite = channel.overwrites_for(ctx.guild.default_role)
            if unlock:
                if saved is None:
                    return "No Actualic lock is recorded for this channel."
                previous = saved["send_messages"]
                if overwrite.send_messages not in (False, previous):
                    return "The channel permissions changed since the lock. Nothing was overwritten; ask an administrator to review them."
                already_restored = overwrite.send_messages == previous
                overwrite.send_messages = previous
                if not already_restored:
                    await channel.set_permissions(
                        ctx.guild.default_role,
                        overwrite=(
                            None
                            if overwrite.is_empty() and not saved["existed"]
                            else overwrite
                        ),
                        reason=f"Actualic unlock requested by {ctx.author.id}",
                    )
                del locks[key]
                updated = dict(self.data, locks=locks)
                await asyncio.to_thread(save_json, self.path, updated)
                self.data = updated
                return "The saved @everyone Send Messages setting has been restored."
            if saved is not None:
                if overwrite.send_messages is False:
                    return f"This channel already has a recorded lock. Use {ctx.clean_prefix}unlock to restore it."
                if overwrite.send_messages != saved["send_messages"]:
                    return "Channel permissions changed since the lock attempt. Ask an administrator to review them."
            if overwrite.send_messages is False:
                return "@everyone is already denied Send Messages here; no setting was changed."
            # Do not remove the bot's ability to accept an unlock command.
            bot_overwrite = channel.overwrites_for(ctx.guild.me)
            explicit_allow = bot_overwrite.send_messages is True or (
                bot_overwrite.send_messages is None
                and any(
                    channel.overwrites_for(role).send_messages is True
                    for role in ctx.guild.me.roles
                    if role != ctx.guild.default_role
                )
            )
            if (
                not channel.permissions_for(ctx.guild.me).administrator
                and not explicit_allow
            ):
                return "Give the bot an explicit Send Messages allow in this channel before locking it, so it can receive an unlock command."
            if saved is None:
                locks[key] = {
                    "send_messages": overwrite.send_messages,
                    "existed": ctx.guild.default_role in channel.overwrites,
                }
            updated = dict(self.data, locks=locks)
            # Save before the API call so a restart/network failure cannot lose restoration data.
            await asyncio.to_thread(save_json, self.path, updated)
            self.data = updated
            overwrite.send_messages = False
            try:
                await channel.set_permissions(
                    ctx.guild.default_role,
                    overwrite=overwrite,
                    reason=f"Actualic lock requested by {ctx.author.id}",
                )
            except discord.HTTPException as error:
                if saved is None and error.status in {400, 401, 403, 404}:
                    del locks[key]
                    updated = dict(self.data, locks=locks)
                    await asyncio.to_thread(save_json, self.path, updated)
                    self.data = updated
                raise
            return f"@everyone can no longer send messages here. Administrators and roles with explicit overrides may still speak. Use {ctx.clean_prefix}unlock to restore the previous setting."


TIMESTAMP_STYLES = (("F", "Full"), ("D", "Date"), ("t", "Time"), ("f", "Date and time"), ("R", "Relative"))


def timestamp_card(moment):
    """The moment as readers see it, then each format ready to copy."""
    embed = card("Discord timestamp", "### " + discord.utils.format_dt(moment, "F") + "\n"
                 + discord.utils.format_dt(moment, "R"))
    field(embed, "Copy a format", "\n".join(
        f"`{discord.utils.format_dt(moment, style)}` {label}" for style, label in TIMESTAMP_STYLES
    ), inline=False)
    embed.set_footer(text="Everyone sees these in their own time zone")
    return embed


def uptime_card(seconds, now):
    days, rest = divmod(max(0, seconds), 86400)
    hours, rest = divmod(rest, 3600)
    minutes, rest = divmod(rest, 60)
    parts = [f"{days}d"] * bool(days) + [f"{hours}h"] * bool(days or hours) + [f"{minutes}m"]
    if not (days or hours):
        parts.append(f"{rest}s")
    return card("Bot uptime", f"## {' '.join(parts)}\n-# Online since <t:{now - seconds}:f>")


def lock_card(channel, result, prefix, *, unlock=False):
    """channel_lock returns a sentence; only these two mean the change was made."""
    where = getattr(channel, "mention", "This channel")
    if result.startswith("@everyone can no longer send messages"):
        embed = card(icons.prefix("mod_lock", "Channel locked", limit=256),
                     f"{where} is read-only for @everyone.\n"
                     "-# Administrators and roles with their own Send Messages allow can still talk.",
                     colour=theme.SUCCESS)
        embed.set_footer(text=f"{prefix}unlock restores the previous setting")
        return embed
    if result.startswith("The saved @everyone Send Messages setting has been restored"):
        return card(icons.prefix("mod_unlock", "Channel unlocked", limit=256),
                    f"{where} is back to how it was before the lock.", colour=theme.SUCCESS)
    return card(icons.prefix("mod_unlock" if unlock else "mod_lock",
                             "Unlock not changed" if unlock else "Lock not changed", limit=256),
                result, colour=WARNING)


class PollView(discord.ui.View):
    def __init__(self, ctx, question, options, *, duration=600, record=None):
        super().__init__(timeout=None)
        self.ctx, self.question, self.options = ctx, question, options
        self.record = record
        self.votes = dict((record or {}).get("votes", {}))
        self.message = None
        self.closed = False
        self.guard = asyncio.Lock()
        self.deadline = (record or {}).get("deadline", int(time.time()) + duration)
        for index in range(len(options)):
            button = discord.ui.Button(
                label=str(index + 1), style=discord.ButtonStyle.primary,
                custom_id=f"actualic:poll:vote:{index}",
            )

            async def vote(interaction, choice=index):
                if interaction.user.bot:
                    await interaction.response.send_message("Bots cannot vote.", ephemeral=True)
                    return
                async with self.guard:
                    if self.closed or time.time() >= self.deadline:
                        await interaction.response.send_message("This poll has closed.", ephemeral=True)
                        return
                    voter = str(interaction.user.id) if self.record is not None else interaction.user.id
                    if voter not in self.votes and len(self.votes) >= 5000:
                        await interaction.response.send_message("This poll has reached 5,000 voters.", ephemeral=True)
                        return
                    if self.record is not None:
                        await interaction.response.defer()
                    votes = dict(self.votes)
                    votes[voter] = choice
                    await self.persist(votes=votes)
                    self.votes = votes
                    if self.record is not None:
                        await interaction.edit_original_response(embed=self.embed(), view=self)
                    else:
                        await interaction.response.edit_message(embed=self.embed(), view=self)

            button.callback = vote
            self.add_item(button)
        close = discord.ui.Button(
            label="Close poll", style=discord.ButtonStyle.secondary,
            custom_id="actualic:poll:close",
        )
        close.callback = self.close_poll
        self.add_item(close)

    async def persist(self, *, votes):
        if self.record is None:
            return
        updated = dict(self.record, votes=votes)
        await asyncio.to_thread(self.ctx.poll_state.put, self.record["message"], updated)
        self.record = updated

    def embed(self):
        voters = len(self.votes)
        end = "Voting closed" if self.closed else f"Closes <t:{self.deadline}:R>"
        lines = [f"-# {end} · {voters:,} voter{'s' if voters != 1 else ''}"]
        for i, option in enumerate(self.options):
            count = sum(v == i for v in self.votes.values())
            fraction = count / voters if voters else 0
            filled = round(fraction * 8)
            bar = "▰" * filled + "▱" * (8 - filled)
            lines.append(f"`{i+1}` **{safe(option, 150)}**\n`{bar}`  {count:,} · {fraction:.0%}")
        return card(safe(self.question, 256), "\n\n".join(lines),
                    colour=theme.NEUTRAL if self.closed else theme.COMMUNITY)

    def disable(self):
        self.closed = True
        for child in self.children:
            child.disabled = True

    async def close_poll(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the poll creator can close it.", ephemeral=True)
            return
        async with self.guard:
            if self.record is not None:
                await interaction.response.defer()
                if self.message is None:
                    self.message = interaction.message
                await self.finish()
            else:
                self.disable()
                await interaction.response.edit_message(embed=self.embed(), view=self)
                self.stop()

    async def finish(self):
        self.disable()
        if self.message is not None:
            try:
                await self.message.edit(embed=self.embed(), view=self)
            except discord.NotFound:
                pass
        if self.record is not None:
            await asyncio.to_thread(self.ctx.poll_state.remove, self.record["message"])
            self.ctx.poll_views.pop(self.record["message"], None)
        self.stop()

    async def on_timeout(self):
        async with self.guard:
            try:
                await self.finish()
            except discord.HTTPException:
                if self.record is None:
                    self.stop()


@commands.command(hidden=True)
@commands.is_owner()
async def panel(ctx):
    import psutil

    from management.console import recent_logs

    from management import operations

    bot = ctx.bot

    def health():
        try:
            resources = operations.stats().get("CPU / RAM", "Unavailable")
        except (OSError, psutil.Error):
            resources = "Unavailable"
        try:
            audio_status = "Running" if operations.audio_node.process() else "Stopped"
        except (OSError, psutil.Error):
            audio_status = "Unavailable"
        return resources, audio_status, len(recent_logs("errors"))

    resources, audio_status, recent_errors = await asyncio.to_thread(health)
    embed = discord.Embed(title=icons.prefix("reply_info", "Actualic owner panel"), color=theme.ACCENT)
    embed.add_field(
        name="Services",
        value=(
            f"Discord: {'Connected' if bot.is_ready() else 'Connecting'}\n"
            f"Lavalink process: {audio_status}\n"
            f"Dashboard listener: {'Running' if getattr(bot, 'dashboard_runner', None) else 'Inactive'}"
        ),
        inline=False,
    )
    embed.add_field(name="Resources", value=resources)
    embed.add_field(
        name="Recent errors",
        value=f"**{recent_errors}{'+' if recent_errors == 18 else ''}** · Control Centre → Logs",
    )
    embed.add_field(
        name="Connected servers",
        value=f"{len(bot.guilds)} · Use Servers to browse IDs and member counts.",
        inline=False,
    )
    embed.add_field(name="Maintenance", value="Disabled")  # filled in by refresh_maintenance

    servers_button = Button(label="Servers", style=discord.ButtonStyle.secondary)

    async def servers_callback(interaction):
        pages = []
        guilds = sorted(bot.guilds, key=lambda guild: guild.name.casefold())
        for offset in range(0, len(guilds), 12):
            lines = [
                f"{safe(guild.name, 70)} · `{guild.id}` · {guild.member_count if guild.member_count is not None else 'Unknown'} members"
                for guild in guilds[offset : offset + 12]
            ]
            pages.append(card("Connected servers", "\n".join(lines)))
        if not pages:
            await interaction.response.send_message(
                "Actualic has no connected servers.", ephemeral=True
            )
            return
        pager = PagesView(ctx, pages)
        await interaction.response.send_message(
            embed=pager.embed(), view=pager, ephemeral=True
        )

    servers_button.callback = servers_callback

    announce_button = Button(label="Announce", style=discord.ButtonStyle.primary)
    maintenance_button = Button(
        label="Maintenance", style=discord.ButtonStyle.secondary
    )
    cancel_button = Button(label="Cancel", style=discord.ButtonStyle.red)

    async def announce_callback(interaction):
        await interaction.response.send_message(
            "Please enter the announcement message:", ephemeral=True
        )

        def msg_check(m):
            return m.author == ctx.author and m.channel == interaction.channel

        try:
            msg = await bot.wait_for("message", timeout=60.0, check=msg_check)
            if not 1 <= len(msg.content.strip()) <= 4096:
                await interaction.followup.send(
                    "Enter between 1 and 4,096 characters.", ephemeral=True
                )
                return
            announcement_embed = discord.Embed(
                title="Staff announcement", description=msg.content, color=theme.ACCENT
            )
            guilds = list(bot.guilds)
            delivered = 0
            for guild in guilds:
                channel = guild.text_channels[0] if guild.text_channels else None
                if channel is None:
                    continue
                try:
                    await channel.send(
                        embed=announcement_embed,
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                    delivered += 1
                except discord.HTTPException:
                    continue
            await interaction.followup.send(
                f"Delivered to {delivered} of {len(guilds)} servers.", ephemeral=True
            )
        except asyncio.TimeoutError:
            await interaction.followup.send(
                "Timed out waiting for the announcement message.", ephemeral=True
            )

    maintenance_panel_lock = asyncio.Lock()
    refresh_button = Button(label="Refresh status", style=discord.ButtonStyle.secondary)

    def refresh_maintenance():
        for index, item in enumerate(embed.fields):
            if item.name == "Maintenance":
                stamp = int(discord.utils.utcnow().timestamp())
                reason = bot.feature_state.maintenance_reason
                state = f"Enabled · {MAINTENANCE_LABELS.get(reason, 'reason unavailable')}" if reason else "Disabled"
                embed.set_field_at(
                    index,
                    name=item.name,
                    value=f"{state} · checked <t:{stamp}:R>",
                    inline=item.inline,
                )
                break

    async def refresh_callback(interaction):
        await interaction.response.defer()
        async with maintenance_panel_lock:
            refresh_maintenance()
            await interaction.edit_original_response(embed=embed)

    refresh_button.callback = refresh_callback
    refresh_maintenance()

    async def maintenance_callback(interaction):
        await interaction.response.defer(ephemeral=True)
        async with maintenance_panel_lock:
            try:
                enabled = await bot.feature_state.set_maintenance()
            except OSError, RuntimeError:
                await interaction.followup.send(
                    "Could not save maintenance mode; no change was applied.",
                    ephemeral=True,
                )
                return
            refresh_maintenance()
            with suppress(discord.HTTPException):
                await interaction.message.edit(embed=embed)
        await interaction.followup.send(
            (
                "Maintenance enabled. Commands are paused across servers."
                if enabled
                else "Maintenance disabled. Commands are available."
            ),
            ephemeral=True,
        )

    async def cancel_callback(interaction):
        view.stop()
        await interaction.response.edit_message(view=None)

    announce_button.callback = announce_callback
    maintenance_button.callback = maintenance_callback
    cancel_button.callback = cancel_callback

    view = RestrictedView(ctx, owner_only=True)
    view.add_item(announce_button)
    view.add_item(maintenance_button)
    view.add_item(refresh_button)
    view.add_item(servers_button)
    view.add_item(cancel_button)

    try:
        await ctx.author.send(embed=embed, view=view)
    except discord.Forbidden:
        await ctx.send("I couldn’t DM you. Enable DMs and try again.")


CHANNEL_RENAME_TYPES = tuple(
    kind for kind in discord.ChannelType if kind.name in
    {"text", "voice", "category", "news", "stage_voice", "forum", "media"}
)
CHANNEL_EMOJI = re.compile(
    r"<a?:[a-zA-Z0-9_]+:\d+>|[0-9#*]\ufe0f?\u20e3|"
    r"(?:[\U0001f000-\U0001faff\u2600-\u27bf\u231a\u231b\u23e9-\u23fa]"
    r"|[©®™‼⁉Ⓜ↔↕↖↗↘↙↩↪▪▫▶◀◻◼◽◾⬛⬜⭐⭕〰〽㊗㊙]\ufe0f)"
    r"[\ufe0e\ufe0f]?[\U000e0020-\U000e007f]*\u200d?"
)


def without_channel_emojis(name):
    cleaned = CHANNEL_EMOJI.sub("", name)
    return cleaned.strip(" -_|·・│–—") if cleaned != name else name


class ChannelRenamePreview(OwnedView):
    def __init__(self, ctx, plan, skipped=0):
        super().__init__(ctx)
        self.plan = plan
        self.skipped = skipped

    def embed(self):
        lines = [f"**{safe(old, 150)}** → **{safe(new, 150)}**" for _, old, new in self.plan]
        details = "\n".join(lines) or "No selected channels have a usable new name."
        if self.skipped:
            details += f"\n-# {self.skipped} skipped · No change, empty name or missing access."
        return card(icons.prefix("voice_rename", "Review channel renames"), details, colour=theme.WARNING)

    @discord.ui.button(label="Apply renames", style=discord.ButtonStyle.primary)
    async def confirm(self, interaction, button):
        if self.is_finished():
            await interaction.response.send_message("This preview has expired.", ephemeral=True)
            return
        self.stop()
        await interaction.response.defer()
        renamed = skipped = 0
        guild = interaction.guild
        for channel_id, old, new in self.plan:
            if getattr(self.ctx.bot.feature_state, "maintenance_reason", None):
                skipped += 1
                continue
            try:
                member = await guild.fetch_member(interaction.user.id)
                channel = await guild.fetch_channel(channel_id)
                if (channel.type not in CHANNEL_RENAME_TYPES or channel.name != old
                        or not channel.permissions_for(member).manage_channels
                        or not channel.permissions_for(member).view_channel
                        or not channel.permissions_for(guild.me).manage_channels):
                    skipped += 1
                    continue
                await channel.edit(name=new, reason=f"Actualic rename panel · requested by {member.id}")
                renamed += 1
            except discord.HTTPException:
                skipped += 1
        detail = f"Applied `{renamed}` of `{len(self.plan)}` proposed renames."
        if skipped:
            detail += f"\n{skipped} could not be applied. Open a fresh preview to check names and access."
        await interaction.edit_original_response(
            embed=card("Channel renames", detail, colour=theme.WARNING if skipped else theme.SUCCESS),
            view=None,
        )

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.is_finished():
            await interaction.response.send_message("This preview has already closed.", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(embed=card("Renames cancelled", "Open a new preview to try again."), view=None)


class ChannelNameModal(discord.ui.Modal, title="Rename a channel or category"):
    name_input = discord.ui.TextInput(label="New name", min_length=1, max_length=100)

    def __init__(self, panel, selection):
        super().__init__()
        self.panel = panel
        self.selection = selection

    async def on_submit(self, interaction):
        if not await self.panel.interaction_check(interaction):
            return
        await self.panel.preview(interaction, self.selection, self.name_input.value.strip())


class ChannelRenamePanel(OwnedView):
    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Choose channels or categories",
                       channel_types=CHANNEL_RENAME_TYPES, min_values=1, max_values=10)
    async def channels(self, interaction, select):
        await interaction.response.defer()

    @discord.ui.button(label="Rename one", style=discord.ButtonStyle.secondary)
    async def rename(self, interaction, button):
        if len(self.channels.values) != 1:
            await interaction.response.send_message("Select one channel or category first.", ephemeral=True)
            return
        await interaction.response.send_modal(ChannelNameModal(self, tuple(self.channels.values)))

    @discord.ui.button(label="Remove emojis", style=discord.ButtonStyle.primary)
    async def strip(self, interaction, button):
        await self.preview(interaction, tuple(self.channels.values))

    async def preview(self, interaction, selection, proposed=None):
        if self.is_finished() or not selection or proposed == "":
            await interaction.response.send_message(
                "Choose channels on an open panel and enter a name with text.", ephemeral=True,
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        member = interaction.user
        plan = []
        for item in selection:
            channel = interaction.guild.get_channel(item.id)
            if (channel is None or channel.type not in CHANNEL_RENAME_TYPES
                    or not channel.permissions_for(member).view_channel
                    or not channel.permissions_for(member).manage_channels
                    or not channel.permissions_for(interaction.guild.me).manage_channels):
                continue
            new = without_channel_emojis(channel.name) if proposed is None else proposed
            if new and new != channel.name:
                plan.append((channel.id, channel.name, new))
        view = ChannelRenamePreview(self.ctx, plan, len(selection) - len(plan))
        view.message = await interaction.followup.send(embed=view.embed(), view=view if plan else None,
                                                      ephemeral=True, wait=True)


def install_utility_commands(bot, root):
    state = FeatureState(root)
    bot.feature_state = state
    polls = Configuration(root / "active_polls.json")
    poll_views = {}
    poll_guards = WeakValueDictionary()

    @tasks.loop(seconds=30)
    async def expire_polls():
        due = sorted(
            (r for r in polls.data.values() if r["deadline"] <= time.time()),
            key=lambda r: r["deadline"],
        )
        for record in due[:20]:
            view = poll_views.get(record["message"])
            if view is None:
                continue
            try:
                async with view.guard:
                    if view.is_finished():
                        continue
                    channel = bot.get_partial_messageable(record["channel"])
                    view.message = channel.get_partial_message(record["message"])
                    await view.finish()
            except (discord.NotFound, discord.Forbidden):
                view.stop()
                poll_views.pop(record["message"], None)
                await asyncio.to_thread(polls.remove, record["message"])
            except (discord.HTTPException, OSError, sqlite3.Error):
                continue

    async def resume_polls():
        for record in polls.data.values():
            if record["message"] not in poll_views:
                context = SimpleNamespace(
                    author=SimpleNamespace(id=record["author"]), poll_state=polls,
                    poll_views=poll_views,
                )
                view = PollView(context, record["question"], record["options"], record=record)
                bot.add_view(view, message_id=record["message"])
                poll_views[record["message"]] = view
        if not expire_polls.is_running():
            expire_polls.start()

    async def remove_guild_polls(guild):
        for record in list(polls.data.values()):
            if record["guild"] == guild.id:
                view = poll_views.pop(record["message"], None)
                if view:
                    async with view.guard:
                        view.disable()
                        view.stop()
                        await asyncio.to_thread(polls.remove, record["message"])
                else:
                    await asyncio.to_thread(polls.remove, record["message"])
        await asyncio.to_thread(update_record, root / "guild_mixtape.json", guild.id, lambda _: None)

    bot.add_listener(resume_polls, "on_ready")
    bot.add_listener(remove_guild_polls, "on_guild_remove")
    bot.poll_expiry = expire_polls

    @bot.command(
        help="View this server’s creation date, membership and channel counts."
    )
    @commands.guild_only()
    async def serverinfo(ctx):
        guild = ctx.guild
        embed = card(
            icons.prefix("diag_server", safe(guild.name, 100), limit=256),
            f"On Discord since {discord.utils.format_dt(guild.created_at, 'D')}",
            colour=theme.INFORMATION,
        )
        members = guild.member_count
        member_count = f"`{members:,}` members" if members is not None else "Member count unavailable"
        field(embed, "Community", f"{member_count} · `{len(guild.roles):,}` roles", inline=False)
        field(embed, "Channels", f"`{len(guild.text_channels):,}` text · `{len(guild.voice_channels):,}` voice", inline=False)
        embed.description += f"\n-# Server ID `{guild.id}`"
        if guild.icon:
            embed.set_thumbnail(url=guild.icon.url)
        await ctx.send(embed=embed)

    @bot.command(
        aliases=["channelrename"], help="Preview a new channel name or remove emojis from several channels and categories."
    )
    @commands.guild_only()
    @commands.has_permissions(manage_channels=True)
    @commands.cooldown(2, 15, commands.BucketType.user)
    async def renamechannels(ctx):
        view = ChannelRenamePanel(ctx)
        view.message = await ctx.send(embed=card(
            icons.prefix("voice_rename", "Rename channels and categories"),
            "Select up to 10 channels or categories to remove emojis from their names. "
            "To enter a new name, select one and choose **Rename one**.\n"
            "-# Review the proposed names before applying.",
            colour=theme.INFORMATION,
        ), view=view)

    @bot.command(help="View a text channel’s topic, slowmode and creation date.")
    @commands.guild_only()
    async def channelinfo(ctx, channel: TextChannelReference = None):
        channel = channel or ctx.channel
        if (
            not isinstance(channel, discord.TextChannel)
            or not channel.permissions_for(ctx.author).view_channel
        ):
            raise commands.BadArgument("Choose an accessible text channel.")
        embed = card("Channel information", channel.mention, ctx=ctx)
        field(embed, "Channel ID", str(channel.id))
        field(embed, "Slowmode", f"{channel.slowmode_delay}s")
        field(embed, "Created", discord.utils.format_dt(channel.created_at, "D"))
        field(embed, "Topic", safe(channel.topic or "No topic set."), inline=False)
        await ctx.send(embed=embed)

    @bot.command(aliases=["perms"], help="Explain a member’s effective permissions here or in a chosen channel.")
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def permissions(ctx, member: MemberReference = None, channel: TextChannelReference = None):
        member = member or ctx.author
        channel = channel or ctx.channel
        if not channel.permissions_for(ctx.author).view_channel:
            raise commands.CheckFailure("You cannot view that channel.")
        if member.id != ctx.author.id and not has_permission(ctx.author, "manage_roles"):
            raise commands.MissingPermissions(["manage_roles"])
        flags = channel.permissions_for(member)
        if not flags.view_channel:
            text = "This member cannot view the channel. Channel actions are unavailable."
        else:
            text = "\n".join(
                f"{icons.icon('reply_success', '✓') if getattr(flags, flag) else '—'} {label}"
                for flag, label in (
                    ("send_messages", "Send messages"), ("read_message_history", "Read history"),
                    ("add_reactions", "Add reactions"), ("attach_files", "Attach files"),
                    ("embed_links", "Embed links"), ("manage_messages", "Manage messages"),
                )
            )
            if has_permission(member, "administrator"):
                text += "\n-# Administrator or server owner bypasses channel overrides."
            else:
                text += "\n-# Includes role permissions, channel overrides and active timeouts."
        embed = card("Channel permissions", f"{member.mention} in {channel.mention}\n\n{text}")
        embed.remove_footer()
        embed.timestamp = None
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @bot.command(help="View a role’s colour, position and granted permissions.")
    @commands.guild_only()
    async def roleinfo(ctx, *, role: RoleReference):
        traits = ["Integration managed" if role.managed else "Server managed",
                  "Mentionable" if role.mentionable else "Not mentionable"]
        embed = card(
            icons.prefix("reply_info", safe(role.name, 200), limit=256),
            f"{role.mention} · {' · '.join(traits)}\n-# ID `{role.id}` · Position `{role.position}` · Colour `{role.colour}`",
            colour=role.colour if role.colour.value else theme.NEUTRAL,
        )
        if role.display_icon and not isinstance(role.display_icon, str):
            embed.set_thumbnail(url=role.display_icon.url)
        permissions = [name.replace("_", " ").title() for name, value in role.permissions if value]
        if permissions:
            for start in range(0, len(permissions), 16):
                field(embed, "Granted permissions" if not start else "More permissions",
                      " · ".join(permissions[start:start + 16]), inline=False)
        else:
            embed.description += "\n\nNo permissions explicitly granted."
        await ctx.send(embed=embed)

    @bot.command(
        help="Start a poll with 2–4 choices. Put a duration before the question, e.g. ?poll 30m | Lunch? | Pasta | Pizza. Default 10m."
    )
    @commands.guild_only()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def poll(ctx, *, text: str):
        parts = [p.strip() for p in text.split("|")]
        duration = duration_seconds(parts[0], maximum=365*86400) if len(parts) >= 4 else None
        if duration is not None:
            if not 60 <= duration <= 7*86400:
                await ctx.send("Use a poll duration from 1m to 7d.")
                return
            parts.pop(0)
        else:
            duration = 600
        if (
            not 3 <= len(parts) <= 5
            or not all(parts)
            or len(parts[0]) > 300
            or any(len(p) > 80 for p in parts[1:])
            or len({p.casefold() for p in parts[1:]}) != len(parts) - 1
        ):
            await ctx.send(
                f"Use {ctx.clean_prefix}poll Question | Option A | Option B with 2–4 distinct choices. Add a duration like 30m before the question if needed."
            )
            return
        guard = poll_guards.setdefault(ctx.guild.id, asyncio.Lock())
        async with guard:
            if sum(record["guild"] == ctx.guild.id for record in polls.data.values()) >= 10:
                await ctx.send("This server already has 10 open polls.")
                return
            view = PollView(ctx, parts[0], parts[1:], duration=duration)
            view.message = await ctx.send(embed=view.embed())
            record = {
                "guild": ctx.guild.id, "channel": ctx.channel.id, "author": ctx.author.id,
                "message": view.message.id, "deadline": view.deadline,
                "question": view.question, "options": view.options, "votes": {},
            }
            view.ctx = SimpleNamespace(author=ctx.author, poll_state=polls, poll_views=poll_views)
            view.record = record
            try:
                await asyncio.to_thread(polls.put, record["message"], record)
                await view.message.edit(view=view)
            except (discord.HTTPException, OSError, sqlite3.Error):
                await asyncio.to_thread(polls.remove, record["message"])
                view.stop()
                try:
                    await view.message.edit(embed=card("Poll unavailable", "Voting could not be enabled."), view=None)
                except discord.HTTPException:
                    pass
                return
            poll_views[record["message"]] = view

    @bot.command(help="Pick between 2–10 options: ?choose pizza | pasta | burgers.")
    async def choose(ctx, *, options: str):
        choices = [p.strip() for p in options.split("|")]
        if (
            not 2 <= len(choices) <= 10
            or not all(choices)
            or any(len(p) > 200 for p in choices)
        ):
            await ctx.send(
                "Provide 2–10 choices separated by |, up to 200 characters each."
            )
            return
        choice = safe(" ".join(random.choice(choices).split()))
        embed = card("Decision made", "## " + choice)
        embed.set_footer(text=f"Picked from {len(choices)} options")
        await ctx.send(embed=embed, classic=card("Decision made", choice))

    @bot.command(
        help="Create a Discord timestamp from an ISO date/time with timezone, e.g. ?timestamp 2026-12-25T18:00+00:00."
    )
    async def timestamp(ctx, *, when: str):
        try:
            moment = datetime.fromisoformat(when)
            if moment.tzinfo is None or not 1970 <= moment.year <= 9999:
                raise ValueError()
            moment = moment.astimezone(timezone.utc)
        except ValueError, OverflowError:
            await ctx.send(
                "Type the date, then T, then the time and time zone, such as 2026-12-25T18:00+00:00 for 6 pm UK time in winter."
            )
            return
        absolute, relative = (discord.utils.format_dt(moment, style) for style in "FR")
        classic = card("Discord timestamp", absolute + "\n" + relative)
        field(classic, "Copy into Discord", f"`{absolute}`\n`{relative}`", inline=False)
        await ctx.send(embed=timestamp_card(moment), classic=classic)

    @bot.command(help="Show how long the current bot process has been running.")
    async def uptime(ctx):
        seconds = int(time.monotonic() - state.started)
        days, rest = divmod(seconds, 86400)
        hours, rest = divmod(rest, 3600)
        minutes, rest = divmod(rest, 60)
        await ctx.send(embed=uptime_card(seconds, int(time.time())),
                       classic=card("Bot uptime", f"{days}d {hours}h {minutes}m {rest}s"))

    @bot.command(
        help="Deny @everyone Send Messages in one text channel; saves the prior setting for ?unlock. Explicit role overrides still apply."
    )
    @commands.guild_only()
    async def lock(ctx, channel: TextChannelReference = None):
        target = channel or ctx.channel
        result = await state.channel_lock(ctx, target)
        await ctx.send(embed=lock_card(target, result, ctx.clean_prefix))

    @bot.command(
        help="Restore a channel’s saved @everyone Send Messages setting after ?lock."
    )
    @commands.guild_only()
    async def unlock(ctx, channel: TextChannelReference = None):
        target = channel or ctx.channel
        result = await state.channel_lock(ctx, target, unlock=True)
        await ctx.send(embed=lock_card(target, result, ctx.clean_prefix, unlock=True))

    @bot.command(
        hidden=True,
        help="Owner only: ?maintenance on, off or status. Pauses commands across servers and survives restarts.",
    )
    @commands.is_owner()
    async def maintenance(ctx, mode: str = "status"):
        if mode.lower() not in ("on", "off", "status"):
            await ctx.send(f"Use {ctx.clean_prefix}maintenance on, off or status.")
            return
        if mode.lower() != "status":
            await state.set_maintenance(mode.lower() == "on")
        await ctx.send(
            embed=card(
                "Maintenance mode",
                (
                    f"Enabled ({MAINTENANCE_LABELS[state.maintenance_reason]}) • commands are paused."
                    if state.data.get("maintenance")
                    else "Disabled • commands are available."
                ),
                ctx=ctx,
            )
        )
