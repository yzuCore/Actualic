"""Review interrupted moderation with an exact Discord audit-log match."""

import asyncio
from datetime import datetime, timezone
from heapq import nlargest
import re
import json
import time

import discord
from discord.ext import commands

from core.command_ui import UsageError, card, safe
from database import cases, data_manager
from database.json_files import load_json

ACTIONS = {
    "ban": discord.AuditLogAction.ban,
    "kick": discord.AuditLogAction.kick,
    "mute": discord.AuditLogAction.member_update,
    "unmute": discord.AuditLogAction.member_update,
    "nickname": discord.AuditLogAction.member_update,
    "role_add": discord.AuditLogAction.member_role_update,
    "role_remove": discord.AuditLogAction.member_role_update,
}


def read_intent(path, guild_id):
    if path.is_symlink() or not path.is_file():
        return None
    record = load_json(path)
    if record.get("guild_id") != guild_id or record.get("id") != path.stem:
        return None
    return record


def matches(entry, record, bot_id):
    return (
        entry.action == ACTIONS.get(record["case"]["action"])
        and getattr(entry.target, "id", None) == record["member"]
        and getattr(entry.user, "id", None) == bot_id
        and (entry.reason or "").endswith(f" [Actualic:{record['id']}]")
        and timeout_matches(entry, record["case"]["action"])
    )


def timeout_matches(entry, action):
    # A timeout sets timed_out_until; a removal clears one that was set. Other
    # member updates carry no timeout change and confirm neither.
    if action not in {"mute", "unmute"}:
        return True
    after = getattr(entry.after, "timed_out_until", _MISSING)
    if action == "mute":
        return after is not _MISSING and after is not None
    before = getattr(entry.before, "timed_out_until", _MISSING)
    return after is None and before is not _MISSING and before is not None


_MISSING = object()


async def review(guild, actor_id, operation, entry_id, root):
    if not re.fullmatch(r"[0-9a-f]{32}", operation) or not 0 < entry_id < 2**64 - 1:
        raise UsageError("Give the reference Actualic showed you, then the ID of the matching entry in Discord's audit log.")
    path = root / "pending_moderation" / f"{operation}.intent"
    record = await asyncio.to_thread(read_intent, path, guild.id)
    if not record:
        raise UsageError(
            "There's no unfinished moderation action with that reference here."
        )
    if not guild.me.guild_permissions.view_audit_log:
        raise UsageError("Give Actualic View Audit Log to verify this entry.")
    entries = guild.audit_logs(limit=1, before=discord.Object(id=entry_id + 1))
    entry = await anext(entries, None)
    if not entry or entry.id != entry_id or not matches(entry, record, guild.me.id):
        raise UsageError("That audit log entry is for something else, so nothing was changed.")
    actor = await guild.fetch_member(actor_id)
    if not actor.guild_permissions.administrator:
        raise UsageError("You need Administrator to complete this review.")
    try:
        result = await asyncio.to_thread(
            data_manager.confirm_intent,
            path,
            evidence={"audit_entry": str(entry.id), "reviewer": str(actor_id)},
        )
    except OSError as error:
        raise UsageError("Actualic couldn't save that. Try again in a minute.") from error
    return result


def pending_items(root, guild_id, limit=251):
    def guild_records():
        for path in (root / "pending_moderation").glob("*.intent"):
            try:
                record = read_intent(path, guild_id)
            except (RuntimeError, OSError):
                continue
            if record and isinstance(record.get("case", {}).get("timestamp"), str):
                yield record

    return nlargest(
        limit, guild_records(), key=lambda row: (row["case"]["timestamp"], row["id"])
    )


def case_incident(db, guild, incident_id):
    return db.execute(
        """SELECT subject,value FROM ops_records WHERE guild=? AND id=? AND kind='incident'
           AND (expires IS NULL OR expires>?)""",
        (guild, incident_id, int(time.time())),
    ).fetchone()


