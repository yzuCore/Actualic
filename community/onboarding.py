import logging
import sqlite3
from time import monotonic

import discord
from discord import app_commands
from discord.ext import commands

from core import theme
from core.application_emojis import icon
from core.command_ui import OwnedView, UsageError, card, field
from community.events import LOG_GROUPS
from community.server_setup import (
    APPLYING,
    everything_guide,
    everything_steps,
    extra_steps,
    EXTRAS,
    chosen,
    glyph,
    GUIDE,
    guide_embed,
    LOG_LAYOUTS,
    NEW,
    owner_check,
    plan,
    run_setup,
    SPOT_LABELS,
    start_protection,
    unchosen,
    welcome_channel,
)

log = logging.getLogger(__name__)

WEBSITE = "https://actualic.net"
DASHBOARD = "https://dashboard.actualic.net"
SUPPORT = "https://discord.gg/MzY8UuR2RN"
SOURCE = "https://github.com/yzuCore/Actualic"
MENTION_COOLDOWN = 30
PRESETS = {
    "everything": ("Everything", "Protection, music and every community feature", tuple(EXTRAS)),
    "community": ("Community", "Welcomes, levels, starboard, suggestions and a server log",
                  ("welcome", "levels", "starboard", "suggestions", "logging")),
    "gaming": ("Gaming", "Welcomes, levels, starboard and voice rooms",
               ("welcome", "levels", "starboard", "voicerooms")),
    "music": ("Music and hangouts", "Levels and voice rooms, with music and Last.fm",
              ("levels", "voicerooms")),
    "support": ("Support", "Tickets, suggestions, welcomes and a server log",
                ("welcome", "suggestions", "tickets", "logging")),
    "protection": ("Protection only", "Alerts and filters, without community features", ()),
}
LITERALLY = "literally"

FEATURES = (
    ("mod_ban", "Moderation", "warnings, timeouts, bans, cases and appeals"),
    ("security_panic", "Protection", "anti-nuke, raid alerts, scam links and quarantine"),
    ("music_play", "Music", "play from links or search, with queue controls"),
    ("lastfm_brand", "Last.fm", "now playing, charts, milestones and Wrapped"),
    ("starboard_star", "Community", "levels, greetings, starboard and voice rooms"),
    ("diag_server", "Server tools", "tickets, logging, personas and the dashboard"),
)


def guild_prefix(bot, guild):
    community = getattr(bot, "community", None)
    if community is None or guild is None:
        return "."
    return community.guild_prefix(guild.id)


def info_embed(bot, guild, *, joined=False, back=False, look=True):
    prefix = guild_prefix(bot, guild)
    title = "Good to be back" if back else "Thanks for adding Actualic" if joined else "Hi, I'm Actualic"
    embed = card(
        f"{glyph('reply_help')}{title}",
        ("Your settings are back on, as you left them. " if back else "") + f"My prefix here is `{prefix}`. Start with `{prefix}help`."
        + ("" if look else f"\nI couldn't put my look back on. Choose it again with `{prefix}persona`."),
        colour=theme.PRIMARY,
    )
    embed.timestamp = None
    field(embed, "What I can do", "\n".join(
        f"{glyph(name)}**{label}** · {text}" for name, label, text in FEATURES), inline=False)
    if not back:
        field(embed, "Get set up",
              f"The server owner can press **Set up Actualic** or run `{prefix}autosetup`. "
              "Nothing is turned on until then.",
              inline=False)
    field(embed, "Links", f"[Website]({WEBSITE}) · [Dashboard]({DASHBOARD}) · [Support server]({SUPPORT})",
          inline=False)
    me = getattr(guild, "me", None) or getattr(bot, "user", None)
    avatar = getattr(getattr(me, "display_avatar", None), "url", None)
    if avatar:
        embed.set_thumbnail(url=avatar)

    return embed


class SetupButton(discord.ui.DynamicItem[discord.ui.Button], template=r"actualic:autosetup"):
    def __init__(self):
        super().__init__(discord.ui.Button(
            label="Set up Actualic", style=discord.ButtonStyle.success,
            custom_id="actualic:autosetup", emoji=icon("reply_success")))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls()

    async def callback(self, interaction):
        await open_autosetup(interaction)


