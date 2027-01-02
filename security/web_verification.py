import asyncio
import hashlib
import logging
import os
import secrets
from collections import OrderedDict
from time import monotonic, time

import discord
from discord.ext import commands

from core.application_emojis import prefix as with_icon
from core import theme
from core.clear_errors import problem_embed
from core.command_input import is_server_owner
from core.command_ui import UsageError, card, field
from security.verify_message import VERIFY_BUTTON, message
from security.web_verification_store import (
    access_rows,
    claim_review,
    forget_guild,
    forget_member,
    joins_seen,
    return_review,
    reviews,
    save_review,
    take_review,
)
from security.verification_access import (
    apply_access,
    can_change,
    drop_waiting,
    plan_access,
    REASON,
    restore_access,
    swap_roles,
    waiting_role,
    wanted_access,
)

log = logging.getLogger(__name__)

TICKET_SECONDS = 600
TICKET_LIMIT = 5000
LINKS_PER_MEMBER = 3
RULES = {
    "young": "Account younger than the server's minimum age",
    "spammer": "Discord marks the account as a likely spammer",
    "rejoin": "Has left and rejoined the server",
    "default_avatar": "No profile picture",
    "raid": "Joined during a burst of joins",
}
DEFAULT_RULES = ["young", "spammer", "raid"]
REVIEW_PREFIX = "actualic:vreview:"


def configured():
    return all(os.getenv(name) for name in (
        "ACTUALIC_VERIFY_ORIGIN", "ACTUALIC_VERIFY_EDGE_KEY", "ACTUALIC_TURNSTILE_SITE_KEY",
        "ACTUALIC_TURNSTILE_SECRET", "ACTUALIC_DASHBOARD_SECRET"))


def uses_website(settings):
    return configured() and settings.get("method", "web") == "web"


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Tickets:
    def __init__(self):
        self.items = OrderedDict()
        self.issued = OrderedDict()

    def prune(self):
        now = monotonic()
        for key in [k for k, v in self.items.items() if v["expires"] <= now or v["state"] == "used"]:
            del self.items[key]
        for key in [k for k, v in self.issued.items() if not [t for t in v if t > now - TICKET_SECONDS]]:
            del self.issued[key]

    def create(self, guild_id, member_id):
        self.prune()
        now = monotonic()
        recent = [t for t in self.issued.get((guild_id, member_id), ()) if t > now - TICKET_SECONDS]
        if len(recent) >= LINKS_PER_MEMBER:
            raise UsageError("You've asked for several links. Use the newest one, or wait ten minutes.")
        if len(self.items) >= TICKET_LIMIT:
            raise UsageError("Verification is busy. Try again in a minute.")
        for key in [k for k, v in self.items.items() if (v["guild"], v["member"]) == (guild_id, member_id)]:
            del self.items[key]
        token = secrets.token_urlsafe(32)
        key = digest(token)
        self.items[key] = {"guild": guild_id, "member": member_id, "expires": now + TICKET_SECONDS,
                           "state": "new", "attempts": 0, "cdata": key[:32]}
        self.issued[(guild_id, member_id)] = recent + [now]
        return token

    def get(self, token, state=None):
        if not isinstance(token, str) or not 20 <= len(token) <= 64:
            return None
        ticket = self.items.get(digest(token))
        if (ticket is None or ticket["expires"] <= monotonic() or ticket["state"] == "used"
                or (state and ticket["state"] != state)):
            return None
        return ticket

    def advance(self, token, before, after):
        ticket = self.get(token, before)
        if ticket is None:
            return None
        ticket["state"] = after
        return ticket


def age_days(member):
    return (discord.utils.utcnow() - member.created_at).days


def check_age(member, settings):
    need, age = settings.get("min_days", 0), age_days(member)
    old = "less than a day" if age < 1 else "1 day" if age == 1 else f"{age:,} days"
    if age >= need:
        return f"✓ Your account is {old} old." + (f" This server asks for {need:,}." if need else "")
    if uses_website(settings) and "young" in settings.get("review", DEFAULT_RULES):
        return (f"Your account is {old} old and this server asks for {need:,}, "
                "so a moderator will have the final say.")
    ready = int(member.created_at.timestamp()) + need * 86400
    raise UsageError(f"This server needs accounts to be at least {need:,} days old. "
                     f"Yours will be on <t:{ready}:D>, so come back then.")


def signals(member, min_days, burst):
    age = (discord.utils.utcnow() - member.created_at).days
    return {
        "young": age < min_days,
        "spammer": bool(getattr(member.public_flags, "spammer", False)),
        "rejoin": bool(getattr(getattr(member, "flags", None), "did_rejoin", False)),
        "default_avatar": member.avatar is None,
        "raid": burst,
    }


