import asyncio
import hashlib
import logging
import os
import time
from collections import OrderedDict
from pathlib import PurePath

import discord
from discord.ext import commands

from core import theme
from core.command_input import require_server_owner
from core.command_ui import BriefUsageError, OwnedView, card, safe
from core.modules import Module
from core.paths import RUNTIME
from core.permissions import has_permission
from database.storage import _connection
from security import virustotal as vt
from security.action_notices import post
from security.auto_actions import missing_permission, protected, punish
from security.file_card import draw

log = logging.getLogger(__name__)
KEEP = 90 * 86400
WAITING, EACH = 200, 3
WAIT, TRIES = 20, 15
QUEUE = 40
BLOCKS = {"off": "Off", "delete": "Delete the message", "quarantine": "Delete the message and quarantine the member"}
WORDS = {
    "malicious": ("🚨 Malicious", theme.ERROR, "**{against} of {heard}** big names flagged this. Don't open it."),
    "suspicious": ("⚠️ Suspicious", theme.WARNING, "**{against} of {heard}** big names and **{rest}** others flagged this. Leave it alone unless you're sure about it."),
    "tricky": ("🤔 Tricky one", theme.WARNING, "**{rest}** smaller engines flagged this, but none of the **{heard}** big names did. "
                                               "That's often a false alarm. Only open it if you trust where it came from."),
    "probably": ("👍 Probably fine", theme.SUCCESS, "Only **{rest}** of **{total}** engines flagged this, and none of the big names. Usually a false alarm."),
    "clean": ("✅ Nothing found", theme.SUCCESS, "None of **{total}** engines flagged this.\n-# No scanner catches everything."),
    "unknown": ("🤷 Can't tell", theme.WARNING, "Too few engines have looked at this file."),
}
REPORTED = {
    "blocked": "Thanks. Actualic now blocks this file in every server that has file blocking on.",
    "waiting": "Thanks. The person who runs Actualic will take a look.",
    "known": "This file is already blocked.",
    "again": "Someone already reported this file. It's waiting to be looked at.",
    "dismissed": "This file was reported before and left alone.",
    "full": "You have a few reports waiting already. Try again once they've been looked at.",
}