def info_view(bot):
    view = discord.ui.View(timeout=None)
    view.add_item(SetupButton())
    view.add_item(discord.ui.Button(label="Website", url=WEBSITE))
    view.add_item(discord.ui.Button(label="Support server", url=SUPPORT))
    view.add_item(discord.ui.Button(label="GitHub", url=SOURCE))
    return view


def setup_embed(guild, steps, *, prefix, done=None, everything=False):
    title = "Automatic setup complete" if done is not None else "Automatic setup"
    changes, kept = [], []
    for step in steps:
        if done is not None and step.key in done:
            mark, text = glyph("reply_success"), f"{step.label} · {done[step.key]}"
        elif step.change and done is None:
            mark, text = glyph("reply_info"), f"**{step.label}** · {step.status} → **{step.change}**"
        else:
            mark, text = "", f"{step.label} · {step.status}"
        if step.note:
            text += f"\n-# {step.note}"
        changed = step.key in done if done is not None else bool(step.change)
        (changes if changed else kept).append(mark + text)
    intro = ("Everything that could be turned on is on." if done is not None and everything else
             "Your starter settings are ready." if done is not None else
             "**This one acts on people by itself**, including staff and other bots. "
             "Check the changes, then press **Apply setup**." if changes and everything else
             "Choose what kind of server this is, check the changes, then press **Apply setup**." if changes else
             "Protection is already set up. Choose what kind of server this is to add more.")
    embed = card(glyph("reply_success" if done is not None else "reply_info") + title, intro,
                 colour=theme.SUCCESS if done is not None else theme.PRIMARY)
    for label, rows in (("Applied" if done is not None else "Proposed changes", changes),
                        ("Keeping your settings", kept)):
        for index, row in enumerate(rows):
            if index == 0:
                field(embed, f"{label} · {len(rows)}", row, inline=False)
            else:
                previous = embed.fields[-1]
                if len(previous.value) + len(row) + 2 <= 1024:
                    embed.set_field_at(len(embed.fields)-1, name=previous.name,
                                       value=previous.value + "\n\n" + row, inline=False)
                else:
                    field(embed, label, row, inline=False)
    embed.timestamp = None
    embed.set_footer(text=f"{guild.name} · Revisit settings with {prefix}setup or the dashboard")
    return embed


class StarterButton(discord.ui.DynamicItem[discord.ui.Button],
                    template=r"actualic:starter:(?P<choice>on|off):(?P<guild>[0-9]+)"):
    def __init__(self, choice, guild_id):
        self.choice, self.guild_id = choice, guild_id
        super().__init__(discord.ui.Button(
            label="Turn on now" if choice == "on" else "Keep them off",
            style=discord.ButtonStyle.success if choice == "on" else discord.ButtonStyle.secondary,
            custom_id=f"actualic:starter:{choice}:{guild_id}"))

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["choice"], int(match["guild"]))

    async def callback(self, interaction):
        bot = interaction.client
        guild = bot.get_guild(self.guild_id)
        if guild is None or interaction.user.id != guild.owner_id:
            await interaction.response.send_message("Only the server owner can choose this.", ephemeral=True)
            return
        await interaction.response.defer()
        if self.choice == "off":
            await bot.protection.change(guild.id, lambda _: {
                **{key: "off" for key in unchosen(bot.protection, guild)}, "starter": "declined"})
            text = "Kept off. You can turn protections on any time with `security` or the dashboard."
        else:
            keys, channel = await start_protection(bot, guild)
            await bot.protection.change(guild.id, {"starter": "done"} if keys else {})
            text = (f"Starter protection is on. Alerts go to {channel.mention}." if keys else
                    "Nothing was turned on. Actualic may need Manage Channels and View Audit Log.")
        await interaction.edit_original_response(
            embed=card(None, text, colour=theme.SUCCESS), view=None)


def activity_ready():
    from dashboard.setup_web import configured

    try:
        return configured() is not None
    except ValueError:
        return False


