import asyncio
import logging

import discord
from discord.ext import commands, tasks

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
    """The channel warning for the configured action. Softban keeps the original text."""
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


class Honeypot:
    def __init__(self, bot, root):
        self.bot = bot
        self.settings = StateFile(root / "honeypot_settings.json")
        self.pending = StateFile(root / "honeypot_pending.json")
        self.busy = set()
        self.setup_busy = set()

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
                await asyncio.to_thread(self.settings.put, guild.id, {**record, "armed": False})
                if channel and record.get("armed"):
                    try:
                        warning = await channel.fetch_message(record["warning"])
                        await warning.edit(
                            content="Honeypot disabled by an administrator."
                        )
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
            await asyncio.to_thread(self.settings.put, guild.id, {"channel": channel.id, "armed": False})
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
        warning = await channel.send(text)
        await asyncio.to_thread(
            self.settings.put, guild.id, {**{k: record[k] for k in ("action", "seconds") if k in record},
                                          "armed": True, "channel": channel.id, "warning": warning.id}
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
        updated = {**record, "action": action}
        if action == "timeout":
            seconds = duration_seconds(duration, maximum=28 * 86400)
            if not seconds or seconds < 60:
                await ctx.send("Use a timeout from 1 minute to 28 days, such as `1h` or `1d`.")
                return
            updated["seconds"] = seconds
        if record.get("armed") and channel:
            # Members must see the current consequence before it applies.
            text = warning_text(updated)
            try:
                warning = await channel.fetch_message(record["warning"])
                await warning.edit(content=text)
                if channel.topic != text:
                    await channel.edit(topic=text)
            except discord.HTTPException:
                await ctx.send("Couldn't update the channel warning, so the action wasn't changed.")
                return
        await asyncio.to_thread(self.settings.put, ctx.guild.id, updated)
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
            f"Check the ban list and Actualic's permissions for user {user_id}. "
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
                or warning.content != warning_text(config)
                or message.id <= warning.id
                or not message.channel.permissions_for(member).read_message_history
                or self.settings.data.get(str(guild.id)) != config
            ):
                return True
            reason = f"Actualic honeypot message {message.id}"
            action = config.get("action", "softban")
            if action != "softban":
                from security.auto_actions import punish

                if action != "alert" and message.channel.permissions_for(guild.me).manage_messages:
                    try:
                        await message.delete()
                    except discord.HTTPException:
                        pass
                outcome = await punish(
                    self.bot, guild, user_id, action, reason, seconds=config.get("seconds", 86400),
                    source="honeypot", channel=message.channel, label="Honeypot",
                    still_authorized=lambda: self.settings.data.get(str(guild.id)) == config,
                )
                await self.bot.protection.alert(
                    guild, "Honeypot triggered", f"{outcome} · user {user_id}.",
                    key=("honeypot-success", user_id),
                )
                return True
            record = {"guild": guild.id, "user": user_id, "reason": reason}
            await asyncio.to_thread(self.pending.put, key, record)
            if self.settings.data.get(str(guild.id)) != config:
                # An administrator changed or disarmed the honeypot while the record was saving.
                await asyncio.to_thread(self.pending.remove, key)
                return True
            await guild.ban(member, reason=reason, delete_message_seconds=300)
            await self.finish(guild, key, record)
            await self.bot.protection.alert(
                guild,
                "Honeypot triggered",
                f"Processed softban for user {user_id}.",
                key=("honeypot-success", user_id),
            )
        except discord.NotFound:
            # A departed member or a missing warning must never trigger a new ban.
            pass
        except discord.HTTPException, OSError, asyncio.TimeoutError:
            await self.report_failure(guild, user_id)
        finally:
            self.busy.discard(key)
        return True


def install_honeypot(bot, root):
    trap = bot.honeypot = Honeypot(bot, root)

    async def ready():
        if not trap.recover.is_running():
            trap.recover.start()

    bot.add_listener(ready, "on_ready")

    @bot.command(
        help="Create a warned spam trap. Use ?honeypot status, ?honeypot off, or ?honeypot action <softban|ban|kick|timeout|quarantine|alert>."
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
