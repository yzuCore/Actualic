"""Introduce Actualic when it joins a server or is mentioned, and offer a safe automatic setup.

Starter protections (STARTER) are on by default. A new server gets them when Actualic joins. A server
that was already here is told first, and only settings its owner never chose are filled in a week later.

Automatic setup only fills gaps: anything a server already configured is left as it
was. Everything it turns on reports to staff and doesn't punish anyone. Automatic quarantine
stays a separate, explicit confirmation from the server owner.
"""

import asyncio
import logging
import re
from time import monotonic, time

import discord
from discord.ext import commands, tasks

from core import theme
from core.application_emojis import icon
from core.command_input import is_server_owner
from core.command_ui import OwnedView, UsageError, card, field

log = logging.getLogger(__name__)

WEBSITE = "https://actualic.net"
DASHBOARD = "https://dashboard.actualic.net"
SUPPORT = "https://discord.gg/MzY8UuR2RN"
ALERT_CHANNEL = "actualic-alerts"
# Channels a welcome message must never land in.
AVOID = re.compile(r"rule|announce|news|update|changelog|info|verify|verification|welcome-?gate", re.I)
MENTION_COOLDOWN = 30
# None of these punish anyone: alerts, removing spam messages, and staff-approved channel restores.
STARTER = {"antinuke": "alerts", "automod": "delete", "recovery": "approval"}
STARTER_TEXT = {
    "antinuke": "**Anti-nuke** · alerts staff when someone deletes channels or bans people quickly",
    "automod": "**Spam filter** · deletes mention spam and repeated messages, and alerts staff",
    "recovery": "**Channel recovery** · lets staff restore a deleted channel or role",
}
STARTER_NOTICE = 7 * 86400

FEATURES = (
    ("mod_ban", "Moderation", "warnings, timeouts, bans, cases and appeals"),
    ("security_panic", "Protection", "anti-nuke, raid alerts, scam links and quarantine"),
    ("music_play", "Music", "play from links or search, with queue controls"),
    ("lastfm_brand", "Last.fm", "now playing, charts, milestones and Wrapped"),
    ("starboard_star", "Community", "levels, greetings, starboard and voice rooms"),
    ("diag_server", "Server tools", "tickets, logging, personas and the dashboard"),
)


def glyph(name):
    emoji = icon(name)
    return f"{emoji} " if emoji else ""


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
          "It only fills in what's missing, and never punishes anyone automatically.", inline=False)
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
    return view


def welcome_channel(guild):
    """A public text channel Actualic can post in, avoiding rules and announcement channels."""
    me = guild.me
    excluded = {getattr(guild, "rules_channel", None), getattr(guild, "public_updates_channel", None)}
    excluded.discard(None)

    def usable(channel):
        if not isinstance(channel, discord.TextChannel) or channel in excluded:
            return False
        if channel.is_news() or AVOID.search(channel.name):
            return False
        perms = channel.permissions_for(me)
        return perms.view_channel and perms.send_messages and perms.embed_links

    system = guild.system_channel
    if system is not None and usable(system):
        return system
    candidates = sorted(guild.text_channels, key=lambda c: (c.category.position if c.category else -1, c.position))
    return next((c for c in candidates if usable(c)), None)


# --- Automatic setup -------------------------------------------------------------------


class Step:
    def __init__(self, key, label, status, change=None, note=None):
        self.key, self.label, self.status, self.change, self.note = key, label, status, change, note


def private_alert_channel(guild, protection):
    channel = guild.get_channel(protection.config(guild.id).get("alert_channel") or 0)
    if isinstance(channel, discord.TextChannel):
        try:
            protection.check_alert_permissions(guild, channel)
            return channel
        except UsageError:
            return None
    return None


def word_filter_outcome(words):
    """What turning the word filter on would do with its saved rules, or None if it would punish members."""
    from security.badwords import TIERS, rules

    actions = {rules(words, tier)["action"] for tier in TIERS}
    if actions & {"warn", "timeout"}:
        return None
    return "On, deleting matches and alerting staff" if "delete" in actions else "On, alerting staff"


def scam_outcome(scam):
    """What turning scam links on would do with its saved settings, or None if it would punish members."""
    if scam.get("punish", "alert") != "alert":
        return None
    return ("On, deleting scam links and alerting staff" if scam.get("mode") == "delete"
            else "On, alerting staff (no automatic punishment)")