class PlacesView(discord.ui.View):
    def __init__(self, panel, setup):
        super().__init__(timeout=600)
        self.panel, self.setup, self.slot = panel, setup, None
        self.arrange()

    def arrange(self):
        guild = self.setup.ctx.guild
        found = {slot: place for step in self.setup.steps if step.change for slot, place in step.places.items()}
        self.what.options = [discord.SelectOption(
            label=SPOT_LABELS[slot], value=slot, default=slot == self.slot,
            description=f"#{channel.name}"[:100] if (channel := guild.get_channel(place if place != NEW else 0)) else
            "Where they're chatting" if slot == "levels" else "A new channel") for slot, place in found.items()][:25]
        self.where.disabled = self.fresh.disabled = self.slot is None

    async def set(self, interaction, place):
        setup = self.setup
        if place != NEW:
            try:
                chosen(setup.ctx.guild, self.slot, {self.slot: place})
            except UsageError as error:
                await interaction.response.send_message(str(error), ephemeral=True)
                return
        setup.places[self.slot] = place
        await setup.choose(self.panel, setup.extras, setup.staff, setup.everything, answer=False)
        self.arrange()
        await interaction.response.edit_message(view=self)

    @discord.ui.select(placeholder="What is it for?", options=[discord.SelectOption(label="Nothing yet")])
    async def what(self, interaction, menu):
        self.slot = menu.values[0]
        self.arrange()
        await interaction.response.edit_message(view=self)

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text], placeholder="Which channel?")
    async def where(self, interaction, menu):
        await self.set(interaction, menu.values[0].id)

    @discord.ui.button(label="Use a new channel", style=discord.ButtonStyle.secondary)
    async def fresh(self, interaction, button):
        await self.set(interaction, NEW)


class PickChannels(discord.ui.Button):
    def __init__(self):
        super().__init__(label="Choose channels", style=discord.ButtonStyle.secondary, row=3)

    async def callback(self, interaction):
        await interaction.response.defer()
        await interaction.followup.send("Pick what it's for, then the channel. Anything you leave alone uses the channel shown.",
                                        view=PlacesView(interaction, self.view), ephemeral=True)


