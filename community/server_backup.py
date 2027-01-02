import asyncio
import logging
from time import time

import aiohttp
import discord
from discord.ext import commands, tasks

from community import server_backup_store as store, server_settings
from community.server_load import ONE, ServerLoad, box, counted, plan
from core import at_rest, theme
from core.application_emojis import prefix, replace_leading
from core.command_input import is_server_owner
from core.command_ui import OwnedView, UsageError, card, field, safe
from core.modules import Module
from core.permissions import has_permission
from security.recovery_features import snapshot

log = logging.getLogger(__name__)
AT_ONCE = 5
PICTURE_BYTES = 80 * 1024 * 1024
SAVES = 2
LOADS = 4
STICKERS = {"png": "png", "apng": "png", "gif": "gif"}


def private_rooms(bot, guild):
    community, protection = getattr(bot, "community", None), getattr(bot, "protection", None)
    cfg = community.config(guild.id) if community else {}
    rooms = {int(channel) for kind in ("tickets", "voice_rooms") for channel in cfg.get(kind, {}) if str(channel).isdigit()}
    quarantine = getattr(protection, "quarantine", None)
    if quarantine is not None:
        data = quarantine.state.data.get(str(guild.id), {})
        rooms.update(data.get("room_ids", ()), data.get("category_ids", ()))
    return rooms


def describe_role(role):
    data = snapshot(role)
    del data["kind"], data["position"]
    secondary, tertiary = role.secondary_colour, role.tertiary_colour
    return {**data, "id": role.id, "secondary": secondary.value if secondary else None,
            "tertiary": tertiary.value if tertiary else None, "emoji": role.unicode_emoji, "icon": role.icon is not None}


def describe_channel(channel, me=None):
    data = snapshot(channel)
    if data is None:
        return None
    people = [saved for saved in data["overwrites"] if not saved["role"]]
    own = next(([saved["allow"], saved["deny"]] for saved in people if saved["id"] == me), None)
    data["overwrites"] = [saved for saved in data["overwrites"] if saved["role"]]
    for unused in ("children", "position", "synced"):
        data.pop(unused, None)
    for tag in data.get("tags", ()):
        if (tag["emoji"] or "").startswith("<"):
            tag["emoji"] = None
    if (data.get("reaction") or "").startswith("<"):
        data["reaction"] = None
    return {**data, "id": channel.id, "people": len(people) - bool(own), "own": own}


def owner_roles(guild):
    owner = guild.get_member(guild.owner_id)
    return [role.id for role in owner.roles if not role.is_default() and not role.managed] if owner else []


def describe(bot, guild):
    skipped = private_rooms(bot, guild)
    kept = [channel for channel in sorted(guild.channels, key=lambda channel: (channel.position, channel.id))
            if channel.id not in skipped and getattr(channel, "category_id", None) not in skipped]
    places = {category.id: number for number, category in enumerate(
        channel for channel in kept if isinstance(channel, discord.CategoryChannel))}
    kept.sort(key=lambda channel: places.get(getattr(channel, "category_id", None), -1))
    channels = [data for channel in kept if (data := describe_channel(channel, guild.me.id))]
    return {
        "version": 1, "guild": guild.id, "bot_role": getattr(guild.self_role, "id", None),
        "owner_roles": owner_roles(guild), "name": guild.name, "description": guild.description,
        "animated_icon": bool(guild.icon and guild.icon.is_animated()),
        "everyone": guild.default_role.permissions.value,
        "roles": [describe_role(role) for role in sorted(guild.roles, reverse=True)
                  if not role.is_default() and not role.managed],
        "categories": [data for data in channels if data["kind"] == "category"],
        "channels": [data for data in channels if data["kind"] != "category"],
        "emojis": [{"id": emoji.id, "name": emoji.name, "animated": emoji.animated, "roles": [role.id for role in emoji.roles]}
                   for emoji in guild.emojis if not emoji.managed],
        "stickers": [{"id": sticker.id, "name": sticker.name, "description": sticker.description or "",
                      "emoji": sticker.emoji or "⭐", "extension": STICKERS[sticker.format.name]}
                     for sticker in guild.stickers if sticker.format.name in STICKERS],
        "settings": {
            "system_channel": getattr(guild.system_channel, "id", None),
            "afk_channel": getattr(guild.afk_channel, "id", None), "afk_timeout": guild.afk_timeout,
            "verification_level": guild.verification_level.value,
            "explicit_content_filter": guild.explicit_content_filter.value,
            "default_notifications": guild.default_notifications.value,
        },
    }


