"""Image moderation pilot: flag possible NSFW images for staff review.

Off by default. The server owner turns it on for the whole server (with exempt
channels) or for chosen channels, and names a private review channel. Actualic
posts a monitoring notice first. Eligible Discord attachments are downloaded into memory, classified
and discarded: the image is never stored, logged or reposted. Reviewers see
the category, the confidence and a link to the message. By default it only
alerts staff; the owner can choose a mute, mute and warn, or quarantine with
?imagescan action. It never deletes messages.

The classifier is OwenElliott/image-safety-classifier-xs (MIT, fine-tuned from
SwiftFormer-XS, Apache-2.0), pinned by revision and SHA-256. It is optional:
without onnxruntime or the model file the feature reports itself unavailable.
Install it with `python -m security.image_safety install`.
"""

import asyncio
import hashlib
import re
import logging
import sys
import time
import urllib.request
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import discord
from discord.ext import commands

from core.application_emojis import icon
from core.command_input import TextChannelReference, require_server_owner
from core.command_ui import BriefUsageError, OwnedView, card, field
from core.paths import RUNTIME
from core.permissions import has_permission
from core.theme import COMMUNITY, WARNING

log = logging.getLogger(__name__)

MODEL_REPO = "OwenElliott/image-safety-classifier-xs"
MODEL_REVISION = "2b33625727f94d117e9896bec2521d8fa030caa2"
MODEL_FILE = "onnx/image-safety-classifier-xs.onnx"
MODEL_SHA256 = "8c28c49d9075f3ad15ebdc2961f02d5b3f99be944815b848b49c9f0e6f3fb689"
MODEL_SIZE = 13137569
MODEL_PATH = RUNTIME / "models" / "image-safety-classifier-xs.onnx"
CLASSES = ("NSFL", "NSFW", "SFW")

CONFIG = "imagescan"
MAX_CHANNELS = 10
MAX_BYTES = 8 * 1024 * 1024
MAX_PIXELS = 40_000_000
MAX_SIDE = 12_000
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
PER_MESSAGE = 4
QUEUE_DEPTH = 20
GUILD_RATE = (30, 60.0)  # Images per server per minute.
DEFAULT_THRESHOLD = 0.85
PREVIEW_SIDE = 448  # Ask Discord's media proxy for a small copy: the model sees 224 px.
READY_CACHE = 60.0  # Seconds to trust a model availability check.
THRESHOLDS = (70, 75, 80, 85, 90, 95)
# Test channels only work on the development (beta) application. Production never runs them,
# even if the setting is copied over.
DEVELOPMENT_APP = 1575483811410616351
# What happens to the poster when an image is flagged. Off (alert) by default.
REACTIONS = {
    "alert": "Alert reviewers only",
    "mute": "Time out",
    "mutewarn": "Time out and warn",
    "quarantine": "Quarantine",
}
DEFAULT_MUTE = 3600
WARN_ACTION = "imagescan_warn"  # Shown as "Image scan warn" in ?cases and ?warns.
REACT_WINDOW = 300  # One reaction per member per five minutes, however many images they post.
NSFL_THRESHOLD = 0.90
NOTICE = (
    "Images posted in this channel are checked automatically for possible NSFW content. "
    "A possible match is sent privately to staff for review. Images aren't stored or reposted, "
    "and nothing is removed automatically."
)


SERVER_NOTICE = NOTICE.replace("in this channel", "in this server")
MAX_EXEMPT = 25


class ImageSafetyUnavailable(RuntimeError):
    pass


def install_model(path=MODEL_PATH):
    """Download the pinned model revision and verify it before saving."""
    url = f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{MODEL_FILE}"
    with urllib.request.urlopen(url, timeout=30) as reply:
        data = reply.read(MODEL_SIZE + 1)
    if len(data) != MODEL_SIZE or hashlib.sha256(data).hexdigest() != MODEL_SHA256:
        raise ValueError("The downloaded model doesn't match the pinned SHA-256.")
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)
    return path


