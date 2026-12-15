"""Who is in quarantine, the roles they had, and giving those roles back."""

import copy

import discord
from discord.ext import commands

from core import theme
from core.command_input import is_server_owner
from core.command_ui import OwnedView, safe, UsageError, card, field
from security.protection_common import administrator
from security.protection_rules import preset_changes


class EnableQuarantineView(OwnedView):
    def __init__(self, ctx, service, preset=None):
        super().__init__(ctx)
        self.service = service
        self.preset = preset
        self.snapshot = copy.deepcopy(service.config(ctx.guild.id))
        self.legacy_snapshot = copy.deepcopy(
            service.legacy().get(str(ctx.guild.id), {})
        )
        self.used = False

    @discord.ui.button(
        label="Enable automatic quarantine", style=discord.ButtonStyle.danger
    )
    async def confirm(self, interaction, button):
        if not is_server_owner(self.ctx.guild, interaction.user):
            await interaction.response.send_message("Only the server owner can enable automatic quarantine.", ephemeral=True)
            return
        if not await self.interaction_check(interaction):
            return
        if self.used or self.is_finished():
            await interaction.response.send_message(
                "This confirmation was already used or expired.", ephemeral=True
            )
            return
        if getattr(interaction, "guild_id", self.ctx.guild.id) != self.ctx.guild.id:
            await interaction.response.send_message("Open the confirmation in this server.", ephemeral=True)
            return
        self.used = True
        self.stop()
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        actor = await self.ctx.guild.fetch_member(interaction.user.id)
        if not is_server_owner(self.ctx.guild, actor) or not administrator(self.ctx.guild.me):
            await interaction.followup.send(
                "Only the server owner can enable this, and Actualic needs Administrator.",
                ephemeral=True,
            )
            return
        if self.snapshot != self.service.config(
            self.ctx.guild.id
        ) or self.legacy_snapshot != self.service.legacy().get(
            str(self.ctx.guild.id), {}
        ):
            await interaction.followup.send(
                "Protection settings changed. Run ?antinuke quarantine again to review the current settings.",
                ephemeral=True,
            )
            return
        try:
            self.service.validate_antinuke(self.ctx.guild, "quarantine")
            changes = preset_changes(self.preset) if self.preset else {}
            reviewed = self.snapshot

            def enable(cfg):
                if cfg != reviewed:
                    raise UsageError("Protection settings changed.")
                return {"antinuke": "quarantine", **changes}

            await self.service.change(self.ctx.guild.id, enable)
        except commands.CommandError, OSError, RuntimeError:
            await interaction.followup.send(
                "Could not enable quarantine. Check the alert channel and saved settings.",
                ephemeral=True,
            )
            return
        await interaction.followup.send(
            "Automatic quarantine enabled for the reviewed audit threshold and exemptions.",
            ephemeral=True,
        )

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
            content="Automatic quarantine was not enabled.", embed=None, view=None
        )


