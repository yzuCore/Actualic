import asyncio
import json
import logging
import re
import sqlite3
from time import time

import discord
from discord.ext import commands, tasks

from core import at_rest, theme
from core.application_emojis import prefix
from core.command_input import OwnerSettingsRequired, TextChannelReference, require_server_owner
from core.command_ui import OwnedView, UsageError, card, field, safe
from core.permissions import has_permission
from security.chat_backup_store import (
    advance,
    autorestore_guilds,
    bot_guilds,
    cancel_unstarted,
    carry_over,
    CHANNEL_LIMIT,
    channel_lost,
    claim,
    current,
    DAY,
    disable,
    discard,
    edit,
    enable,
    enabled_channels,
    expire,
    finish,
    forget_guild,
    history,
    journal_post,
    kept_embeds,
    KEEP_DAYS,
    MESSAGE_LIMIT,
    migrate_plain,
    opt_out,
    prepare,
    PURPOSE,
    release,
    SERVER_LIMIT,
    server_settings,
    set_autorestore,
    set_bots,
    set_exempt,
    set_server,
    status,
    store,
    store_many,
)

log = logging.getLogger(__name__)
GROUP_SECONDS = 7 * 60
POST_DELAY = 1.2
RECONCILE_LIMIT = 100
RECONCILE_GRACE = 15
RESTORE_WEBHOOK = "Actualic restore"
TEXT_TYPES = (discord.MessageType.default, discord.MessageType.reply)
BOT_TYPES = (*TEXT_TYPES, discord.MessageType.chat_input_command, discord.MessageType.context_menu_command)


def audience(channel):
    guild = channel.guild
    if not guild.chunked:
        return None
    return {
        "roles": sorted(role.id for role in guild.roles if channel.permissions_for(role).view_channel),
        "viewers": sorted(member.id for member in guild.members if not member.bot
                          and channel.permissions_for(member).view_channel),
        "denied": sorted(target.id for target, overwrite in channel.overwrites.items()
                         if not isinstance(target, discord.Role) and overwrite.view_channel is False),
        "nsfw": bool(getattr(channel, "nsfw", False)),
    }


def newcomer(channel, member_id, since):
    member = channel.guild.get_member(member_id)
    joined = getattr(member, "joined_at", None)
    if since is None or joined is None or joined.timestamp() <= since:
        return False
    return not any(getattr(target, "id", None) == member_id and overwrite.view_channel
                   for target, overwrite in channel.overwrites.items() if not isinstance(target, discord.Role))


def wider(channel, original, since=None):
    if not original or "viewers" not in original:
        return ("This backup was saved before Actualic recorded who could see the channel, so it can't check "
                "that the history would stay private. It won't be reposted.")
    now = audience(channel)
    if now is None:
        return "Actualic can't verify the destination's full member list. Try again once it has loaded."
    extra = {m for m in set(now["viewers"]) - set(original["viewers"]) if not newcomer(channel, m, since)}
    if (set(now["roles"]) - set(original["roles"]) or extra
            or set(now["viewers"]) & set(original.get("denied", ()))):
        return (f"{channel.mention} is visible to roles or members who couldn't see the original channel. "
                "Match its permissions to the original first.")
    if original["nsfw"] and not now["nsfw"]:
        return f"The original channel was age-restricted. Mark {channel.mention} age-restricted first."
    return None


class MemberId:
    def __init__(self, uid):
        self.id = uid


def snapshot(message):
    text = message.content or ""
    if message.attachments:
        count = len(message.attachments)
        text = (text + "\n" if text else "") + f"*({count} attachment{'s' if count != 1 else ''} not kept)*"
    author = message.author
    bot = (kept_embeds([embed.to_dict() for embed in message.embeds]),) if author.bot else ()
    if not text.strip() and not any(bot):
        return None
    return (message.guild.id, message.channel.id, message.id, author.id, author.display_name[:80],
            str(author.display_avatar.url), text[:2000], int(message.created_at.timestamp()), *bot)


def webhook_name(name):
    cleaned = re.sub(r"(?i)discord|clyde", "", name or "").strip()
    return (cleaned or "Member")[:80]


def posts(rows):
    grouped = []
    for message, author, name, avatar, content, created, *bot in rows:
        if bot:
            if content.strip() or bot[0]:
                grouped.append(dict(author=author, name=name, avatar=avatar, last=created, ids=[message], embeds=bot[0],
                                    content=f"-# <t:{created}:f> · Sent by a bot\n{content}".strip()[:2000]))
            continue
        if not content.strip():
            continue
        line = content
        last = grouped[-1] if grouped else None
        if (last and "embeds" not in last and last["author"] == author and created - last["last"] <= GROUP_SECONDS
                and len(last["content"]) + 1 + len(line) <= 2000):
            last["content"] += "\n" + line
            last["last"] = created
            last["ids"].append(message)
            continue
        header = f"-# <t:{created}:f>\n"
        grouped.append(dict(author=author, name=name, avatar=avatar, last=created, ids=[message],
                            content=(header + line)[:2000]))
    return grouped


