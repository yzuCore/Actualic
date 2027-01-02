import asyncio
import logging
import sqlite3

import discord
from discord.ext import commands, tasks

from core.application_emojis import icon
from security.action_notices import note
from security.auto_actions import PUNISHED, punish
from security.protection_common import StateFile
from core.permissions import has_permission

log = logging.getLogger(__name__)
HONEYPOT_ACTIONS = ("softban", "ban", "kick", "timeout", "quarantine", "alert")
WARNING = (
    "DO NOT TALK IN HERE. Posting here triggers an automatic softban. "
    "You will be removed and your last five minutes of messages across this "
    "server will be deleted. You can rejoin using an invite after the ban is lifted."
)


def warning_text(record):
    from core.command_input import duration_label

    action = record.get("action", "softban")
    if action == "softban":
        return WARNING
    consequence = {
        "ban": "an automatic ban. You will be removed and your last five minutes of messages "
               "across this server will be deleted.",
        "kick": "an automatic kick. You will be removed from the server.",
        "timeout": f"an automatic timeout of {duration_label(record.get('seconds', 86400))}. "
                   "Your message will be deleted.",
        "quarantine": "automatic quarantine until staff review it. Your message will be deleted.",
        "alert": "an alert to the server's staff.",
    }[action]
    return f"DO NOT TALK IN HERE. Posting here triggers {consequence}"


def card_text(record):
    from core.command_input import duration_label

    action = record.get("action", "softban")
    result = {
        "timeout": f"a **timeout** of {duration_label(record.get('seconds', 86400))}",
        "quarantine": "**quarantine** until staff review it",
        "alert": "an **alert** to the server's staff",
    }.get(action, f"a **{action}**")
    return f"> This channel is a trap for compromised accounts.\n> Sending any message here will result in {result}."


def warning_card(record):
    sign = icon("mod_warn", "⚠️")
    parts = [discord.ui.TextDisplay(f"## {sign} DO NOT SEND MESSAGES HERE! {sign}"), discord.ui.Separator(),
             discord.ui.TextDisplay(card_text(record))]
    if record.get("action") != "alert":
        parts.append(discord.ui.TextDisplay(f"-# 🍯 Accounts caught: {record.get('caught', 0):,}"))
    return boxed(*parts)


def boxed(*parts):
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.Container(*parts))
    return view


def shows_warning(message, record):
    if message.content == warning_text(record):
        return True
    shown = [getattr(part, "content", "") for box in message.components for part in getattr(box, "children", ())]
    return card_text(record) in shown


def rules(record):
    return {key: value for key, value in (record or {}).items() if key != "caught"}