class WebVerification(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.tickets = Tickets()
        self.locks = {}
        self.setting_up = set()
        self.caught_up = False

    @property
    def ops_cog(self):
        return self.bot.get_cog("StaffOperations")

    def settings(self, guild):
        return self.ops_cog.ops.config(guild).get("verification", {})

    def web_enabled(self, guild):
        cfg = self.settings(guild)
        return bool(cfg.get("enabled")) and uses_website(cfg)

    async def owner_member(self, guild):
        return guild.owner or await guild.fetch_member(guild.owner_id)

    async def checked_role(self, guild, member):
        cfg = self.settings(guild)
        if not cfg.get("enabled") or not cfg.get("role"):
            raise UsageError("Verification is off in this server.")
        role = self.ops_cog.ops.role(guild, await self.owner_member(guild), int(cfg["role"]), verification=True)
        if not guild.me.guild_permissions.manage_roles:
            raise UsageError("Actualic needs Manage Roles to verify members.")
        if self.bot.protection.quarantine.active(guild.id, member.id):
            raise UsageError("Quarantined members can't verify. Ask the server's staff.")
        panic = getattr(self.bot, "panic_service", None)
        if panic is not None and panic.record(guild.id).get("active"):
            raise UsageError("Verification is paused while the server is in panic mode. Try again later.")
        return role

    def start(self, guild, member):
        if not self.web_enabled(guild):
            raise UsageError("Website verification is off in this server.")
        if member.bot:
            raise UsageError("Bots can't verify.")
        origin = os.environ["ACTUALIC_VERIFY_ORIGIN"].rstrip("/")
        return f"{origin}/v/{self.tickets.create(guild.id, member.id)}"

    async def finish(self, guild_id, member_id):
        guild = self.bot.get_guild(guild_id)
        if guild is None or guild.unavailable:
            raise UsageError("That server isn't available right now. Try again later.")
        key = (guild_id, member_id)
        lock = self.locks.setdefault(key, asyncio.Lock())
        try:
            async with lock:
                return await self._finish(guild, member_id)
        finally:
            if not lock.locked():
                self.locks.pop(key, None)

    async def _finish(self, guild, member_id):
        if not self.web_enabled(guild):
            raise UsageError("Website verification has been turned off in this server.")
        try:
            member = await guild.fetch_member(member_id)
        except discord.NotFound:
            raise UsageError("You're not in that server any more.") from None
        role = await self.checked_role(guild, member)
        cfg = self.settings(guild)
        if role in member.roles:
            await drop_waiting(member, cfg)
            return "verified", f"You're already verified in {guild.name}."
        monitor = getattr(self.bot, "join_monitor", None)
        found = signals(member, cfg.get("min_days", 0), bool(monitor and monitor.burst_recent(guild.id)))
        rules = cfg.get("review", DEFAULT_RULES)
        reasons = [rule for rule in RULES if rule in rules and found[rule]]
        if found["young"] and "young" not in rules:
            await self.ops_cog.verification_log(member, cfg, "age declined")
            return "declined", (f"{guild.name} needs accounts to be at least {cfg.get('min_days', 0)} "
                                "days old. Try again when yours is.")
        if reasons:
            created = await asyncio.to_thread(save_review, self.root, guild.id, member.id, reasons)
            await self.ops_cog.verification_log(member, cfg, "held for review")
            await self.review_card(guild, member, reasons, cfg, created)
            return "review", f"A moderator in {guild.name} will review your verification. You can close this page."
        await swap_roles(self.ops_cog.ops, guild, member, role, cfg, "Actualic website verification")
        await self.ops_cog.verification_log(member, cfg, "verified on the website")
        return "verified", f"You're verified in {guild.name}. You can close this page."

    async def review_card(self, guild, member, reasons, cfg, created):
        if not cfg.get("channel"):
            return
        try:
            channel = self.ops_cog.ops.private(guild, guild.get_channel(int(cfg["channel"])))
        except UsageError:
            return
        embed = card("Verification review", f"{member.mention} needs a moderator's decision.",
                     colour=theme.WARNING)
        field(embed, "Why", "\n".join("• " + RULES[r] for r in reasons), inline=False)
        field(embed, "Account created", f"<t:{int(member.created_at.timestamp())}:R>")
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label="Approve", style=discord.ButtonStyle.success,
                                        custom_id=f"{REVIEW_PREFIX}approve:{member.id}:{created}"))
        view.add_item(discord.ui.Button(label="Deny", style=discord.ButtonStyle.secondary,
                                        custom_id=f"{REVIEW_PREFIX}deny:{member.id}:{created}"))
        try:
            await channel.send(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("Verification review card failed.")

    async def decide(self, guild, staff_id, member_id, approve, created=None):
        try:
            staff = await guild.fetch_member(staff_id)
        except discord.NotFound:
            raise UsageError("You're not in this server.") from None
        if not self.ops_cog.ops.allowed(guild, staff, "verification"):
            raise UsageError("You need Administrator, or Manage Roles with a verification grant, to review members.")
        member = None
        if approve:
            try:
                member = await guild.fetch_member(member_id)
            except discord.NotFound:
                await asyncio.to_thread(take_review, self.root, guild.id, member_id, created)
                return "That member has left, so the review was closed."
            role = await self.checked_role(guild, member)
        claimed = await asyncio.to_thread(claim_review, self.root, guild.id, member_id, created)
        if claimed is None:
            return "This review was already decided, has expired, or was replaced by a newer one."
        cfg = self.settings(guild)
        if approve:
            try:
                await swap_roles(self.ops_cog.ops, guild, member, role, cfg,
                                 f"Verification approved by {staff} ({staff.id})")
            except (discord.HTTPException, UsageError):
                await asyncio.to_thread(return_review, self.root, guild.id, member_id, *claimed)
                raise UsageError("Discord didn't let Actualic give the roles, so the review is still open. "
                                 "Check Actualic's role position and try again.") from None
            await self.ops_cog.verification_log(member, cfg, "approved by staff")
            return "Approved. They're verified now."
        await self.ops_cog.ops.optional_record(guild, "verification", actor=staff.id, subject=member_id,
                                               details={"event": "denied by staff"})
        return "Denied. They stay unverified."

    @commands.Cog.listener()
    async def on_interaction(self, interaction):
        custom = (interaction.data or {}).get("custom_id", "") if interaction.type == discord.InteractionType.component else ""
        if custom == VERIFY_BUTTON:
            await self.button(interaction)
        elif custom.startswith(REVIEW_PREFIX):
            await self.review_button(interaction, custom[len(REVIEW_PREFIX):])

    async def button(self, interaction):
        guild = interaction.guild
        if guild is None:
            return
        try:
            cfg = self.settings(guild)
            role = await self.checked_role(guild, interaction.user)
            if role in getattr(interaction.user, "roles", ()):
                if cfg.get("unverified"):
                    await drop_waiting(interaction.user, cfg)
                raise UsageError("You're already verified here, so there's nothing to do.")
            check_age(interaction.user, cfg)
            if not uses_website(cfg):
                await self.by_age(interaction, role, cfg)
                return
            link = self.start(guild, interaction.user)
        except UsageError as error:
            await interaction.response.send_message(
                embed=problem_embed("You can't verify right now", str(error), example=False), ephemeral=True)
            return
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Open verify.actualic.net", url=link))
        await interaction.response.send_message(
            embed=card("Your private link", "Pass the quick check and sign in with Discord. Actualic only sees who you are.\n"
                       "-# Works once, for the next 10 minutes.", colour=theme.SUCCESS),
            view=view, ephemeral=True)

    async def by_age(self, interaction, role, cfg):
        await interaction.response.defer(ephemeral=True)
        try:
            await swap_roles(self.ops_cog.ops, interaction.guild, interaction.user, role, cfg,
                             "Actualic account-age verification")
        except discord.HTTPException:
            await interaction.followup.send(embed=problem_embed(
                "You can't verify right now", "Actualic couldn't give you the role. Let this server's staff know.",
                example=False), ephemeral=True)
            return
        await self.ops_cog.verification_log(interaction.user, cfg, "verified")
        await interaction.followup.send(
            embed=card(None, with_icon("reply_success", "You're verified. Your channels are open now."), colour=theme.SUCCESS), ephemeral=True)

    async def review_button(self, interaction, value):
        decision, _, rest = value.partition(":")
        member, _, created = rest.partition(":")
        if (interaction.guild is None or decision not in ("approve", "deny") or not member.isdigit()
                or (created and not created.isdigit())):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            message = await self.decide(interaction.guild, interaction.user.id, int(member), decision == "approve",
                                        int(created) if created else None)
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        if message.startswith("This review was already"):
            await interaction.followup.send(message, ephemeral=True)
            return
        await interaction.followup.send(message, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
        try:
            verdict = "Approved" if decision == "approve" else "Denied"
            await interaction.message.edit(content=f"{verdict}: <@{member}> · by {interaction.user.mention}", view=None,
                                           allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    def require_staff(self, guild, actor):
        if not self.ops_cog.ops.allowed(guild, actor, "verification"):
            raise UsageError("Your role isn't allowed to change verification. Ask an administrator.")

    async def post_panel(self, guild, actor, channel):
        if not self.settings(guild).get("enabled"):
            raise UsageError("Turn verification on first, from `.verification`.")
        self.require_staff(guild, actor)
        perms = channel.permissions_for(guild.me)
        if not (perms.view_channel and perms.send_messages and perms.embed_links):
            raise UsageError(f"Actualic needs View Channel, Send Messages and Embed Links in {channel.mention}.")
        embed, view = message(guild, self.settings(guild))
        sent = await channel.send(embed=embed, view=view)
        try:
            await self.ops_cog.ops.configure(guild, actor, "verification",
                                             {"posted": {"channel": channel.id, "message": sent.id}})
        except UsageError:
            await sent.delete()
            raise

    async def publish(self, guild, actor, channel):
        await self.post_panel(guild, actor, channel)
        note = f"Posted in {channel.mention}."
        if self.settings(guild).get("lobby"):
            return note
        if not is_server_owner(guild, actor):
            return note + " The server owner can hide it from verified members with `verification lobby`."
        try:
            await self.ops_cog.ops.configure(guild, actor, "verification", {"lobby": channel.id})
        except UsageError as error:
            return f"{note} Verified members can still see that channel: {error}"
        return note + " Verified members won't see that channel any more."

    async def refresh_message(self, guild):
        place = self.settings(guild).get("posted")
        channel = guild.get_channel(int(place["channel"])) if place else None
        if channel is None:
            return "Saved. It isn't posted anywhere yet."
        embed, view = message(guild, self.settings(guild))
        try:
            await channel.get_partial_message(int(place["message"])).edit(embed=embed, view=view)
        except discord.NotFound:
            return "Saved. The posted message was deleted, so it needs posting again."
        except discord.HTTPException:
            return f"Saved, but Actualic couldn't update the message in {channel.mention}. Try posting it again."
        return f"Saved, and updated in {channel.mention}."

    def access_plan(self, guild, waiting, verified, verify_channel):
        quarantine = self.bot.protection.quarantine.state.data.get(str(guild.id), {})
        return plan_access(guild, waiting, verified, verify_channel, self.ops_cog.ops.protected_channels(guild),
                           set(quarantine.get("category_ids", [])) | set(quarantine.get("room_ids", [])))

    async def set_up_server(self, guild, actor, *, waiting=None, verified=None, channel=None, days=7, progress=None):
        if not is_server_owner(guild, actor):
            raise UsageError("Only the server owner can set this up.")
        if guild.id in self.setting_up:
            raise UsageError("This server is already being set up. Give it a moment.")
        perms = guild.me.guild_permissions
        if not (perms.manage_roles and perms.manage_channels):
            raise UsageError("Actualic needs Manage Roles and Manage Channels to set this up.")
        ops = self.ops_cog.ops
        given = {int(r) for r in self.bot.community.config(guild.id).get("autorole", {}).get("roles", [])}
        if verified is not None and verified.id in given:
            raise UsageError(f"{verified.mention} is given to everyone who joins, so nobody would need to verify. "
                             "Take it out of `.autorole` first.")
        if channel is not None and channel.id in ops.protected_channels(guild):
            raise UsageError(f"{channel.mention} is a staff, log or ticket channel. Choose another one for verifying.")
        self.setting_up.add(guild.id)
        made = []
        try:
            try:
                if waiting is None:
                    made.append(waiting := await guild.create_role(
                        name="Unverified", permissions=discord.Permissions.none(), reason=REASON))
                if verified is None:
                    made.append(verified := await guild.create_role(
                        name="Verified", permissions=discord.Permissions.none(), reason=REASON))
                if channel is None:
                    made.append(channel := await guild.create_text_channel(
                        "verify", position=0, topic="Verify here to open the rest of the server.", reason=REASON,
                        overwrites={
                            guild.default_role: discord.PermissionOverwrite(
                                view_channel=True, send_messages=True, add_reactions=False, create_public_threads=False,
                                create_private_threads=False),
                            guild.me: discord.PermissionOverwrite(view_channel=True, send_messages=True, embed_links=True,
                                                                  read_message_history=True)}))
                actor = await guild.fetch_member(actor.id)
                cfg = self.settings(guild)
                notes = []
                patch = {"unverified": str(waiting.id), "role": str(verified.id), "min_days": days, "server": True,
                         "gates": [g for g in cfg.get("gates", []) if g != str(channel.id)],
                         "lobby": str(channel.id), "enabled": True}
                try:
                    await ops.configure(guild, actor, "verification", patch)
                except UsageError as error:
                    if self.settings(guild).get("role") != str(verified.id) or not self.settings(guild).get("server"):
                        raise
                    notes.append(str(error))
            except Exception:
                for item in made:
                    try:
                        await item.delete(reason=REASON)
                    except discord.HTTPException:
                        log.warning("A part-finished verification setup couldn't be removed.")
                raise
            plan = self.access_plan(guild, waiting, verified, channel.id)
            failed = await apply_access(self.root, guild, plan["changes"], progress)
            try:
                if (self.settings(guild).get("posted") or {}).get("channel") == str(channel.id):
                    note = await self.refresh_message(guild)
                    if "again" in note:
                        await self.post_panel(guild, actor, channel)
                else:
                    await self.post_panel(guild, actor, channel)
            except (UsageError, discord.HTTPException) as error:
                notes.append(str(error) if isinstance(error, UsageError) else
                             f"Actualic couldn't post the Verify button in {channel.mention}.")
            return dict(waiting=waiting, verified=verified, channel=channel, plan=plan, failed=failed, notes=notes)
        finally:
            self.setting_up.discard(guild.id)

    async def undo_server(self, guild, actor):
        if not is_server_owner(guild, actor):
            raise UsageError("Only the server owner can undo this.")
        if guild.id in self.setting_up:
            raise UsageError("This server is being set up. Wait for it to finish.")
        self.setting_up.add(guild.id)
        try:
            try:
                await self.ops_cog.ops.configure(guild, actor, "verification",
                                                 {"enabled": False, "server": False, "lobby": None})
            except UsageError:
                if self.settings(guild).get("enabled"):
                    raise
            return await restore_access(self.root, guild)
        finally:
            self.setting_up.discard(guild.id)

    def holding(self, guild):
        if self.ops_cog is None or getattr(self.ops_cog, "ops", None) is None:
            return None, {}
        cfg = self.settings(guild)
        role = waiting_role(guild, cfg) if cfg.get("enabled") else None
        if role is not None and self.ops_cog.ops.unverified_problem(guild, role, cfg):
            log.warning("A server's Unverified role can't be given any more: its position or permissions changed.")
            role = None
        return role, cfg

    async def hold(self, member):
        role, cfg = self.holding(member.guild)
        if role is None or member.bot or member.pending:
            return
        if not {role.id, int(cfg["role"])} & {r.id for r in member.roles}:
            try:
                await member.add_roles(role, reason="Actualic: not verified yet")
            except discord.NotFound:
                return
            except discord.HTTPException:
                log.warning("The Unverified role couldn't be given to a new member.")
                return
        if member.joined_at and self.caught_up:
            await asyncio.to_thread(joins_seen, self.root, member.guild.id, int(member.joined_at.timestamp()))

    @commands.Cog.listener()
    async def on_member_join(self, member):
        await self.hold(member)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.pending and not after.pending:
            await self.hold(after)

    @commands.Cog.listener()
    async def on_disconnect(self):
        self.caught_up = False

    @commands.Cog.listener()
    async def on_resumed(self):
        await self.catch_up()

    @commands.Cog.listener()
    async def on_ready(self):
        await self.catch_up()

    async def catch_up(self):
        for guild in list(self.bot.guilds):
            role, _ = self.holding(guild)
            if role is None:
                continue
            seen = await asyncio.to_thread(joins_seen, self.root, guild.id)
            if seen is None:
                await asyncio.to_thread(joins_seen, self.root, guild.id, int(time()))
                continue
            missed = [m for m in guild.members if m.joined_at and int(m.joined_at.timestamp()) > seen]
            for member in missed:
                await self.hold(member)
            if missed:
                await asyncio.to_thread(joins_seen, self.root, guild.id,
                                        max(int(member.joined_at.timestamp()) for member in missed))
        self.caught_up = True

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        guild = channel.guild
        role, cfg = self.holding(guild)
        if role is None or not cfg.get("server") or guild.id in self.setting_up:
            return
        verified = guild.get_role(int(cfg["role"]))
        if verified is None or not channel.permissions_for(role).view_channel or not can_change(guild, channel):
            return
        changes = [(channel, who, wanted) for who, wanted in wanted_access(
            guild, channel, role, verified, int(cfg.get("lobby") or 0), self.ops_cog.ops.protected_channels(guild))]
        await apply_access(self.root, guild, changes)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await asyncio.to_thread(forget_guild, self.root, guild.id)