QUIET = "\n-# Members aren't told. They can keep theirs out with `{}chatbackup optout`."


class LostChannels(OwnedView):
    def __init__(self, ctx, cog, rows=(), *, everything=False, bots=False):
        super().__init__(ctx)
        self.cog, self.rows = cog, rows
        every = [discord.SelectOption(label="Every deleted channel", value="all",
                                      description=f"{sum(row[4] for row in rows):,} messages")] if len(rows) > 1 else []
        self.pick.options = every + [
            discord.SelectOption(label=f"#{name}"[:100], value=str(channel), description=f"{count} messages")
            for channel, name, _, _, count, _ in rows[:25 - len(every)]]
        for item, shown in ((self.pick, rows), (self.cover_everything, everything), (self.keep_bots, bots)):
            if not shown:
                self.remove_item(item)

    @discord.ui.select(placeholder="Bring back a deleted channel's messages", options=[discord.SelectOption(label="-")])
    async def pick(self, interaction, select):
        member = interaction.guild.get_member(interaction.user.id)
        if member is None or not has_permission(member, "administrator"):
            return await interaction.response.send_message("You need Administrator to restore messages.", ephemeral=True)
        await interaction.response.defer()
        try:
            if select.values[0] == "all":
                await self.cog.restore_all(self.ctx, self.rows)
            else:
                await self.cog.restore.callback(self.cog, self.ctx, int(select.values[0]))
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)

    async def switched(self, interaction, button, *changes):
        try:
            said = [await change(interaction.guild, interaction.user, True) for change in changes]
        except (UsageError, OwnerSettingsRequired) as error:
            return await interaction.response.send_message(str(error), ephemeral=True)
        self.remove_item(button)
        await interaction.response.edit_message(view=self)
        text = "\n".join(said)
        if button is self.cover_everything:
            text += QUIET.format(self.ctx.clean_prefix)
        await interaction.followup.send(embed=card(None, text, colour=theme.SUCCESS))

    @discord.ui.button(label="Every channel + auto restore", style=discord.ButtonStyle.success)
    async def cover_everything(self, interaction, button):
        await self.switched(interaction, button, self.cog.change_server, self.cog.change_autorestore)

    @discord.ui.button(label="Keep bot messages and embeds")
    async def keep_bots(self, interaction, button):
        await self.switched(interaction, button, self.cog.change_bots)


