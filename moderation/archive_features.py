import asyncio
import discord
from discord.ext import commands
from core.command_ui import OwnedView, card
from security.protection_common import (
    StateFile,
    administrator,
    encode_overwrites,
    private_overwrites,
    compatible_private_overwrites,
)


class ArchiveManager:
    def __init__(self, root):
        self.state = StateFile(root / "archive_state.json")
        self.guard = asyncio.Lock()

    async def run(self, ctx):
        async with self.guard:
            guild = ctx.guild
            actor = await guild.fetch_member(ctx.author.id)
            if not administrator(actor) or not administrator(guild.me):
                raise commands.CheckFailure(
                    "Both requester and bot must have Administrator for administrator-only archives."
                )
            channel = await guild.fetch_channel(ctx.channel.id)
            if (
                not isinstance(channel, discord.TextChannel)
                or channel.type != discord.ChannelType.text
            ):
                raise commands.BadArgument("Use a normal server text channel.")
            saved = dict(self.state.data.get(str(guild.id), {}))
            records = dict(saved.get("channels", {}))
            if str(channel.id) in records:
                raise commands.BadArgument(
                    "This channel already has an archive operation recorded. Review its saved status before retrying."
                )
            overwrites = private_overwrites(guild)
            category = guild.get_channel(saved.get("category_id", 0))
            if category is not None:
                category = await guild.fetch_channel(category.id)
                if not isinstance(
                    category, discord.CategoryChannel
                ) or not compatible_private_overwrites(category, overwrites):
                    raise commands.BadArgument(
                        "The saved archive category permissions changed. Review it first; no channel was modified."
                    )
            if category is not None and channel.category_id == category.id:
                raise commands.BadArgument(
                    "This channel is already in the archive category."
                )
            if category is None:
                category = next(
                    (
                        c
                        for c in guild.categories
                        if c.name.casefold() in ("archives", "actualic archives")
                        and compatible_private_overwrites(c, overwrites)
                        and len(c.channels) < 50
                    ),
                    None,
                )
            if category is None or len(category.channels) >= 50:
                category = await guild.create_category(
                    (
                        "Archives"
                        if not any(
                            c.name.casefold() == "archives" for c in guild.categories
                        )
                        else "Actualic Archives"
                    ),
                    overwrites=overwrites,
                    reason=f"Actualic archive requested by {actor.id}",
                )
            if channel.category_id == category.id:
                raise commands.BadArgument(
                    "Choose a channel outside the archive category."
                )
            record = {
                "status": "prepared",
                "old_id": channel.id,
                "name": channel.name,
                "category_id": channel.category_id,
                "position": channel.position,
                "overwrites": encode_overwrites(channel),
                "new_id": None,
                "archive_id": category.id,
            }
            records[str(channel.id)] = record
            saved.update(category_id=category.id, channels=records)
            await asyncio.to_thread(self.state.put, guild.id, saved)
            replacement = await channel.clone(
                name=channel.name,
                category=channel.category,
                reason=f"Actualic archive replacement requested by {actor.id}",
            )
            record.update(new_id=replacement.id, status="replacement_created")
            await asyncio.to_thread(self.state.put, guild.id, saved)
            await replacement.edit(
                category=channel.category,
                position=channel.position,
                reason="Preserve original channel placement",
            )
            # Explicit overwrites remove old role/member allows. Equal category overwrites
            # make the archived channel synced without relying on stale old settings.
            archived = await channel.edit(
                category=category,
                overwrites=overwrites,
                reason=f"Archived by {actor.id}; replacement {replacement.id}",
            )
            if archived is None or not compatible_private_overwrites(
                archived, overwrites
            ):
                raise RuntimeError(
                    "Archive privacy could not be verified. Review the recorded channels."
                )
            record["status"] = "complete"
            await asyncio.to_thread(self.state.put, guild.id, saved)
            return replacement, channel.id


class ArchiveView(OwnedView):
    def __init__(self, ctx, manager):
        super().__init__(ctx)
        self.manager, self.used = manager, False

    @discord.ui.button(label="Archive and replace", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if not await self.interaction_check(interaction):
            return
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation has expired or was already used.", ephemeral=True
            )
            return
        self.used = True
        self.stop()
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        try:
            replacement, old_id = await self.manager.run(self.ctx)
        except (
            commands.CommandError,
            discord.HTTPException,
            OSError,
            RuntimeError,
        ) as error:
            reason = (
                str(error)
                if isinstance(error, commands.CommandError)
                else "The operation could not finish. Nothing was deleted. Review the old channel, any replacement, and archive_state.json before retrying."
            )
            await interaction.followup.send(reason, ephemeral=True)
            return
        await interaction.followup.send(
            f"Archived channel `{old_id}` for administrators. Fresh channel: {replacement.mention}. Messages and threads remain in the archive.",
            ephemeral=True,
        )
        try:
            await replacement.send(
                embed=card(
                    "Fresh channel",
                    "The previous channel and its history are preserved in the administrator-only archive.",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.HTTPException:
            pass

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if not await self.interaction_check(interaction):
            return
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation was already used or expired.", ephemeral=True
            )
            return
        self.used = True
        self.stop()
        await interaction.response.edit_message(
            content="Archive cancelled.", embed=None, view=None
        )


def install_archive_command(bot, root):
    manager = ArchiveManager(root)
    bot.archive_manager = manager

    @bot.command(
        help="Preserve this channel in an administrator-only archive and create a fresh copy. Requires confirmation; deletes no history."
    )
    @commands.guild_only()
    @commands.has_permissions(administrator=True)
    @commands.bot_has_permissions(administrator=True)
    async def archivenuke(ctx):
        if (
            not isinstance(ctx.channel, discord.TextChannel)
            or ctx.channel.type != discord.ChannelType.text
        ):
            await ctx.send("Use this in a normal server text channel.")
            return
        view = ArchiveView(ctx, manager)
        view.message = await ctx.send(
            embed=card(
                "Archive and replace this channel?",
                f"{ctx.channel.mention} will become administrator-only. A new channel keeps its name, settings and original placement. History and threads stay in the archive. Integrations and saved channel IDs still point to the old channel. Nothing is deleted.",
                ctx=ctx,
            ),
            view=view,
        )