async def review_incident(store, guild, actor, incident_id, decision, text):
    from database.ops_store import event

    def commit(db):
        row = case_incident(db, guild, incident_id)
        if not row:
            raise UsageError("There's no security incident with that number here.")
        subject, raw = row
        details = json.loads(raw)
        if decision == "resolve" and details.get("resolved"):
            raise UsageError("This incident is already resolved.")
        value = {"incident": incident_id, "decision": decision, "note": text}
        if decision == "resolve":
            details["resolved"] = True
            db.execute(
                "UPDATE ops_records SET value=? WHERE guild=? AND id=?",
                (json.dumps(details), guild, incident_id),
            )
        days = store.settings.get(guild, {}).get("retention", 90)
        event(db, guild, "incident_review", actor, subject, value, days)

    await store.write(commit)


def incident_detail(db, guild, incident_id):
    incident = case_incident(db, guild, incident_id)
    if not incident:
        return None
    rows = db.execute(
        """SELECT actor,value FROM ops_records WHERE guild=? AND kind='incident_review'
           AND json_extract(value,'$.incident')=? AND expires>? ORDER BY id DESC LIMIT 8""",
        (guild, incident_id, int(time.time())),
    ).fetchall()
    return json.loads(incident[1]), [(actor, json.loads(raw)) for actor, raw in rows]