class ChatBackup(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.root = root
        self.enabled = set()
        self.servers = {}
        self.exempt = set()
        self.writing = asyncio.Lock()
        self.pending, self.pending_names = {}, {}
        self.restoring = set()
        self.auto_tasks = set()
        self.autorestore = set()
        self.bots = set()
        self.lost = set()
        self.post_delay = POST_DELAY
        self.cipher = None

    def server_on(self, guild_id):
        return bool(self.servers.get(guild_id))

    def covered(self, channel):
        guild = channel.guild
        starts = self.servers.get(guild.id)
        if not starts:
            return (guild.id, channel.id) in self.enabled
        if (time() < starts or (guild.id, channel.id) in self.exempt or not isinstance(channel, discord.TextChannel)
                or channel.nsfw):
            return False
        community = getattr(self.bot, "community", None)
        if community is not None and str(channel.id) in community.config(guild.id).get("tickets", {}):
            return False
        protection = getattr(self.bot, "protection", None)
        quarantine = getattr(protection, "quarantine", None)
        if quarantine is not None:
            data = quarantine.state.data.get(str(guild.id), {})
            if channel.id in data.get("room_ids", ()) or channel.category_id in data.get("category_ids", ()):
                return False
        return True

    async def cog_load(self):
        cancelled = await asyncio.to_thread(cancel_unstarted, self.root, int(time()))
        if cancelled:
            log.info("Cancelled chat backup in %s servers where nobody had turned it on.", cancelled)
        try:
            self.cipher = at_rest.cipher(PURPOSE)
        except at_rest.Unavailable:
            log.warning("Chat backup is paused: no encryption key is configured.")
        if self.cipher is not None:
            moved = await asyncio.to_thread(migrate_plain, self.root, self.cipher)
            if moved:
                log.info("Encrypted %s chat backup copies from an earlier release.", moved)
            self.enabled = await asyncio.to_thread(enabled_channels, self.root)
            self.servers, self.exempt = await asyncio.to_thread(server_settings, self.root)
        self.autorestore = await asyncio.to_thread(autorestore_guilds, self.root)
        self.bots = await asyncio.to_thread(bot_guilds, self.root)
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    def need_cipher(self):
        if self.cipher is None:
            raise UsageError("Chat backup isn't set up on this copy of Actualic. The person who runs it needs to add its key.")
        return self.cipher

    def always_restore(self, guild_id, channel_id):
        key = (guild_id, channel_id)
        return guild_id in self.autorestore and (key in self.enabled or key in self.lost)

    async def change_autorestore(self, guild, actor, on):
        require_server_owner(guild, actor)
        await asyncio.to_thread(set_autorestore, self.root, guild.id, on)
        (self.autorestore.add if on else self.autorestore.discard)(guild.id)
        return "Chat backup will now restore channels automatically." if on else "Chat backup won't restore channels automatically any more."

    def keeps_bot(self, message):
        guild, channel = message.guild, message.channel
        if guild.id not in self.bots or message.flags.ephemeral:
            return False
        ops = getattr(self.bot.get_cog("StaffOperations"), "ops", None)
        if ops is None or channel.id in (private := ops.protected_channels(guild)) or channel.category_id in private:
            return False
        return channel.id != self.bot.community.config(guild.id).get("calls", {}).get("channel")

    async def change_bots(self, guild, actor, on):
        require_server_owner(guild, actor)
        if on:
            self.need_cipher()
        async with self.writing:
            (self.bots.add if on else self.bots.discard)(guild.id)
            if not on:
                self.pending = {key: row for key, row in self.pending.items() if key[0] != guild.id or len(row) == 8}
            await asyncio.to_thread(set_bots, self.root, guild.id, on, self.cipher)
        if not on:
            return "Bots' messages aren't kept any more, and the saved ones are deleted."
        started = self.server_on(guild.id) or any(key[0] == guild.id for key in self.enabled)
        return ("New bot messages and embeds are kept too" + ("." if started else ", once chat backup is on.")
                + " Restored ones say a bot sent them.")

    def suggestions(self, ctx):
        owner = ctx.author.id == ctx.guild.owner_id and self.cipher is not None
        return {"everything": owner and not (self.server_on(ctx.guild.id) and ctx.guild.id in self.autorestore),
                "bots": owner and ctx.guild.id not in self.bots}

    async def change_server(self, guild, actor, on, prefix="."):
        require_server_owner(guild, actor)
        if on:
            self.need_cipher()
            if self.server_on(guild.id) and self.servers[guild.id] <= time():
                return "Chat backup already covers the whole server."
            now = int(time())
            async with self.writing:
                await asyncio.to_thread(set_server, self.root, guild.id, now)
            self.servers[guild.id] = now
            return "Chat backup is on for the whole server. New messages from now on are kept."
        async with self.writing:
            self.servers[guild.id] = 0
            for key in [key for key in self.pending if key[0] == guild.id]:
                del self.pending[key]
            await asyncio.to_thread(set_server, self.root, guild.id, None)
            self.enabled = {key for key in self.enabled if key[0] != guild.id}
            self.lost = {key for key in self.lost if key[0] != guild.id}
        return "Chat backup is off, and every saved copy from this server is deleted."

    async def change_exempt(self, guild, channel, on):
        key = (guild.id, channel.id)
        if on:
            if key not in self.exempt:
                return f"{channel.mention} isn't backed up." if channel.nsfw else f"{channel.mention} is already backed up.", False
            if channel.nsfw:
                raise UsageError("Server-wide backup doesn't cover age-restricted channels.")
            await asyncio.to_thread(set_exempt, self.root, guild.id, channel.id, False)
            self.exempt.discard(key)
            return f"{channel.mention} is backed up again. New messages from now on are kept.", True
        async with self.writing:
            self.exempt.add(key)
            for item in [item for item in self.pending if item[:2] == key]:
                del self.pending[item]
            changed = await asyncio.to_thread(set_exempt, self.root, guild.id, channel.id, True)
            self.enabled.discard(key)
        return (f"{channel.mention} is left out of backups and its copies are deleted." if changed
                else f"{channel.mention} is already left out."), changed

    async def change_channel(self, guild, actor, channel, on, prefix="."):
        require_server_owner(guild, actor)
        if self.server_on(guild.id):
            return await self.change_exempt(guild, channel, on)
        if on:
            self.need_cipher()
            if not channel.permissions_for(guild.me).view_channel:
                raise UsageError(f"Actualic needs View Channel in {channel.mention} to back it up.")
            changed = await asyncio.to_thread(enable, self.root, guild.id, channel.id, channel.name, int(time()))
            if not changed:
                return f"{channel.mention} is already backed up.", False
            self.enabled.add((guild.id, channel.id))
            return f"Chat backup is on for {channel.mention}. New messages from now on are kept.", True
        async with self.writing:
            found = await asyncio.to_thread(disable, self.root, guild.id, channel.id)
        self.enabled.discard((guild.id, channel.id))
        return (f"Chat backup is off for {channel.mention} and its copies are deleted." if found
                else f"{channel.mention} wasn't backed up."), found

    async def overview(self, guild):
        channels, _, _ = await asyncio.to_thread(status, self.root, guild.id, 0)
        counts = {c: n for c, _, lost, _, n, _ in channels if lost is None}
        return {
            "autorestore": guild.id in self.autorestore, "bots": guild.id in self.bots,
            "server": self.server_on(guild.id), "starts": self.servers.get(guild.id) or None,
            "limit": CHANNEL_LIMIT, "messages": MESSAGE_LIMIT, "days": KEEP_DAYS,
            "channels": [{"id": str(c.id), "name": c.name, "count": counts.get(c.id, 0),
                          "on": (guild.id, c.id) not in self.exempt and not c.nsfw if self.server_on(guild.id) else c.id in counts}
                         for c in guild.text_channels],
            "deleted": [{"id": str(c), "name": name, "count": n, "reposted": str(to) if to and done else None}
                        for c, name, lost, to, n, done in channels if lost is not None],
        }

    async def plan_restore(self, guild, old_id, channel=None):
        found, rows = await asyncio.to_thread(history, self.root, guild.id, old_id, self.need_cipher())
        if not found or found["lost_at"] is None:
            raise UsageError("That deleted channel has no backup.")
        if found["done"]:
            raise UsageError(f"This backup was already reposted in <#{found['restored_to']}>.")
        if channel is None:
            channel = self.find_replacement(guild, old_id, found)
            if channel is None:
                raise UsageError("Restore the channel first, then repost its messages.")
        if found["restored_to"] and found["restored_to"] != channel.id:
            raise UsageError(f"This backup is partly reposted in <#{found['restored_to']}>. Continue it there.")
        problem = wider(channel, found["audience"], found["lost_at"])
        if problem:
            raise UsageError(problem)
        if not channel.permissions_for(guild.me).manage_webhooks:
            raise UsageError(f"Actualic needs Manage Webhooks in {channel.mention} to repost messages.")
        if not rows and not found["pending_post"]:
            raise UsageError("That backup has no messages left to repost.")
        if guild.id in self.restoring:
            raise UsageError("A restore is already running in this server. Wait for it to finish.")
        return channel, found, rows

    async def dashboard_restore(self, guild, uid, old_id):
        require_server_owner(guild, MemberId(uid))
        channel, found, rows = await self.plan_restore(guild, old_id)
        protection = getattr(self.bot, "protection", None)

        async def tell(text):
            if protection is not None:
                await protection.alert(guild, "Chat backup", text, key=("chat_backup", old_id))

        task = asyncio.create_task(self.auto_restore(guild, old_id, channel, rows, found, tell, uid))
        self.auto_tasks.add(task)
        task.add_done_callback(self.auto_tasks.discard)
        return f"Reposting {len(rows)} messages in {channel.mention}. The alert channel says when it's done."

    @tasks.loop(minutes=30)
    async def sweep(self):
        try:
            await asyncio.to_thread(expire, self.root, int(time()))
        except (sqlite3.Error, OSError):
            log.warning("Chat backup retention sweep failed.")

    @commands.group(name="chatbackup", invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def chatbackup(self, ctx):
        """Show which channels keep a restorable copy of their recent messages."""
        channels, out, mine = await asyncio.to_thread(status, self.root, ctx.guild.id, ctx.author.id)
        p, author = ctx.clean_prefix, ctx.author
        staff = has_permission(author, "administrator")

        def visible(channel_id):
            channel = ctx.guild.get_channel(channel_id)
            return channel is not None and channel.permissions_for(author).view_channel

        active = [f"<#{c}> · {n} messages" for c, _, lost, _, n, _ in channels
                  if lost is None and (staff or visible(c))]
        lost = [row for row in channels if row[2] is not None] if staff else []
        server = self.server_on(ctx.guild.id)
        if server:
            starts = self.servers[ctx.guild.id]
            exempt = [f"<#{c}>" for g, c in sorted(self.exempt) if g == ctx.guild.id and visible(c)]
            text = "**On** for every text channel" + (f", starting <t:{starts}:R>" if starts > time() else "")
            if exempt:
                text += f", except {' '.join(exempt[:20])}" + (f" and {len(exempt) - 20} more" if len(exempt) > 20 else "")
        elif active:
            text = "\n".join(active[:15]) + (f"\nand {len(active) - 15} more" if len(active) > 15 else "")
        elif any(row[2] is None for row in channels):
            text = "**On**, in channels you can't see"
        else:
            text = f"**Off** · `{p}chatbackup server on` starts it"
        if server or active:
            text += (f"\n-# Newest {MESSAGE_LIMIT} per channel, kept {KEEP_DAYS} days · automatic restore "
                     f"{'on' if ctx.guild.id in self.autorestore else 'off'} · bot messages "
                     f"{'on' if ctx.guild.id in self.bots else 'off'}")
        embed = card("Chat backup", text)
        if lost:
            field(embed, "Deleted channels", "\n".join(
                f"**#{safe(name, 60)}** · {n} messages"
                + (f" · back in <#{to}>" if to and done else f" · partly back in <#{to}>" if to else "")
                for _, name, _, to, n, done in lost[:6]) + (f"\nand {len(lost) - 6} more" if len(lost) > 6 else ""),
                inline=False)
        if out:
            embed.set_footer(text=f"Your messages aren't kept · {p}chatbackup optin")
        elif mine:
            embed.set_footer(text=f"{mine} of your messages kept · {p}chatbackup optout deletes them")
        await self.send_with_suggestions(ctx, embed, [row for row in lost if not row[5]])

    async def send_with_suggestions(self, ctx, embed, waiting=()):
        view = LostChannels(ctx, self, waiting, **self.suggestions(ctx))
        if not view.children:
            return await ctx.send(embed=embed)
        view.message = await ctx.send(embed=embed, view=view)

    @chatbackup.command(name="on")
    @commands.guild_only()
    async def turn_on(self, ctx, channel: TextChannelReference = None):
        """Back up a channel's recent messages. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        channel = channel or ctx.channel
        if not isinstance(channel, discord.TextChannel):
            raise UsageError("Choose a text channel.")
        text, changed = await self.change_channel(ctx.guild, ctx.author, channel, True)
        await self.send_with_suggestions(ctx, card(None, text + (QUIET.format(ctx.clean_prefix) if changed else ""),
                                                   colour=theme.SUCCESS))

    @chatbackup.command(name="off")
    @commands.guild_only()
    async def turn_off(self, ctx, channel: TextChannelReference = None):
        """Stop backing up a channel and delete its copies. Server owner only."""
        require_server_owner(ctx.guild, ctx.author)
        channel = channel or ctx.channel
        text, _ = await self.change_channel(ctx.guild, ctx.author, channel, False)
        await ctx.send(text)

    @chatbackup.command(name="server")
    @commands.guild_only()
    async def whole_server(self, ctx, mode: str):
        """Back up every text channel: on or off. Off deletes all saved copies. Server owner only."""
        if mode.casefold() not in ("on", "off"):
            raise UsageError(f"Use `{ctx.clean_prefix}chatbackup server on` or `off`.")
        on = mode.casefold() == "on"
        text = await self.change_server(ctx.guild, ctx.author, on) + (QUIET.format(ctx.clean_prefix) if on else "")
        embed = card(None, text, colour=theme.SUCCESS)
        await (self.send_with_suggestions(ctx, embed) if on else ctx.send(embed=embed))

    @chatbackup.command(name="autorestore")
    @commands.guild_only()
    async def auto_restore_setting(self, ctx, mode: str):
        """Bring backed-up channels and their messages back whoever deletes them: on or off. Server owner only."""
        if mode.casefold() not in ("on", "off"):
            raise UsageError(f"Use `{ctx.clean_prefix}chatbackup autorestore on` or `off`.")
        on = mode.casefold() == "on"
        text = await self.change_autorestore(ctx.guild, ctx.author, on)
        if on:
            text += "\n-# To delete one for good, turn chat backup off for it first."
        await ctx.send(embed=card(None, text, colour=theme.SUCCESS))

    @chatbackup.command(name="embeds")
    @commands.guild_only()
    async def embeds_setting(self, ctx, mode: str):
        """Keep bots' messages and embeds too: on or off. Off deletes the saved ones. Server owner only."""
        if mode.casefold() not in ("on", "off"):
            raise UsageError(f"Use `{ctx.clean_prefix}chatbackup embeds on` or `off`.")
        on = mode.casefold() == "on"
        text = await self.change_bots(ctx.guild, ctx.author, on)
        if on:
            text += "\n-# Staff, log, ticket and call channels are left out. Buttons and uploaded pictures don't come back."
        await ctx.send(embed=card(None, text, colour=theme.SUCCESS))

    async def opt_out(self, guild_id, author_id, out):
        async with self.writing:
            if out:
                for key in [key for key, row in self.pending.items() if key[0] == guild_id and row[3] == author_id]:
                    del self.pending[key]
            return await asyncio.to_thread(opt_out, self.root, guild_id, author_id, out)

    @chatbackup.command(name="optout")
    @commands.guild_only()
    async def optout(self, ctx):
        """Keep your messages out of chat backups in this server and delete existing copies."""
        removed = await self.opt_out(ctx.guild.id, ctx.author.id, True)
        recovery = getattr(self.bot, "get_cog", lambda _: None)("MessageRecovery")
        if recovery:
            await recovery.erase_member(ctx.guild.id, ctx.author.id)
        await ctx.send(embed=card(None, "Your messages won't be backed up here.\n"
                                  f"-# {removed} saved cop{'y was' if removed == 1 else 'ies were'} deleted"
                                  + (", and your saved messages here too." if recovery else "."), colour=theme.SUCCESS))

    @chatbackup.command(name="optin")
    @commands.guild_only()
    async def optin(self, ctx):
        """Allow your new messages to be backed up again in this server."""
        await self.opt_out(ctx.guild.id, ctx.author.id, False)
        await ctx.send("✅ Your new messages can be backed up here again.")

    @chatbackup.command(name="preview")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def preview_restore(self, ctx, old_channel_id: int, channel: TextChannelReference = None):
        """Check a chat restore and send the plan privately."""
        command = ctx.clean_prefix
        try:
            target, found, rows = await self.plan_restore(ctx.guild, old_channel_id, channel)
        except UsageError as error:
            embed = card(prefix("reply_error", "Restore needs attention"), str(error), colour=theme.WARNING)
            field(embed, "Find a backup", f"Use `{command}chatbackup` for eligible deleted channels.", inline=False)
        else:
            embed = card("Chat restore preview", "Actualic hasn't reposted anything.", colour=theme.INFORMATION)
            field(embed, "Destination", target.mention)
            field(embed, "Saved messages left", f"{len(rows):,}")
            if found["pending_post"]:
                field(embed, "Interrupted post", "Actualic will check the destination for the last post before continuing.",
                      inline=False)
            field(embed, "Repost", f"`{command}chatbackup restore {old_channel_id} {target.id}`", inline=False)
        actor = ctx.guild.get_member(ctx.author.id)
        if actor is None or not has_permission(actor, "administrator"):
            raise commands.MissingPermissions(["administrator"])
        try:
            await ctx.author.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            await ctx.send(embed=card(prefix("reply_error", "Couldn't send the preview"),
                                      "Allow direct messages from this server and try again.", colour=theme.ERROR))
        else:
            await ctx.send(embed=card(None, "📬 Check your direct messages.", colour=theme.INFORMATION))

    @chatbackup.command(name="restore")
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    async def restore(self, ctx, old_channel_id: int, channel: TextChannelReference = None):
        """Repost a deleted channel's backed-up messages into its restored channel."""
        p = ctx.clean_prefix
        try:
            channel, found, rows = await self.plan_restore(ctx.guild, old_channel_id, channel)
        except UsageError as error:
            if "Restore the channel first" in str(error):
                raise UsageError(f"Restore the channel first with `{p}protection restore {old_channel_id}`, "
                                 f"or name a channel: `{p}chatbackup restore {old_channel_id} #channel`.") from None
            if "no backup" in str(error):
                raise UsageError(f"No deleted channel with a backup has that ID. `{p}chatbackup` lists them.") from None
            raise
        minutes = max(1, round(len(posts(rows)) * self.post_delay / 60))
        await ctx.send(f"Reposting {len(rows)} messages in {channel.mention}. This takes about "
                       f"{minutes} minute{'s' if minutes != 1 else ''}.")
        sent, total = await self.run_restore(ctx.guild, old_channel_id, channel, rows, found, ctx.author.id)
        if sent < total:
            await ctx.send(f"Restore stopped after {sent} of {total} posts because your Administrator permission, "
                           f"{channel.mention} or its permissions changed. Run the command again to continue.")
        else:
            await ctx.send(f"✅ Reposted {len(rows)} messages in {channel.mention}.")

    async def restore_all(self, ctx, rows):
        await ctx.send(embed=card(None, f"Reposting messages in {len(rows)} channels, one at a time. This can take a while."))
        done, problems = 0, []
        for old_id, name, *_ in rows:
            problem = None
            try:
                channel, found, saved = await self.plan_restore(ctx.guild, old_id)
                sent, total = await self.run_restore(ctx.guild, old_id, channel, saved, found, ctx.author.id)
                if sent < total:
                    problem = "Stopped part way, because permissions changed."
            except UsageError as error:
                problem = str(error)
            except discord.HTTPException:
                problem = "Interrupted. Restore it again to continue."
            if problem is None:
                done += 1
            else:
                problems.append(f"**#{safe(name, 60)}** · {problem}")
        text = "\n".join([f"Reposted messages in {done} of {len(rows)} channels.", *problems[:8],
                          *([f"and {len(problems) - 8} more"] if len(problems) > 8 else [])])
        await ctx.send(embed=card(None, text, colour=theme.WARNING if problems else theme.SUCCESS),
                       allowed_mentions=discord.AllowedMentions.none())

    def find_replacement(self, guild, old_id, found):
        recovery = getattr(getattr(self.bot, "protection", None), "recovery", None)
        replacement = recovery.replacement(guild, old_id) if recovery else old_id
        channel = guild.get_channel(replacement) if replacement != old_id else None
        if isinstance(channel, discord.TextChannel):
            return channel
        lost_at = found["lost_at"] or 0
        matches = [c for c in guild.text_channels
                   if c.name == found["name"] and c.created_at.timestamp() >= lost_at - 60]
        return matches[0] if len(matches) == 1 else None

    async def run_restore(self, guild, old_id, channel, rows, found, actor_id=None):
        if guild.id in self.restoring:
            raise UsageError("A restore is already running in this server. Wait for it to finish.")
        self.restoring.add(guild.id)
        progress = {"sent": 0}
        batch = posts(rows)
        try:
            if not await asyncio.to_thread(claim, self.root, guild.id, old_id, channel.id):
                raise UsageError("This backup was already reposted.")
            try:
                if found["pending_post"] and self.still_allowed(guild, actor_id, channel, found):
                    await self.reconcile_post(guild, old_id, channel, found["pending_post"])
                    found, rows = await asyncio.to_thread(history, self.root, guild.id, old_id, self.cipher)
                    if not found:
                        raise UsageError("This backup was removed during the restore.")
                    batch = posts(rows)
                completed = await self.repost(guild, old_id, actor_id, channel, batch, found, progress)
            except BaseException:
                await asyncio.to_thread(release, self.root, guild.id, old_id)
                raise
            if completed:
                await asyncio.to_thread(finish, self.root, guild.id, old_id)
            else:
                await asyncio.to_thread(release, self.root, guild.id, old_id)
        finally:
            self.restoring.discard(guild.id)
        return progress["sent"], len(batch)

    def still_allowed(self, guild, actor_id, channel, found):
        live = guild.get_channel(channel.id)
        if live is None or wider(live, found["audience"], found["lost_at"]):
            return False
        if actor_id is None:
            return True
        member = guild.get_member(actor_id)
        return member is not None and has_permission(member, "administrator")

    async def reconcile_post(self, guild, old_id, channel, pending):
        webhook_id, after, checkpoint, started = pending
        if not channel.permissions_for(guild.me).read_message_history:
            raise UsageError("Give Actualic Read Message History in the restored channel to check the interrupted post.")
        try:
            count = 0
            async for message in channel.history(limit=RECONCILE_LIMIT + 1, oldest_first=True,
                                                 after=discord.Object(id=after)):
                if message.webhook_id == webhook_id:
                    await asyncio.to_thread(advance, self.root, guild.id, old_id, checkpoint)
                    return
                count += 1
        except discord.HTTPException:
            raise UsageError("Actualic couldn't check the interrupted post. Try again when Discord is available.") from None
        if count > RECONCILE_LIMIT:
            raise UsageError("The restore is paused. There are too many new messages to check whether the last one was posted, and posting it twice would be worse.")
        if time() - started < RECONCILE_GRACE:
            raise UsageError("Discord may still finish the interrupted post. Wait a few seconds, then retry.")
        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)

    async def remove_leftover_webhooks(self, guild, channel):
        try:
            for webhook in await channel.webhooks():
                if webhook.name == RESTORE_WEBHOOK and getattr(webhook.user, "id", None) == guild.me.id:
                    await webhook.delete(reason="Cleaning up an interrupted chat restore")
        except discord.NotFound:
            pass
        except discord.HTTPException:
            raise UsageError("Actualic couldn't check or clean up earlier restore webhooks. Check Manage Webhooks and try again.") from None

    async def repost(self, guild, old_id, actor_id, channel, batch, found, progress):
        if not self.still_allowed(guild, actor_id, channel, found):
            return False
        await self.remove_leftover_webhooks(guild, channel)
        if not self.still_allowed(guild, actor_id, channel, found):
            return False
        if not batch:
            return True
        if found["progress"] is None:
            await channel.send(f"Restoring messages backed up from **#{safe(found['name'], 80)}**. "
                               "Times show when each was first sent.", allowed_mentions=discord.AllowedMentions.none())
        try:
            webhook = await channel.create_webhook(name=RESTORE_WEBHOOK, reason="Chat backup restore")
        except discord.HTTPException:
            raise UsageError(f"Actualic couldn't create a webhook in {channel.mention}.") from None
        after = max(1, (webhook.id >> 22) << 22)
        try:
            for post in batch:
                if not self.still_allowed(guild, actor_id, channel, found):
                    return False
                rows = await asyncio.to_thread(current, self.root, guild.id, old_id, post["ids"], self.cipher)
                if rows is None:
                    return False
                for fresh in posts(rows):
                    if not self.still_allowed(guild, actor_id, channel, found):
                        return False
                    checkpoint = max(fresh["ids"])
                    intent = json.dumps([webhook.id, after, checkpoint, time()])
                    if not await asyncio.to_thread(journal_post, self.root, guild.id, old_id, intent):
                        return False
                    if not self.still_allowed(guild, actor_id, channel, found):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        return False
                    approved = await asyncio.to_thread(current, self.root, guild.id, old_id, fresh["ids"], self.cipher)
                    if approved is None:
                        return False
                    if posts(approved) != [fresh] or not self.still_allowed(guild, actor_id, channel, found):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        return False
                    try:
                        sent = await webhook.send(fresh["content"], username=webhook_name(fresh["name"]),
                                                  avatar_url=fresh["avatar"],
                                                  embeds=[discord.Embed.from_dict(item) for item in fresh.get("embeds", ())],
                                                  allowed_mentions=discord.AllowedMentions.none(), wait=True)
                    except (discord.Forbidden, discord.NotFound):
                        await asyncio.to_thread(journal_post, self.root, guild.id, old_id, None)
                        raise
                    except discord.HTTPException as error:
                        if error.status != 400 or not fresh.get("embeds"):
                            raise
                        await asyncio.to_thread(advance, self.root, guild.id, old_id, checkpoint)
                        continue
                    await asyncio.to_thread(advance, self.root, guild.id, old_id, checkpoint)
                    after = sent.id
                await asyncio.to_thread(advance, self.root, guild.id, old_id, max(post["ids"]))
                progress["sent"] += 1
                await asyncio.sleep(self.post_delay)
            return True
        finally:
            try:
                await webhook.delete(reason="Chat backup restore finished")
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_message(self, message):
        if (self.cipher is None or message.guild is None or message.webhook_id
                or message.type not in (BOT_TYPES if message.author.bot else TEXT_TYPES)
                or not self.covered(message.channel) or message.author.bot and not self.keeps_bot(message)):
            return
        row = snapshot(message)
        if row is None:
            return
        self.pending[row[:3]] = row
        if self.server_on(message.guild.id):
            self.pending_names[row[:2]] = message.channel.name
        async with self.writing:
            rows, names = list(self.pending.values()), self.pending_names
            self.pending, self.pending_names = {}, {}
            if not rows:
                return
            try:
                await asyncio.to_thread(store_many, self.root, rows, self.cipher, names)
            except (sqlite3.Error, OSError):
                log.warning("Chat backup could not store messages.")
            else:
                self.enabled.update(key for key in names if self.server_on(key[0]) and key not in self.exempt)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if self.cipher is not None and self.holds(payload) and "content" in payload.data:
            async with self.writing:
                key, text = (payload.guild_id, payload.channel_id, payload.message_id), str(payload.data["content"])[:2000]
                embeds = payload.data.get("embeds")
                if key in self.pending:
                    *before, _, created = self.pending[key][:8]
                    bot = self.pending[key][8:]
                    if bot and embeds is not None:
                        bot = (kept_embeds(embeds),)
                    if text.strip() or any(bot):
                        self.pending[key] = (*before, text, created, *bot)
                    else:
                        del self.pending[key]
                    return
                await asyncio.to_thread(edit, self.root, payload.guild_id, payload.channel_id,
                                        payload.message_id, text, self.cipher, embeds)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        await self.drop(payload, (payload.message_id,))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload):
        await self.drop(payload, payload.message_ids)

    def holds(self, payload):
        return self.server_on(payload.guild_id) or (payload.guild_id, payload.channel_id) in self.enabled

    async def drop(self, payload, messages):
        for message in messages:
            self.pending.pop((payload.guild_id, payload.channel_id, message), None)
        if self.holds(payload):
            async with self.writing:
                await asyncio.to_thread(discard, self.root, payload.guild_id, payload.channel_id, messages)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        key = (channel.guild.id, channel.id)
        if key in self.enabled:
            self.enabled.discard(key)
            self.lost.add(key)
            try:
                seen = audience(channel)
            except (AttributeError, TypeError):
                seen = None
            async with self.writing:
                await asyncio.to_thread(channel_lost, self.root, channel.guild.id, channel.id, int(time()), seen)

    @commands.Cog.listener()
    async def on_actualic_channel_restored(self, guild, old_id, new_id):
        count = await asyncio.to_thread(carry_over, self.root, guild.id, old_id, new_id, int(time()))
        if count is None:
            return
        self.lost.discard((guild.id, old_id))
        self.enabled.add((guild.id, new_id))
        channel = guild.get_channel(new_id)
        if not count or channel is None or self.cipher is None:
            return
        protection = getattr(self.bot, "protection", None)

        async def tell(text):
            if protection is not None:
                await protection.alert(guild, "Chat backup", text, key=("chat_backup", old_id))

        try:
            channel, found, rows = await self.plan_restore(guild, old_id, channel)
        except UsageError as error:
            await tell(f"<#{new_id}> was restored with {count} backed-up messages, but they weren't reposted: "
                       f"{error} Then run `chatbackup restore {old_id}`.")
            return
        task = asyncio.create_task(self.auto_restore(guild, old_id, channel, rows, found, tell))
        self.auto_tasks.add(task)
        task.add_done_callback(self.auto_tasks.discard)

    async def auto_restore(self, guild, old_id, channel, rows, found, tell, actor_id=None):
        try:
            sent, total = await self.run_restore(guild, old_id, channel, rows, found, actor_id)
        except UsageError as error:
            await tell(f"Couldn't repost the backup in <#{channel.id}>: {error} Run `chatbackup restore {old_id}` to retry.")
        except discord.HTTPException:
            await tell(f"Reposting the backup in <#{channel.id}> was interrupted. Run `chatbackup restore {old_id}` "
                       "to continue from where it stopped.")
        else:
            await tell(f"Reposted {len(rows)} backed-up messages in <#{channel.id}>." if sent == total
                       else f"Stopped reposting in <#{channel.id}> after {sent} of {total} posts because the channel "
                            f"or its permissions changed. Run `chatbackup restore {old_id}` to continue.")

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.enabled = {key for key in self.enabled if key[0] != guild.id}
        self.autorestore.discard(guild.id)
        self.bots.discard(guild.id)
        self.servers.pop(guild.id, None)
        self.exempt = {key for key in self.exempt if key[0] != guild.id}
        self.pending = {key: row for key, row in self.pending.items() if key[0] != guild.id}
        async with self.writing:
            await asyncio.to_thread(forget_guild, self.root, guild.id)