def prepare(data):
    """Decode one image within fixed bounds into a 1×3×224×224 array of 0–255 floats."""
    from PIL import Image

    if len(data) > MAX_BYTES:
        raise ValueError("too large")
    try:
        image = Image.open(BytesIO(data), formats=("PNG", "JPEG", "WEBP", "GIF"))
    except Image.DecompressionBombError:
        raise ValueError("too many pixels") from None
    with image:
        if image.format not in {"PNG", "JPEG", "WEBP", "GIF"}:
            raise ValueError("unsupported format")
        width, height = image.size
        if width * height > MAX_PIXELS or max(width, height) > MAX_SIDE:
            raise ValueError("too many pixels")
        if image.format == "JPEG":
            image.draft("RGB", (448, 448))  # Decode a reduced JPEG directly.
        image.seek(0)  # Animated images: first frame only.
        frame = image.convert("RGB").resize((224, 224), Image.BILINEAR)
    import numpy as np  # Optional (config/requirements-image.txt); only needed past the bounds checks.

    return np.asarray(frame, dtype=np.float32).transpose(2, 0, 1)[np.newaxis]


class Classifier:
    def __init__(self, path=MODEL_PATH):
        self.path = Path(path)
        self.session = None

    def available(self):
        try:
            import numpy  # noqa: F401
            import onnxruntime  # noqa: F401
        except ImportError:
            return False
        return self.path.is_file()

    def load(self):
        if self.session is not None:
            return self.session
        if not self.available():
            raise ImageSafetyUnavailable("The image model isn't installed on this Actualic instance.")
        data = self.path.read_bytes()
        if hashlib.sha256(data).hexdigest() != MODEL_SHA256:
            raise ImageSafetyUnavailable("The installed image model doesn't match its pinned SHA-256.")
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(data, options, providers=["CPUExecutionProvider"])
        return self.session

    def classify(self, data):
        pixels = prepare(data)
        probabilities = self.load().run(None, {"image": pixels})[0][0]
        return {name: float(value) for name, value in zip(CLASSES, probabilities)}


def verdict(scores, threshold):
    """The category staff should review, or None."""
    if scores.get("NSFW", 0) >= threshold:
        return "Possible NSFW", scores["NSFW"]
    if scores.get("NSFL", 0) >= max(threshold, NSFL_THRESHOLD):
        return "Possible graphic violence", scores["NSFL"]
    return None


def covers(cfg, channel):
    """Whether images in this channel are checked. A thread follows its parent channel."""
    if not cfg.get("enabled"):
        return False
    places = {channel.id, getattr(channel, "parent_id", None)}
    if cfg.get("scope") == "server":
        return not places & {cfg.get("review"), *cfg.get("exempt", ())}
    return bool(places & set(cfg.get("channels", ())))


def notice_channel(guild):
    """Where members are told that the whole server is checked: somewhere everyone can read."""
    for channel in (guild.system_channel, guild.rules_channel, *guild.text_channels):
        if channel is None or private_channel(channel, guild):
            continue
        perms = channel.permissions_for(guild.me)
        if perms.send_messages and perms.embed_links:
            return channel
    return None


def private_channel(channel, guild):
    return not channel.permissions_for(guild.default_role).view_channel


def preview_url(attachment):
    """A downscaled copy from Discord's media proxy, or None to read the original."""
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
    if not channel.permissions_for(guild.me).send_messages:
        raise BriefUsageError(f"Actualic needs to post a monitoring notice in {channel.mention} first.")


class ReviewView(discord.ui.View):
    """Reviewers record whether a flag was right. Nothing happens to the message."""

    def __init__(self, cog):
        super().__init__(timeout=None)
        self.cog = cog

    async def record(self, interaction, outcome):
        guild, message = interaction.guild, interaction.message
        cfg = self.cog.config(guild.id) if guild else {}
        footer = (message.embeds[0].footer.text or "") if (guild and message.embeds) else ""
        source = guild.get_channel(int(footer.split(":")[-1])) if footer.rpartition(":")[2].isdigit() else None
        poster = re.search(r"user:(\d+)", footer)
        until = re.search(r"until:(\d+)", footer)
        member = guild.get_member(interaction.user.id) if guild else None
        active = cfg.get("enabled") or (source is not None and self.cog.is_test(cfg, source))
        if not active or member is None or source is None or not (
            guild.owner_id == member.id or source.permissions_for(member).manage_messages
        ):
            await interaction.response.send_message(
                "Reviewers need Manage Messages in the channel the image was posted in.", ephemeral=True)
            return
        self.cog.count(guild.id, outcome)
        embed = message.embeds[0]
        embed.colour = COMMUNITY
        note = ""
        if outcome == "dismissed" and poster and until and not self.cog.is_test(cfg, source):
            note = await self.cog.lift_timeout(guild, int(poster.group(1)), int(until.group(1)), member)
        embed.add_field(name="Review", value=f"{'Flag correct' if outcome == 'confirmed' else 'Not a problem'} · "
                        f"{member.mention}{note}", inline=False)
        await interaction.response.edit_message(embed=embed, view=None)

    @discord.ui.button(label="Flag correct", style=discord.ButtonStyle.secondary, custom_id="imagescan:confirmed")
    async def confirmed(self, interaction, button):
        await self.record(interaction, "confirmed")

    @discord.ui.button(label="Not a problem", style=discord.ButtonStyle.secondary, custom_id="imagescan:dismissed")
    async def dismissed(self, interaction, button):
        await self.record(interaction, "dismissed")


