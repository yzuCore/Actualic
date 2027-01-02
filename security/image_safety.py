import asyncio
import re
import logging
import sqlite3
import sys
import time
from types import SimpleNamespace
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import discord
from discord.ext import commands

from core.application_emojis import icon
from core.command_input import TextChannelReference, require_server_owner
from core.command_ui import BriefUsageError, OwnedView, card, field
from core.permissions import has_permission
from core.theme import COMMUNITY, SUCCESS, WARNING
from security.image_classifier import (
    concerning,
    Classifier,
    GRAPHIC,
    ImageSafetyUnavailable,
    install_models,
    MAX_BYTES,
    MAX_PIXELS,
    NSFW,
)

log = logging.getLogger(__name__)


CONFIG = "imagescan"
CREDIT = "Image scanning by Federal"
MAX_CHANNELS = 10
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
PER_MESSAGE = 4
QUEUE_DEPTH = 20
GUILD_RATE = (30, 60.0)
DEFAULT_THRESHOLD = NSFW
CATEGORIES = {"nsfw": "Possible NSFW", "gore": "Possible graphic violence"}
PREVIEW_SIDE = 448
READY_CACHE = 60.0
THRESHOLDS = (70, 75, 80, 85, 90, 95)
TIDY_AFTER, TIDY_EVERY = 60, 86_400
DEVELOPMENT_APP = 1575483811410616351
REACTIONS = {
    "alert": "Alert reviewers only",
    "mute": "Delete it and time out",
    "mutewarn": "Delete it, time out and warn",
    "imute": "Delete it and stop them posting images",
    "quarantine": "Delete it and quarantine",
}
TIMED = {"mute", "mutewarn", "imute"}
PUNISHMENTS = {"mute": "timeout", "mutewarn": "timeout", "imute": "imute", "quarantine": "quarantine"}
DEFAULT_MUTE = 3600
WARN_ACTION = "imagescan_warn"
REACT_WINDOW = 300
MAX_EXEMPT = 25


def covers(cfg, channel):
    if not cfg.get("enabled"):
        return False
    places = {channel.id, getattr(channel, "parent_id", None)}
    if cfg.get("scope") == "server":
        return not places & {cfg.get("review"), *cfg.get("exempt", ())}
    return bool(places & set(cfg.get("channels", ())))


def private_channel(channel, guild):
    return not channel.permissions_for(guild.default_role).view_channel


def levels(cfg):
    nsfw = cfg.get("threshold", DEFAULT_THRESHOLD)
    return nsfw, cfg.get("graphic", max(nsfw, GRAPHIC))


def sureness(result):
    if result.confidence is None:
        return "Staff flagged this image before"
    text = f"{result.confidence:.0%}"
    if result.decision == "review":
        text += " · second opinions disagree" if result.decided_by == "second" else " · no second opinion on this frame"
    if result.frames > 1:
        text += f" · frame {result.frame + 1} of {result.frames}"
    return text


def may_move(attachment):
    kind = (getattr(attachment, "content_type", None) or "").split(";")[0]
    return kind in {"image/gif", "image/webp"} or bool(getattr(getattr(attachment, "flags", None), "animated", False))


def preview_url(attachment):
    if may_move(attachment):
        return None
    url, width, height = getattr(attachment, "proxy_url", None), attachment.width, attachment.height
    if not url or not width or not height:
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.hostname != "media.discordapp.net":
        return None
    if max(width, height) <= PREVIEW_SIDE:
        return url
    scale = PREVIEW_SIDE / max(width, height)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k not in {"width", "height", "format"}]
    query += [("width", str(max(1, round(width * scale)))), ("height", str(max(1, round(height * scale))))]
    return urlunsplit(parts._replace(query=urlencode(query)))


def check_review_channel(guild, channel):
    if not private_channel(channel, guild):
        raise BriefUsageError("Choose a review channel that @everyone can't see.")
    perms = channel.permissions_for(guild.me)
    if not (perms.send_messages and perms.embed_links):
        raise BriefUsageError(f"Actualic needs Send Messages and Embed Links in {channel.mention}.")


def check_checked_channel(guild, channel):
    if not channel.permissions_for(guild.me).view_channel:
        raise BriefUsageError(f"Actualic needs View Channel in {channel.mention} to check it.")