def create(root):
    with _connection(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS file_reports(
            sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, status TEXT NOT NULL, reporter INTEGER,
            created INTEGER NOT NULL, against INTEGER NOT NULL, others INTEGER NOT NULL)""")


def exists(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='file_reports'").fetchone()


def tidy(db, now):
    if exists(db):
        db.execute("DELETE FROM file_reports WHERE status!='blocked' AND created<=?", (now - KEEP,))


def report(root, sha256, size, reporter, against, others, now):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        tidy(db, now)
        if row := db.execute("SELECT status FROM file_reports WHERE sha256=?", (sha256,)).fetchone():
            return {"blocked": "known", "pending": "again"}.get(row[0], "dismissed")
        sure = against >= vt.SURE
        if not sure:
            total, mine = db.execute("SELECT count(*), coalesce(sum(reporter=?), 0) FROM file_reports WHERE status='pending'", (reporter,)).fetchone()
            if total >= WAITING or mine >= EACH:
                return "full"
        db.execute("INSERT INTO file_reports VALUES (?,?,?,?,?,?,?)",
                   (sha256, size, "blocked" if sure else "pending", None if sure else reporter, now, against, others))
        return "blocked" if sure else "waiting"


def pending(root):
    with _connection(root) as db:
        return db.execute("SELECT sha256, size, against, others, created FROM file_reports WHERE status='pending' ORDER BY created").fetchall()


def decide(root, sha256, status, now):
    with _connection(root) as db:
        return db.execute("UPDATE file_reports SET status=?, reporter=NULL, created=? WHERE sha256=?", (status, now, sha256)).rowcount


def blocked(root):
    sizes = {}
    with _connection(root) as db:
        for sha256, size in db.execute("SELECT sha256, size FROM file_reports WHERE status='blocked'"):
            sizes.setdefault(size, set()).add(sha256)
    return sizes


def forget_member(db, member_id):
    if exists(db):
        db.execute("UPDATE file_reports SET reporter=NULL WHERE reporter=?", (member_id,))


def reported_by(db, member_id):
    return [{"sha256": sha256, "created": created} for sha256, created in db.execute(
        "SELECT sha256, created FROM file_reports WHERE reporter=? ORDER BY created", (member_id,))] if exists(db) else []


def files_in(message):
    return [file for part in (message, *(getattr(message, "message_snapshots", None) or ())) for file in part.attachments]


def human(size):
    return f"{size / 1_000_000:.1f} MB" if size >= 100_000 else f"{max(1, round(size / 1000))} KB"


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def page(sha256):
    return f"https://www.virustotal.com/gui/file/{sha256}"


class ResultView(OwnedView):
    def __init__(self, ctx, cog, sha256, size, verdict):
        super().__init__(ctx)
        self.cog, self.sha256, self.size, self.verdict = cog, sha256, size, verdict
        self.add_item(discord.ui.Button(label="VirusTotal", url=page(sha256)))
        if not verdict.flagged:
            self.remove_item(self.report)

    @discord.ui.button(label="Report to Actualic", emoji="🚩", style=discord.ButtonStyle.danger)
    async def report(self, interaction, button):
        button.disabled = True
        await interaction.response.edit_message(view=self)
        outcome = await asyncio.to_thread(report, self.cog.root, self.sha256, self.size, interaction.user.id,
                                          self.verdict.against, len(self.verdict.others), int(time.time()))
        if outcome == "blocked":
            await self.cog.refresh()
        await interaction.followup.send(REPORTED[outcome], ephemeral=True)


class UploadView(OwnedView):
    def __init__(self, ctx, cog, file, sha256, poster):
        super().__init__(ctx)
        self.cog, self.file, self.sha256, self.poster, self.pressed = cog, file, sha256, poster, False

    @discord.ui.button(label="Upload and check it", style=discord.ButtonStyle.primary)
    async def upload(self, interaction, button):
        if self.pressed:
            await interaction.response.defer()
            return
        if interaction.user.id != self.poster and not has_permission(interaction.user, "manage_messages"):
            await interaction.response.send_message("Only the person who posted the file, or a moderator, can upload it.", ephemeral=True)
            return
        self.pressed = True
        self.stop()
        await interaction.response.edit_message(embed=card(None, "⏳ VirusTotal is checking it. This usually takes a minute or two."), view=None)
        try:
            verdict = await self.cog.upload(self.file, self.sha256)
        except BriefUsageError as error:
            await interaction.edit_original_response(embed=card(None, f"⚠️ {error}"))
            return
        embed, picture, view = await self.cog.answer(self.ctx, self.file, self.sha256, verdict, None)
        view.message = await interaction.edit_original_response(embed=embed, attachments=[picture], view=view)


class ReviewView(OwnedView):
    def __init__(self, ctx, cog, rows):
        super().__init__(ctx)
        self.cog, self.rows = cog, rows
        self.link = discord.ui.Button(label="VirusTotal", url=page(rows[0][0]))
        self.add_item(self.link)

    def embed(self):
        sha256, size, against, others, created = self.rows[0]
        self.link.url = page(sha256)
        return card(f"Reported files · {len(self.rows)}", f"`{sha256}`\n{human(size)} · reported <t:{created}:R>\n"
                                                          f"**{against}** big names and **{others}** others flagged it")

    async def settle(self, interaction, status):
        if not await self.cog.bot.is_owner(interaction.user):
            await interaction.response.send_message("Only the person who runs Actualic can decide this.", ephemeral=True)
            return
        await interaction.response.defer()
        await asyncio.to_thread(decide, self.cog.root, self.rows.pop(0)[0], status, int(time.time()))
        await self.cog.refresh()
        if self.rows:
            await interaction.edit_original_response(embed=self.embed(), view=self)
        else:
            self.stop()
            await interaction.edit_original_response(embed=card(None, "✅ That's all of them."), view=None)

    @discord.ui.button(label="Block it", style=discord.ButtonStyle.danger)
    async def block(self, interaction, button):
        await self.settle(interaction, "blocked")

    @discord.ui.button(label="Leave it alone")
    async def leave(self, interaction, button):
        await self.settle(interaction, "dismissed")


class FileChecks(commands.Cog):
    def __init__(self, bot, root=RUNTIME, key=None):
        self.bot, self.root = bot, root
        self.key = os.getenv("ACTUALIC_VIRUSTOTAL_KEY", "").strip() if key is None else key
        self.service = vt.VirusTotal(self.key)
        self.known = OrderedDict()
        self.sizes = {}
        self.reading, self.uploading = asyncio.Semaphore(2), asyncio.Semaphore(1)
        self.waiting = 0

    async def cog_load(self):
        await asyncio.to_thread(create, self.root)
        await self.refresh()

    async def refresh(self):
        self.sizes = await asyncio.to_thread(blocked, self.root)

    async def read(self, file, seconds=60):
        async with self.reading:
            try:
                data = await asyncio.wait_for(file.read(), seconds)
            except (discord.HTTPException, TimeoutError, OSError):
                raise BriefUsageError("Discord didn't hand over the file. Try sending it again.") from None
            return data, await asyncio.to_thread(fingerprint, data)

    def remember(self, sha256, verdict, when):
        self.known[sha256] = time.monotonic() + 3600, verdict, when
        self.known.move_to_end(sha256)
        while len(self.known) > 64:
            self.known.popitem(last=False)

    async def look_up(self, sha256):
        saved = self.known.get(sha256)
        if saved and time.monotonic() < saved[0]:
            return saved[1:]
        results, when = await self.service.look_up(sha256)
        verdict = vt.judge(results)
        self.remember(sha256, verdict, when)
        return verdict, when

    async def upload(self, file, sha256):
        if self.uploading.locked():
            raise BriefUsageError("Another file is being uploaded. Try again in a few minutes.")
        async with self.uploading:
            data, now = await self.read(file)
            if now != sha256:
                raise BriefUsageError("That file changed. Check it again.")
            number = await self.service.upload(data, "file" + PurePath(file.filename).suffix[:12])
            del data
            for _ in range(TRIES):
                await asyncio.sleep(WAIT)
                try:
                    results = await self.service.finished(number)
                except (BriefUsageError, vt.NotSeen):
                    continue
                if results:
                    verdict = vt.judge(results)
                    self.remember(sha256, verdict, int(time.time()))
                    return verdict
        raise BriefUsageError("VirusTotal is taking a while. Run the command again in a few minutes.")

    async def answer(self, ctx, file, sha256, verdict, when):
        title, colour, words = WORDS[verdict.kind]
        rest = len(verdict.others)
        text = words.format(against=verdict.against, heard=verdict.heard, rest=rest, total=verdict.heard + verdict.answered)
        embed = card(title, text + (f"\n-# Last checked <t:{when}:R>" if when else ""), colour=colour)
        picture = discord.File(await asyncio.to_thread(draw, verdict, file.filename, human(file.size)), "file-check.png")
        embed.set_image(url="attachment://file-check.png")
        return embed, picture, ResultView(ctx, self, sha256, file.size, verdict)

    @commands.group(aliases=["vt", "scanfile", "filescan"], invoke_without_command=True, case_insensitive=True)
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def virustotal(self, ctx):
        """Check a file with about 70 antiviruses. Attach it, or reply to it."""
        message, files = ctx.message, files_in(ctx.message)
        reference = message.reference
        if not files and reference and reference.message_id:
            message = reference.resolved if isinstance(reference.resolved, discord.Message) else None
            try:
                message = message or await ctx.channel.fetch_message(reference.message_id)
            except discord.HTTPException:
                raise BriefUsageError("I couldn't open that message.") from None
            files = files_in(message)
        if not files:
            raise BriefUsageError("Attach a file, or reply to a message that has one.")
        if not self.key:
            raise BriefUsageError("File checks aren't set up on this bot yet.")
        file = files[0]
        if file.size > vt.MAX_FILE:
            raise BriefUsageError(f"That file is {human(file.size)}. The most Actualic can check is {human(vt.MAX_FILE)}.")
        async with ctx.typing():
            _, sha256 = await self.read(file)
            try:
                verdict, when = await self.look_up(sha256)
            except vt.NotSeen:
                view = UploadView(ctx, self, file, sha256, message.author.id)
                view.message = await ctx.send(embed=card("New to VirusTotal", f"Nobody has checked **{safe(file.filename, 80)}** there before.\n"
                                                         "-# Uploading it lets other people at VirusTotal see it, so don't upload anything private."),
                                              view=view, as_written=True)
                return
            embed, picture, view = await self.answer(ctx, file, sha256, verdict, when)
        view.message = await ctx.send(embed=embed, file=picture, view=view, as_written=True)

    def action(self, guild_id):
        chosen = (self.bot.community.config(guild_id).get("virustotal") or {}).get("block")
        return chosen if chosen in BLOCKS else "off"

    @virustotal.command(name="block")
    @commands.guild_only()
    @commands.cooldown(5, 30, commands.BucketType.guild)
    async def block(self, ctx, action: str = ""):
        """Remove files that were reported and confirmed as harmful, in any server."""
        if not action:
            await ctx.send(embed=card("File blocking", f"**{BLOCKS[self.action(ctx.guild.id)]}**\n-# {ctx.clean_prefix}virustotal block off · delete · quarantine"))
            return
        require_server_owner(ctx.guild, ctx.author)
        action = action.casefold()
        if action not in BLOCKS:
            raise BriefUsageError("Choose off, delete or quarantine.")
        needed = []
        if action != "off" and not ctx.guild.me.guild_permissions.manage_messages:
            needed.append("Manage Messages")
        if action == "quarantine" and (missing := missing_permission(ctx.guild, "quarantine")):
            needed.append(missing)
        if needed:
            raise BriefUsageError(f"Actualic needs {' and '.join(needed)} first.")

        def change(current):
            return {**(current or {}), "virustotal": {"block": action}}
        await asyncio.to_thread(self.bot.community.state.mutate, ctx.guild.id, change)
        await ctx.send(f"✅ File blocking: **{BLOCKS[action]}**.")

    @commands.Cog.listener()
    async def on_message(self, message):
        guild = message.guild
        if guild is None or message.author.bot or not self.sizes or self.action(guild.id) == "off":
            return
        suspects = [file for file in files_in(message) if file.size in self.sizes and file.size <= vt.MAX_FILE]
        if not suspects:
            return
        if self.waiting >= QUEUE:
            log.warning("Too many files are waiting to be compared.")
            return
        self.waiting += 1
        try:
            for file in suspects:
                try:
                    _, sha256 = await self.read(file, 30)
                except BriefUsageError:
                    continue
                if sha256 in self.sizes.get(file.size, ()):
                    await self.remove(message, sha256)
                    return
        finally:
            self.waiting -= 1

    async def remove(self, message, sha256):
        guild, action = message.guild, self.action(message.guild.id)
        member = guild.get_member(message.author.id)
        protection = self.bot.protection
        if action == "off":
            return
        if member is not None and (why := protected(guild, member, self.bot)):
            await protection.alert(guild, "Harmful file posted", f"{message.author.mention} posted a file that's on Actualic's blocked list in "
                                   f"{message.channel.mention}. Nothing was done, because the member {why}.", key=("file", sha256))
            return
        protection.bounded(protection.deleted, message.id, time.monotonic())
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException:
            await protection.alert(guild, "Harmful file posted", f"Actualic couldn't delete a harmful file in {message.channel.mention}. "
                                   "Check that it has Manage Messages there.", key=("file", sha256))
        if action == "quarantine":
            await punish(self.bot, guild, message.author.id, "quarantine", f"Posted a harmful file ({sha256[:12]})", source="virustotal",
                         still_authorized=lambda: self.action(guild.id) == "quarantine", channel=message.channel, label="Harmful file")
        else:
            await post(message.channel, message.author.id, "delete", "Harmful file", name=getattr(message.author, "display_name", None))

    @virustotal.command(name="reports", hidden=True)
    @commands.is_owner()
    async def reports(self, ctx):
        """Decide on reported files."""
        rows = await asyncio.to_thread(pending, self.root)
        if not rows:
            await ctx.send(embed=card(None, f"✅ No reports waiting. {sum(map(len, self.sizes.values())):,} files are blocked."))
            return
        view = ReviewView(ctx, self, list(rows))
        view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)

    @virustotal.command(name="unblock", hidden=True)
    @commands.is_owner()
    async def unblock(self, ctx, sha256: str):
        """Stop blocking a file."""
        if not await asyncio.to_thread(decide, self.root, sha256.strip().casefold(), "dismissed", int(time.time())):
            raise BriefUsageError("That file isn't on the list.")
        await self.refresh()
        await ctx.send("✅ That file isn't blocked any more.")


MODULE = Module(
    name="file-checks", title="File checks", category="Utilities", summary="Check files with VirusTotal, and keep reported ones out.",
    cogs=(lambda ctx: FileChecks(ctx.bot, ctx.runtime),), background=True, configurable=False,
    files=("security/file_checks.py", "security/file_card.py", "security/virustotal.py"), forget_member=forget_member,
)
