import asyncio
import copy
import logging
import sqlite3
from datetime import datetime, timezone
from time import time
from uuid import uuid4
from weakref import WeakValueDictionary

import discord
from discord.ext import commands, tasks

from core.command_input import TextChannelReference, duration_seconds, require_server_owner
from core.command_ui import OwnedView, UsageError, card, safe
from core import application_emojis as icons
from core.theme import NEUTRAL, SECURITY, SUCCESS, WARNING
from security.protection_common import StateFile, administrator

log = logging.getLogger(__name__)
MAX_CHANNELS = 25
AT_ONCE = 10
MAX_REASON = 400
FAILURES = (discord.HTTPException, OSError, TimeoutError, sqlite3.Error)
DEFAULT = {"hide": True, "lock": True, "invites": False, "raid": True, "slow": 0, "duration": 900, "exempt": []}


def invite_state(guild):
    until = guild.invites_paused_until
    return until.timestamp() if until and until.timestamp() > time() else None


def lock_plan(channel, everyone, staff):
    overwrite = channel.overwrites_for(everyone)
    if overwrite.send_messages is False:
        return None
    for role, access in channel.overwrites.items():
        if role.id != everyone.id and access.send_messages is True and role.id not in staff:
            return None
    return {"kind": "lock", "channel": channel.id, "before": overwrite.send_messages,
            "after": False, "existed": everyone in channel.overwrites}


def hide_plan(channel, staff):
    guild, everyone = channel.guild, channel.guild.default_role
    held = {target.id: (target, access) for target, access in channel.overwrites.items()}

    def stays(target):
        permissions = getattr(target, "guild_permissions", None) or getattr(target, "permissions", None)
        return (target.id in staff or target.id == guild.owner_id or (permissions and permissions.administrator)
                or any(role.id in staff for role in getattr(target, "roles", ())))

    before = held[everyone.id][1].view_channel if everyone.id in held else None
    changes = [] if before is False else [[everyone.id, before, False, everyone.id in held]]
    changes += [[target.id, True, False, True] for target, access in held.values()
                if target.id != everyone.id and access.view_channel and not stays(target)]
    if not changes:
        return None
    for role in guild.roles:
        if role.id not in staff or role.permissions.administrator or not channel.permissions_for(role).view_channel:
            continue
        before = held[role.id][1].view_channel if role.id in held else None
        if not before:
            changes.append([role.id, before, True, role.id in held])
    return {"kind": "hide", "channel": channel.id, "changes": changes}


PANIC_STEPS = {
    "hide": ("mod_lock", "Hide {n} channel{s}"),
    "lock": ("mod_lock", "Lock {n} public channel{s}"),
    "slow": ("mod_timeout", "Slow down {n} channel{s}"),
    "invites": ("ticket_open", "Pause invites"),
    "raid": ("security_panic", "Turn on raid alerts"),
}


def panic_card(icon, title, text, colour):
    return card(icons.prefix(icon, title, limit=256), text, colour=colour)


def panic_preview(jobs):
    steps = []
    for kind, (icon, label) in PANIC_STEPS.items():
        count = sum(job["kind"] == kind for job in jobs)
        if count:
            steps.append(icons.prefix(icon, label.format(n=f"**{count:,}**", s="s" * (count != 1))))
    if not steps:
        return panic_card("reply_info", "Nothing to change", "Panic has no eligible settings to change here.", NEUTRAL)
    if any(job["kind"] == "hide" for job in jobs):
        steps.append("-# Administrators and your staff roles can still see them.")
    embed = panic_card("security_panic", "Activate panic?", "\n".join(steps), SECURITY)
    embed.set_footer(text="Everything is restored when panic ends")
    return embed


