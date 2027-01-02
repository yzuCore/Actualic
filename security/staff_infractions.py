import asyncio

import discord

from community.log_cards import person, picture
from core import application_emojis as icons, theme
from core.command_ui import OwnedView, UsageError, card, safe
from security.staff_commands import STAFF_ACTION_STYLE

CHOICES = ("infraction", "strike", "demotion", "suspension", "termination")
NAMES = {"infraction": "Warning"}
NO_REASON = "No reason provided."


def name_of(kind):
    return NAMES.get(kind, kind.title())


def ordinal(number):
    ending = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{ending}"


def infraction_log(kind, number, target, actor, reason, count):
    _, emoji, colour = STAFF_ACTION_STYLE[kind]
    name = name_of(kind)
    embed = card(icons.prefix(emoji, name, limit=256),
                 f"{person(target)}\n>>> {safe(reason, 1000)}", colour=colour)
    embed.add_field(name="\u200b", value=icons.prefix("log_by", f"By <@{actor.id}>"), inline=False)
    if url := picture(target):
        embed.set_thumbnail(url=url)
    embed.set_footer(text=f"Case {number}" + (f" · {ordinal(count)} {name.casefold()}" if count > 1 else ""))
    embed.timestamp = discord.utils.utcnow()
    return embed


def log_channel(ops, guild):
    saved = ops.config(guild).get("staff", {}).get("channel")
    return guild.get_channel(int(saved)) if saved else None


async def record_infraction(ops, guild, actor, target, kind, reason):
    number = await ops.staff_action(guild, actor, "infraction", target, reason,
                                    outcome=None if kind == "infraction" else kind)
    if not ops.config(guild).get("staff", {}).get("channel"):
        return number, None
    channel = log_channel(ops, guild)
    try:
        ops.staff_only(guild, channel)
        count = await ops.infraction_count(guild, target.id, kind)
        await channel.send(embed=infraction_log(kind, number, target, actor, reason, count),
                           allowed_mentions=discord.AllowedMentions.none())
    except (UsageError, discord.HTTPException):
        return number, "I couldn't post it in the infraction channel. Check it still exists, that only staff can see it and that I can send there."
    return number, f"Logged in {channel.mention}."


class ReasonForm(discord.ui.Modal):
    def __init__(self, view):
        super().__init__(title="Reason", timeout=600)
        self.view = view
        self.reason = discord.ui.TextInput(style=discord.TextStyle.paragraph, max_length=1000, required=False,
                                           default=view.reason or None, placeholder="What happened?")
        self.add_item(discord.ui.Label(text="Reason", component=self.reason))

    async def on_submit(self, interaction):
        self.view.reason = self.reason.value.strip()
        await self.view.show(interaction)


class PunishmentMenu(discord.ui.Select):
    def __init__(self, current):
        super().__init__(placeholder="Choose a punishment", row=1, options=[
            discord.SelectOption(label=name_of(kind), value=kind, default=kind == current,
                                 emoji=icons.icon(STAFF_ACTION_STYLE[kind][1])) for kind in CHOICES])

    async def callback(self, interaction):
        view = self.view
        view.kind = self.values[0]
        view.remove_item(self)
        await view.show(interaction)


class InfractionCard(OwnedView):
    def __init__(self, ctx, ops, target, reason=""):
        super().__init__(ctx)
        self.ops, self.target, self.reason, self.busy = ops, target, reason.strip()[:1000], False
        self.kind = "infraction"
        self.complete.emoji = icons.icon("reply_success", "✅")
        self.change.emoji = icons.icon("staff_hammer", "🔨")
        self.explain.emoji = icons.icon("log_plus", "➕")
        self.explain.label = self.reason_label()

    def reason_label(self):
        return "Edit Reason" if self.reason else "Add Reason"

    def embed(self):
        channel = log_channel(self.ops, self.ctx.guild)
        where = (f"Complete logs it in {channel.mention}." if channel else
                 f"There's no log channel yet. Choose one with `{self.ctx.clean_prefix}staff channel #channel`.")
        embed = card(None, f"### {icons.prefix('mod_warn', f'Infracting <@{self.target.id}>')}\n"
                     f"**Punishment**\n{name_of(self.kind)}\n\n**Reason**\n{safe(self.reason or NO_REASON, 1000)}\n\n"
                     f"-# {where} Their Discord roles stay as they are.", colour=None)
        if url := picture(self.target):
            embed.set_thumbnail(url=url)
        return embed

    async def show(self, interaction):
        if self.busy or self.is_finished():
            await interaction.response.send_message("This one is already recorded or has expired.", ephemeral=True)
            return
        self.explain.label = self.reason_label()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="Complete", style=discord.ButtonStyle.secondary)
    async def complete(self, interaction, _):
        await self.finish(interaction, self.kind, self.reason or NO_REASON)

    @discord.ui.button(label="Change Punishment", style=discord.ButtonStyle.secondary)
    async def change(self, interaction, _):
        menu = next((item for item in self.children if isinstance(item, PunishmentMenu)), None)
        if menu:
            self.remove_item(menu)
        else:
            self.add_item(PunishmentMenu(self.kind))
        await self.show(interaction)

    @discord.ui.button(label="Add Reason", style=discord.ButtonStyle.secondary)
    async def explain(self, interaction, _):
        await interaction.response.send_modal(ReasonForm(self))

    async def finish(self, interaction, kind, reason):
        await interaction.response.defer()
        if self.busy or self.is_finished():
            await interaction.followup.send("This one is already recorded.", ephemeral=True)
            return
        self.busy = True
        guild = self.ctx.guild
        try:
            if self.ctx.bot.feature_state.data.get("maintenance") or getattr(self.ctx.bot, "staff_ops", None) is not self.ops:
                raise UsageError("These buttons have expired. Run the command again.")
            actor, target = await asyncio.gather(guild.fetch_member(interaction.user.id), guild.fetch_member(self.target.id))
            number, note = await record_infraction(self.ops, guild, actor, target, kind, reason)
        except (UsageError, ValueError, discord.HTTPException, OSError) as error:
            self.busy = False
            await interaction.followup.send(str(error) if isinstance(error, (UsageError, ValueError)) else
                                            "That couldn't be saved. Check they're still in the server, then try again.", ephemeral=True)
            return
        self.stop()
        name = name_of(kind)
        done = card(None, icons.prefix("reply_success", f"**{name}** recorded for {person(target)}.") + (f"\n{note}" if note else "")
                    + f"\n-# Case {number} · `{self.ctx.clean_prefix}staff records {number}`", colour=theme.SUCCESS)
        await interaction.edit_original_response(embed=done, view=None)