class QuarantineRecords(OwnedView):
    PAGE_SIZE = 10

    def __init__(self, ctx, manager):
        super().__init__(ctx)
        self.manager, self.page = manager, 0
        self.selection = None

    def current(self):
        rows = list(self.manager.records(self.ctx.guild.id).items())
        self.page = min(max(0, self.page), max(0, (len(rows) - 1) // self.PAGE_SIZE))
        return rows

    def render(self):
        rows = self.current()
        display = []
        self.pick.options = []
        for uid, item in rows[
            self.page * self.PAGE_SIZE : (self.page + 1) * self.PAGE_SIZE
        ]:
            member = self.ctx.guild.get_member(int(uid))
            name = member.display_name if member else "Unavailable member"
            room = (
                self.ctx.guild.get_channel(item["room_id"])
                if item.get("room_id")
                else None
            )
            room_name = "#" + room.name if room else "No quarantine channel"
            state = item.get("status", "Unknown")
            if state == "releasing":
                if (self.ctx.guild.id, int(uid)) not in self.manager.releasing:
                    state = "Release interrupted · retry available"
                else:
                    state = "Release in progress"
            elif state == "release_partial":
                state = "Release incomplete · retry available"
            display.append(
                f"**{safe(name, 65)}** · {safe(room_name, 65)}\n{safe(state.replace('_', ' '), 65).capitalize()}"
            )
            self.pick.append_option(
                discord.SelectOption(
                    label=name[:80], description=room_name[:80], value=str(uid)
                )
            )
        self.pick.disabled = not self.pick.options
        if self.pick.disabled:
            self.pick.append_option(
                discord.SelectOption(label="No active records", value="empty")
            )
        self.previous.disabled = self.page == 0
        self.next.disabled = (self.page + 1) * self.PAGE_SIZE >= len(rows)
        self.release_selected.disabled = self.details.disabled = self.selection is None
        if self.selection:
            for option in self.pick.options:
                option.default = option.value == self.selection[0]
        embed = card(
            "Quarantine",
            "\n\n".join(display) or "No active quarantines.",
            colour=theme.SECURITY,
        )
        if len(rows) > self.PAGE_SIZE:
            embed.set_footer(text=f"Page {self.page+1}/{(len(rows)+9)//10}")
        else:
            embed.remove_footer()
        embed.timestamp = None
        return embed

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        member = self.ctx.guild.get_member(interaction.user.id)
        if interaction.guild_id is not None or not administrator(member):
            await interaction.response.send_message(
                "Administrator is required.", ephemeral=True
            )
            return False
        return True

    @discord.ui.select(placeholder="Choose a member to review")
    async def pick(self, interaction, select):
        uid = select.values[0]
        entry = self.manager.records(self.ctx.guild.id).get(uid)
        if entry is None:
            await interaction.response.send_message(
                "That record is no longer active.", ephemeral=True
            )
            return
        self.selection = (uid, entry.get("room_id"))
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Previous")
    async def previous(self, interaction, button):
        self.page -= 1
        self.selection = None
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Next")
    async def next(self, interaction, button):
        self.page += 1
        self.selection = None
        await interaction.response.edit_message(embed=self.render(), view=self)

    @discord.ui.button(label="Case details")
    async def details(self, interaction, button):
        selection = self.selection
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = self.ctx.guild
        try:
            actor = await guild.fetch_member(interaction.user.id)
        except discord.HTTPException:
            actor = None
        if not administrator(actor):
            await interaction.followup.send(
                "Administrator access is required.", ephemeral=True
            )
            return
        uid, room_id = selection or (None, None)
        entry = self.manager.records(guild.id).get(uid)
        if not entry or entry.get("room_id") != room_id:
            await interaction.followup.send(
                "That case changed. Choose it again.", ephemeral=True
            )
            return
        member = guild.get_member(int(uid))
        room = guild.get_channel(room_id) if room_id else None
        name = safe(member.display_name, 60) if member else "Unavailable member"
        reason = safe(entry.get("reason") or "No reason recorded.", 800)
        embed = card(f"Quarantine · {name}", reason, colour=theme.SECURITY)
        if room:
            field(embed, "Quarantine channel", room.mention)
        field(embed, "Saved roles", str(len(entry.get("roles", ()))))
        embed.remove_footer()
        await interaction.followup.send(
            embed=embed, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
        )

    @discord.ui.button(label="Confirm release", style=discord.ButtonStyle.danger)
    async def release_selected(self, interaction, button):
        selection, self.selection = self.selection, None
        if selection is None:
            await interaction.response.send_message(
                "Choose an active record first.", ephemeral=True
            )
            return
        uid, room_id = selection
        await interaction.response.defer(ephemeral=True)
        try:
            try:
                result = await self.manager.release(
                    self.ctx, int(uid), expected_room=room_id, reviewed=True
                )
            except (commands.CheckFailure, UsageError) as error:
                result = str(error)
            await interaction.followup.send(
                result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
            )
        finally:
            if self.message:
                try:
                    await self.message.edit(embed=self.render(), view=self)
                except discord.HTTPException:
                    pass  # A deleted or inaccessible DM does not alter release state.


class QuarantineCleanup(OwnedView):
    """Archive or delete quarantine channels nobody is held in any more."""

    PAGE = 25

    def __init__(self, ctx, manager):
        super().__init__(ctx)
        self.manager, self.page, self.chosen = manager, 0, set()
        self.asking = False  # Delete was pressed once and is waiting for a second press.
        self.busy = False
        self.note = ""
        self.refresh()

    def refresh(self):
        self.rooms = self.manager.old_rooms(self.ctx.guild)
        self.chosen &= {room.id for room in self.rooms}
        pages = max(1, -(-len(self.rooms) // self.PAGE))
        self.page = min(self.page, pages - 1)
        shown = self.rooms[self.page * self.PAGE:(self.page + 1) * self.PAGE]
        self.pick.disabled = not shown or self.busy
        self.pick.options = [
            discord.SelectOption(
                label=f"#{room.name}"[:100], value=str(room.id), default=room.id in self.chosen,
                description=f"{room.created_at:%d %b %Y}" + (" · archived" if self.manager.is_archived(room) else ""))
            for room in shown] or [discord.SelectOption(label="No old channels", value="none")]
        self.pick.max_values = len(self.pick.options)
        self.everything.disabled = self.busy or not self.rooms or len(self.chosen) == len(self.rooms)
        self.archive.disabled = self.busy or not any(
            room.id in self.chosen and not self.manager.is_archived(room) for room in self.rooms)
        self.delete.disabled = self.busy or not self.chosen
        self.delete.label = f"Yes, delete {len(self.chosen)} for good" if self.asking else "Delete"
        self.previous.disabled = self.busy or not self.page
        self.next.disabled = self.busy or self.page + 1 >= pages

    def embed(self):
        count = len(self.rooms)
        text = (f"**{count} old channel{'s' * (count != 1)}** · {len(self.chosen)} chosen" if count
                else "There are no old quarantine channels to tidy up.")
        if self.asking:
            text += "\n\nDeleting removes these channels and their messages. **This can't be undone.**"
        if self.note:
            text += f"\n\n{self.note}"
        embed = card("Old quarantine channels", text, colour=theme.SECURITY)
        if count:
            field(embed, "Archive", "Keeps the messages in a staff-only category.", inline=False)
        embed.set_footer(text="Channels with someone in quarantine aren't listed")
        embed.timestamp = None
        return embed

    async def redraw(self, interaction):
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    async def work(self, interaction, action, done):
        guild = self.ctx.guild
        if self.busy:
            await interaction.response.send_message("That's already running.", ephemeral=True)
            return
        rooms = [room for room in self.rooms if room.id in self.chosen]
        self.busy, self.asking, self.note = True, False, f"Working through {len(rooms)}…"
        await self.redraw(interaction)
        finished = failed = 0
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if not administrator(actor):
                self.note = "You need Administrator to do that."
                return
            for room in rooms:
                try:
                    finished += bool(await action(guild, room, actor))
                except discord.NotFound:
                    finished += 1
                except (discord.HTTPException, OSError):
                    failed += 1
            self.note = f"{done} {finished} channel{'s' * (finished != 1)}."
            if failed:
                self.note += f" {failed} couldn't be changed. Check Actualic's permissions there."
            if left := len(rooms) - finished - failed:
                self.note += f" {left} skipped because someone is being held there again."
        finally:
            self.busy = False
            self.chosen.clear()
            self.refresh()
            try:
                await interaction.edit_original_response(embed=self.embed(), view=self)
            except discord.HTTPException:
                pass

    @discord.ui.select(placeholder="Choose channels", min_values=0, row=0,
                       options=[discord.SelectOption(label="No old channels", value="none")])
    async def pick(self, interaction, select):
        shown = {int(option.value) for option in select.options if option.value != "none"}
        self.chosen = self.chosen - shown | {int(value) for value in select.values if value != "none"}
        self.asking, self.note = False, ""
        await self.redraw(interaction)

    @discord.ui.button(label="Choose all", row=1)
    async def everything(self, interaction, button):
        self.chosen = {room.id for room in self.rooms}
        self.asking, self.note = False, ""
        await self.redraw(interaction)

    @discord.ui.button(label="Archive", style=discord.ButtonStyle.primary, row=1)
    async def archive(self, interaction, button):
        await self.work(interaction, self.manager.archive_room, "Archived")

    @discord.ui.button(label="Delete", style=discord.ButtonStyle.danger, row=1)
    async def delete(self, interaction, button):
        if not self.asking:
            self.asking = True
            await self.redraw(interaction)
            return
        await self.work(interaction, self.manager.delete_room, "Deleted")

    @discord.ui.button(label="Previous", row=2)
    async def previous(self, interaction, button):
        self.page -= 1
        await self.redraw(interaction)

    @discord.ui.button(label="Next", row=2)
    async def next(self, interaction, button):
        self.page += 1
        await self.redraw(interaction)