def lockdown_notice(actor, reason="", *, hidden=True):
    embed = panic_card("security_panic", "This server is on lockdown",
                       "Every channel is hidden until the staff team ends it." if hidden else
                       "You can read the channels, but not talk in them, until the staff team ends it.", SECURITY)
    embed.add_field(name="Reason", value=safe(reason, MAX_REASON) if reason else "No reason given", inline=False)
    embed.add_field(name="Started by", value=f"<@{actor}>")
    return embed


def lockdown_room(channel):
    return (isinstance(channel, discord.TextChannel) and channel.name == "lockdown"
            and channel.topic == "Actualic emergency lockdown notice")


class PanicService:
    def __init__(self, bot, root):
        self.bot = bot
        self.state = StateFile(root / "panic_state.json")
        self.guards = WeakValueDictionary()

    def guard(self, guild_id):
        lock = self.guards.get(guild_id)
        if lock is None:
            lock = self.guards[guild_id] = asyncio.Lock()
        return lock

    def record(self, guild_id):
        return self.state.data.get(str(guild_id), {})

    def config(self, guild_id):
        return dict(DEFAULT, **self.record(guild_id).get("config", {}))

    async def store(self, guild_id, **fields):
        task = asyncio.create_task(asyncio.to_thread(self.state.patch, guild_id, fields))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise

    async def authorise(self, guild, actor_id, *, require_bot=True):
        if not administrator(await guild.fetch_member(actor_id)):
            raise UsageError("You need Administrator to do that.")
        if require_bot and not administrator(await guild.fetch_member(self.bot.user.id)):
            raise UsageError("Actualic needs Administrator for panic recovery.")

    def summary(self, guild_id, *, markdown=True):
        active = self.record(guild_id).get("active")
        if not active:
            return "Panic is off."
        pending = sum(job["state"] != "applied" for job in active["jobs"])
        expires = active["expires"]
        phase = active["phase"].title()
        heading = f"**{phase}**" if markdown else phase
        ending = (
            f"Expires <t:{int(expires)}:R>"
            if markdown and expires
            else f"Expires {datetime.fromtimestamp(expires, timezone.utc):%H:%M UTC}" if expires
            else "Manual release"
        )
        return (
            f"{heading} · {len(active['jobs'])} tracked changes"
            + (f" · {pending} need review or retry" if pending else "")
            + f" · {ending}"
        )

    async def plan(self, guild, cfg, control_channel):
        jobs = []
        protect = self.bot.protection.config(guild.id)
        staff = set(protect["staff_roles"])
        exempt = set(cfg["exempt"]) | {control_channel, protect["alert_channel"]}
        skipped = 0
        if cfg["hide"]:
            for channel in await guild.fetch_channels():
                if isinstance(channel, discord.CategoryChannel) or lockdown_room(channel):
                    continue
                if {channel.id, channel.category_id} & {*cfg["exempt"], protect["alert_channel"]} - {None}:
                    continue
                if job := hide_plan(channel, staff):
                    jobs.append(job)
        elif cfg["lock"] or cfg["slow"]:
            channels = await guild.fetch_channels()
            for channel in channels:
                if not isinstance(channel, discord.TextChannel) or channel.id in exempt or channel.category_id in exempt:
                    continue
                if lockdown_room(channel):
                    continue
                everyone = guild.default_role
                if not channel.permissions_for(everyone).view_channel:
                    continue
                if cfg["lock"]:
                    job = lock_plan(channel, everyone, staff)
                    if job is None:
                        skipped += 1
                    else:
                        jobs.append(job)
                if cfg["slow"] > channel.slowmode_delay:
                    jobs.append({"kind":"slow", "channel":channel.id, "before":channel.slowmode_delay,
                                 "after":cfg["slow"]})
            if len({job["channel"] for job in jobs}) > MAX_CHANNELS:
                raise UsageError(f"Exempt more channels first. A panic can change at most {MAX_CHANNELS} channels.")
        if cfg["raid"] and protect["raid_mode"] == "off":
            self.bot.protection.validate_alert_channel(guild)
            jobs.append({"kind":"raid","before":"off","after":"alerts"})
        if cfg["invites"]:
            current = await self.bot.fetch_guild(guild.id)
            if invite_state(current) is None and not current.invites_paused():
                jobs.append({"kind":"invites","before":None,"after":int(time())+min(cfg["duration"] or 3600, 23*3600)})
        return jobs, skipped

    async def read_job(self, guild, job):
        kind = job["kind"]
        if kind == "raid":
            return self.bot.protection.config(guild.id)["raid_mode"], None
        if kind == "invites":
            current = await self.bot.fetch_guild(guild.id)
            stamp = invite_state(current)
            return (int(stamp) if stamp else ("paused" if current.invites_paused() else None)), current
        channel = await guild.fetch_channel(job["channel"])
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise UsageError("That channel was deleted, or Actualic can't see it.")
        if kind == "slow":
            return channel.slowmode_delay, channel
        return channel.overwrites_for(guild.default_role).send_messages, channel

    async def write_job(self, guild, job, resource, value, reason):
        kind = job["kind"]
        if kind == "raid":
            def change(current):
                current = current or {}
                expected = job["before"] if value == job["after"] else job["after"]
                if current.get("raid_mode", "alerts") != expected:
                    raise UsageError("Raid settings changed during panic.")
                return dict(current, raid_mode=value)

            await asyncio.to_thread(self.bot.protection.state.mutate, guild.id, change)
        elif kind == "invites":
            until = datetime.fromtimestamp(value, timezone.utc) if value else None
            await resource.edit(invites_disabled_until=until, reason=reason)
        elif kind == "slow":
            await resource.edit(slowmode_delay=value, reason=reason)
        else:
            overwrite = resource.overwrites_for(guild.default_role)
            overwrite.send_messages = value
            await resource.set_permissions(
                guild.default_role, overwrite=None if overwrite.is_empty() and not job["existed"] else overwrite,
                reason=reason,
            )

    async def change_views(self, guild, jobs, reason, actor, *, back=False):
        channels = {channel.id: channel for channel in await guild.fetch_channels()}
        went, newer = {}, 0

        async def change(job):
            nonlocal newer
            channel = channels.get(job["channel"])
            if channel is None:
                went[job["channel"]] = "done"
                return
            held = {target.id: (target, access) for target, access in channel.overwrites.items()}
            changed = False
            for target_id, before, after, existed in job["changes"]:
                target, access = held.get(target_id) or (guild.get_role(target_id), discord.PermissionOverwrite())
                old, new = (after, before) if back else (before, after)
                if access.view_channel != old:
                    if access.view_channel != new:
                        if not back:
                            went[channel.id] = "refused"
                            return
                        newer += 1
                    continue
                if target is None:
                    continue
                changed = True
                access.view_channel = new
                if back and not existed and access.is_empty():
                    del held[target_id]
                else:
                    held[target_id] = target, access
            try:
                if changed:
                    await channel.edit(overwrites=dict(held.values()), reason=reason)
                went[channel.id] = "done"
            except discord.HTTPException as error:
                if error.code == 10003:
                    went[channel.id] = "done"
                else:
                    sure = 400 <= error.status < 500 and error.status not in {408, 429}
                    went[channel.id] = "refused" if sure else "unsure"
            except FAILURES:
                went[channel.id] = "unsure"

        try:
            for start in range(0, len(jobs), AT_ONCE):
                if actor is not None:
                    await self.authorise(guild, actor)
                await asyncio.gather(*map(change, jobs[start:start + AT_ONCE]))
        except (UsageError, *FAILURES):
            log.warning("Panic stopped part way through the channels of guild %s", guild.id)
        return went, newer

    async def hide(self, guild, actor, run, reason):
        jobs = [job for job in run["jobs"] if job["kind"] == "hide"]
        if not jobs:
            return
        for job in jobs:
            job["state"] = "uncertain"
        await self.store(guild.id, active=copy.deepcopy(run))
        try:
            went, _ = await self.change_views(guild, jobs, reason, actor)
        except FAILURES:
            went = {}
        for job in jobs:
            job["state"] = {"done": "applied", "unsure": "uncertain"}.get(went.get(job["channel"]), "planned")
        await self.store(guild.id, active=copy.deepcopy(run))

    async def audit(self, guild, actor, label, text, token):
        log.info("Panic %s guild=%s actor=%s case=%s", label, guild.id, actor, token)
        try:
            await self.bot.protection.alert(guild, "Emergency protection", text,
                key=("panic", token, label), incident_context={"actor": actor})
        except (OSError, RuntimeError, discord.HTTPException, TimeoutError):
            log.warning("Could not deliver panic alert for guild %s", guild.id)

    async def announce_lockdown(self, guild, actor, notice):
        channel = await guild.create_text_channel(
            "lockdown",
            topic="Actualic emergency lockdown notice",
            overwrites={
                guild.default_role: discord.PermissionOverwrite(
                    view_channel=True, read_message_history=True, send_messages=False, add_reactions=False,
                    create_public_threads=False, create_private_threads=False, send_messages_in_threads=False,
                ),
            },
            position=0,
            reason=f"Actualic lockdown notice authorised by {actor}",
        )
        message = await channel.send(embed=notice, allowed_mentions=discord.AllowedMentions.none())
        return [channel.id, message.id]

    async def activate(self, guild, actor, cfg, control_channel, preview, why=""):
        async with self.guard(guild.id):
            await self.authorise(guild, actor)
            if self.record(guild.id).get("active") or cfg != self.config(guild.id):
                raise UsageError("Panic mode changed while this was open. Run `?panic` again.")
            jobs, _ = await self.plan(guild, cfg, control_channel)
            def comparable(items):
                return [{key: value for key, value in job.items() if key != "after" or job["kind"] != "invites"} for job in items]
            if comparable(jobs) != comparable(preview):
                raise UsageError("The server's settings changed while this was open. Run `?panic` again.")
            if not jobs:
                raise UsageError("There's nothing here for panic mode to change.")
            await self.authorise(guild, actor)
            run = {"token":uuid4().hex, "phase":"activating", "actor":actor,
                   "expires":int(time())+cfg["duration"] if cfg["duration"] else None,
                   "jobs":[dict(job, state="planned") for job in jobs]}
            await self.store(guild.id, active=copy.deepcopy(run))
            log.info("Panic activation started guild=%s actor=%s",guild.id,actor)
            reason = f"Actualic panic activated by {actor} ({run['token']})"
            await self.hide(guild, actor, run, reason)
            for job in run["jobs"]:
                if job["kind"] == "hide":
                    continue
                try:
                    await self.authorise(guild, actor)
                    current, resource = await self.read_job(guild, job)
                    if current != job["before"]:
                        continue
                    if job["kind"] in {"lock", "slow"}:
                        if not resource.permissions_for(guild.default_role).view_channel:
                            continue
                        if job["kind"] == "lock":
                            staff = set(self.bot.protection.config(guild.id)["staff_roles"])
                            expected = {k: v for k, v in job.items() if k != "state"}
                            if lock_plan(resource, guild.default_role, staff) != expected:
                                continue
                    job["state"] = "uncertain"
                    await self.store(guild.id, active=copy.deepcopy(run))
                    await self.write_job(guild, job, resource, job["after"], reason)
                    job["state"] = "applied"
                    await self.store(guild.id, active=copy.deepcopy(run))
                except discord.HTTPException as error:
                    if 400 <= error.status < 500 and error.status not in {408, 429}:
                        if job["state"] == "uncertain":
                            job["state"] = "planned"
                    break
                except (UsageError, *FAILURES):
                    break
            run["phase"] = "active" if all(job["state"] == "applied" for job in run["jobs"]) else "partial"
            await self.store(guild.id, active=copy.deepcopy(run))
            summary = self.summary(guild.id)
            missed = [f"<#{job['channel']}>" for job in run["jobs"] if job["kind"] == "hide" and job["state"] != "applied"]
            if missed:
                more = f" and {len(missed) - 10} more" if len(missed) > 10 else ""
                summary += f"\nStill visible: {', '.join(missed[:10])}{more}. Discord may need them to stay open."
            closed = {job["kind"] for job in run["jobs"] if job["state"] == "applied"} & {"hide", "lock"}
            if closed:
                announcement = lockdown_notice(actor, why, hidden="hide" in closed)
                try:
                    await self.authorise(guild, actor)
                    room = next(
                        (c for c in await guild.fetch_channels()
                         if lockdown_room(c)
                         and c.permissions_for(guild.default_role).view_channel
                         and not c.permissions_for(guild.default_role).send_messages),
                        None,
                    )
                    if room is not None:
                        message = await room.send(embed=announcement, allowed_mentions=discord.AllowedMentions.none())
                        notice = [room.id, message.id]
                    else:
                        notice = await self.announce_lockdown(guild, actor, announcement)
                    run["notice"] = notice
                    await self.store(guild.id, active=copy.deepcopy(run))
                except (UsageError, *FAILURES):
                    summary += " · Could not post the lockdown notice."
            await self.audit(guild, actor, "activated", summary, run["token"])
            return summary

    async def restore(self, guild, actor=None, *, token=None):
        async with self.guard(guild.id):
            if actor is not None:
                await self.authorise(guild, actor)
            run = copy.deepcopy(self.record(guild.id).get("active"))
            if not run or (token is not None and run["token"] != token):
                return "This panic session has ended." if run else "Panic is off."
            run["phase"] = "restoring"
            await self.store(guild.id, active=copy.deepcopy(run))
            failures, preserved = [], 0
            reason = f"Actualic panic ended by {actor or 'automatic expiry'}"
            hidden = [job for job in run["jobs"] if job["kind"] == "hide" and job["state"] != "planned"]
            if hidden:
                try:
                    went, preserved = await self.change_views(guild, hidden, reason, actor, back=True)
                except FAILURES:
                    went = {}
                failures += [job for job in hidden if went.get(job["channel"]) != "done"]
            for job in reversed(run["jobs"]):
                if job["state"] == "planned" or job["kind"] == "hide":
                    continue
                try:
                    if actor is not None:
                        await self.authorise(guild, actor)
                    current, resource = await self.read_job(guild, job)
                    if current == job["after"]:
                        await self.write_job(guild, job, resource, job["before"], reason)
                    elif current != job["before"]:
                        preserved += 1
                except discord.NotFound as error:
                    if error.code != 10003:
                        failures.append(job)
                except (UsageError, *FAILURES):
                    failures.append(job)
            if failures:
                run.update(phase="partial",jobs=failures,retry_after=int(time())+120)
            if not failures and run.get("notice"):
                channel_id, message_id = run["notice"]
                try:
                    channel = await guild.fetch_channel(channel_id)
                    if channel.guild.id == guild.id:
                        message = channel.get_partial_message(message_id)
                        await message.edit(embed=panic_card(
                            "reply_success", "Lockdown ended",
                            "Channels are open again. Thanks for bearing with the staff team.", SUCCESS,
                        ), allowed_mentions=discord.AllowedMentions.none())
                except discord.NotFound:
                    pass
                except (*FAILURES, AttributeError):
                    log.warning("Could not update the lockdown notice for guild %s", guild.id)
            await self.store(guild.id, active=run if failures else None)
            text = f"Panic {'still needs review' if failures else 'is off'}. {len(failures)} changes to retry. {preserved} newer settings kept."
            await self.audit(guild, actor, "restore", text, run["token"])
            return text