def pictures(guild, manifest):
    if guild.icon:
        if guild.icon.is_animated():
            yield "icon", guild.icon
        yield "icon-still", guild.icon.replace(format="png")
    if guild.banner:
        yield "banner", guild.banner.replace(format="png")
    for role in guild.roles:
        if role.icon is not None and not role.managed:
            yield f"role-{role.id}", role.icon.replace(format="png")
    for kind, name in (("emojis", "emoji"), ("stickers", "sticker")):
        saved = {item["id"] for item in manifest[kind]}
        for item in getattr(guild, kind):
            if item.id in saved:
                yield f"{name}-{item.id}", item


def sentence(names):
    text = ", ".join(names[:-1]) + f" and {names[-1]}" if len(names) > 1 else names[0]
    return text[0].upper() + text[1:] + "."


def amounts(source):
    return " · ".join(counted(len(source[kind]), kind) for kind in ONE if source[kind]) or "No roles, channels or emojis"


class StopView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.danger, custom_id="serverbackup:stop")
    async def stop_load(self, interaction, button):
        if not is_server_owner(interaction.guild, interaction.user):
            await interaction.response.send_message("Only the server owner can stop this.", ephemeral=True)
            return
        found = self.cog.stop(interaction.guild_id)
        await interaction.response.send_message(
            "Stopping after the next item. Nothing already made is removed." if found else "This isn't running any more.",
            ephemeral=True)


class ConfirmLoad(OwnedView):
    def __init__(self, ctx, cog, backup):
        super().__init__(ctx)
        self.cog, self.backup = cog, backup

    @discord.ui.button(label="Confirm", style=discord.ButtonStyle.success)
    async def confirm(self, interaction, button):
        await interaction.response.defer()
        self.stop()
        try:
            channel = await self.cog.begin(self.ctx.guild.id, interaction.user.id, self.backup)
            result = card(None, f"Loading it now. Follow along in {channel.mention}.", colour=theme.SUCCESS)
        except UsageError as error:
            result = card(None, str(error), colour=theme.ERROR)
        await interaction.edit_original_response(embed=result, view=None)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(embed=card(None, "Nothing was changed.", colour=theme.NEUTRAL), view=None)