class StaffView(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    async def reviewer(self, interaction):
        guild, message = interaction.guild, interaction.message
        cfg = self.cog.config(guild.id) if guild else {}
        footer = (message.embeds[0].footer.text or "") if (guild and message.embeds) else ""
        source = guild.get_channel(int(footer.split(":")[-1])) if footer.rpartition(":")[2].isdigit() else None
        member = guild.get_member(interaction.user.id) if guild else None
        active = cfg.get("enabled") or (source is not None and self.cog.is_test(cfg, source))
        if not active or member is None or source is None or not (
            guild.owner_id == member.id or source.permissions_for(member).manage_messages
        ):
            await interaction.response.send_message(
                "Reviewers need Manage Messages in the channel the image was posted in.", ephemeral=True)
            return None
        return cfg, footer, source, member


class ReviewView(StaffView):
    async def record(self, interaction, outcome):
        allowed = await self.reviewer(interaction)
        if allowed is None:
            return
        cfg, footer, source, member = allowed
        guild, message = interaction.guild, interaction.message
        poster = re.search(r"user:(\d+)", footer)
        until = re.search(r"until:(\d+)", footer)
        picture = re.search(r"picture:([0-9a-f]{16})", footer)
        saved = await self.cog.reviewed(self.cog.scope(cfg, source, guild), picture and picture.group(1),
                                        outcome == "confirmed")
        embed = message.embeds[0]
        embed.colour = COMMUNITY
        note = " · it won't be flagged here again" if saved and outcome == "dismissed" else ""
        if outcome == "dismissed" and poster and until and not self.cog.is_test(cfg, source):
            note += await self.cog.lift_timeout(guild, int(poster.group(1)), int(until.group(1)), member)
        embed.add_field(name="Review", value=f"{'Flag correct' if outcome == 'confirmed' else 'Not a problem'} · "
                        f"{member.mention}{note}", inline=False)
        await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Flag correct", style=discord.ButtonStyle.secondary, custom_id="imagescan:confirmed")
    async def confirmed(self, interaction, button):
        await self.record(interaction, "confirmed")

    @discord.ui.button(label="Not a problem", style=discord.ButtonStyle.secondary, custom_id="imagescan:dismissed")
    async def dismissed(self, interaction, button):
        await self.record(interaction, "dismissed")


class LabelView(StaffView):
    WORDS = {"right": "Federal was right", "missed": "Federal missed it", "false alarm": "false alarm"}

    async def label(self, interaction, label, name):
        allowed = await self.reviewer(interaction)
        if allowed is None:
            return
        cfg, footer, source, member = allowed
        test = re.search(r"test:([0-9a-f]{16})", footer)
        verdict = await self.cog.record(self.cog.classifier.label, self.cog.scope(cfg, source, interaction.guild),
                                        test and test.group(1), label)
        if verdict is None:
            await interaction.response.send_message("That test isn't saved any more. Post the image again.", ephemeral=True)
            return
        embed = interaction.message.embeds[0]
        for at, item in enumerate(embed.fields):
            if item.name == "Answer":
                embed.remove_field(at)
                break
        embed.add_field(name="Answer", value=f"{name} · {self.WORDS[verdict]} · {member.mention}", inline=False)
        embed.colour = SUCCESS if verdict == "right" else COMMUNITY
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="Safe", style=discord.ButtonStyle.secondary, custom_id="imagescan:label:safe")
    async def safe(self, interaction, button):
        await self.label(interaction, "safe", "Safe")

    @discord.ui.button(label="NSFW", style=discord.ButtonStyle.secondary, custom_id="imagescan:label:nsfw")
    async def nsfw(self, interaction, button):
        await self.label(interaction, "nsfw", "NSFW")

    @discord.ui.button(label="Graphic", style=discord.ButtonStyle.secondary, custom_id="imagescan:label:gore")
    async def graphic(self, interaction, button):
        await self.label(interaction, "gore", "Graphic")