def plan(bot, guild):
    """What automatic setup would change. Pure: reads settings, writes nothing."""
    protection = bot.protection
    cfg = protection.config(guild.id)
    perms = guild.me.guild_permissions
    steps = []
    channel = private_alert_channel(guild, protection)
    if channel is not None:
        steps.append(Step("alerts", "Staff alerts", f"Already set to {channel.mention}"))
    elif perms.manage_channels:
        steps.append(Step("alerts", "Staff alerts", "Not set", f"Create a private #{ALERT_CHANNEL} channel"))
    else:
        steps.append(Step("alerts", "Staff alerts", "Not set",
                          note="Actualic needs Manage Channels to create a private alerts channel"))
    alerts_ready = channel is not None or perms.manage_channels

    if cfg["antinuke"] != "off":
        steps.append(Step("antinuke", "Anti-nuke", f"Already {cfg['antinuke']}"))
    elif not perms.view_audit_log:
        steps.append(Step("antinuke", "Anti-nuke", "Off", note="Actualic needs View Audit Log"))
    elif alerts_ready:
        steps.append(Step("antinuke", "Anti-nuke", "Off", "Alerts only"))
    if cfg["raid_mode"] != "off":
        steps.append(Step("raid", "Raid alerts", f"Already {cfg['raid_mode']}"))
    elif alerts_ready:
        steps.append(Step("raid", "Raid alerts", "Off", "Alerts only"))

    if cfg["automod"] != "off":
        steps.append(Step("automod", "Spam filter", f"Already {cfg['automod']}"))
    elif alerts_ready:
        steps.append(Step("automod", "Spam filter", "Off",
                          "Delete spam and alert staff" if perms.manage_messages else "Alerts only"))
    if cfg["recovery"] != "off":
        steps.append(Step("recovery", "Channel recovery", f"Already {cfg['recovery']}"))
    elif alerts_ready:
        steps.append(Step("recovery", "Channel recovery", "Off", "Staff approve each restore"))

    words = cfg.get("badwords", {})
    if words.get("enabled"):
        steps.append(Step("badwords", "Word filter", "Already on"))
    elif alerts_ready:
        outcome = word_filter_outcome(words)
        steps.append(Step("badwords", "Word filter", "Off", outcome,
                          note="Add phrases later with ?badwords" if outcome else
                          "Your saved rules warn or time members out, so setup leaves it off. "
                          "Turn it on yourself with ?badwords"))

    staff = getattr(bot, "staff_ops", None)
    if staff is not None:
        scam = staff.config(guild).get("scam", {})
        if scam.get("enabled"):
            steps.append(Step("scam", "Scam links", "Already on"))
        elif alerts_ready:
            outcome = scam_outcome(scam)
            steps.append(Step("scam", "Scam links", "Off", outcome,
                              note=None if outcome else "Your saved settings punish members, so setup leaves it off. "
                                                        "Turn it on yourself in the dashboard"))

    community = getattr(bot, "community", None)
    if community is not None:
        if community.enabled(guild.id, "music"):
            steps.append(Step("music", "Music", "Already on"))
        else:
            steps.append(Step("music", "Music", "Off", "On",
                              note=None if perms.connect and perms.speak else "Actualic needs Connect and Speak"))

    quarantine = "On" if cfg["antinuke"] == "quarantine" else "Off"
    steps.append(Step("quarantine", "Automatic quarantine", quarantine,
                      note=None if quarantine == "On" else "Optional. Confirm it separately after setup"))
    return steps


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
             "Review the proposed changes before applying them." if changes else
             "Your existing settings cover every step.")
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


async def create_alert_channel(guild, owner):
    overwrites = {
        guild.default_role: discord.PermissionOverwrite(view_channel=False),
        guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                              read_message_history=True),
        owner: discord.PermissionOverwrite(view_channel=True),
    }
    return await guild.create_text_channel(
        ALERT_CHANNEL, overwrites=overwrites, topic="Private Actualic staff alerts.",
        reason="Actualic automatic setup")


async def apply_plan(bot, guild, actor, steps):
    """Apply the reviewed plan. Each step rechecks the live setting first."""
    protection = bot.protection
    done = {}
    keys = {step.key for step in steps if step.change}
    if "alerts" in keys:
        if private_alert_channel(guild, protection) is None:
            channel = await create_alert_channel(guild, actor)
            # Creating the channel waited on Discord: recheck ownership before writing settings.
            owner_check(guild, await guild.fetch_member(actor.id))
            await asyncio.to_thread(protection.update, guild.id, alert_channel=channel.id)
            done["alerts"] = f"Created {channel.mention}"
    channel = private_alert_channel(guild, protection)
    if channel is None:
        keys &= {"music"}
    reviewed = dict(protection.config(guild.id))
    changes = {}
    if "antinuke" in keys and reviewed["antinuke"] == "off":
        changes["antinuke"] = "alerts"
    if "raid" in keys and reviewed["raid_mode"] == "off":
        changes["raid_mode"] = "alerts"
    if "automod" in keys and reviewed["automod"] == "off":
        changes["automod"] = "delete" if guild.me.guild_permissions.manage_messages else "alerts"
    if "recovery" in keys and reviewed["recovery"] == "off":
        changes["recovery"] = "approval"
    if changes:
        await protection.apply_setup(guild.id, reviewed, changes)
        if "antinuke" in changes:
            done["antinuke"] = "Alerts only"
        if "raid_mode" in changes:
            done["raid"] = "Alerts only"
        if "automod" in changes:
            done["automod"] = "Deleting spam and alerting staff" if changes["automod"] == "delete" else "Alerts only"
        if "recovery" in changes:
            done["recovery"] = "Staff approve each restore"
    words = bot.get_cog("BadWords")
    # Rechecked here: rules saved after the preview may punish, and setup never turns punishment on.
    outcome = words and word_filter_outcome(words.config(guild.id))
    if "badwords" in keys and outcome and not words.config(guild.id).get("enabled"):
        await words.change(guild.id, None, lambda cfg: cfg.update(enabled=True))
        done["badwords"] = outcome
    staff = getattr(bot, "staff_ops", None)
    scam = staff.config(guild).get("scam", {}) if staff is not None else {}
    outcome = scam_outcome(scam)
    if "scam" in keys and staff is not None and outcome and not scam.get("enabled"):
        await staff.configure(guild, actor, "scam", {"enabled": True, "channel": str(channel.id)})
        done["scam"] = outcome
    community = getattr(bot, "community", None)
    if "music" in keys and community is not None and not community.enabled(guild.id, "music"):
        await asyncio.to_thread(community.set_module, guild.id, "music", True)
        done["music"] = "On"
    return done