class AutoSetupView(OwnedView):
    def __init__(self, ctx, steps):
        super().__init__(ctx)
        self.steps = steps
        self.busy = False
        self.extras, self.staff, self.everything, self.logs = (), None, False, None
        self.places = {}
        self.remove_item(self.quarantine)
        self.pick_channels = PickChannels()
        self.add_item(self.pick_channels)
        if not activity_ready():
            self.remove_item(self.activity)
        self.arrange()

    def arrange(self):
        self.apply.disabled = not any(step.change for step in self.steps)
        self.pick_channels.disabled = not any(step.change and step.places for step in self.steps)
        for option in self.kind.options:
            option.default = (option.value == LITERALLY if self.everything else
                              bool(self.extras) and option.value in PRESETS and set(PRESETS[option.value][2]) == set(self.extras))
        for option in self.features.options:
            option.default = option.value in self.extras
        self.remove_item(self.staff_role)
        self.remove_item(self.log_menu)
        if "logging" in self.extras:
            for option in self.log_menu.options:
                option.default = option.value in (self.logs or ())
            self.add_item(self.log_menu)
        ticket = next((step for step in self.steps if step.key == "tickets"), None)
        if ticket and ticket.status == "Off" and (self.staff or ticket.note):
            if self.staff:
                self.staff_role.default_values = [discord.SelectDefaultValue(
                    id=self.staff.id, type=discord.SelectDefaultValueType.role)]
            self.add_item(self.staff_role)

    async def preview(self, extras, staff, everything, logs):
        bot, guild = self.ctx.bot, self.ctx.guild
        if everything:
            return await everything_steps(bot, guild, staff, logs, places=self.places)
        return plan(bot, guild, places=self.places, restore="chatbackup" in extras) + await extra_steps(bot, guild, extras, staff, logs, self.places)

    async def choose(self, interaction, extras, staff, everything=False, logs=None, *, answer=True):
        if self.busy:
            if answer:
                await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        if answer:
            await interaction.response.defer()
        self.extras, self.staff, self.everything = tuple(key for key in EXTRAS if key in extras), staff, everything
        self.logs = logs or self.logs
        guild = interaction.guild
        try:
            steps = await self.preview(self.extras, staff, everything, self.logs)
        except UsageError as error:
            self.places = {}
            await interaction.followup.send(f"{error} Your channel choices were cleared.", ephemeral=True)
            steps = await self.preview(self.extras, staff, everything, self.logs)
        if self.busy:
            return
        self.steps = steps
        self.arrange()
        await interaction.edit_original_response(
            embed=setup_embed(guild, steps, prefix=self.ctx.clean_prefix, everything=everything), view=self)

    @discord.ui.select(placeholder="What kind of server is this?", row=0, options=[
        discord.SelectOption(label=label, description=about, value=key) for key, (label, about, _) in PRESETS.items()] + [
        discord.SelectOption(label="Literally Everything", value=LITERALLY,
                             description="Every single feature, and protection that acts on people by itself")])
    async def kind(self, interaction, menu):
        everything = menu.values[0] == LITERALLY
        await self.choose(interaction, tuple(EXTRAS) if everything else PRESETS[menu.values[0]][2], self.staff, everything)

    @discord.ui.select(placeholder="Or pick features yourself", row=1, min_values=0, max_values=len(EXTRAS), options=[
        discord.SelectOption(label=label, description=about, value=key) for key, (label, about, _) in EXTRAS.items()])
    async def features(self, interaction, menu):
        await self.choose(interaction, menu.values, self.staff)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Which role answers tickets?", row=2)
    async def staff_role(self, interaction, menu):
        await self.choose(interaction, self.extras, menu.values[0], self.everything)

    @discord.ui.select(placeholder="How many log channels?", row=4, max_values=len(LOG_GROUPS), options=[
        discord.SelectOption(label=label, description=about, value=key) for key, (label, about) in LOG_LAYOUTS.items()] + [
        discord.SelectOption(label=f"Only #{name}", description=about, value=key) for key, (name, about, _) in LOG_GROUPS.items()])
    async def log_menu(self, interaction, menu):
        picked = tuple(menu.values)
        whole = tuple(key for key in LOG_LAYOUTS if key in picked)[:1]
        await self.choose(interaction, self.extras, self.staff, self.everything, whole or picked)

    @discord.ui.button(label="Apply setup", style=discord.ButtonStyle.success, row=3)
    async def apply(self, interaction, button):
        if self.busy:
            await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        guild, bot = interaction.guild, self.ctx.bot
        if guild.id in APPLYING:
            await interaction.response.send_message("Setup is already running in this server.", ephemeral=True)
            return
        self.busy = True
        steps, staff, everything = self.steps, self.staff, self.everything
        p = self.ctx.clean_prefix
        try:
            await interaction.response.defer()
            done, failed = await run_setup(bot, guild, interaction.user.id, steps, staff, everything=everything, prefix=p)
        except (UsageError, commands.CommandError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            self.busy = False
            return
        except discord.HTTPException:
            await interaction.followup.send(
                "Discord refused part of the setup. Check Actualic's permissions and try again.",
                ephemeral=True)
            self.busy = False
            return
        for item in (self.kind, self.features, self.staff_role, self.log_menu, self.apply, self.pick_channels, self.cancel, self.activity):
            self.remove_item(item)
        self.quarantine.disabled = bot.protection.config(guild.id)["antinuke"] == "quarantine"
        self.places = {}
        after = await self.preview(self.extras, staff, everything, None)
        if not (everything and self.quarantine.disabled):
            self.add_item(self.quarantine)
        for step in after:
            step.note = failed.get(step.key, step.note)
        embed = setup_embed(guild, after, prefix=p, done=done, everything=everything)
        if everything:
            tickets = any(step.key == "tickets" and step.status == "Already on" for step in after)
            guide = card(f"{glyph('reply_help')}What to do next", "\n".join(everything_guide(bot, guild, p, tickets)))
            await interaction.edit_original_response(embeds=[embed, guide], view=self)
            return
        field(embed, "Worth doing next",
              f"`{p}levelreward 5 @Role` · roles for levels\n`{p}rolepanel button @Role` · let members pick roles\n"
              f"`{p}autorole` · a role for everyone who joins", inline=False)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="Post a guide for members", style=discord.ButtonStyle.primary, row=3)
    async def guide(self, interaction, button):
        guild, channel = interaction.guild, interaction.channel
        allowed = channel.permissions_for(guild.me)
        if not (allowed.send_messages and allowed.embed_links):
            await interaction.response.send_message(
                "Actualic needs Send Messages and Embed Links in this channel.", ephemeral=True)
            return
        button.disabled = True
        await interaction.response.edit_message(view=self)
        try:
            await channel.send(embed=await guide_embed(self.ctx.bot, guild, self.ctx.clean_prefix),
                               allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            button.disabled = False
            await interaction.edit_original_response(view=self)
            await interaction.followup.send("Discord wouldn't let Actualic post here. Try another channel.", ephemeral=True)

    @discord.ui.button(label="Review automatic quarantine", style=discord.ButtonStyle.secondary, row=3)
    async def quarantine(self, interaction, button):
        try:
            embed, view = self.ctx.bot.protection.quarantine_prompt(self.ctx)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="Open the setup screen", style=discord.ButtonStyle.primary, row=3)
    async def activity(self, interaction, button):
        try:
            on = (await self.ctx.bot.application_info()).flags.embedded
        except discord.HTTPException:
            on = True
        if not on:
            await interaction.response.send_message(
                "The setup screen isn't turned on for this bot yet. Its owner needs to turn on **Enable Activities** in "
                "Discord's Developer Portal. The menus above do the same job.", ephemeral=True)
            return
        try:
            await interaction.response.launch_activity()
        except discord.HTTPException:
            await self.ctx.send("Discord couldn't open the setup screen here. The menus above do the same job.")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=3)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Automatic setup cancelled. Nothing changed.",
                                                embed=None, view=None)


