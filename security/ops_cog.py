from collections import OrderedDict
from datetime import datetime, timezone
import asyncio
import json
import logging
import os
import sqlite3
from time import monotonic
from urllib.parse import urlsplit

import aiohttp
import discord
from discord.ext import commands, tasks

from community.settings import fill
from core.clear_errors import plain_reason
from core.application_emojis import prefix as with_icon
from core import theme
from core.command_ui import BriefUsageError, PagesView, UsageError, card, field, safe
from core.command_input import MemberReference
from security.operations import PRIVATE_ACTIONS, RECORDS, Operations
from security.link_checks import CREDIT, LinkChecks, feed_health, switched_on
from security.ops_policy import MODULES, automation_matches, automation_rule_id, snowflake
from security.staff_commands import PRIVATE_TITLES, staff_record_card, STAFF_ACTION_STYLE
from security.scam_links import ScamLinkStore, links
from security.threat_feed import ThreatFeed

LOG = logging.getLogger(__name__)
FEED_SOURCE = "feed:openphish"
SCAM_RECENT_LIMIT = 4096
SCAM_RECENT_SECONDS = 60


class StaffRecordPages(PagesView):
    def __init__(self, ctx, service, action, pages):
        super().__init__(ctx, pages)
        self.service = service
        self.scope = RECORDS[action][0]

    async def interaction_check(self, interaction):
        if not await super().interaction_check(interaction):
            return False
        guild = self.ctx.bot.get_guild(self.ctx.guild.id)
        member = guild.get_member(interaction.user.id) if guild else None
        if not member or not self.service.allowed(guild, member, self.scope):
            await interaction.response.send_message(
                "Your access to these records changed.", ephemeral=True
            )
            return False
        return True