class DeactivatePanicView(OwnedView):
    def __init__(self, ctx, service, token):
        super().__init__(ctx)
        self.service = service
        self.token = token

    @discord.ui.button(label="Deactivate panic", style=discord.ButtonStyle.secondary)
    async def deactivate(self, interaction, button):
        if interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("Use this control in its server.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            result = await self.service.restore(
                self.ctx.guild, interaction.user.id, token=self.token
            )
        except (UsageError, *FAILURES) as error:
            result = str(error) if isinstance(error, UsageError) else "Could not finish. Try the button again."
        else:
            active = self.service.record(self.ctx.guild.id).get("active")
            if not active or active["token"] != self.token:
                self.stop()
                if self.message:
                    try:
                        await self.message.edit(
                            embed=panic_card("reply_success", "Panic ended", result, SUCCESS),
                            view=None,
                        )
                    except discord.HTTPException:
                        pass
        await interaction.followup.send(result, ephemeral=True)


class PanicView(OwnedView):
    def __init__(self, ctx, service, config, jobs, reason=""):
        super().__init__(ctx)
        self.service, self.config, self.jobs, self.reason = service, config, jobs, reason
        self.confirm.disabled = not jobs
        self.used = False

    @discord.ui.button(label="Activate panic", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction, button):
        if interaction.guild_id != self.ctx.guild.id or self.used:
            await interaction.response.send_message("This preview has expired. Run `?panic` again.", ephemeral=True)
            return
        self.used = True
        self.stop()
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if self.service.bot.feature_state.data.get("maintenance"):
                raise UsageError("Actualic is being updated. Try again in a few minutes.")
            result = await self.service.activate(
                self.ctx.guild, interaction.user.id, self.config, self.ctx.channel.id, self.jobs, self.reason
            )
        except (UsageError, *FAILURES) as error:
            result = str(error) if isinstance(error, UsageError) else "Panic could not finish. Check its status before retrying."
        active = self.service.record(self.ctx.guild.id).get("active")
        if self.message:
            try:
                if active:
                    view = DeactivatePanicView(self.ctx, self.service, active["token"])
                    view.message = self.message
                    await self.message.edit(
                        embed=panic_card(
                            "security_panic", "Panic is active",
                            (f"<#{active['notice'][0]}> tells members why. " if active.get("notice") else "")
                            + (f"Everything comes back <t:{active['expires']}:R>, or sooner if you deactivate it."
                               if active["expires"] else "Deactivate it to put everything back."), SECURITY,
                        ) if active["phase"] == "active" else panic_card(
                            "mod_warn", "Panic applied partially",
                            "Some settings couldn't be changed. Check its status or deactivate to restore "
                            "settings.", WARNING,
                        ),
                        view=view,
                    )
                else:
                    await self.message.edit(view=None)
            except discord.HTTPException:
                pass
        await interaction.followup.send(result, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        if self.used or interaction.guild_id != self.ctx.guild.id:
            await interaction.response.send_message("This preview is closed.", ephemeral=True)
            return
        self.used = True
        self.stop()
        await interaction.response.edit_message(
            embed=panic_card("reply_info", "Panic cancelled", "Nothing was changed.", NEUTRAL), view=None
        )


def install_panic(bot, root):
    service = bot.panic_service = PanicService(bot, root)

    @bot.group(invoke_without_command=True, case_insensitive=True, aliases=["lockdown"],
               help="Preview emergency protection before activating it.")
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(2, 12, commands.BucketType.guild)
    async def panic(ctx, *, reason: str = ""):
        if len(reason) > MAX_REASON:
            raise UsageError(f"Keep the reason under {MAX_REASON} characters.")
        await service.authorise(ctx.guild, ctx.author.id, require_bot=False)
        active = service.record(ctx.guild.id).get("active")
        if active:
            view = DeactivatePanicView(ctx, service, active["token"])
            view.message = await ctx.send(service.summary(ctx.guild.id), view=view)
            return
        await service.authorise(ctx.guild, ctx.author.id)
        cfg = service.config(ctx.guild.id)
        jobs, _ = await service.plan(ctx.guild, cfg, ctx.channel.id)
        view = PanicView(ctx, service, cfg, jobs, reason.strip())
        view.message = await ctx.send(
            embed=panic_preview(jobs),
            view=view,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @panic.command(name="status", help="Show current emergency protection and pending restoration.")
    @commands.has_guild_permissions(administrator=True)
    async def status(ctx):
        await service.authorise(ctx.guild, ctx.author.id, require_bot=False)
        await ctx.send(service.summary(ctx.guild.id))

    @panic.command(name="off", help="Restore panic changes and retry any incomplete recovery.")
    @commands.has_guild_permissions(administrator=True)
    async def off(ctx):
        await ctx.send(await service.restore(ctx.guild, ctx.author.id))

    @panic.command(name="set", help="Set hide/lock/invites/raid on or off, slowmode 0–120s, or expiry like 15m or off.")
    @commands.has_guild_permissions(administrator=True)
    async def setting(ctx, action: str, value: str):
        action, value = action.casefold(), value.casefold()
        if action in {"hide","lock","invites","raid"} and value in {"on","off"}:
            parsed = value == "on"
        elif action in {"slow","duration"}:
            cap = 120 if action == "slow" else 23*3600
            parsed = 0 if value in {"0","off"} else duration_seconds(value,maximum=cap)
            if parsed is None:
                raise UsageError(
                    "Use 1s–120s, for example 30s, or off." if action == "slow"
                    else "Use 1s–23h, for example 15m or 2h, or off for manual release."
                )
        else:
            raise UsageError("Choose hide, lock, invites, raid, slow or duration.")
        async with service.guard(ctx.guild.id):
            await service.authorise(ctx.guild,ctx.author.id, require_bot=False)
            require_server_owner(ctx.guild, ctx.author)
            await service.store(ctx.guild.id,config=dict(service.config(ctx.guild.id),**{action:parsed}))
        log.info("Panic setting changed guild=%s actor=%s setting=%s", ctx.guild.id, ctx.author.id, action)
        await ctx.send("✅ Panic settings saved.")

    @panic.command(name="exempt", help="Add or remove a channel exemption.")
    @commands.has_guild_permissions(administrator=True)
    async def exempt(ctx, action:str, channel:TextChannelReference):
        action = action.casefold()
        if action not in {"add","remove"}:
            raise UsageError("Choose add or remove.")
        async with service.guard(ctx.guild.id):
            await service.authorise(ctx.guild,ctx.author.id, require_bot=False)
            require_server_owner(ctx.guild, ctx.author)
            cfg=service.config(ctx.guild.id)
            current=set(cfg["exempt"])
            if action=="add":
                current.add(channel.id)
            else:
                current.discard(channel.id)
            if len(current)>100:
                raise UsageError("You can leave out up to 100 channels. Remove one first.")
            await service.store(ctx.guild.id,config=dict(cfg,exempt=sorted(current)))
        log.info("Panic exemption changed guild=%s actor=%s action=%s", ctx.guild.id, ctx.author.id, action)
        await ctx.send("✅ Panic exemptions saved.")

    @tasks.loop(seconds=30)
    async def expiry():
        now = time()
        due = []
        for guild_id, record in service.state.data.items():
            active = record.get("active")
            if active and active["expires"] and active["expires"] <= now and active.get("retry_after",0)<=now:
                guild = bot.get_guild(int(guild_id))
                if guild and not guild.unavailable:
                    due.append((guild, active["token"]))
        for guild, token in due[:5]:
            try:
                await service.restore(guild, token=token)
            except (RuntimeError, *FAILURES):
                log.warning("Panic expiry failed for guild %s", guild.id)

    async def ready():
        if not expiry.is_running():
            expiry.start()

    bot.panic_expiry = expiry
    bot.add_listener(ready,"on_ready")