class ServerBackup(commands.Cog, name="ServerBackup"):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.box = None
        self.saving = set()
        self.loads = {}
        self.starting = set()
        self.tasks = set()

    async def cog_load(self):
        try:
            self.box = store.cipher()
        except at_rest.Unavailable:
            log.warning("Server backups are paused: no encryption key is configured.")
            return
        self.bot.add_view(StopView(self))
        self.sweep.start()
        self.keep(self.start_again())

    async def cog_unload(self):
        self.sweep.cancel()
        for task in list(self.tasks):
            task.cancel()

    def keep(self, work):
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    @tasks.loop(hours=1)
    async def sweep(self):
        try:
            await asyncio.to_thread(store.sweep, self.root)
        except store.ERRORS:
            log.warning("Old server backups couldn't be cleared.")

    def need_box(self):
        if self.box is None:
            raise UsageError("Server backups aren't set up on this copy of Actualic. The person who runs it needs to add its key.")
        return self.box

    def stop(self, guild_id):
        load = self.loads.get(guild_id)
        if load is not None:
            load.stopping = True
        return load is not None

    async def download(self, guild, manifest, path):
        missed = total = 0
        waiting = list(pictures(guild, manifest))
        for start in range(0, len(waiting), AT_ONCE):
            batch = waiting[start:start + AT_ONCE]
            results = await asyncio.gather(*(asyncio.wait_for(asset.read(), 20) for _, asset in batch), return_exceptions=True)
            ready = {}
            for (key, _), data in zip(batch, results):
                if isinstance(data, (discord.DiscordException, aiohttp.ClientError, OSError)) or (
                        isinstance(data, bytes) and total + len(data) > PICTURE_BYTES):
                    missed += 1
                elif isinstance(data, BaseException):
                    raise data
                else:
                    ready[key] = data
                    total += len(data)
            await asyncio.to_thread(store.add_pictures, path, self.box, ready)
        return missed

    async def save_server(self, guild, owner_id):
        key = self.need_box()
        if guild.id in self.saving:
            raise UsageError("This server is already being saved.")
        if len(self.saving) >= SAVES:
            raise UsageError("Actualic is busy saving other servers. Try again in a few minutes.")
        self.saving.add(guild.id)
        path = None
        try:
            if await asyncio.to_thread(store.saved_count, self.root, owner_id) >= store.PER_OWNER:
                raise UsageError(f"You already have {store.PER_OWNER} backups. Delete one first.")
            if not await asyncio.to_thread(store.room, self.root):
                raise UsageError("Actualic has no space for more backups right now. Try again another day.")
            manifest = describe(self.bot, guild)
            manifest["actualic"] = await server_settings.save(self.bot, guild, manifest)
            backup_id = store.new_id()
            path = store.folder(self.root) / f"{backup_id}.part"
            missed = await self.download(guild, manifest, path)
            if guild.owner_id != owner_id:
                raise UsageError("This server has a new owner, so the backup wasn't kept.")
            if not await asyncio.to_thread(store.save_backup, self.root, key, backup_id, owner_id, guild.id, manifest, path):
                raise UsageError(f"You already have {store.PER_OWNER} backups. Delete one first.")
            return backup_id, manifest, missed
        except store.ERRORS:
            log.warning("A server backup couldn't be saved.")
            raise UsageError("The backup couldn't be saved. Try again in a few minutes.") from None
        finally:
            self.saving.discard(guild.id)
            if path is not None:
                await asyncio.to_thread(path.unlink, missing_ok=True)

    async def find(self, owner_id, backup_id=""):
        found = await asyncio.to_thread(store.backups, self.root, self.need_box(), owner_id, backup_id.casefold() or None)
        if not found:
            raise UsageError("You don't have a backup with that ID. See yours with `.serverbackup`." if backup_id else
                             "You don't have any backups yet. Run `.serverbackup create` in the server you want to copy.")
        return found[0]

    def may_load(self, guild, owner_id, source_id):
        if not is_server_owner(guild, discord.Object(owner_id)):
            raise UsageError("Only the server owner can load a backup.")
        if guild.id == source_id:
            raise UsageError("This is the server the backup came from. Run this in your new server.")
        source = self.bot.get_guild(source_id)
        if source is not None and source.owner_id != owner_id:
            raise UsageError("That server has a new owner, so its backup can't be loaded.")
        if not has_permission(guild.me, "administrator"):
            raise UsageError("Actualic needs Administrator here to load a backup. You can take it away again afterwards.")
        if guild.id in self.loads or guild.id in self.starting:
            raise UsageError("A backup is already loading here.")
        if len(self.loads) + len(self.starting) >= LOADS:
            raise UsageError("Actualic is busy loading other servers. Try again in a few minutes.")
        quarantine = getattr(getattr(self.bot, "protection", None), "quarantine", None)
        if quarantine is not None and quarantine.records(guild.id):
            raise UsageError("Someone is quarantined here, and they'd be able to see the new channels. "
                             "Release or remove them first.")

    async def begin(self, guild_id, owner_id, backup_id):
        backup_id, source_id, _, manifest = await self.find(owner_id, backup_id)
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            raise UsageError("Actualic can't see this server any more.")
        self.may_load(guild, owner_id, source_id)
        self.starting.add(guild_id)
        try:
            job = await asyncio.to_thread(store.job, self.root, guild_id)
            again = job is not None and job["backup"] == backup_id and job["owner"] == owner_id
            if not again:
                job = {"guild": guild_id, "owner": owner_id, "backup": backup_id, "started": int(time()),
                       "made": {}, "done": [], "channel": 0}
            job.update(state="running", notes={})
            channel = guild.get_channel(job["channel"]) or await self.progress_channel(guild)
            job.update(channel=channel.id, message=0)
            load = ServerLoad(self.bot, self.root, self.box, guild, manifest, job, resumed=again)
            load.view = StopView(self)
            try:
                load.message = await channel.send(embed=load.embed(), view=load.view)
            except discord.HTTPException:
                raise UsageError(f"Actualic couldn't post in {channel.mention}.") from None
            job["message"] = load.message.id
            await asyncio.to_thread(store.start_job, self.root, job)
            self.run(load)
            return channel
        finally:
            self.starting.discard(guild_id)

    async def progress_channel(self, guild):
        try:
            return await guild.create_text_channel(
                "server-backup", reason="Showing a server backup's progress",
                overwrites={guild.default_role: discord.PermissionOverwrite(view_channel=False),
                            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True)})
        except discord.HTTPException:
            raise UsageError("Actualic couldn't make a channel to show the progress in.") from None

    def run(self, load):
        self.loads[load.guild.id] = load

        async def work():
            try:
                await load.run()
            finally:
                self.loads.pop(load.guild.id, None)

        self.keep(work())

    async def start_again(self):
        try:
            await self.carry_on()
        except store.ERRORS:
            log.warning("Interrupted server backup loads couldn't be read.")

    async def carry_on(self):
        await self.bot.wait_until_ready()
        for job in await asyncio.to_thread(store.running_jobs, self.root):
            if job["guild"] in self.loads or job["guild"] in self.starting:
                continue
            guild = self.bot.get_guild(job["guild"])
            found = await asyncio.to_thread(store.backups, self.root, self.box, job["owner"], job["backup"])
            if guild is None or not found:
                job["state"] = "stopped"
                await asyncio.to_thread(store.update_job, self.root, job)
                continue
            load = ServerLoad(self.bot, self.root, self.box, guild, found[0][3], job, resumed=True)
            load.view = StopView(self)
            channel = guild.get_channel(job["channel"])
            if channel is not None:
                load.message = channel.get_partial_message(job["message"])
            self.run(load)

    @commands.group(name="serverbackup", aliases=["backupserver"], invoke_without_command=True, case_insensitive=True)
    async def serverbackup(self, ctx, *, choice: str = ""):
        """Copy a server you own into a new one. See your saved backups."""
        p = ctx.clean_prefix
        if choice:
            raise UsageError(f"Use `{p}serverbackup create`, `{p}serverbackup load <ID>`, `{p}serverbackup delete <ID>` "
                             f"or `{p}serverbackup stop`.")
        saved = await asyncio.to_thread(store.backups, self.root, self.need_box(), ctx.author.id)
        embed = card(box("Server backups"), "Save how a server is set up, then load it into a new one you own.",
                     colour=theme.INFORMATION)
        for backup_id, _, created, manifest in saved:
            field(embed, safe(manifest["name"], 100), f"`{backup_id}` · saved <t:{created}:R> · deleted "
                  f"<t:{created + store.KEEP_DAYS * 86400}:R>\n{amounts(manifest)}", inline=False)
        field(embed, "How to use it", f"1. In the old server · `{p}serverbackup create`\n"
              f"2. In the new server · `{p}serverbackup load`", inline=False)
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @serverbackup.command(name="create", aliases=["save"])
    @commands.guild_only()
    @commands.cooldown(2, 600, commands.BucketType.guild)
    async def create(self, ctx):
        """Server owner: save this server's roles, channels, emojis, look and Actualic settings."""
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can back up this server.")
        self.need_box()
        async with ctx.typing():
            backup_id, manifest, missed = await self.save_server(ctx.guild, ctx.author.id)
        embed = card(box("Backup saved"), f"**{safe(manifest['name'], 100)}** · `{backup_id}`\n{amounts(manifest)}",
                     colour=theme.SUCCESS)
        field(embed, prefix("log_plus", "Load it"), f"In your new server, run `{ctx.clean_prefix}serverbackup load {backup_id}`.", inline=False)
        people = sum(item["people"] for item in manifest["categories"] + manifest["channels"])
        field(embed, prefix("log_note", "Actualic's setup"), sentence(server_settings.included(manifest["actualic"])), inline=False)
        left = ["Members and their roles, messages, other bots and who Actualic trusts", "Sticky messages and social feeds"]
        if people:
            left.append(f"{people} channel permission{'' if people == 1 else 's'} given to one person or bot")
        panels = manifest["actualic"].get("missed", 0)
        if panels:
            left.append(f"{panels} ticket or role panel{'' if panels == 1 else 's'} Actualic couldn't find")
        if missed:
            left.append(f"{missed} picture{'' if missed == 1 else 's'} that couldn't be downloaded")
        field(embed, prefix("log_minus", "Not included"), "\n".join(f"• {line}" for line in left), inline=False)
        if ctx.guild.icon:
            embed.set_thumbnail(url=ctx.guild.icon.url)
        embed.set_footer(text=f"Kept for {store.KEEP_DAYS} days, even if this server is deleted. Only you can use it.")
        await ctx.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    @serverbackup.command(name="load")
    @commands.guild_only()
    async def load(self, ctx, backup_id: str = ""):
        """Server owner: add everything from a backup to this server. You confirm it first."""
        backup_id, source_id, created, manifest = await self.find(ctx.author.id, backup_id)
        self.may_load(ctx.guild, ctx.author.id, source_id)
        job = await asyncio.to_thread(store.job, self.root, ctx.guild.id)
        again = job is not None and job["backup"] == backup_id and job["owner"] == ctx.author.id
        view = ConfirmLoad(ctx, self, backup_id)
        view.message = await ctx.send(embed=self.preview(ctx.guild, manifest, created, job["made"] if again else {}),
                                      view=view, allowed_mentions=discord.AllowedMentions.none())

    def preview(self, guild, manifest, created, made):
        items, left = plan(manifest, guild, made)
        embed = card(box("Load this backup?"), f"**{safe(manifest['name'], 100)}**, saved <t:{created}:R>, into "
                     f"**{safe(guild.name, 100)}**.\nNothing already here is deleted.", colour=theme.WARNING)
        if made:
            field(embed, "Carrying on", "This was loaded here before, so anything it already made is skipped.", inline=False)
        field(embed, prefix("log_plus", "Adds"), amounts(items), inline=False)
        field(embed, prefix("log_note", "Changes"), "The server's name, icon and safety settings, and what @everyone can do.", inline=False)
        saved = manifest.get("actualic")
        if saved:
            warning = "\n**It can act on people as soon as it's done.**" if server_settings.enforces(saved) else ""
            field(embed, prefix("log_note", "Replaces Actualic's settings here"),
                  sentence(server_settings.included(saved)) + warning, inline=False)
        elif saved is None:
            field(embed, "Actualic's settings", "This backup is too old to have them. To copy them too, run "
                  "`.serverbackup create` again in the old server.", inline=False)
        strong = [role["name"] for role in manifest["roles"] if role["permissions"] & 8]
        if manifest["everyone"] & 8:
            strong.insert(0, "@everyone")
        if strong:
            more = f" and {len(strong) - 10} more" if len(strong) > 10 else ""
            field(embed, replace_leading("⚠️ Roles with Administrator"), ", ".join(safe(name, 60) for name in strong[:10]) + more, inline=False)
        full = [counted(number, kind) for kind, number in left.items() if number]
        if full:
            field(embed, "Won't fit", ", ".join(full) + ". This server doesn't have enough free spaces.", inline=False)
        return embed

    @serverbackup.command(name="stop")
    @commands.guild_only()
    async def stop_command(self, ctx):
        """Server owner: stop the backup that's loading here."""
        if not is_server_owner(ctx.guild, ctx.author):
            raise UsageError("Only the server owner can stop this.")
        if not self.stop(ctx.guild.id):
            raise UsageError("No backup is loading here.")
        await ctx.send(embed=card(None, "Stopping after the next item. Nothing already made is removed.",
                                  colour=theme.SUCCESS))

    @serverbackup.command(name="delete", aliases=["remove"])
    async def delete(self, ctx, backup_id: str):
        """Delete one of your backups for good."""
        result = await asyncio.to_thread(store.delete_backup, self.root, ctx.author.id, backup_id.casefold())
        if result == "busy":
            raise UsageError("That backup is being loaded right now. Stop it first.")
        if result == "missing":
            raise UsageError(f"You don't have a backup with that ID. See yours with `{ctx.clean_prefix}serverbackup`.")
        await ctx.send(embed=card(None, "That backup is deleted.", colour=theme.SUCCESS))


MODULE = Module(
    name="server-backup",
    title="Server backups",
    summary="Copies a server's roles, channels, emojis, look and Actualic settings into a new one.",
    category="Server tools",
    cogs=(lambda ctx: ServerBackup(ctx.bot, ctx.runtime),),
    background=True,
    configurable=False,
    files=("community/server_backup.py", "community/server_backup_store.py", "community/server_load.py",
           "community/server_settings.py"),
    forget_member=store.forget_member,
    forget_guild=store.forget_guild,
)