class StaffOperations(commands.Cog):
    def __init__(self, bot, root):
        self.bot = bot
        self.ops = Operations(bot, root)
        self.feed = ThreatFeed()
        self.ops.feed = self.feed
        self.links = ScamLinkStore(root)
        self.ops.links = self.links
        self.link_checks = self.ops.link_checks = LinkChecks(root)
        self.cooldowns = OrderedDict()
        self.scam_recent = OrderedDict()
        self.verifying = set()
        self.edit_queue = asyncio.Queue(maxsize=64)
        self.pending_edits = set()
        self.edit_worker = None

    async def cog_load(self):
        await self.ops.store.start()
        try:
            await asyncio.to_thread(self.links.setup)
            if os.getenv("ACTUALIC_OPENPHISH") == "1":
                state, urls = await asyncio.to_thread(self.links.feed_snapshot, FEED_SOURCE)
                if state and state[0] and urls:
                    self.feed.entries = urls
                    self.feed.fetched = datetime.fromtimestamp(state[0], timezone.utc)
                    self.feed.attempted = datetime.fromtimestamp(state[1] or state[0], timezone.utc)
                    self.feed.failed = bool(state[2])
        except (OSError, sqlite3.Error):
            LOG.warning("Scam link store could not be opened.")
        self.bot.staff_ops = self.ops
        self.feed_task.start()
        self.retention_task.start()
        self.start_edit_worker()

    def start_edit_worker(self):
        if self.edit_worker is None or self.edit_worker.done():
            self.edit_worker = asyncio.create_task(self.process_uncached_edits())

    def cog_unload(self):
        self.feed_task.cancel()
        self.retention_task.cancel()
        if self.edit_worker is not None:
            self.edit_worker.cancel()
        self.link_checks.close()

    @tasks.loop(minutes=5)
    async def feed_task(self):
        if not any(
            record.get("scam", {}).get("enabled")
            for record in self.ops.store.settings.values()
        ):
            return
        if switched_on():
            before = self.link_checks.state.get("tried")
            problem = await asyncio.to_thread(self.link_checks.refresh)
            if problem and self.link_checks.state.get("tried") != before:
                LOG.warning("PhishTank's list wasn't updated: %s", problem)
        if os.getenv("ACTUALIC_OPENPHISH") != "1":
            return
        now = datetime.now(timezone.utc)
        if not self.feed.refresh_due(now):
            return
        self.feed.attempted = now
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15)
            ) as http:
                await self.feed.refresh(http)
            self.feed.failed = False
        except (aiohttp.ClientError, TimeoutError, ValueError):
            self.feed.failed = True
            LOG.warning("Phishing feed refresh failed.")
            try:
                await asyncio.to_thread(self.links.record_failure, FEED_SOURCE, int(now.timestamp()))
            except (OSError, sqlite3.Error):
                pass
            return
        try:
            await asyncio.to_thread(self.links.replace_feed, FEED_SOURCE, self.feed.entries,
                                    int(self.feed.fetched.timestamp()))
        except (OSError, sqlite3.Error):
            LOG.warning("Phishing feed snapshot could not be saved; the in-memory copy is still used.")

    @tasks.loop(hours=6)
    async def retention_task(self):
        try:
            await self.ops.store.sweep()
            if self.bot.is_ready():
                await self.clean_departed()
                protection = getattr(self.bot, "protection", None)
                if protection:
                    for guild in self.bot.guilds:
                        try:
                            await protection.quarantine.prune_releases(guild.id)
                        except OSError:
                            LOG.warning(
                                "Completed quarantine history could not be pruned."
                            )
        except OSError:
            LOG.warning("Staff records retention could not run.")

    def reserve(self, key, seconds):
        now = monotonic()
        if self.cooldowns.get(key, 0) > now:
            return False
        if len(self.cooldowns) >= 4096:
            self.cooldowns = OrderedDict(
                (k, v) for k, v in self.cooldowns.items() if v > now
            )
            if len(self.cooldowns) >= 4096:
                return False
        self.cooldowns[key] = now + seconds
        return True

    def first_scam_match(self, key):
        now = monotonic()
        while self.scam_recent:
            oldest, expires = next(iter(self.scam_recent.items()))
            if expires > now:
                break
            del self.scam_recent[oldest]
        if key in self.scam_recent:
            return False
        if len(self.scam_recent) >= SCAM_RECENT_LIMIT:
            self.scam_recent.popitem(last=False)
        self.scam_recent[key] = now + SCAM_RECENT_SECONDS
        return True

    async def traced(self, guild, content, cfg):
        checks, store = vars(self).get("link_checks"), vars(self).get("links")
        if checks is None or not switched_on() or not content:
            return None
        trusted = set(cfg.get("trusted", ()))

        def work():
            for found in checks.check(content):
                try:
                    if found[1] not in trusted and not (
                        store is not None and guild.id in store.allowing and store.allowlisted(guild.id, found[2])
                    ):
                        return found
                except (OSError, sqlite3.Error):
                    return None
            return None

        return await asyncio.to_thread(work)

    async def scan(self, message):
        guild = message.guild
        if not guild or message.author.bot or message.webhook_id:
            return False
        cfg = self.ops.config(guild).get("scam", {})
        if not cfg.get("enabled"):
            return False
        host, source = None, "feed"
        store = vars(self).get("links")
        if os.getenv("ACTUALIC_OPENPHISH") == "1":
            host = self.feed.match(
                message.content, cfg.get("trusted", ()), datetime.now(timezone.utc)
            )
            if host and store is not None and guild.id in store.allowing:
                trusted = set(cfg.get("trusted", ()))
                matched = [url for url in links(message.content)
                           if url in self.feed.entries and urlsplit(url).hostname not in trusted]
                try:
                    allowed = await asyncio.to_thread(
                        lambda: {url for url in matched if store.allowlisted(guild.id, url)})
                    remaining = [url for url in matched if url not in allowed]
                    host = urlsplit(remaining[0]).hostname if remaining else None
                except (OSError, sqlite3.Error):
                    pass
        traced = None if host else await self.traced(guild, message.content, cfg)
        if traced and traced[0]:
            host = traced[1]
        if not host and store is not None and guild.id in store.guilds:
            found = links(message.content)
            try:
                hit = await asyncio.to_thread(store.match, guild.id, found)
            except (OSError, sqlite3.Error):
                hit = None
            if hit and hit["host"] not in cfg.get("trusted", ()):
                host, source, traced = hit["host"], "reviewed " + hit["kind"], None
        if not host and traced:
            host, source = traced[1], "suspicious"
        if not host or not self.first_scam_match((guild.id, message.id)):
            return False
        deleted = False
        punish = "alert" if source == "suspicious" else cfg.get("punish", "alert")
        if (
            (source == "feed" or punish != "alert")
            and cfg.get("mode", "alert") == "delete"
            and message.channel.permissions_for(guild.me).manage_messages
        ):
            try:
                await message.delete()
                deleted = True
            except discord.HTTPException:
                LOG.warning("Scam message deletion failed.")
        outcome = "Alert only"
        if punish != "alert" and self.reserve(("scam-punish", guild.id, message.author.id), 300):
            from security.auto_actions import punish as apply_punishment

            outcome = await apply_punishment(
                self.bot, guild, message.author.id, punish,
                f"Scam link ({source}) for {host} in channel {message.channel.id}",
                seconds=cfg.get("punish_seconds", 86400), source="scam",
                channel=message.channel, label="Scam link",
                still_authorized=lambda: self.ops.config(guild).get("scam", {}).get("punish") == punish,
            )
        context = {
            "host": host,
            "source": source,
            "channel": str(message.channel.id),
            "message": str(message.id),
            "deleted": deleted,
            "punishment": outcome,
        }
        await self.ops.incident(
            guild, {"feed": "Phishing feed match", "suspicious": "Suspicious link"}.get(source, "Reviewed scam link"),
            subject=message.author.id, context=context
        )
        await self.ops.optional_record(
            guild,
            "audit",
            subject=message.author.id,
            details={"event": "scam", **context},
        )
        if self.reserve((guild.id, "scam", message.author.id), 30) and self.reserve(
            (guild.id, "scam-alert"), 3
        ):
            try:
                channel = self.ops.private(
                    guild, guild.get_channel(int(cfg["channel"]))
                )
                from core.application_emojis import icon

                mark = icon("security_panic")
                embed = card(
                    (f"{mark} " if mark else "") + ("Suspicious link" if source == "suspicious" else "Potential scam link"),
                    (f"`{host}`\n{safe(traced[3], 900)}" if traced else
                     f"`{host}` is a known scam link." if source == "feed" else
                     f"`{host}` was flagged by your moderators ({source.split()[-1]})."),
                    colour=theme.SECURITY,
                )
                embed.timestamp = None
                field(embed, "Member", f"<@{message.author.id}>\n`{message.author.id}`")
                field(embed, "Channel", f"<#{message.channel.id}>")
                field(embed, "Message", "Removed" if deleted else
                      f"[Jump to message](https://discord.com/channels/{guild.id}/{message.channel.id}/{message.id})")
                field(embed, "Action", outcome, inline=False)
                if traced:
                    embed.set_footer(text=CREDIT)

                await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            except (discord.HTTPException, UsageError):
                LOG.warning("Scam alert delivery failed.")
        return deleted

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.content != after.content and not self.bot.feature_state.data.get(
            "maintenance"
        ):
            await self.scan(after)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        if (
            payload.cached_message is not None
            or not payload.guild_id
            or self.bot.feature_state.data.get("maintenance")
        ):
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        cfg = self.ops.config(guild).get("scam", {})
        content = payload.data.get("content")
        if not cfg.get("enabled") or not isinstance(content, str):
            return
        known = os.getenv("ACTUALIC_OPENPHISH") == "1" and self.feed.match(
            content, cfg.get("trusted", ()), datetime.now(timezone.utc)
        )
        if not known and not await self.traced(guild, content, cfg):
            return
        key = (guild.id, payload.channel_id, payload.message_id)
        if key in self.pending_edits:
            return
        try:
            self.edit_queue.put_nowait(key)
        except asyncio.QueueFull:
            if self.reserve(("edit-overflow",), 60):
                LOG.warning("Uncached phishing edit queue is full.")
        else:
            self.pending_edits.add(key)

    async def process_uncached_edits(self):
        while True:
            await self.process_uncached_edit()
            await asyncio.sleep(1)

    async def process_uncached_edit(self):
        key = await self.edit_queue.get()
        try:
            guild_id, channel_id, message_id = key
            guild = self.bot.get_guild(guild_id)
            if (
                not guild
                or self.bot.feature_state.data.get("maintenance")
                or not self.ops.enabled(guild, "scam")
                or not (switched_on() or os.getenv("ACTUALIC_OPENPHISH") == "1")
            ):
                return
            channel = guild.get_channel_or_thread(channel_id)
            if channel is None:
                return
            message = await channel.fetch_message(message_id)
            await self.scan(message)
        except (discord.HTTPException, OSError, RuntimeError):
            LOG.debug("Could not inspect a queued phishing edit.")
        except Exception as error:
            LOG.warning("Phishing edit check failed: %s", type(error).__name__)
        finally:
            self.pending_edits.discard(key)
            self.edit_queue.task_done()

    @commands.Cog.listener("on_ready")
    async def clean_departed(self):
        try:
            await self.ops.clean_departed({guild.id for guild in self.bot.guilds})
        except OSError:
            LOG.warning("Staff settings reconciliation failed.")

    @commands.Cog.listener()
    async def on_guild_join(self, guild):
        async with self.ops.configure_lock:
            if guild.id not in self.ops.pending_cleanup:
                self.ops.departed.discard(guild.id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        async with self.ops.configure_lock:
            self.ops.departed.add(guild.id)

    async def forget_server(self, guild):
        await self.ops.leave(guild)

    async def automate(self, guild, actor, trigger, content="", channel=None):
        if (
            actor.bot
            or not self.ops.enabled(guild, "automation")
            or self.bot.feature_state.data.get("maintenance")
        ):
            return False
        rules = self.ops.config(guild)["automation"].get("rules", [])
        for rule in rules:
            rule_id = automation_rule_id(rule)
            if not automation_matches(
                rule, trigger, content, (datetime.now(timezone.utc) - actor.created_at).days
            ):
                continue
            action = rule["action"]
            target = (
                channel
                if action == "reply"
                else guild.get_channel(int(rule["channel"]))
            )
            if not isinstance(target, discord.TextChannel):
                continue
            try:
                if action == "alert":
                    self.ops.private(guild, target)
                perms = target.permissions_for(guild.me)
                if not (perms.view_channel and perms.send_messages):
                    continue
                if trigger != "join" and action == "send" and target != channel:
                    continue
                if not self.reserve((guild.id, "rule", rule_id), rule["cooldown"]):
                    return trigger == "command"
                if not self.reserve((guild.id, "automation"), 2):
                    return trigger == "command"
                await target.send(
                    fill(rule["text"], actor, target), allowed_mentions=discord.AllowedMentions.none()
                )
                await self.ops.optional_record(
                    guild,
                    "audit",
                    subject=actor.id,
                    details={"event": "automation", "rule": rule_id},
                )
                return True
            except (discord.HTTPException, UsageError):
                LOG.warning("Automation action could not be delivered.")
        return False

    async def custom_message(self, message, ctx):
        if not message.guild or message.webhook_id or ctx.command:
            return False
        if ctx.prefix:
            return await self.automate(
                message.guild,
                message.author,
                "command",
                (ctx.invoked_with or "").casefold(),
                message.channel,
            )
        return await self.automate(
            message.guild, message.author, "keyword", message.content, message.channel
        )

    async def verification_log(self, member, cfg, outcome):
        await self.ops.optional_record(
            member.guild, "verification", subject=member.id, details={"event": outcome}
        )
        if cfg.get("channel") and self.reserve((member.guild.id, "verification"), 5):
            try:
                channel = self.ops.private(
                    member.guild, member.guild.get_channel(int(cfg["channel"]))
                )
                await channel.send(
                    embed=card(
                        "Member verification", f"{member.mention} · `{member.id}` · {outcome}"
                    ),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except (discord.HTTPException, UsageError):
                LOG.warning("Verification log delivery failed.")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        if member.bot or self.bot.feature_state.data.get("maintenance"):
            return
        guild = member.guild
        cfg = self.ops.config(guild).get("verification", {})
        if cfg.get("enabled"):
            young = (discord.utils.utcnow() - member.created_at).days < cfg.get(
                "min_days", 0
            )
            await self.verification_log(
                member, cfg, "eligible" if not young else "below minimum age"
            )
        await self.automate(guild, member, "join")

    @commands.hybrid_command(
        help="Verify yourself to open the rest of the server."
    )
    @commands.guild_only()
    @commands.cooldown(2, 30, commands.BucketType.user)
    async def verify(self, ctx):
        if getattr(ctx, "interaction", None):
            await ctx.defer(ephemeral=True)
        cfg = self.ops.config(ctx.guild).get("verification", {})
        if not cfg.get("enabled"):
            raise UsageError("Verification is turned off in this server.")
        from security.web_verification import uses_website

        if uses_website(cfg):
            await self.web_verify(ctx)
            return
        owner = ctx.guild.owner
        if not owner:
            raise UsageError("Actualic is still loading this server. Try again in a minute.")
        role = self.ops.role(ctx.guild, owner, int(cfg["role"]), verification=True)
        if not ctx.guild.me.guild_permissions.manage_roles:
            raise UsageError("Actualic needs Manage Roles to verify members.")
        from security.web_verification import check_age
        from security.verification_access import drop_waiting, swap_roles

        if role in ctx.author.roles:
            opened = await drop_waiting(ctx.author, cfg)
            await ctx.send("You're verified, and your channels are open again." if opened else "You are already verified.")
            return
        if self.bot.protection.quarantine.active(ctx.guild.id, ctx.author.id):
            raise UsageError("You're in quarantine, so you can't verify. Ask this server's staff.")
        key = (ctx.guild.id, ctx.author.id)
        if key in self.verifying:
            raise UsageError("You're already being verified. Give it a moment.")
        self.verifying.add(key)
        try:
            try:
                check_age(ctx.author, cfg)
            except UsageError:
                await self.verification_log(ctx.author, cfg, "age declined")
                raise
            await swap_roles(self.ops, ctx.guild, ctx.author, role, cfg, "Actualic account-age verification")
            await self.verification_log(ctx.author, cfg, "verified")
        finally:
            self.verifying.discard(key)
        await ctx.send(
            embed=card(
                None,
                with_icon("reply_success", "You're verified. Your channels are open now."),
                colour=theme.SUCCESS,
            )
        )

    async def web_verify(self, ctx):
        from security.verify_message import message

        cog = self.bot.get_cog("WebVerification")
        if cog is None:
            raise BriefUsageError("The verification website isn't working right now. Try again in a few minutes.")
        role = await cog.checked_role(ctx.guild, ctx.author)
        cfg = cog.settings(ctx.guild)
        if role in ctx.author.roles:
            from security.verification_access import drop_waiting

            await drop_waiting(ctx.author, cfg)
            await ctx.send(embed=card(None, "You're already verified here.", colour=theme.SUCCESS))
            return
        from security.web_verification import check_age

        try:
            check_age(ctx.author, cfg)
        except UsageError:
            await self.verification_log(ctx.author, cfg, "age declined")
            raise
        embed, view = message(ctx.guild, cfg)
        await ctx.send(embed=embed, view=view, delete_after=600)

    @commands.command(
        help="DM Actualic with appeal SERVER_ID REASON to appeal your own active ban."
    )
    @commands.dm_only()
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def appeal(self, ctx, guild_id: int, *, reason: str):
        guild = self.bot.get_guild(guild_id)
        if not guild or guild.unavailable:
            raise UsageError("Actualic isn't in that server, or can't reach it right now. Check the server ID.")
        try:
            number = await self.ops.submit_appeal(guild, ctx.author, reason)
        except ValueError as exc:
            raise UsageError(plain_reason(exc)) from None
        try:
            channel = self.ops.private(
                guild,
                guild.get_channel(int(self.ops.config(guild)["appeals"]["channel"])),
            )
            await channel.send(
                embed=card(
                    "Ban appeal submitted",
                    f"Appeal #{number} is ready for administrator review.",
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (discord.HTTPException, UsageError):
            LOG.warning("Appeal notification delivery failed.")
        await ctx.send(f"✅ Appeal #{number} was recorded for review.")

    @commands.command(
        help="DM Actualic with appealstatus SERVER_ID to check your latest appeal."
    )
    @commands.dm_only()
    @commands.cooldown(4, 60, commands.BucketType.user)
    async def appealstatus(self, ctx, guild_id: int):
        guild = self.bot.get_guild(guild_id)
        if guild is None or guild.unavailable:
            raise UsageError("Actualic isn't in that server, or can't reach it right now. Check the server ID.")
        status = await self.ops.appeal_status(guild, ctx.author.id)
        await ctx.send(status)

    @commands.command(
        name="ops",
        help="Staff operations. Use without arguments for setup and examples.",
    )
    @commands.guild_only()
    @commands.cooldown(4, 15, commands.BucketType.member)
    async def operations_command(self, ctx, action: str = "", *, args: str = ""):
        action = action.casefold()
        if not action:
            p = ctx.clean_prefix
            embed = card(
                "Staff operations",
                "Private records are sent by DM.",
                ctx=ctx,
            )
            field(
                embed,
                "Configuration",
                f"`{p}staff` · `{p}scam` · `{p}verification` · `{p}automation` · `{p}appeals`\n`{p}ops feed` checks the scam link list.",
                inline=False,
            )
            field(
                embed,
                "Staff management",
                f"`{p}ops note <member> <text>` · `{p}ops infraction <member> <text>`\n`{p}ops leaderboard`",
                inline=False,
            )
            field(
                embed,
                "Reviews and history",
                f"`{p}ops review <id> <approve|deny> <reason>`\n`{p}ops <staff|appeals|incidents|verification|audit>`",
                inline=False,
            )
            field(
                embed,
                "Data and modules",
                f"`{p}staff purge <member ID> DELETE` · " + ", ".join(MODULES),
                inline=False,
            )
            await ctx.send(embed=embed)
            return
        await self.send_result(ctx, action, args)

    async def send_result(self, ctx, action, args=""):
        actor = ctx.author
        try:
            result = await self.perform(ctx, action, args)
        except (ValueError, TypeError, KeyError) as exc:
            raise UsageError(
                plain_reason(exc)
                if isinstance(exc, ValueError)
                else "Part of that isn't something this command understands. Run `.ops` on its own for the guide."
            ) from None
        if isinstance(result, list) and action in RECORDS:
            guild = self.bot.get_guild(ctx.guild.id)
            member = guild.get_member(actor.id) if guild else None
            if not member or not self.ops.allowed(guild, member, RECORDS[action][0]):
                raise UsageError("Your access to these records changed.")
            pages = result if action == "staff" else [
                card(
                    PRIVATE_TITLES.get(action, "Staff records"),
                    "\n\n".join(result[i : i + 5]),
                )
                for i in range(0, len(result), 5)
            ]
            pages = pages or [card(PRIVATE_TITLES.get(action, "Staff records"), "No records yet.")]
            view = (
                StaffRecordPages(ctx, self.ops, action, pages)
                if len(pages) > 1
                else None
            )
            try:
                sent = await actor.send(
                    embed=view.embed() if view else pages[0],
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                raise UsageError(
                    "Enable server DMs to receive private staff records."
                ) from None
            if view:
                view.message = sent
            await ctx.send("📬 The private records were sent by DM.", delete_after=10)
            return
        if action in PRIVATE_ACTIONS or action == "leaderboard":
            try:
                await actor.send(
                    embed=card(
                        PRIVATE_TITLES.get(action, "Staff operations"),
                        result,
                        colour=theme.PRIMARY,
                    ) if not isinstance(result, discord.Embed) else result,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                if action in {"note", "infraction", "review"}:
                    await ctx.send(
                        "Saved. I couldn’t send the private receipt by DM. Enable server DMs before viewing it."
                    )
                    return
                raise UsageError(
                    "Enable DMs from this server to receive private staff results."
                ) from None
            await ctx.send("📬 The private result was sent by DM.", delete_after=10)
        else:
            await ctx.send(embed=card("Staff operations", result, ctx=ctx))

    async def perform(self, ctx, action, args):
        guild, actor = ctx.guild, ctx.author
        if action == "feed":
            if not self.ops.allowed(guild, actor, "scam"):
                raise UsageError("Your role isn't allowed to change scam protection. Ask an administrator.")
            health = feed_health(self.ops, datetime.now(timezone.utc),
                                 bool(self.ops.config(guild).get("scam", {}).get("enabled")))
            return (
                f"{'PhishTank' if switched_on() else 'OpenPhish Community Feed'} · {health['status'].title()}\n"
                f"{health['reason']}\n"
                f"Last success: {health['last_success'] or 'Never'}\n"
                f"Last attempt: {health['last_attempt'] or 'Never'}"
                + (" · failed" if health["last_attempt_failed"] else "")
                + f"\nRun `{ctx.clean_prefix}scam test` for a local simulation."
            )
        if action in ("config", "retention"):
            section, _, value = (
                args.partition(" ") if action == "config" else ("retention", "", args)
            )
            await self.ops.configure(guild, actor, section, json.loads(value))
            return "Settings saved."
        if action in ("note", "infraction", "review"):
            self.ops.private(guild, ctx.channel)
            if action == "review":
                number, decision, reason = args.split(maxsplit=2)
                await self.ops.review(guild, actor, snowflake(number), decision, reason)
                return "Review recorded. For an approved appeal, use the existing unban command after checking the current ban."
            from discord.ext.commands.view import StringView

            arguments = StringView(args)
            arguments.skip_ws()
            member = arguments.get_quoted_word()
            text = arguments.read_rest().strip()
            if not member or not text:
                raise UsageError("Say who it's about, then what happened.")
            target = await MemberReference().convert(ctx, member)
            number = await self.ops.staff_action(guild, actor, action, target, text)
            return staff_record_card(action, number, target.id, actor.id, int(discord.utils.utcnow().timestamp()))
        if action in ("staff", "appeals", "incidents", "verification", "audit"):
            record_id = None
            if action == "staff" and args:
                record_id = int(args)
                if not 1 <= record_id <= 2**63 - 1:
                    raise UsageError("Choose a record number from `.staff records`.")
            rows = await self.ops.list_records(guild, actor, action, record_id=record_id)
            if action == "staff":
                if record_id is not None and not rows:
                    return [card("Staff record unavailable", "No active staff record has that number in this server.",
                                 colour=theme.WARNING)]
                pages = []
                for row in rows:
                    kind = row["details"].get("outcome")
                    if kind not in STAFF_ACTION_STYLE:
                        kind = row["kind"]
                    pages.append(staff_record_card(
                        kind, row["id"], row["subject"], row["actor"], row["created"],
                        reason=row["details"].get("text") or "No reason recorded.",
                    ))
                return pages
            return [
                f"**#{row['id']} · {row['kind'].replace('_',' ').title()}** · <t:{row['created']}:d>\n"
                + " · ".join(
                    part
                    for part in (
                        f"Member <@{row['subject']}>" if row["subject"] else "",
                        f"By <@{row['actor']}>" if row["actor"] else "",
                    )
                    if part
                )
                + "\n"
                + " · ".join(
                    f"**{safe(key.replace('_',' ').title(),30)}** {safe(value,140)}"
                    for key, value in list(row["details"].items())[:6]
                )[:240]
                for row in rows
            ]
        if action == "leaderboard":
            return (
                "\n".join(
                    f"{safe(member.display_name, 70) if (member := guild.get_member(int(actor_id))) else 'Former or unavailable member'} · {count} actions ({cases} moderation cases)"
                    for actor_id, count, cases in await self.ops.stats(
                        guild, actor
                    )
                )
                or "No recorded activity."
            )
        if action == "purge":
            subject, _, confirmation = args.strip().partition(" ")
            if confirmation.strip().casefold() != "delete":
                raise UsageError("Type DELETE after the member ID to confirm removal.")
            return f"Deleted {await self.ops.purge(guild, actor, snowflake(subject))} staff-operation records."
        raise UsageError("That isn't one of the staff actions. Run `.ops` on its own to see them all.")


async def start_staff_operations(bot, runtime, *, offline=False):
    from core.modules import add_feature_cog
    from security.staff_commands import StaffCommands

    if bot.get_cog("StaffOperations") is not None:
        return
    bot.staff_ops_unavailable = True
    bot.staff_ops = None
    try:
        implementation = StaffOperations(bot, runtime)
        await add_feature_cog(bot, implementation, offline=offline)
        try:
            await bot.add_cog(StaffCommands(implementation))
        except Exception:
            await bot.remove_cog("StaffOperations")
            raise
        bot.staff_ops_unavailable = False
    except (OSError, RuntimeError, ValueError):
        bot.staff_ops = None
        LOG.exception("Optional staff operations could not start.")
