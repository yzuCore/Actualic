"""Verification through verify.actualic.net: Turnstile, Discord sign-in, then the role or a staff review.

Privacy rules: no IP addresses, IP hashes, device fingerprints or cross-server identifiers are
read or stored. Links live in memory only. A review keeps which rules matched, never raw data.
"""

import asyncio
import hashlib
import logging
import os
import secrets
from collections import OrderedDict
from time import monotonic, time

import discord
from discord.ext import commands

from core import theme
from core.clear_errors import problem_embed
from core.command_ui import UsageError, card, field
from database.storage import _connection
from security.verify_message import VERIFY_BUTTON, message

log = logging.getLogger(__name__)

TICKET_SECONDS = 600
TICKET_LIMIT = 5000
LINKS_PER_MEMBER = 3  # In ten minutes.
REVIEW_DAYS = 7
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
    """Web verification needs its public origin, edge key and Turnstile keys."""
    return all(os.getenv(name) for name in (
        "ACTUALIC_VERIFY_ORIGIN", "ACTUALIC_VERIFY_EDGE_KEY", "ACTUALIC_TURNSTILE_SITE_KEY",
        "ACTUALIC_TURNSTILE_SECRET", "ACTUALIC_DASHBOARD_SECRET"))


def uses_website(settings):
    """Members verify on the website wherever it's set up, unless the server has chosen the command."""
    return configured() and settings.get("method", "web") == "web"


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Tickets:
    """Single-use links, kept in memory by hash. A restart simply cancels open links."""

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
        # A new link replaces any older one for the same member and server.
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
        """Move a ticket on only from the expected state. No await between check and set, so it's atomic."""
        ticket = self.get(token, before)
        if ticket is None:
            return None
        ticket["state"] = after
        return ticket


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS verification_reviews (
        guild INTEGER NOT NULL, member INTEGER NOT NULL, reasons TEXT NOT NULL, created INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")
    # The verify channel's View Channel setting for the verification role before Actualic changed it.
    db.execute("""CREATE TABLE IF NOT EXISTS verification_lobby (
        guild INTEGER PRIMARY KEY, channel INTEGER NOT NULL, role INTEGER NOT NULL, prior TEXT NOT NULL)""")


PRIOR = {True: "allow", False: "deny", None: "neutral"}
PRIOR_VALUE = {text: value for value, text in PRIOR.items()}


def lobby_save(root, guild, channel, role, prior):
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR REPLACE INTO verification_lobby VALUES (?,?,?,?)", (guild, channel, role, PRIOR[prior]))


def lobby_take(root, guild, channel, role):
    """The saved earlier setting for this channel and role, removing the record. None if Actualic has none."""
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        row = db.execute("SELECT prior FROM verification_lobby WHERE guild=? AND channel=? AND role=?",
                         (guild, channel, role)).fetchone()
        db.execute("DELETE FROM verification_lobby WHERE guild=?", (guild,))
        return row[0] if row else None


def prune(db):
    db.execute("DELETE FROM verification_reviews WHERE created<?", (int(time()) - REVIEW_DAYS * 86400,))


def save_review(root, guild, member, reasons):
    """Store a pending review and return its revision, which the review card carries."""
    created = int(time())
    with _connection(root) as db:
        prepare(db)
        prune(db)
        db.execute("""INSERT INTO verification_reviews VALUES (?,?,?,?)
            ON CONFLICT(guild, member) DO UPDATE SET reasons=excluded.reasons, created=excluded.created""",
                   (guild, member, ",".join(reasons), created))
    return created


def claim_review(root, guild, member, created=None):
    """Atomically remove a pending, unexpired review and return (reasons, created).

    None if it was already decided, has expired, or `created` names an older review of the same member.
    """
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        prune(db)
        row = db.execute("SELECT reasons, created FROM verification_reviews WHERE guild=? AND member=?",
                         (guild, member)).fetchone()
        if row is None or (created is not None and row[1] != created):
            return None
        db.execute("DELETE FROM verification_reviews WHERE guild=? AND member=?", (guild, member))
        return row[0].split(","), row[1]


def take_review(root, guild, member, created=None):
    """Remove and return a pending review's reasons, or None if someone already decided it."""
    claimed = claim_review(root, guild, member, created)
    return claimed[0] if claimed else None


def return_review(root, guild, member, reasons, created):
    """Put a claimed review back after the decision couldn't be carried out."""
    with _connection(root) as db:
        prepare(db)
        db.execute("INSERT OR IGNORE INTO verification_reviews VALUES (?,?,?,?)",
                   (guild, member, ",".join(reasons), created))


def reviews(root, guild):
    with _connection(root) as db:
        prepare(db)
        prune(db)
        return [(member, reasons.split(","), created) for member, reasons, created in db.execute(
            "SELECT member, reasons, created FROM verification_reviews WHERE guild=? ORDER BY created", (guild,))]


def forget_member(db, member):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='verification_reviews'").fetchone():
        db.execute("DELETE FROM verification_reviews WHERE member=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare(db)
        db.execute("DELETE FROM verification_reviews WHERE guild=?", (guild,))
        db.execute("DELETE FROM verification_lobby WHERE guild=?", (guild,))


def signals(member, min_days, burst):
    """Only signals Discord already gives every bot. No tracking."""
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
        """Fresh checks shared by completion and staff approval. Returns the role."""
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
        """A link for this member, after the same checks the button and ?verify make."""
        if not self.web_enabled(guild):
            raise UsageError("Website verification is off in this server.")
        if member.bot:
            raise UsageError("Bots can't verify.")
        origin = os.environ["ACTUALIC_VERIFY_ORIGIN"].rstrip("/")
        return f"{origin}/v/{self.tickets.create(guild.id, member.id)}"

    async def finish(self, guild_id, member_id):
        """Called after Turnstile and Discord sign-in. Returns ("verified"|"review"|"declined", message)."""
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
        if role in member.roles:
            return "verified", f"You're already verified in {guild.name}."
        cfg = self.settings(guild)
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
        await member.add_roles(*self.ops_cog.ops.verification_roles(guild, role, cfg),
                               reason="Actualic website verification")
        await self.ops_cog.verification_log(member, cfg, "verified on the website")
        return "verified", f"You're verified in {guild.name}. You can close this page."

    async def review_card(self, guild, member, reasons, cfg, created):
        if not cfg.get("channel"):
            return
        try:
            channel = self.ops_cog.ops.private(guild, guild.get_channel(int(cfg["channel"])))
        except UsageError:
            return
        embed = card("Verification review", f"{member.mention} (`{member.id}`) needs a moderator's decision.",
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
        """Shared by the review buttons and the dashboard. Rechecks the moderator first.

        `created` is the review revision the moderator saw; a newer review of the same member isn't decided by it.
        """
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
                await member.add_roles(*self.ops_cog.ops.verification_roles(guild, role, cfg),
                                       reason=f"Verification approved by {staff} ({staff.id})")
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
            if not self.web_enabled(guild):
                raise UsageError("Website verification is off in this server.")
            role = await self.checked_role(guild, interaction.user)
            if role in getattr(interaction.user, "roles", ()):
                raise UsageError("You're already verified here, so there's nothing to do.")
            # Last, so a refused click doesn't use up one of the member's links.
            link = self.start(guild, interaction.user)
        except UsageError as error:
            await interaction.response.send_message(
                embed=problem_embed("You can't verify right now", str(error), example=False), ephemeral=True)
            return
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Open verify.actualic.net", url=link))
        await interaction.response.send_message(
            embed=card("Your private link", "It works once, for the next 10 minutes.\n"
                       "**1.** Pass the quick check.\n**2.** Sign in with Discord. Actualic only sees who you are.\n"
                       "**3.** Come back here. Your channels open by themselves.", colour=theme.SUCCESS),
            view=view, ephemeral=True)

    async def review_button(self, interaction, value):
        decision, _, rest = value.partition(":")
        member, _, created = rest.partition(":")
        if (interaction.guild is None or decision not in ("approve", "deny") or not member.isdigit()
                or (created and not created.isdigit())):
            return
        await interaction.response.defer(ephemeral=True)
        try:
            # Cards posted before revisions existed carry no revision, so they decide whatever is pending.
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
        """Post the server's verify message and remember where it is, so later changes reach it."""
        if not configured():
            raise UsageError("The verification website isn't set up on this copy of Actualic.")
        if not self.web_enabled(guild):
            raise UsageError("Turn verification on first, from `?verification`. If you chose the command, "
                             "switch back with `?verification method website`.")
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
            # Verification can't work as it's set up, so don't leave a button that refuses everyone.
            await sent.delete()
            raise

    async def publish(self, guild, actor, channel):
        """Post it, then hide that channel from verified members when the owner is the one posting."""
        await self.post_panel(guild, actor, channel)
        note = f"Posted in {channel.mention}."
        if self.settings(guild).get("lobby"):
            return note
        if actor.id != guild.owner_id:
            return note + " The server owner can hide it from verified members with `verification lobby`."
        try:
            await self.ops_cog.ops.configure(guild, actor, "verification", {"lobby": channel.id})
        except UsageError as error:
            return f"{note} Verified members can still see that channel: {error}"
        return note + " Verified members won't see that channel any more."

    async def refresh_message(self, guild):
        """Update the posted message after a change. Returns what to tell the person who changed it."""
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

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await asyncio.to_thread(forget_guild, self.root, guild.id)