class InteractionContext:
    def __init__(self, interaction):
        self.bot = interaction.client
        self.guild = interaction.guild
        self.author = interaction.user
        self.channel = interaction.channel
        self.clean_prefix = guild_prefix(interaction.client, interaction.guild)
        self.command = None


async def open_autosetup(interaction):
    try:
        owner_check(interaction.guild, interaction.user)
    except UsageError as error:
        await interaction.response.send_message(str(error), ephemeral=True)
        return
    ctx = InteractionContext(interaction)
    steps = plan(interaction.client, interaction.guild)
    view = AutoSetupView(ctx, steps)
    await interaction.response.send_message(embed=setup_embed(interaction.guild, steps, prefix=ctx.clean_prefix), view=view, ephemeral=True)


async def send_info(send, bot, guild, **kwargs):
    view = info_view(bot)
    try:
        return await send(embed=info_embed(bot, guild, **kwargs.pop("info", {})), view=view,
                          allowed_mentions=discord.AllowedMentions.none(), **kwargs)
    finally:
        view.stop()


class Onboarding(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.recent = {}

    async def cog_load(self):
        self.bot.add_dynamic_items(SetupButton, StarterButton)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(SetupButton, StarterButton)

    def cooled(self, key):
        now = monotonic()
        if self.recent.get(key, 0) > now:
            return False
        if len(self.recent) > 2048:
            self.recent = {k: v for k, v in self.recent.items() if v > now}
        self.recent[key] = now + MENTION_COOLDOWN
        return True

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        try:
            back = await self.bot.get_cog("Retention").returned(guild)
            look = not back or await self.bot.get_cog("Personas").restore(guild)
        except (OSError, sqlite3.Error):
            log.warning("A returning server's settings couldn't be checked.")
            back = look = False
        channel = welcome_channel(guild)
        if channel is None:
            return
        try:
            await send_info(channel.send, self.bot, guild, info={"joined": True, "back": back, "look": look})
        except discord.HTTPException:
            log.info("Welcome message unavailable in a new server.")

    @commands.Cog.listener()
    async def on_message(self, message):
        user = self.bot.user
        if (message.author.bot or user is None or message.guild is None
                or message.content.strip() not in (f"<@{user.id}>", f"<@!{user.id}>")):
            return
        if not self.cooled(message.channel.id):
            return
        perms = message.channel.permissions_for(message.guild.me)
        if not (perms.send_messages and perms.embed_links):
            return
        try:
            await send_info(message.reply, self.bot, message.guild, mention_author=False)
        except discord.HTTPException:
            pass

    @commands.hybrid_command(name="about", aliases=["botinfo", "invite", "support"],
                             help="What Actualic does, its prefix here, and links to the website and support server.")
    async def about(self, ctx):
        await send_info(ctx.send, self.bot, ctx.guild)

    @commands.hybrid_command(name="autosetup", aliases=["quicksetup"],
                             description="Server owner: set up the whole server in a few clicks.",
                             help="Server owner: set up protection, music and community features in a few clicks. "
                                  "You see every change first, and existing settings are kept. "
                                  "Literally Everything turns on every feature, including protection that punishes people.")
    @commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def autosetup(self, ctx):
        owner_check(ctx.guild, ctx.author)
        steps = plan(self.bot, ctx.guild)
        view = AutoSetupView(ctx, steps)
        view.message = await ctx.send(embed=setup_embed(ctx.guild, steps, prefix=ctx.clean_prefix), view=view)