def install(bot, root):
    @bot.command(
        help="Review an interrupted action using its journal reference and Discord audit entry ID."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(3, 10, commands.BucketType.guild)
    async def modreconcile(ctx, operation: str, audit_entry: int):
        number, status = await review(
            ctx.guild, ctx.author.id, operation, audit_entry, root
        )
        await ctx.send(f"Case #{number} recovered." if number is not None else status)

    @bot.command(
        help="Read a security incident by DM. Add notes and resolve it in a restricted staff channel."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(4, 10, commands.BucketType.member)
    async def incidentreview(
        ctx, incident_id: int, decision: str = "view", *, text: str = ""
    ):
        ops = getattr(bot, "staff_ops", None)
        if not ops:
            raise UsageError("Staff tools aren't working right now. Try again in a minute.")
        decision, text = decision.casefold(), text.strip()
        if not 0 < incident_id < 2**63 or decision not in {"view", "note", "resolve"}:
            raise UsageError("Choose an incident number, then `view`, `note` or `resolve`.")
        if (decision == "view" and text) or (
            decision != "view" and not 1 <= len(text) <= 300
        ):
            raise UsageError(
                "Add a note of up to 300 characters when you use `note` or `resolve`."
            )
        if decision != "view":
            ops.private(ctx.guild, ctx.channel)
            actor = await ctx.guild.fetch_member(ctx.author.id)
            if not actor.guild_permissions.administrator:
                raise UsageError("You need Administrator to review this incident.")
            ops.private(ctx.guild, ctx.channel)
            await review_incident(
                ops.store, ctx.guild.id, actor.id, incident_id, decision, text
            )
            await ctx.send("Recorded the incident review.")
            return
        detail = await ops.store.read(
            lambda db: incident_detail(db, ctx.guild.id, incident_id)
        )
        if not detail:
            raise UsageError("There's no security incident with that number here.")
        incident, reviews = detail
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError("You need Administrator to view this incident.")
        state = "Resolved" if incident.get("resolved") else "Open"
        summary = "\n".join(
            f"**{item['decision'].title()}** · `{author}`\n{safe(item['note'], 300)}"
            for author, item in reviews
        )
        embed = card(
            f"Incident #{incident_id} · {state}",
            safe(incident.get("event", "Security incident"), 100)
            + ("\n\n" + summary if summary else ""),
        )
        embed.set_footer(text="Up to eight recent notes")
        try:
            await ctx.author.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden:
            raise UsageError("Allow DMs to receive this incident.") from None
        await ctx.send("Sent the incident by DM.")

    @bot.command(
        help="Send a private timeline of recent moderation and security incidents."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(3, 10, commands.BucketType.guild)
    async def incidents(ctx, scope: str = "all", page: int = 1):
        scope = scope.casefold()
        if (
            scope not in {"all", "moderation", "security", "pending", "recovery"}
            or not 1 <= page <= 25
        ):
            raise UsageError(
                "Choose all, moderation, security, recovery or pending and a page from 1 to 25."
            )
        rows = []
        limit = page * 10 + 1
        if scope in {"all", "moderation"}:
            for row in await asyncio.to_thread(
                cases.read, root, ctx.guild.id, limit=limit
            ):
                rows.append(
                    (
                        row.get("timestamp", ""),
                        f"Case **#{row['case_id']}** · {safe(row.get('action', 'Moderation'), 30)} · member `{row['member']}`",
                    )
                )
        if scope in {"all", "pending"}:
            for row in await asyncio.to_thread(
                pending_items, root, ctx.guild.id, limit
            ):
                rows.append(
                    (row["case"]["timestamp"], f"Review needed · `{row['id']}`")
                )
        ops = getattr(bot, "staff_ops", None)
        if ops and scope in {"all", "security"}:
            for row in await ops.store.records(
                ctx.guild.id, ("incident",), limit=limit
            ):
                timestamp = datetime.fromtimestamp(
                    row["created"], timezone.utc
                ).strftime("%Y-%m-%d %H:%M:%S UTC")
                data = row["details"]
                actor_ref = f" · actor `{row['actor']}`" if row["actor"] else ""
                subject = f" · target `{row['subject']}`" if row["subject"] else ""
                evidence = str(data.get("audit_entry", ""))
                proof = (
                    f" · audit entry `{evidence}`"
                    if evidence.isascii() and evidence.isdecimal()
                    else ""
                )
                label = safe(data.get("event") or "Security incident", 100)
                status = "Resolved" if data.get("resolved") else "Open"
                rows.append(
                    (
                        timestamp,
                        f"**#{row['id']}** · {label} · {status}{actor_ref}{subject}{proof}",
                    )
                )
        if scope in {"all", "recovery"} and (
            protection := getattr(bot, "protection", None)
        ):
            for subject, item in nlargest(
                limit,
                protection.recovery.records(ctx.guild).items(),
                key=lambda row: (row[1]["observed"], row[0]),
            ):
                stamp = datetime.fromtimestamp(item["observed"], timezone.utc).strftime(
                    "%Y-%m-%d %H:%M:%S UTC"
                )
                status = safe(item.get("state", "pending"), 30)
                rows.append((stamp, f"Resource recovery · `{subject}` · **{status}**"))
            for subject, item in nlargest(
                limit, protection.quarantine.records(ctx.guild.id).items()
            ):
                status = safe(item.get("status", "pending"), 30)
                rows.append(
                    ("", f"Current quarantine · member `{subject}` · **{status}**")
                )
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not actor.guild_permissions.administrator:
            raise UsageError("You need Administrator to view this timeline.")
        items = sorted(rows, key=lambda row: row[0], reverse=True)[(page - 1) * 10 : page * 10]
        embed = card(
            "Incident centre",
            "\n".join(
                f"{label}\n-# {stamp}" if stamp else label for stamp, label in items
            )
            or "No incidents on this page.",
        )
        continuation = (
            f"Next: {ctx.clean_prefix}incidents {scope} {page + 1}"
            if len(rows) > page * 10 and page < 25
            else (
                "More records exist · narrow the filter"
                if len(rows) > page * 10
                else "End of available records"
            )
        )
        embed.set_footer(text=f"Page {page} · {continuation}")
        try:
            await ctx.author.send(
                embed=embed, allowed_mentions=discord.AllowedMentions.none()
            )
        except discord.Forbidden:
            raise UsageError(
                "Allow DMs from this server to receive the timeline."
            ) from None
        await ctx.send("Sent the incident timeline by DM.")
