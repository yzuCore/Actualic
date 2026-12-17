"""Introduce Actualic when it joins a server or is mentioned, and offer a safe automatic setup.

Starter protections (STARTER) are on by default. A new server gets them when Actualic joins. A server
that was already here is told first, and only settings its owner never chose are filled in a week later.

Automatic setup only fills gaps: anything a server already configured is left as it
was. Everything it turns on reports to staff and doesn't punish anyone. Automatic quarantine
stays a separate, explicit confirmation from the server owner.

The owner can also pick a kind of server, which adds community features such as levels and voice
rooms, along with any channels they need. The preview lists each one before anything is made.
"""

import logging
from time import monotonic, time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from core import theme
from core.application_emojis import icon
from core.command_input import is_server_owner
from core.command_ui import OwnedView, UsageError, card, field
from community.server_setup import (
    apply_extras,
    apply_plan,
    extra_steps,
    EXTRAS,
    glyph,
    GUIDE,
    guide_embed,
    owner_check,
    plan,
    private_alert_channel,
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
STARTER_TEXT = {
    "antinuke": "**Anti-nuke** · alerts staff when someone deletes channels or bans people quickly",
    "automod": "**Spam filter** · deletes mention spam and repeated messages, and alerts staff",
    "recovery": "**Channel recovery** · lets staff restore a deleted channel or role",
}
STARTER_NOTICE = 7 * 86400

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
        return "?"
    return community.guild_prefix(guild.id)


def info_embed(bot, guild, *, joined=False):
    prefix = guild_prefix(bot, guild)
    title = "Thanks for adding Actualic" if joined else "Hi, I'm Actualic"
    embed = card(
        f"{glyph('reply_help')}{title}",
        f"My prefix here is `{prefix}`. You can also mention me instead of the prefix.\n"
        f"-# Start with `{prefix}help`, or `{prefix}help <command>` for details.",
        colour=theme.PRIMARY,
    )
    embed.timestamp = None
    field(embed, "What I can do", "\n".join(
        f"{glyph(name)}**{label}** · {text}" for name, label, text in FEATURES), inline=False)
    field(embed, "Get set up",
          f"Server owners can press **Set up Actualic** or run `{prefix}autosetup`. "
          "Pick a kind of server and it sets up the rest. Your own settings are kept, and nobody gets punished automatically.",
          inline=False)
    field(embed, "Links", f"[Website]({WEBSITE}) · [Dashboard]({DASHBOARD}) · [Support server]({SUPPORT})",
          inline=False)
    me = getattr(guild, "me", None) or getattr(bot, "user", None)
    avatar = getattr(getattr(me, "display_avatar", None), "url", None)
    if avatar:
        embed.set_thumbnail(url=avatar)
    embed.set_footer(text="Actualic is free. Every feature, every server.")
    return embed


class SetupButton(discord.ui.DynamicItem[discord.ui.Button], template=r"actualic:autosetup"):
    """Works on old welcome messages too, including after a restart."""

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
    # Sent views are stopped straight away (see send_info): the dynamic button
    # handles clicks without keeping a view in memory for every message.
    view = discord.ui.View(timeout=None)
    view.add_item(SetupButton())
    view.add_item(discord.ui.Button(label="Website", url=WEBSITE))
    view.add_item(discord.ui.Button(label="Support server", url=SUPPORT))
    view.add_item(discord.ui.Button(label="GitHub", url=SOURCE))
    return view


# --- Automatic setup -------------------------------------------------------------------


def setup_embed(guild, steps, *, prefix, done=None):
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
    intro = ("Your starter settings are ready." if done is not None else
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


# --- Community features ----------------------------------------------------------------


# --- Starter protections ---------------------------------------------------------------


def starter_embed(guild, keys, *, prefix, due=None):
    names = "\n".join(STARTER_TEXT[key] for key in keys)
    if due:
        embed = card(f"{glyph('reply_info')}Better protection starts soon",
                     f"These turn on in **{discord.utils.escape_markdown(guild.name)}** <t:{due}:R>. "
                     "Nobody gets punished automatically, and settings you've already chosen stay as they are.",
                     colour=theme.INFORMATION)
        field(embed, "What turns on", names, inline=False)
        field(embed, "Your choice", "Turn them on now, or keep them off. Only the server owner can choose.", inline=False)
    else:
        embed = card(f"{glyph('reply_success')}Starter protection is on",
                     "Alerts about this server appear here. Nobody gets punished automatically.", colour=theme.SUCCESS)
        field(embed, "Turned on", names, inline=False)
        field(embed, "Change anything", f"Use `{prefix}security`, or the [dashboard]({DASHBOARD}).", inline=False)
    embed.timestamp = None
    return embed


class StarterButton(discord.ui.DynamicItem[discord.ui.Button],
                    template=r"actualic:starter:(?P<choice>on|off):(?P<guild>[0-9]+)"):
    """The owner's answer to the starter notice. Works in DMs and after a restart."""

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
            # Saved as the owner's own choice, so nothing fills these in later.
            await bot.protection.change(guild.id, lambda _: {
                **{key: "off" for key in unchosen(bot.protection, guild)}, "starter": "declined"})
            text = "Kept off. You can turn protections on any time with `security` or the dashboard."
        else:
            keys, channel = await start_protection(bot, guild)
            await bot.protection.change(guild.id, {"starter": "done"} if keys else {})
            text = (f"Starter protection is on. Alerts go to {channel.mention}." if keys else
                    "Nothing was turned on. Actualic may need Manage Channels and View Audit Log.")
        await interaction.edit_original_response(
            embed=card("Starter protection", text, colour=theme.SUCCESS), view=None)


APPLYING = set()  # Servers being set up right now, so two open panels can't both create channels.


class AutoSetupView(OwnedView):
    def __init__(self, ctx, steps):
        super().__init__(ctx)
        self.steps = steps
        self.busy = False
        self.extras, self.staff = (), None
        self.quarantine.disabled = True
        self.arrange()

    def arrange(self):
        """Match the menus and buttons to what's chosen."""
        self.apply.disabled = not any(step.change for step in self.steps)
        for option in self.kind.options:
            option.default = bool(self.extras) and set(PRESETS[option.value][2]) == set(self.extras)
        for option in self.features.options:
            option.default = option.value in self.extras
        self.remove_item(self.staff_role)
        ticket = next((step for step in self.steps if step.key == "tickets"), None)
        if ticket and ticket.status == "Off" and (self.staff or ticket.note):
            if self.staff:
                self.staff_role.default_values = [discord.SelectDefaultValue(
                    id=self.staff.id, type=discord.SelectDefaultValueType.role)]
            self.add_item(self.staff_role)

    async def choose(self, interaction, extras, staff):
        if self.busy:
            await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        await interaction.response.defer()
        self.extras, self.staff = tuple(key for key in EXTRAS if key in extras), staff
        bot, guild = self.ctx.bot, interaction.guild
        steps = plan(bot, guild) + await extra_steps(bot, guild, self.extras, staff)
        if self.busy:
            return  # Apply was pressed meanwhile, with the preview that was showing.
        self.steps = steps
        self.arrange()
        await interaction.edit_original_response(
            embed=setup_embed(guild, steps, prefix=self.ctx.clean_prefix), view=self)

    @discord.ui.select(placeholder="What kind of server is this?", row=0, options=[
        discord.SelectOption(label=label, description=about, value=key) for key, (label, about, _) in PRESETS.items()])
    async def kind(self, interaction, menu):
        await self.choose(interaction, PRESETS[menu.values[0]][2], self.staff)

    @discord.ui.select(placeholder="Or pick features yourself", row=1, min_values=0, max_values=len(EXTRAS), options=[
        discord.SelectOption(label=label, description=about, value=key) for key, (label, about, _) in EXTRAS.items()])
    async def features(self, interaction, menu):
        await self.choose(interaction, menu.values, self.staff)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Which role answers tickets?", row=2)
    async def staff_role(self, interaction, menu):
        await self.choose(interaction, self.extras, menu.values[0])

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
        APPLYING.add(guild.id)
        # Kept as they were shown: these are the changes the owner agreed to.
        steps, staff = self.steps, self.staff
        try:
            await interaction.response.defer()
            actor = await guild.fetch_member(interaction.user.id)
            if not is_server_owner(guild, actor):
                raise UsageError("Only the server owner can run automatic setup.")
            done = await apply_plan(bot, guild, actor, steps)
            agreed = [step.key for step in steps if step.key in EXTRAS and step.change]
            added, failed = await apply_extras(bot, guild, actor, agreed, staff)
            done.update(added)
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
        finally:
            APPLYING.discard(guild.id)
        for item in (self.kind, self.features, self.staff_role, self.apply, self.cancel):
            self.remove_item(item)
        self.quarantine.disabled = bot.protection.config(guild.id)["antinuke"] == "quarantine"
        after = plan(bot, guild) + await extra_steps(bot, guild, self.extras, staff)
        for step in after:
            step.note = failed.get(step.key, step.note)
        embed = setup_embed(guild, after, prefix=self.ctx.clean_prefix, done=done)
        p = self.ctx.clean_prefix
        field(embed, "Worth doing next", f"Press **Post a guide for members** so people know what's here.\n"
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

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=3)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Automatic setup cancelled. Nothing changed.",
                                                embed=None, view=None)


class InteractionContext:
    """The parts of a command context the setup views use, built from a button press."""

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
        self.starter.cancel()
        self.bot.remove_dynamic_items(SetupButton, StarterButton)

    @commands.Cog.listener()
    async def on_ready(self):
        if not self.starter.is_running():
            self.starter.start()

    @tasks.loop(hours=6)
    async def starter(self):
        for guild in list(self.bot.guilds):
            try:
                await self.check_starter(guild, int(time()))
            except (discord.HTTPException, OSError, UsageError):
                log.info("Starter protection couldn't be checked in one server.")

    async def check_starter(self, guild, now):
        """Tell an existing server first; turn on what its owner never chose once the notice is a week old."""
        protection = self.bot.protection
        due = protection.state.data.get(str(guild.id), {}).get("starter")
        keys = unchosen(protection, guild)
        if due in ("done", "declined") or not keys:
            return
        prefix = guild_prefix(self.bot, guild)
        if due is None:
            due = now + STARTER_NOTICE
            target = private_alert_channel(guild, protection) or guild.owner
            if target is None:
                return
            view = discord.ui.View(timeout=None)
            view.add_item(StarterButton("on", guild.id))
            view.add_item(StarterButton("off", guild.id))
            try:
                await target.send(embed=starter_embed(guild, keys, prefix=prefix, due=due), view=view,
                                  allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return  # Nobody was told, so nothing changes.
            finally:
                view.stop()
            await protection.change(guild.id, {"starter": due})
        elif now >= due:
            await self.begin(guild, prefix)

    async def begin(self, guild, prefix):
        keys, channel = await start_protection(self.bot, guild)
        if not keys:
            return
        await self.bot.protection.change(guild.id, {"starter": "done"})
        await channel.send(embed=starter_embed(guild, keys, prefix=prefix),
                           allowed_mentions=discord.AllowedMentions.none())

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
        if getattr(self.bot, "protection", None) is not None:
            try:
                await self.begin(guild, guild_prefix(self.bot, guild))
            except (discord.HTTPException, OSError, UsageError):
                log.info("Starter protection couldn't be turned on in a new server.")
        channel = welcome_channel(guild)
        if channel is None:
            return
        try:
            await send_info(channel.send, self.bot, guild, info={"joined": True})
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
                                  "You see every change first, and existing settings are kept.")
    @commands.guild_only()
    @app_commands.default_permissions(administrator=True)
    async def autosetup(self, ctx):
        owner_check(ctx.guild, ctx.author)
        steps = plan(self.bot, ctx.guild)
        view = AutoSetupView(ctx, steps)
        view.message = await ctx.send(embed=setup_embed(ctx.guild, steps, prefix=ctx.clean_prefix), view=view)