class ImageSafety(commands.Cog, name="Image moderation"):
    def __init__(self, bot, classifier=None):
        self.bot = bot
        self.classifier = classifier or Classifier()
        self.queue = asyncio.Queue(QUEUE_DEPTH)
        self.worker = None
        self.windows = {}
        self.stats = {}
        self.dropped = 0
        self.ready = None  # (checked at, ready); None until the first check.
        self.timing = {}
        self.saving = set()

    def model_ready(self):
        """Cached so a missing model doesn't cost a file check (or a download) per image."""
        now = time.monotonic()
        # monotonic() starts near zero after boot, so never treat "0" as a past check.
        if self.ready is None or now - self.ready[0] > READY_CACHE:
            ready = bool(getattr(self.classifier, "available", lambda: True)())
            self.ready = (now, ready)
        return self.ready[1]

    def ensure_worker(self):
        """Restart the worker if something stopped it, so the queue never silently stalls."""
        if self.worker is not None and self.worker.done():
            if not self.worker.cancelled() and self.worker.exception() is not None:
                log.warning("Image check worker stopped; restarting it.")
            self.worker = asyncio.create_task(self.work())

    async def cog_load(self):
        self.bot.add_view(ReviewView(self))
        self.worker = asyncio.create_task(self.work())

    async def cog_unload(self):
        if self.worker:
            self.worker.cancel()

    def config(self, guild_id):
        return dict(self.bot.community.config(guild_id).get(CONFIG) or {})

    async def save(self, guild_id, cfg):
        await asyncio.to_thread(self.bot.community.change, guild_id, **{CONFIG: cfg})

    def count(self, guild_id, key, amount=1):
        bucket = self.stats.setdefault(guild_id, {})
        bucket[key] = bucket.get(key, 0) + amount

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
        if getattr(message.channel, "is_nsfw", lambda: False)():
            return
        if not self.model_ready():
            return  # Nothing can be checked, so don't download anything.
        self.ensure_worker()
        for attachment in message.attachments[:PER_MESSAGE]:
            if (
                (attachment.content_type or "").split(";")[0] not in IMAGE_TYPES
                or attachment.size > MAX_BYTES
                or (attachment.width or 0) * (attachment.height or 0) > MAX_PIXELS
            ):
                continue
            if not self.allowed_now(guild.id):
                self.count(guild.id, "skipped")
                return
            try:
                self.queue.put_nowait((message, attachment))
            except asyncio.QueueFull:
                self.dropped += 1
                self.count(guild.id, "skipped")
                return

    async def work(self):
        while True:
            message, attachment = await self.queue.get()
            try:
                await self.check(message, attachment)
            except asyncio.CancelledError:
                raise
            except Exception as error:  # One image must never stop the queue.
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
                pass  # Fall back to the original file.
        return await asyncio.wait_for(attachment.read(), 15)

    async def check(self, message, attachment):
        guild = message.guild
        started = time.perf_counter()
        cfg = self.config(guild.id)
        if not self.is_test(cfg, message.channel) and not covers(cfg, message.channel):
            return  # Scanning was turned off for this channel while the image was queued.
        try:
            data = await self.fetch(attachment)
            scores = await asyncio.to_thread(self.classifier.classify, data)
        except (ValueError, OSError, discord.HTTPException, TimeoutError, ImageSafetyUnavailable):
            self.count(guild.id, "skipped")
            return
        finally:
            data = None  # Transient: the bytes are not kept.
        self.count(guild.id, "scanned")
        count, total = self.timing.get(guild.id, (0, 0.0))
        self.timing[guild.id] = (count + 1, total + time.perf_counter() - started)
        cfg = self.config(guild.id)  # Settings may have changed while the image was checked.
        if self.is_test(cfg, message.channel):
            await self.report_test(message, cfg, scores, time.perf_counter() - started)
            return
        if not covers(cfg, message.channel):
            return
        result = verdict(scores, cfg.get("threshold", DEFAULT_THRESHOLD))
        if result is None:
            return
        review = guild.get_channel(cfg.get("review") or 0)
        if review is None or not private_channel(review, guild):
            return
        self.count(guild.id, "flagged")
        category, confidence = result

        def still():
            # Rechecked inside punish, after its waits: every setting that justified acting must still hold.
            now = self.config(guild.id)
            return bool(covers(now, message.channel)
                        and self.reaction(now) == self.reaction(cfg)
                        and now.get("seconds", DEFAULT_MUTE) == cfg.get("seconds", DEFAULT_MUTE)
                        and verdict(scores, now.get("threshold", DEFAULT_THRESHOLD)) is not None)

        outcome, until = await self.react(message, cfg, category, confidence, still)
        embed = card(category, f"[Jump to the message]({message.jump_url}) in {message.channel.mention}", colour=WARNING)
        field(embed, "Confidence", f"{confidence:.0%}")
        field(embed, "Posted by", message.author.mention)
        field(embed, "Action", outcome, inline=False)
        embed.set_footer(text=f"Pilot check · the image isn't stored · user:{message.author.id}"
                              + (f" · until:{until}" if until else "") + f" · channel:{message.channel.id}")
        try:
            await review.send(embed=embed, view=ReviewView(self), allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            self.count(guild.id, "undelivered")

    def reaction(self, cfg):
        action = cfg.get("action", "alert")
        return action if action in REACTIONS else "alert"

    def reaction_label(self, cfg):
        from core.command_input import duration_label

        action = self.reaction(cfg)
        label = REACTIONS[action]
        if action in {"mute", "mutewarn"}:
            label += f" for {duration_label(cfg.get('seconds', DEFAULT_MUTE))}"
        return label

    async def react(self, message, cfg, category, confidence, still=None):
        """Apply the server's chosen reaction to the poster. Returns what happened, for the review card."""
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
        reason = f"Image scan: {category} ({confidence:.0%}) in channel {message.channel.id}"
        if still is None:
            still = lambda: self.reaction(self.config(guild.id)) == action  # noqa: E731
        outcome = await punish(
            self.bot, guild, message.author.id, "quarantine" if action == "quarantine" else "timeout",
            reason, seconds=cfg.get("seconds", DEFAULT_MUTE), source="imagescan", still_authorized=still,
            channel=message.channel, label=f"{category.upper()} image")
        applied = not outcome.startswith(("Not applied", "Needs review"))
        if action == "mutewarn" and applied:
            outcome += " · " + await self.warn(guild, message.author, reason)
        # Only a timeout this check applied can be lifted later; an existing one belongs to someone else.
        until = (int(time.time()) + cfg.get("seconds", DEFAULT_MUTE)
                 if outcome.startswith("Timed out") and action in {"mute", "mutewarn"} else None)
        return outcome, until

    async def warn(self, guild, member, reason):
        from database.data_manager import add_case

        try:
            await asyncio.to_thread(add_case, member.id, "low", reason, guild.me.id,
                                    guild_id=guild.id, action=WARN_ACTION)
        except (OSError, RuntimeError) as error:
            log.warning("Image scan warning not recorded: %s", type(error).__name__)
            return "warning couldn't be recorded"
        try:
            await asyncio.wait_for(member.send(
                f"You received a warning in {guild.name}: an image you posted was flagged for review.",
                allowed_mentions=discord.AllowedMentions.none()), 4)
        except (discord.HTTPException, TimeoutError, AttributeError):
            pass
        return "Image scan warn recorded"

    async def lift_timeout(self, guild, user_id, until, reviewer):
        """A reviewer said the flag was wrong: undo the image-scan timeout if it is still the one running."""
        from security.auto_actions import journaled

        if not has_permission(reviewer, "moderate_members"):
            return " · ask a moderator to lift the timeout"
        try:
            target = await guild.fetch_member(user_id)
        except discord.HTTPException:
            return ""
        ends = getattr(target, "timed_out_until", None)
        if (not target.is_timed_out() or ends is None or abs(ends.timestamp() - until) > 120
                or not guild.me.guild_permissions.moderate_members):
            return ""  # Not timed out any more, or a moderator has set a different timeout since.
        try:
            await journaled(guild, target, "unmute", f"Image scan flag dismissed by reviewer {reviewer.id}", (),
                            lambda audit: target.timeout(None, reason=audit))
        except discord.HTTPException:
            return " · couldn't lift the timeout"
        return " · timeout lifted"

    async def set_reaction(self, guild, actor_id, action, seconds=None):
        from security.auto_actions import missing_permission

        if action not in REACTIONS:
            raise BriefUsageError("Choose " + ", ".join(f"`{a}`" for a in REACTIONS) + ".")
        if seconds is not None and not 60 <= seconds <= 28 * 86400:
            raise BriefUsageError("Choose a timeout from 1 minute to 28 days.")

        async def change(cfg):
            cfg["action"] = action
            if seconds is not None:
                cfg["seconds"] = seconds
            needed = missing_permission(guild, "quarantine" if action == "quarantine" else "timeout")
            return (f"Flagged images now: **{self.reaction_label(cfg)}**."
                    + (f" Actualic needs **{needed}** to do this." if action != "alert" and needed else ""))
        return await self.update(guild, actor_id, change)

    async def report_test(self, message, cfg, scores, seconds):
        """Beta only: every image gets a review card, so the whole flow can be tried safely."""
        guild = message.guild
        threshold = cfg.get("threshold", DEFAULT_THRESHOLD)
        result = verdict(scores, threshold)
        would = (f"Would flag as **{result[0]}** · reaction: {self.reaction_label(cfg)}" if result
                 else "Wouldn't be flagged")
        scores_text = " · ".join(f"{name} `{scores.get(name, 0):.0%}`" for name in ("SFW", "NSFW", "NSFL"))
        review = guild.get_channel(cfg.get("review") or 0)
        sent = None
        if review is not None:
            embed = card(f"Test check · {result[0] if result else 'Possible NSFW'}",
                         f"[Jump to the message]({message.jump_url}) in {message.channel.mention}\n"
                         f"-# Test channel: every image is sent here. {would} at {threshold:.0%}.",
                         colour=WARNING)
            field(embed, "Confidence", f"{(result[1] if result else scores.get('NSFW', 0)):.0%}")
            field(embed, "Posted by", message.author.mention)
            field(embed, "Scores", scores_text, inline=False)
            embed.set_footer(text=f"Test check · the image isn't stored · channel:{message.channel.id}")
            try:
                sent = await review.send(embed=embed, view=ReviewView(self),
                                         allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                sent = None
        where = (f"Review card sent to {review.mention}." if sent else
                 "Choose a review channel in `?imagescan` to see the review card too.")
        try:
            await message.reply(f"**Test check** · {scores_text}\n{would} at {threshold:.0%} · "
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
            return (f"Every image posted in {channel.mention} is now checked and sent for review, "
                    "whatever it shows. Use it to try ImageScan with harmless pictures.")
        return await self.update(guild, actor_id, change)

    # Owner configuration --------------------------------------------------------
    # Commands and the setup panel share these, including the owner recheck after waits.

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
            before = set(cfg.get("channels", ()))
            for channel in channels:
                if channel.id not in before:  # Members are told before checks start.
                    await channel.send(embed=card("Image checks are on in this channel", NOTICE, colour=COMMUNITY))
            cfg["channels"] = [channel.id for channel in channels]
            added = len([c for c in channels if c.id not in before])
            return f"Checking {len(channels)} channel{'s' * (len(channels) != 1)}." + (
                f" Posted a monitoring notice in {added} new one{'s' * (added != 1)}." if added else "")
        return await self.update(guild, actor_id, change)

    async def set_scope(self, guild, actor_id, server):
        """Check the whole server, or only the chosen channels. Each keeps its own list."""
        where = notice_channel(guild) if server else None
        if server and where is None:
            raise BriefUsageError("Actualic needs a channel everyone can read, where it can post the monitoring notice.")

        async def change(cfg):
            cfg.setdefault("channels", [])
            if not server:
                cfg["scope"] = "channels"
                return "Only the channels you choose are checked."
            if cfg.get("scope") != "server":  # Members are told before checks start.
                await where.send(embed=card("Image checks cover this server", SERVER_NOTICE, colour=COMMUNITY))
                note = f" Posted a notice in {where.mention}."
            else:
                note = ""
            cfg["scope"] = "server"
            return "Every channel is checked, apart from the ones you exempt." + note
        return await self.update(guild, actor_id, change)

    async def set_exempt(self, guild, actor_id, channels):
        if len(channels) > MAX_EXEMPT:
            raise BriefUsageError(f"You can exempt up to {MAX_EXEMPT} channels.")

        async def change(cfg):
            cfg["exempt"] = [channel.id for channel in channels]
            return (f"{len(channels)} channel{'s' * (len(channels) != 1)} skipped." if channels
                    else "No channels are skipped.")
        return await self.update(guild, actor_id, change)

    async def set_threshold_value(self, guild, actor_id, percent):
        if not 70 <= percent <= 99:
            raise BriefUsageError("Choose 70–99%.")

        async def change(cfg):
            cfg["threshold"] = percent / 100
            return f"Staff see flags at {percent}% confidence or higher."
        return await self.update(guild, actor_id, change)

    def status(self, guild, prefix="?"):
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
        embed = card(title, state + "\n-# Possible NSFW images go privately to staff. Nothing is deleted "
                     "automatically and images aren't stored.", colour=COMMUNITY if on and ready else WARNING)
        embed.timestamp = None
        steps = [
            ("Model ready", ready),
            (f"Private review channel · {review.mention}" if review else "Choose a private review channel", review is not None),
            ("Checking every channel" if server else
             f"Checking {' '.join(f'<#{c}>' for c in channels)}" if channels else
             "Choose channels, or check the whole server", server or bool(channels)),
            ("Turned on", on),
        ]
        field(embed, "Setup", "\n".join(("✓ " if done else "○ ") + text for text, done in steps), inline=False)
        if server and exempt:
            field(embed, "Skipped channels", " ".join(f"<#{c}>" for c in exempt), inline=False)
        field(embed, "Threshold", f"{cfg.get('threshold', DEFAULT_THRESHOLD):.0%}")
        field(embed, "Reaction", self.reaction_label(cfg))
        if self.test_mode():
            test = guild.get_channel(cfg.get("test_channel") or 0)
            field(embed, "Test channel (beta only)",
                  f"{test.mention} · every image is sent for review" if test else
                  f"Off · `{prefix}imagescan test #channel`")
        stats = self.stats.get(guild.id, {})
        count, total = self.timing.get(guild.id, (0, 0.0))
        summary = " · ".join(f"{stats[k]} {k}" for k in ("scanned", "flagged", "skipped", "confirmed", "dismissed")
                             if stats.get(k))
        if count:
            summary += f" · {total / count * 1000:.0f} ms average"
        field(embed, "Since restart", summary or "Nothing checked yet")
        embed.set_footer(text=f"Server owner · {prefix}imagescan on|off|server|add|remove|threshold|action also work")
        return embed

    @commands.group(name="imagescan", invoke_without_command=True)
    @commands.guild_only()
    async def imagescan(self, ctx):
        """Server owner: set up image checks: review channel, checked channels and threshold."""
        require_server_owner(ctx.guild, ctx.author)
        view = ImageScanPanel(ctx, self)
        view.message = await ctx.send(embed=self.status(ctx.guild, ctx.clean_prefix), view=view)

    @imagescan.command(name="on")
    @commands.guild_only()
    async def turn_on(self, ctx, review: TextChannelReference = None):
        """Server owner: turn image checks on. Optionally name the private review channel."""
        require_server_owner(ctx.guild, ctx.author)
        if review is not None:
            await self.set_review(ctx.guild, ctx.author.id, review)
        await self.set_enabled(ctx.guild, ctx.author.id, True)
        review = ctx.guild.get_channel(self.config(ctx.guild.id).get("review"))
        await ctx.send(f"Image checks are on. Possible matches go to {review.mention}. "
                       f"Cover everything with `{ctx.clean_prefix}imagescan server`, or add channels with "
                       f"`{ctx.clean_prefix}imagescan add #channel`.")

    @imagescan.command(name="off")
    @commands.guild_only()
    async def turn_off(self, ctx):
        """Server owner: turn image checks off. Channel choices are kept."""
        require_server_owner(ctx.guild, ctx.author)
        await ctx.send(await self.set_enabled(ctx.guild, ctx.author.id, False))

    @imagescan.command(name="server")
    @commands.guild_only()
    async def whole_server(self, ctx, mode: str = "on"):
        """Server owner: check every channel, including new ones. Use off to go back to chosen channels."""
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
            await ctx.send(f"Images in {channel.mention} are checked.")
            return
        current = [ctx.guild.get_channel(c) for c in self.config(ctx.guild.id).get("channels", ())]
        current = [c for c in current if c is not None]
        if channel in current:
            raise BriefUsageError(f"{channel.mention} is already checked.")
        await self.set_channels(ctx.guild, ctx.author.id, current + [channel])
        await ctx.send(f"Images in {channel.mention} are now checked. A monitoring notice was posted there.")

    @imagescan.command(name="remove")
    @commands.guild_only()
    async def remove_channel(self, ctx, channel: TextChannelReference):
        """Server owner: stop checking images in a channel."""
        require_server_owner(ctx.guild, ctx.author)
        if self.config(ctx.guild.id).get("scope") == "server":
            skipped = self.exempted(ctx.guild)
            await self.set_exempt(ctx.guild, ctx.author.id, skipped if channel in skipped else [*skipped, channel])
            await ctx.send(f"Images in {channel.mention} are skipped.")
            return
        current = [ctx.guild.get_channel(c) for c in self.config(ctx.guild.id).get("channels", ())]
        await self.set_channels(ctx.guild, ctx.author.id, [c for c in current if c is not None and c != channel])
        await ctx.send(f"Images in {channel.mention} are no longer checked.")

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
        """Server owner: what happens to the poster: alert, mute, mutewarn or quarantine. Example: ?imagescan action mutewarn 1h"""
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
    async def set_threshold(self, ctx, percent: int):
        """Server owner: how confident the classifier must be before staff see a flag (70–99%)."""
        require_server_owner(ctx.guild, ctx.author)
        await ctx.send(await self.set_threshold_value(ctx.guild, ctx.author.id, percent))


class ImageScanPanel(OwnedView):
    """One place to set image checks up. Uses the same checks as the commands."""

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
        await interaction.edit_original_response(embed=self.cog.status(self.ctx.guild, self.ctx.clean_prefix),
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

    @discord.ui.select(placeholder="Confidence threshold", row=2, options=[
        discord.SelectOption(label=f"{value}%", value=str(value),
                             description="Fewer false flags" if value >= 90 else
                             ("Recommended" if value == 85 else "Catches more, more false flags"))
        for value in THRESHOLDS])
    async def threshold(self, interaction, select):
        percent = int(select.values[0])
        await self.run(interaction, lambda: self.cog.set_threshold_value(interaction.guild, interaction.user.id, percent))

    @discord.ui.select(placeholder="What happens to the poster", row=3, options=[
        discord.SelectOption(label="Alert reviewers only", value="alert", description="Default: nothing happens to the member"),
        *(discord.SelectOption(label=f"{name} for {text}", value=f"{key}:{seconds}",
                               description=hint)
          for key, name, hint in (("mute", "Time out", "Lifted if a reviewer picks Not a problem"),
                                  ("mutewarn", "Time out and warn", "Also adds an Image scan warn case"))
          for seconds, text in ((600, "10 minutes"), (3600, "1 hour"), (86400, "1 day"))),
        discord.SelectOption(label="Quarantine", value="quarantine", description="Staff release them with ?q release"),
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
        await self.run(interaction, lambda: self.cog.set_scope(interaction.guild, interaction.user.id, not self.server))


if __name__ == "__main__" and sys.argv[1:] == ["install"]:
    print("Installed", install_model())