# --- Starter protections ---------------------------------------------------------------


def unchosen(protection, guild):
    """Starter settings this server's owner has never set either way."""
    saved = protection.state.data.get(str(guild.id), {})
    return [key for key in STARTER if key not in saved]


async def start_protection(bot, guild):
    """Fill in the starter settings nobody chose. Returns (keys turned on, alert channel)."""
    protection = bot.protection
    perms = guild.me.guild_permissions
    channel = private_alert_channel(guild, protection)
    wanted = unchosen(protection, guild)
    if not perms.view_audit_log:
        wanted = [key for key in wanted if key != "antinuke"]
    if not wanted or (channel is None and not perms.manage_channels):
        return [], channel
    if channel is None:
        owner = guild.owner or await guild.fetch_member(guild.owner_id)
        channel = await create_alert_channel(guild, owner)
        await protection.change(guild.id, {"alert_channel": channel.id})

    applied = []

    def fill(_):
        # Checked again here: the owner may have chosen something while the channel was being made.
        still = set(unchosen(protection, guild))
        changes = {key: STARTER[key] for key in wanted if key in still}
        if changes.get("automod") == "delete" and not perms.manage_messages:
            changes["automod"] = "alerts"
        applied[:] = changes
        return changes

    await protection.change(guild.id, fill)
    return applied, channel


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


class AutoSetupView(OwnedView):
    def __init__(self, ctx, steps):
        super().__init__(ctx)
        self.steps = steps
        self.busy = False
        self.apply.disabled = not any(step.change for step in steps)
        self.quarantine.disabled = True

    @discord.ui.button(label="Apply setup", style=discord.ButtonStyle.success)
    async def apply(self, interaction, button):
        if self.busy:
            await interaction.response.send_message("Setup is already being saved.", ephemeral=True)
            return
        self.busy = True
        await interaction.response.defer()
        guild = interaction.guild
        try:
            actor = await guild.fetch_member(interaction.user.id)
            if not is_server_owner(guild, actor):
                raise UsageError("Only the server owner can run automatic setup.")
            done = await apply_plan(self.ctx.bot, guild, actor, self.steps)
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
        button.disabled = True
        self.quarantine.disabled = self.ctx.bot.protection.config(guild.id)["antinuke"] == "quarantine"
        await interaction.edit_original_response(embed=setup_embed(guild, plan(self.ctx.bot, guild), prefix=self.ctx.clean_prefix, done=done),
                                                 view=self)

    @discord.ui.button(label="Review automatic quarantine", style=discord.ButtonStyle.secondary)
    async def quarantine(self, interaction, button):
        try:
            embed, view = self.ctx.bot.protection.quarantine_prompt(self.ctx)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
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


def owner_check(guild, member):
    if guild is None:
        raise UsageError("Run automatic setup in a server.")
    if not is_server_owner(guild, member):
        raise UsageError("Only the server owner can run automatic setup.")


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

    @commands.command(name="about", aliases=["botinfo", "invite", "support"],
                      help="What Actualic does, its prefix here, and links to the website and support server.")
    async def about(self, ctx):
        await send_info(ctx.send, self.bot, ctx.guild)

    @commands.command(name="autosetup", aliases=["quicksetup"],
                      help="Server owner: preview and apply a safe starter setup. Existing settings are kept.")
    @commands.guild_only()
    async def autosetup(self, ctx):
        owner_check(ctx.guild, ctx.author)
        steps = plan(self.bot, ctx.guild)
        view = AutoSetupView(ctx, steps)
        view.message = await ctx.send(embed=setup_embed(ctx.guild, steps, prefix=ctx.clean_prefix), view=view)