class Honeypot:
    def __init__(self, bot, root):
        self.bot = bot
        self.settings = StateFile(root / "honeypot_settings.json")
        self.pending = StateFile(root / "honeypot_pending.json")
        self.busy = set()
        self.setup_busy = set()
        self.editing = {}
        self.waiting = set()

    def lock(self, guild):
        return self.editing.setdefault(guild.id, asyncio.Lock())

    def unchanged(self, guild, config):
        return rules(self.settings.data.get(str(guild.id))) == rules(config)

    async def update_warning(self, guild):
        if guild.id in self.waiting:
            return True
        self.waiting.add(guild.id)
        async with self.lock(guild):
            self.waiting.discard(guild.id)
            config = self.settings.data.get(str(guild.id), {})
            channel = guild.get_channel(config.get("channel", 0))
            if not config.get("armed") or channel is None:
                return False
            try:
                warning = await channel.fetch_message(config["warning"])
                await warning.edit(content=None, view=warning_card(config))
            except discord.HTTPException:
                return False
            return True

    async def count(self, guild):
        def add(current):
            return {**current, "caught": current.get("caught", 0) + 1} if current else None

        try:
            await asyncio.to_thread(self.settings.mutate, guild.id, add)
        except (OSError, sqlite3.Error):
            log.warning("Couldn't count a honeypot catch in guild %s.", guild.id)
            return
        await self.update_warning(guild)

    async def configure(self, ctx, action, choice="", duration="1d"):
        guild = ctx.guild
        record = self.settings.data.get(str(guild.id), {})
        channel = guild.get_channel(record.get("channel", 0))
        if action == "action":
            await self.set_action(ctx, record, channel, choice, duration)
            return
        if action == "status":
            from core.command_input import duration_label
            from core.command_ui import card, field
            from core.theme import SECURITY, SUCCESS
            from security.auto_actions import LABELS

            armed = bool(record.get("armed") and channel)
            chosen = record.get("action", "softban")
            count = sum(r["guild"] == guild.id for r in self.pending.data.values())
            embed = card("Honeypot", f"**Armed** in {channel.mention}" if armed else "**Off**",
                         colour=SUCCESS if armed else SECURITY)
            embed.timestamp = None
            field(embed, "Action", LABELS.get(chosen, chosen) + (
                f" for {duration_label(record.get('seconds', 86400))}" if chosen == "timeout" else ""))
            if count:
                field(embed, "Softbans being finished", f"`{count}`")
            p = ctx.clean_prefix
            field(embed, "Commands", f"`{p}honeypot` set up · `{p}honeypot off` disarm\n"
                  f"`{p}honeypot action <softban|ban|kick|timeout|quarantine|alert>`", inline=False)
            await ctx.send(embed=embed)
            return
        if action == "off":
            if record:
                await asyncio.to_thread(self.settings.patch, guild.id, {"armed": False})
                if channel and record.get("armed"):
                    try:
                        async with self.lock(guild):
                            warning = await channel.fetch_message(record["warning"])
                            await warning.edit(content=None, view=boxed(
                                discord.ui.TextDisplay("Honeypot disabled by an administrator.")))
                        await channel.edit(topic="Honeypot disabled.")
                    except discord.HTTPException:
                        await ctx.send(
                            "Enforcement is off. The channel warning could not be updated."
                        )
            await ctx.send(
                "✅ Honeypot disabled. The channel can now be archived or deleted."
            )
            return
        if action != "setup":
            await ctx.send(
                f"Use `{ctx.clean_prefix}honeypot` to set up, `{ctx.clean_prefix}honeypot status` to check, or `{ctx.clean_prefix}honeypot off` to disable."
            )
            return
        perms = guild.me.guild_permissions
        if not perms.ban_members or not perms.manage_channels:
            await ctx.send("Actualic needs Ban Members and Manage Channels for setup.")
            return
        if channel and record.get("armed"):
            if await self.update_warning(guild):
                await ctx.send(f"Already set up in {channel.mention}.")
                return
            await ctx.send(
                f"Already configured in {channel.mention}. To replace its warning, run `{ctx.clean_prefix}honeypot off`, then `{ctx.clean_prefix}honeypot`."
            )
            return
        if channel is None:
            if any(c.name == "honeypot" for c in guild.text_channels):
                await ctx.send(
                    "A different #honeypot already exists. Rename it before setup so its members aren't caught unexpectedly."
                )
                return
            channel = await guild.create_text_channel(
                "honeypot",
                topic=WARNING,
                reason=f"Honeypot setup by {ctx.author.id}",
            )
            await asyncio.to_thread(self.settings.patch, guild.id, {"channel": channel.id, "armed": False})
        perms = channel.permissions_for(guild.me)
        if not (
            perms.view_channel and perms.send_messages and perms.read_message_history
        ):
            await ctx.send(
                "Give Actualic **View Channel**, **Send Messages** and **Read Message History** in the honeypot, then try again."
            )
            return
        text = warning_text(record)
        if channel.topic != text:
            await channel.edit(topic=text)
        warning = await channel.send(view=warning_card(record))
        await asyncio.to_thread(
            self.settings.patch, guild.id, {"armed": True, "channel": channel.id, "warning": warning.id}
        )
        await ctx.send(
            f"Armed in {channel.mention}. Disable from another channel with `{ctx.clean_prefix}honeypot off`."
        )

    async def set_action(self, ctx, record, channel, choice, duration):
        from core.command_input import duration_seconds
        from security.auto_actions import LABELS, choose, missing_permission

        try:
            action = choose(choice, HONEYPOT_ACTIONS)
        except commands.BadArgument as error:
            await ctx.send(str(error))
            return
        chosen = {"action": action}
        if action == "timeout":
            seconds = duration_seconds(duration, maximum=28 * 86400)
            if not seconds or seconds < 60:
                await ctx.send("Use a timeout from 1 minute to 28 days, such as `1h` or `1d`.")
                return
            chosen["seconds"] = seconds
        async with self.lock(ctx.guild):
            updated = {**self.settings.data.get(str(ctx.guild.id), {}), **chosen}
            if record.get("armed") and channel:
                text = warning_text(updated)
                try:
                    warning = await channel.fetch_message(record["warning"])
                    await warning.edit(content=None, view=warning_card(updated))
                    if channel.topic != text:
                        await channel.edit(topic=text)
                except discord.HTTPException:
                    await ctx.send("Couldn't update the channel warning, so the action wasn't changed.")
                    return
            await asyncio.to_thread(self.settings.patch, ctx.guild.id, chosen)
        missing = missing_permission(ctx.guild, action)
        await ctx.send(f"Honeypot action set to **{LABELS[action]}**."
                       + (f" Actualic needs **{missing}** to do this." if missing else ""))

    async def finish(self, guild, key, record):
        user = discord.Object(id=record["user"])
        try:
            entry = await guild.fetch_ban(user)
            if entry.reason == record["reason"]:
                await guild.unban(user, reason="Actualic honeypot softban complete")
        except discord.NotFound:
            pass
        await asyncio.to_thread(self.pending.remove, key)

    async def report_failure(self, guild, user_id):
        log.warning(
            "Honeypot action needs review in guild %s for member %s", guild.id, user_id
        )
        await self.bot.protection.alert(
            guild,
            "Honeypot needs review",
            f"Check the ban list and Actualic's permissions for <@{user_id}>. "
            "Pending softbans are checked again every minute.",
            key=("honeypot", user_id),
        )

    @tasks.loop(minutes=1)
    async def recover(self):
        for key, record in list(self.pending.data.items()):
            guild = self.bot.get_guild(record["guild"])
            if guild is None or key in self.busy:
                continue
            self.busy.add(key)
            try:
                await self.finish(guild, key, record)
            except discord.HTTPException, OSError:
                await self.report_failure(guild, record["user"])
            finally:
                self.busy.discard(key)

    async def handle(self, message):
        guild = message.guild
        if (
            guild is None
            or message.author.bot
            or message.webhook_id
            or message.is_system()
        ):
            return False
        config = self.settings.data.get(str(guild.id), {})
        if not config.get("armed") or config["channel"] != message.channel.id:
            return False
        user_id = message.author.id
        key = f"{guild.id}/{user_id}"
        if key in self.busy or key in self.pending.data:
            return True
        self.busy.add(key)
        caught = False
        try:
            member = await guild.fetch_member(user_id)
            if (
                has_permission(member, "administrator")
                or member.top_role >= guild.me.top_role
                or self.bot.protection.exempt(guild, user_id, member)
                or (member.joined_at and member.joined_at > message.created_at)
            ):
                return False
            warning = await message.channel.fetch_message(config["warning"])
            if (
                warning.author.id != guild.me.id
                or not shows_warning(warning, config)
                or message.id <= warning.id
                or not message.channel.permissions_for(member).read_message_history
                or not self.unchanged(guild, config)
            ):
                return True
            reason = f"Actualic honeypot message {message.id}"
            action = config.get("action", "softban")
            if action != "softban":
                if action != "alert" and message.channel.permissions_for(guild.me).manage_messages:
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass
                outcome = await punish(
                    self.bot, guild, user_id, action, reason, seconds=config.get("seconds", 86400),
                    source="honeypot", channel=message.channel, label="Honeypot",
                    still_authorized=lambda: self.unchanged(guild, config),
                )
                caught = outcome in PUNISHED
                await self.bot.protection.alert(
                    guild, "Honeypot triggered", f"{outcome} · <@{user_id}> in {message.channel.mention}.",
                    key=("honeypot-success", user_id),
                )
                return True
            record = {"guild": guild.id, "user": user_id, "reason": reason}
            await asyncio.to_thread(self.pending.put, key, record)
            if not self.unchanged(guild, config):
                await asyncio.to_thread(self.pending.remove, key)
                return True
            await guild.ban(member, reason=reason, delete_message_seconds=300)
            caught = True
            await self.finish(guild, key, record)
            await note(message.channel, user_id, "softban", "Honeypot", name=getattr(member, "display_name", None))
            await self.bot.protection.alert(
                guild,
                "Honeypot triggered",
                f"Softbanned <@{user_id}> for posting in {message.channel.mention}.",
                key=("honeypot-success", user_id),
            )
        except discord.NotFound:
            pass
        except discord.HTTPException, OSError, asyncio.TimeoutError:
            await self.report_failure(guild, user_id)
        finally:
            self.busy.discard(key)
            if caught:
                await self.count(guild)
        return True


def install_honeypot(bot, root):
    trap = bot.honeypot = Honeypot(bot, root)

    async def ready():
        if not trap.recover.is_running():
            trap.recover.start()

    bot.add_listener(ready, "on_ready")

    @bot.command(
        help="Create a warned spam trap. Use .honeypot status, .honeypot off, or .honeypot action <softban|ban|kick|timeout|quarantine|alert>."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def honeypot(ctx, action: str = "setup", choice: str = "", duration: str = "1d"):
        if ctx.guild.id in trap.setup_busy:
            await ctx.send("Someone is already setting up the honeypot. Give it a moment.")
            return
        trap.setup_busy.add(ctx.guild.id)
        try:
            await trap.configure(ctx, action.lower(), choice, duration)
        finally:
            trap.setup_busy.remove(ctx.guild.id)