class ImageSafety(commands.Cog, name="Image moderation"):
    def __init__(self, bot, classifier=None):
        self.bot = bot
        self.classifier = classifier or Classifier()
        self.queue = asyncio.Queue(QUEUE_DEPTH)
        self.worker = None
        self.windows = {}
        self.missed = Counter()
        self.dropped = 0
        self.ready = None
        self.saving = set()

    def model_ready(self):
        now = time.monotonic()
        if self.ready is None or now - self.ready[0] > READY_CACHE:
            ready = bool(getattr(self.classifier, "available", lambda: True)())
            self.ready = (now, ready)
        return self.ready[1]

    def ensure_worker(self):
        if self.worker is not None and self.worker.done():
            if not self.worker.cancelled() and self.worker.exception() is not None:
                log.warning("Image check worker stopped; restarting it.")
            self.worker = asyncio.create_task(self.work())

    async def cog_load(self):
        self.bot.add_view(ReviewView(self))
        self.bot.add_view(LabelView(self))
        self.worker = asyncio.create_task(self.work())

    async def cog_unload(self):
        if self.worker:
            self.worker.cancel()
        close = getattr(self.classifier, "close", None)
        if close:
            await asyncio.to_thread(close)

    def config(self, guild_id):
        return dict(self.bot.community.config(guild_id).get(CONFIG) or {})

    async def save(self, guild_id, cfg):
        await asyncio.to_thread(self.bot.community.change, guild_id, **{CONFIG: cfg})

    def scope(self, cfg, channel, guild):
        return f"{guild.id}:test" if self.is_test(cfg, channel) else str(guild.id)

    async def record(self, work, *args, otherwise=None, **kwargs):
        try:
            return await asyncio.to_thread(work, *args, **kwargs)
        except (sqlite3.Error, OSError, ImageSafetyUnavailable) as error:
            log.warning("Image check records unavailable: %s", type(error).__name__)
            return otherwise

    async def reviewed(self, scope, picture, correct):
        return await self.record(self.classifier.review, scope, picture, correct, otherwise=False)

    async def numbers(self, guild_id):
        scope = str(guild_id)
        if not self.classifier.available():
            return {}
        if missed := self.missed.pop(scope, 0):
            await self.record(self.classifier.count, scope, skipped=missed)
        return await self.record(self.classifier.stats, scope, otherwise={})

    async def forget(self, guild_id):
        gone = 0
        for scope in (str(guild_id), f"{guild_id}:test"):
            self.missed.pop(scope, None)
            gone += await self.record(self.classifier.forget, scope, otherwise=0)
        return gone

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        await self.forget(guild.id)

    def allowed_now(self, guild_id):
        limit, window = GUILD_RATE
        now = time.monotonic()
        recent = [t for t in self.windows.get(guild_id, ()) if now - t < window]
        if len(recent) >= limit:
            self.windows[guild_id] = recent
            return False
        recent.append(now)
        self.windows[guild_id] = recent
        return True

    def test_mode(self):
        return getattr(self.bot, "application_id", None) == DEVELOPMENT_APP

    def is_test(self, cfg, channel):
        return self.test_mode() and cfg.get("test_channel") == channel.id

    @commands.Cog.listener()
    async def on_message(self, message):
        guild = message.guild
        if guild is None or message.author.bot or not message.attachments:
            return
        cfg = self.config(guild.id)
        testing = self.is_test(cfg, message.channel)
        if not testing and not covers(cfg, message.channel):
            return
        if testing and not self.model_ready():
            try:
                await message.reply("Test check: the image model isn't installed on this bot.", mention_author=False)
            except discord.HTTPException:
                pass
            return
        if not testing and getattr(message.channel, "is_nsfw", lambda: False)():
            return
        if not self.model_ready():
            return
        self.ensure_worker()
        scope = self.scope(cfg, message.channel, guild)
        if testing:
            await self.queue_tests(message)
            return
        for attachment in message.attachments[:PER_MESSAGE]:
            if (attachment.content_type or "").split(";")[0] not in IMAGE_TYPES:
                continue
            if attachment.size > MAX_BYTES or (attachment.width or 0) * (attachment.height or 0) > MAX_PIXELS:
                self.missed[scope] += 1
                continue
            if not self.allowed_now(guild.id):
                self.missed[scope] += 1
                return
            try:
                self.queue.put_nowait((message, attachment))
            except asyncio.QueueFull:
                self.dropped += 1
                self.missed[scope] += 1
                return

    async def queue_tests(self, message):
        skipped = 0
        for attachment in message.attachments:
            kind = (attachment.content_type or "").split(";")[0]
            pixels = (attachment.width or 0) * (attachment.height or 0)
            if kind not in IMAGE_TYPES or attachment.size > MAX_BYTES or pixels > MAX_PIXELS or self.queue.full():
                skipped += 1
                continue
            self.queue.put_nowait((message, attachment))
        if skipped:
            try:
                await message.reply(f"Skipped {skipped} of {len(message.attachments)}. I can check PNG, JPG, WebP and GIF files up "
                                    f"to 8 MB, with {QUEUE_DEPTH} waiting at once.", mention_author=False)
            except discord.HTTPException:
                pass

    async def work(self):
        wait = TIDY_AFTER
        while True:
            try:
                message, attachment = await asyncio.wait_for(self.queue.get(), wait)
            except TimeoutError:
                wait = TIDY_EVERY
                if await asyncio.to_thread(self.classifier.available):
                    await self.record(self.classifier.tidy)
                continue
            try:
                await self.check(message, attachment)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                log.warning("Image check failed: %s", type(error).__name__)
            finally:
                self.queue.task_done()

    async def fetch(self, attachment):
        url = preview_url(attachment)
        http = getattr(getattr(self.bot, "http", None), "get_from_cdn", None)
        if url and http:
            try:
                return await asyncio.wait_for(http(url), 10)
            except (discord.HTTPException, OSError, TimeoutError):
                pass
        return await asyncio.wait_for(attachment.read(), 15)

    async def check(self, message, attachment):
        guild = message.guild
        started = time.perf_counter()
        cfg = self.config(guild.id)
        if not self.is_test(cfg, message.channel) and not covers(cfg, message.channel):
            return
        scope, testing = self.scope(cfg, message.channel, guild), self.is_test(cfg, message.channel)
        test = answer = None
        try:
            data = await self.fetch(attachment)
            strict = {"strict": True} if self.test_mode() else {}
            if testing:
                result, test, answer = await asyncio.to_thread(self.classifier.test, data, scope, *levels(cfg))
            else:
                result = await asyncio.to_thread(self.classifier.scan, data, scope, *levels(cfg), **strict)
        except (ValueError, OSError, sqlite3.Error, discord.HTTPException, TimeoutError, ImageSafetyUnavailable):
            self.missed[scope] += 1
            return
        finally:
            data = None
        cfg = self.config(guild.id)
        if testing:
            if self.is_test(cfg, message.channel):
                await self.report_test(message, cfg, result, time.perf_counter() - started, test, answer)
            return
        if not covers(cfg, message.channel) or not concerning(result, *levels(cfg)):
            return
        review = guild.get_channel(cfg.get("review") or 0)
        if review is None or not private_channel(review, guild):
            return
        category = CATEGORIES[result.category]

        def still():
            now = self.config(guild.id)
            return bool(covers(now, message.channel)
                        and self.reaction(now) == self.reaction(cfg)
                        and now.get("seconds", DEFAULT_MUTE) == cfg.get("seconds", DEFAULT_MUTE)
                        and concerning(result, *levels(now)))

        removed = False
        if result.decision == "flagged":
            removed, note = await self.remove(message, cfg, still)
            outcome, until = await self.react(message, cfg, category, sureness(result), still)
            outcome = f"{note} · {outcome}" if note else outcome
        else:
            outcome, until = "Alert only · nothing was done to the member, because the check isn't sure", None
        where = (f"Posted in {message.channel.mention}. The message was deleted." if removed else
                 f"[Jump to the message]({message.jump_url}) in {message.channel.mention}")
        embed = card(category, where, colour=WARNING)
        field(embed, "Confidence", sureness(result))
        field(embed, "Posted by", message.author.mention)
        field(embed, "Action", outcome, inline=False)
        embed.set_footer(text=f"{CREDIT} · user:{message.author.id}"
                              + (f" · until:{until}" if until else "")
                              + (f" · picture:{result.id}" if result.id else "") + f" · channel:{message.channel.id}")
        try:
            await review.send(embed=embed, view=ReviewView(self), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            log.warning("An image check alert couldn't be sent to its review channel.")
            return
        await self.record(self.classifier.count, scope, alerts=1)

    def reaction(self, cfg):
        action = cfg.get("action", "alert")
        return action if action in REACTIONS else "alert"

    def reaction_label(self, cfg):
        from core.command_input import duration_label

        action = self.reaction(cfg)
        label = REACTIONS[action]
        if action in TIMED:
            label += f" for {duration_label(cfg.get('seconds', DEFAULT_MUTE))}"
        return label

    async def remove(self, message, cfg, still):
        from security.auto_actions import protected

        guild = message.guild
        if self.reaction(cfg) == "alert" or not still():
            return False, None
        member = guild.get_member(message.author.id)
        if member is not None and protected(guild, member, self.bot):
            return False, None
        if not message.channel.permissions_for(guild.me).manage_messages:
            return False, "Not deleted: Actualic needs Manage Messages"
        if (protection := getattr(self.bot, "protection", None)) is not None:
            protection.bounded(protection.deleted, message.id, time.monotonic())
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            log.warning("A flagged image couldn't be deleted.")
            return False, "Not deleted: Discord refused"
        return True, "Deleted"

    async def react(self, message, cfg, category, sure, still=None):
        from security.auto_actions import punish

        action = self.reaction(cfg)
        if action == "alert":
            return "Alert only · nothing was done to the member", None
        guild = message.guild
        key, now = (guild.id, message.author.id), time.monotonic()
        self.reacted = {k: t for k, t in getattr(self, "reacted", {}).items() if now - t < REACT_WINDOW}
        if key in self.reacted:
            return "Already acted on this member for a flagged image in the last 5 minutes", None
        self.reacted[key] = now
        reason = f"Image scan: {category} ({sure}) in channel {message.channel.id}"
        if still is None:
            still = lambda: self.reaction(self.config(guild.id)) == action  # noqa: E731
        outcome = await punish(
            self.bot, guild, message.author.id, PUNISHMENTS[action],
            reason, seconds=cfg.get("seconds", DEFAULT_MUTE), source="imagescan", still_authorized=still,
            channel=message.channel, label=f"{category.upper()} image")
        applied = not outcome.startswith(("Not applied", "Needs review"))
        if action == "mutewarn" and applied:
            outcome += " · " + await self.warn(guild, message.author, reason)
        until = (int(time.time()) + cfg.get("seconds", DEFAULT_MUTE)
                 if outcome.startswith(("Timed out", "Image muted")) and action in TIMED else None)
        return outcome, until

    async def warn(self, guild, member, reason):
        from database.data_manager import add_case
        from moderation.moderation_notices import dm_embed

        try:
            await asyncio.to_thread(add_case, member.id, "low", reason, guild.me.id,
                                    guild_id=guild.id, action=WARN_ACTION)
        except (OSError, RuntimeError) as error:
            log.warning("Image scan warning not recorded: %s", type(error).__name__)
            return "warning couldn't be recorded"
        try:
            await asyncio.wait_for(member.send(
                embed=dm_embed(SimpleNamespace(guild=guild), "Warned", "An image you posted was flagged for review."),
                allowed_mentions=discord.AllowedMentions.none()), 4)
        except (discord.HTTPException, TimeoutError, AttributeError):
            pass
        return "Image scan warn recorded"

    async def lift_timeout(self, guild, user_id, until, reviewer):
        from security.auto_actions import journaled

        if not has_permission(reviewer, "moderate_members"):
            return " · ask a moderator to unmute them"
        try:
            target = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return ""
        reason = f"Image scan flag dismissed by reviewer {reviewer.id}"
        timers = self.bot.get_cog("TimedRoles") if hasattr(self.bot, "get_cog") else None
        try:
            if timers is not None and await timers.lift_flagged(guild, target, until, reason):
                return " · image mute lifted"
        except discord.HTTPException:
            return " · couldn't lift the image mute"
        ends = getattr(target, "timed_out_until", None)
        if (not target.is_timed_out() or ends is None or abs(ends.timestamp() - until) > 120
                or not guild.me.guild_permissions.moderate_members):
            return ""
        try:
            await journaled(guild, target, "unmute", reason, (),
                            lambda audit: target.timeout(None, reason=audit))
        except discord.HTTPException:
            return " · couldn't lift the timeout"
        return " · timeout lifted"

    async def set_reaction(self, guild, actor_id, action, seconds=None):
        from security.auto_actions import missing_permission

        if action not in REACTIONS:
            raise BriefUsageError("Choose " + ", ".join(f"`{a}`" for a in REACTIONS) + ".")
        if seconds is not None and not 60 <= seconds <= 28 * 86400:
            raise BriefUsageError("Choose a time from 1 minute to 28 days.")

        async def change(cfg):
            if action == "imute":
                timers = self.bot.get_cog("TimedRoles")
                if timers is None:
                    raise BriefUsageError("Image mutes aren't working right now. Try again in a minute.")
                await timers.set_up(guild)
            cfg["action"] = action
            if seconds is not None:
                cfg["seconds"] = seconds
            needed = [name for name in (
                missing_permission(guild, PUNISHMENTS.get(action)),
                None if getattr(guild.me.guild_permissions, "manage_messages", False) else "Manage Messages") if name]
            return (f"Flagged images now: **{self.reaction_label(cfg)}**."
                    + (f" Actualic needs **{' and '.join(needed)}** to do this." if action != "alert" and needed else ""))
        return await self.update(guild, actor_id, change)

    @staticmethod
    def scores_text(result):
        if not result.scores:
            return "Decided by staff earlier"
        text = lambda scores: " · ".join(  # noqa: E731
            f"{name} `{scores[key]:.0%}`" for key, name in (("nsfw", "NSFW"), ("gore", "Graphic")) if key in scores)
        lines = [text(result.scores)]
        if result.second_scores:
            lines.append(f"Second opinion: {text(result.second_scores)}")
        if result.frames > 1:
            rest = ("" if result.category or result.frames_checked == result.frames else
                    ". The others look the same" if result.complete else ". Not every frame was covered")
            lines.append(f"{result.frames_checked} of {result.frames} frames checked{rest}")
        return "\n".join(lines)

    async def report_test(self, message, cfg, result, seconds, test, answer):
        guild = message.guild
        nsfw, graphic = levels(cfg)
        category = CATEGORIES.get(result.category)
        if not concerning(result, nsfw, graphic):
            would = "Wouldn't be flagged"
        elif result.decision == "flagged":
            would = f"Would flag as **{category}** · reaction: {self.reaction_label(cfg)}"
        else:
            would = f"Would tell staff about **{category}** and do nothing else, because the check isn't sure"
        would += f" · set to {nsfw:.0%} NSFW, {graphic:.0%} graphic"
        scores_text = self.scores_text(result)
        review = guild.get_channel(cfg.get("review") or 0)
        sent = None
        if review is not None:
            embed = card(f"Test flag · {category or 'Nothing found'}",
                         f"[Jump to the message]({message.jump_url}) in {message.channel.mention}\n"
                         f"What does it really show? Your answer is saved with the scores.\n"
                         f"-# Test channel: every image is flagged. {would}.",
                         colour=WARNING)
            if category:
                field(embed, "Confidence", sureness(result))
            field(embed, "Posted by", message.author.mention)
            field(embed, "Scores", scores_text, inline=False)
            if answer:
                field(embed, "Answered before", {"safe": "Safe", "nsfw": "NSFW", "gore": "Graphic"}[answer], inline=False)
            embed.set_footer(text=f"{CREDIT} · the image isn't stored · test:{test} · channel:{message.channel.id}")
            try:
                sent = await review.send(embed=embed, view=LabelView(self),
                                         allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                sent = None
        where = (f"Review card sent to {review.mention}." if sent else
                 "Choose a review channel in `.imagescan` to see the review card too.")
        try:
            await message.reply(f"**Test check** · {scores_text}\n{would} · "
                                f"checked in {seconds * 1000:.0f} ms\n-# {where}",
                                mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            pass

    async def set_test_channel(self, guild, actor_id, channel):
        if not self.test_mode():
            raise BriefUsageError("Test channels only work on the beta bot.")
        if channel is not None and not channel.permissions_for(guild.me).send_messages:
            raise BriefUsageError(f"Actualic needs Send Messages in {channel.mention}.")

        async def change(cfg):
            if channel is None:
                cfg.pop("test_channel", None)
                return "Test channel removed."
            cfg["test_channel"] = channel.id
            return (f"Every image posted in {channel.mention} is now flagged for staff, whatever it shows. "
                    "Use the buttons to say what it really is.")
        return await self.update(guild, actor_id, change)

    async def update(self, guild, actor_id, change):
        if guild.id in self.saving:
            raise BriefUsageError("Image check settings are already being saved.")
        self.saving.add(guild.id)
        try:
            require_server_owner(guild, await guild.fetch_member(actor_id))
            cfg = self.config(guild.id)
            message = await change(cfg)
            require_server_owner(guild, await guild.fetch_member(actor_id))
            await self.save(guild.id, cfg)
            return message
        finally:
            self.saving.discard(guild.id)

    async def set_review(self, guild, actor_id, channel):
        check_review_channel(guild, channel)

        async def change(cfg):
            cfg["review"] = channel.id
            cfg.setdefault("channels", [])
            return f"Possible matches go to {channel.mention}."
        return await self.update(guild, actor_id, change)

    async def set_enabled(self, guild, actor_id, enabled):
        async def change(cfg):
            if enabled:
                if not self.classifier.available():
                    raise BriefUsageError("Image checks aren't available on this Actualic instance yet.")
                review = guild.get_channel(cfg.get("review") or 0)
                if review is None:
                    raise BriefUsageError("Choose a private review channel first.")
                check_review_channel(guild, review)
            cfg["enabled"] = enabled
            cfg.setdefault("channels", [])
            return "Image checks are on." if enabled else "Image checks are off. Channel choices are kept."
        return await self.update(guild, actor_id, change)

    async def set_channels(self, guild, actor_id, channels):
        if len(channels) > MAX_CHANNELS:
            raise BriefUsageError(f"Image checks cover up to {MAX_CHANNELS} channels.")
        for channel in channels:
            check_checked_channel(guild, channel)

        async def change(cfg):
            cfg["channels"] = [channel.id for channel in channels]
            return f"Checking {len(channels)} channel{'s' * (len(channels) != 1)}."
        return await self.update(guild, actor_id, change)

    async def set_scope(self, guild, actor_id, server):
        async def change(cfg):
            cfg.setdefault("channels", [])
            cfg["scope"] = "server" if server else "channels"
            return "The whole server is checked." if server else "Only the channels you choose are checked."
        return await self.update(guild, actor_id, change)

    async def set_exempt(self, guild, actor_id, channels):
        if len(channels) > MAX_EXEMPT:
            raise BriefUsageError(f"You can exempt up to {MAX_EXEMPT} channels.")

        async def change(cfg):
            cfg["exempt"] = [channel.id for channel in channels]
            return (f"{len(channels)} channel{'s' * (len(channels) != 1)} skipped." if channels
                    else "No channels are skipped.")
        return await self.update(guild, actor_id, change)

    async def set_threshold_value(self, guild, actor_id, percent, category="nsfw"):
        if category not in {"nsfw", "graphic"}:
            raise BriefUsageError("Choose `nsfw` or `graphic`.")
        if not 70 <= percent <= 99:
            raise BriefUsageError("Choose 70–99%.")

        async def change(cfg):
            cfg["threshold" if category == "nsfw" else "graphic"] = percent / 100
            nsfw, graphic = levels(cfg)
            return f"Staff see NSFW flags from {nsfw:.0%} confidence, and graphic ones from {graphic:.0%}."
        return await self.update(guild, actor_id, change)

    async def overview(self, guild, prefix="."):
        numbers = await self.numbers(guild.id)
        if self.test_mode() and self.config(guild.id).get("test_channel"):
            numbers = {**numbers, "tests": await self.record(self.classifier.answers, f"{guild.id}:test", otherwise={})}
        return self.status(guild, prefix, numbers)

    @staticmethod
    def tested(numbers):
        found = (numbers or {}).get("tests") or {}
        parts = [f"{found[name]:,} {words}" for name, words in (
            ("right", "right"), ("missed", "missed"), ("false alarm", "false alarms")) if found.get(name)]
        return "\nAnswers: " + " · ".join(parts) if parts else ""

    def status(self, guild, prefix=".", numbers=None):
        cfg = self.config(guild.id)
        ready = self.classifier.available()
        review = guild.get_channel(cfg.get("review") or 0)
        channels = [c for c in cfg.get("channels", ()) if guild.get_channel(c)]
        server = cfg.get("scope") == "server"
        exempt = [c for c in cfg.get("exempt", ()) if guild.get_channel(c)]
        on = bool(cfg.get("enabled"))
        mark = icon("reply_success")
        title = (f"{mark} " if mark and on else "") + "Image checks"
        if not ready:
            state = "**Unavailable** on this Actualic instance. The image model isn't installed yet."
        elif on and server:
            state = "**On** · checking the whole server" + (
                f", except {len(exempt)} channel{'s' * (len(exempt) != 1)}" if exempt else "")
        elif on and channels:
            state = f"**On** · checking {len(channels)} channel{'s' * (len(channels) != 1)}"
        elif on:
            state = "**On**, but no channels are checked yet"
        else:
            state = "**Off**"
        embed = card(title, state, colour=COMMUNITY if on and ready else WARNING)
        embed.timestamp = None
        steps = [
            ("Model ready", ready),
            (f"Private review channel · {review.mention}" if review else "Choose a private review channel", review is not None),
            ("Checking every channel" if server else
             f"Checking {' '.join(f'<#{c}>' for c in channels)}" if channels else
             "Choose channels, or check the whole server", server or bool(channels)),
            ("Turned on", on),
        ]
        if all(done for _, done in steps):
            field(embed, "Staff channel", review.mention, inline=False)
        else:
            field(embed, "Setup", "\n".join(("✓ " if done else "○ ") + text for text, done in steps), inline=False)
        if server and exempt:
            field(embed, "Skipped channels", " ".join(f"<#{c}>" for c in exempt), inline=False)
        field(embed, "Threshold", "NSFW {:.0%} · graphic {:.0%}".format(*levels(cfg)))
        field(embed, "Reaction", self.reaction_label(cfg))
        if self.test_mode():
            test = guild.get_channel(cfg.get("test_channel") or 0)
            field(embed, "Test channel (beta only)",
                  f"{test.mention} · every image is flagged" + self.tested(numbers) if test else
                  f"Off · `{prefix}imagescan test #channel`")
        numbers = numbers or {}
        summary = " · ".join(f"{numbers[key]:,} {name}" for key, name in (
            ("scanned", "checked"), ("alerts", "sent to staff"), ("confirmed", "correct"),
            ("dismissed", "not a problem"), ("incomplete", "only partly checked"),
            ("skipped", "couldn't be checked")) if numbers.get(key))
        if numbers.get("average_ms"):
            summary += f" · {numbers['average_ms']:.0f} ms average"
        field(embed, "So far", summary or "Nothing checked yet")
        embed.set_footer(text=CREDIT)

        return embed

    @commands.group(name="imagescan", invoke_without_command=True)
    @commands.guild_only()
    async def imagescan(self, ctx):
        """Server owner: set up image checks: review channel, checked channels and threshold."""
        require_server_owner(ctx.guild, ctx.author)
        view = ImageScanPanel(ctx, self)
        view.message = await ctx.send(embed=await self.overview(ctx.guild, ctx.clean_prefix), view=view)

    @imagescan.command(name="on")
    @commands.guild_only()
    async def turn_on(self, ctx, review: TextChannelReference = None):
        """Server owner: turn image checks on. Optionally name the private review channel."""
        require_server_owner(ctx.guild, ctx.author)
        if review is not None:
            await self.set_review(ctx.guild, ctx.author.id, review)
        await self.set_enabled(ctx.guild, ctx.author.id, True)
        review = ctx.guild.get_channel(self.config(ctx.guild.id).get("review"))
        await ctx.send(embed=card(None, f"Image checks are on. Possible matches go to {review.mention}.\n"
                                  f"-# Next, choose what to check: `{ctx.clean_prefix}imagescan server` or "
                                  f"`{ctx.clean_prefix}imagescan add #channel`.", colour=SUCCESS))

    @imagescan.command(name="off")
    @commands.guild_only()
    async def turn_off(self, ctx):
        """Server owner: turn image checks off. Channel choices are kept."""
        require_server_owner(ctx.guild, ctx.author)
        await ctx.send(await self.set_enabled(ctx.guild, ctx.author.id, False))

    @imagescan.command(name="server")
    @commands.guild_only()
    async def whole_server(self, ctx, mode: str = "on"):
        """Server owner: check every channel. Use off to go back to the ones you chose."""
        require_server_owner(ctx.guild, ctx.author)
        if mode.casefold() not in {"on", "off"}:
            raise BriefUsageError("Use on or off.")
        note = await self.set_scope(ctx.guild, ctx.author.id, mode.casefold() == "on")
        if not self.config(ctx.guild.id).get("enabled"):
            note += f" Image checks are still off. Turn them on with `{ctx.clean_prefix}imagescan on`."
        await ctx.send(note)

    def exempted(self, guild):
        return [c for c in map(guild.get_channel, self.config(guild.id).get("exempt", ())) if c is not None]

    @imagescan.command(name="add")
    @commands.guild_only()
    async def add_channel(self, ctx, channel: TextChannelReference):
        """Server owner: check images in a channel. With the whole server covered, this stops skipping it."""
        require_server_owner(ctx.guild, ctx.author)
        if self.config(ctx.guild.id).get("scope") == "server":
            await self.set_exempt(ctx.guild, ctx.author.id, [c for c in self.exempted(ctx.guild) if c != channel])
            await ctx.send(f"✅ Images in {channel.mention} are checked.")
            return
        current = [ctx.guild.get_channel(c) for c in self.config(ctx.guild.id).get("channels", ())]
        current = [c for c in current if c is not None]
        if channel in current:
            raise BriefUsageError(f"{channel.mention} is already checked.")
        await self.set_channels(ctx.guild, ctx.author.id, current + [channel])
        await ctx.send(f"✅ Images in {channel.mention} are now checked.")

    @imagescan.command(name="remove")
    @commands.guild_only()
    async def remove_channel(self, ctx, channel: TextChannelReference):
        """Server owner: stop checking images in a channel."""
        require_server_owner(ctx.guild, ctx.author)
        if self.config(ctx.guild.id).get("scope") == "server":
            skipped = self.exempted(ctx.guild)
            await self.set_exempt(ctx.guild, ctx.author.id, skipped if channel in skipped else [*skipped, channel])
            await ctx.send(f"✅ Images in {channel.mention} are skipped.")
            return
        current = [ctx.guild.get_channel(c) for c in self.config(ctx.guild.id).get("channels", ())]
        await self.set_channels(ctx.guild, ctx.author.id, [c for c in current if c is not None and c != channel])
        await ctx.send(f"✅ Images in {channel.mention} are no longer checked.")

    @imagescan.command(name="test")
    @commands.guild_only()
    async def test_channel(self, ctx, channel: str = None):
        """Server owner, beta bot only: a channel where every image is checked and sent for review. Use off to stop."""
        require_server_owner(ctx.guild, ctx.author)
        if channel is None:
            channel = ctx.channel
        elif channel.casefold() == "off":
            channel = None
        else:
            channel = await TextChannelReference().convert(ctx, channel)
        await ctx.send(await self.set_test_channel(ctx.guild, ctx.author.id, channel))

    @imagescan.command(name="action")
    @commands.guild_only()
    async def set_action(self, ctx, action: str, duration: str = None):
        """Server owner: what happens to a flagged image: alert, or delete it and mute, mutewarn, imute or quarantine."""
        from core.command_input import duration_seconds

        require_server_owner(ctx.guild, ctx.author)
        seconds = None
        if duration is not None:
            seconds = duration_seconds(duration, maximum=28 * 86400)
            if not seconds:
                raise BriefUsageError("Use a duration like `10m`, `1h` or `1d` (up to 28 days).")
        await ctx.send(await self.set_reaction(ctx.guild, ctx.author.id, action.casefold(), seconds))

    @imagescan.command(name="threshold")
    @commands.guild_only()
    async def set_threshold(self, ctx, percent: int, category: str = "nsfw"):
        """Server owner: how sure the check must be before staff are told (70–99%). Add graphic to set that separately."""
        require_server_owner(ctx.guild, ctx.author)
        await ctx.send(await self.set_threshold_value(ctx.guild, ctx.author.id, percent, category.casefold()))

    @imagescan.command(name="reset")
    @commands.guild_only()
    async def reset(self, ctx):
        """Server owner: forget what staff decided about earlier images, and start the counts again. Settings stay."""
        require_server_owner(ctx.guild, ctx.author)
        gone = await self.forget(ctx.guild.id)
        await ctx.send(f"✅ Forgot {gone} image{'s' * (gone != 1)} and cleared the counts. Your settings are the same.")


class ImageScanPanel(OwnedView):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        cfg = cog.config(ctx.guild.id)
        on = bool(cfg.get("enabled"))
        self.toggle.label = "Turn off" if on else "Turn on"
        self.toggle.style = discord.ButtonStyle.secondary if on else discord.ButtonStyle.success
        self.toggle.disabled = not on and not cog.classifier.available()
        self.server = cfg.get("scope") == "server"
        self.scope.label = "Choose channels instead" if self.server else "Check whole server"
        guild = ctx.guild
        listed = cfg.get("exempt" if self.server else "channels", ())
        self.channels.placeholder = "Channels to skip" if self.server else f"Channels to check (up to {MAX_CHANNELS})"
        self.channels.max_values = MAX_EXEMPT if self.server else MAX_CHANNELS
        self.channels.default_values = [discord.Object(c) for c in listed if guild.get_channel(c)][:self.channels.max_values]
        current = cfg.get("threshold", DEFAULT_THRESHOLD) * 100
        for option in self.threshold.options:
            option.default = int(option.value) == round(current)
        chosen = cog.reaction(cfg)
        key = chosen if chosen in {"alert", "quarantine"} else f"{chosen}:{cfg.get('seconds', DEFAULT_MUTE)}"
        for option in self.reaction_menu.options:
            option.default = option.value == key

    async def run(self, interaction, action):
        await interaction.response.defer()
        try:
            note = await action()
        except BriefUsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except discord.HTTPException:
            await interaction.followup.send("Discord refused that change. Check Actualic's permissions.",
                                            ephemeral=True)
            return
        fresh = ImageScanPanel(self.ctx, self.cog)
        fresh.message = self.message
        self.stop()
        await interaction.edit_original_response(embed=await self.cog.overview(self.ctx.guild, self.ctx.clean_prefix),
                                                 view=fresh)
        if note:
            await interaction.followup.send(note, ephemeral=True)

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text],
                       placeholder="Private review channel", row=0)
    async def review(self, interaction, select):
        channel = interaction.guild.get_channel(select.values[0].id)
        await self.run(interaction, lambda: self.cog.set_review(interaction.guild, interaction.user.id, channel))

    @discord.ui.select(cls=discord.ui.ChannelSelect, channel_types=[discord.ChannelType.text],
                       placeholder="Channels to check (up to 10)", min_values=0, max_values=MAX_CHANNELS, row=1)
    async def channels(self, interaction, select):
        chosen = [interaction.guild.get_channel(c.id) for c in select.values]
        chosen = [c for c in chosen if c is not None]
        save = self.cog.set_exempt if self.server else self.cog.set_channels
        await self.run(interaction, lambda: save(interaction.guild, interaction.user.id, chosen))

    @discord.ui.select(placeholder="NSFW confidence threshold", row=2, options=[
        discord.SelectOption(label=f"{value}%", value=str(value),
                             description="Fewer false flags" if value >= 90 else
                             ("Recommended" if value == 85 else "Catches more, more false flags"))
        for value in THRESHOLDS])
    async def threshold(self, interaction, select):
        percent = int(select.values[0])
        await self.run(interaction, lambda: self.cog.set_threshold_value(interaction.guild, interaction.user.id, percent))

    @discord.ui.select(placeholder="What happens to a flagged image", row=3, options=[
        discord.SelectOption(label="Alert reviewers only", value="alert", description="Default: the image stays up for staff to check"),
        *(discord.SelectOption(label=f"{name} for {text}", value=f"{key}:{seconds}",
                               description=hint)
          for key, name, hint in (("mute", "Delete and time out", "Lifted if a reviewer picks Not a problem"),
                                  ("mutewarn", "Delete, time out and warn", "Also adds an Image scan warn case"),
                                  ("imute", "Delete and image mute", "They can still talk, but not post images"))
          for seconds, text in ((600, "10 minutes"), (3600, "1 hour"), (86400, "1 day"))),
        discord.SelectOption(label="Delete and quarantine", value="quarantine", description="Staff release them with .q release"),
    ])
    async def reaction_menu(self, interaction, select):
        action, _, seconds = select.values[0].partition(":")
        await self.run(interaction, lambda: self.cog.set_reaction(
            interaction.guild, interaction.user.id, action, int(seconds) if seconds else None))

    @discord.ui.button(label="Turn on", style=discord.ButtonStyle.success, row=4)
    async def toggle(self, interaction, button):
        enabled = not self.cog.config(interaction.guild.id).get("enabled")
        await self.run(interaction, lambda: self.cog.set_enabled(interaction.guild, interaction.user.id, enabled))

    @discord.ui.button(label="Check whole server", style=discord.ButtonStyle.secondary, row=4)
    async def scope(self, interaction, button):
        await self.run(interaction, lambda: self.cog.set_scope(
            interaction.guild, interaction.user.id, not self.server))


if __name__ == "__main__" and sys.argv[1:] == ["install"]:
    print("Installed", *install_models(), sep="\n")
