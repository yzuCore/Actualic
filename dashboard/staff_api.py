import asyncio
from datetime import datetime, timezone
import os

from aiohttp import web
import discord

from core.command_ui import UsageError, with_names
from security.operations import RECORDS
from security.ops_policy import (
    FIELDS,
    MODULES,
    SCOPES,
    TEMPLATES,
    aliases,
    config_revision,
    snowflake,
)

from security.web_verification import configured as website_ready


async def staff_api(req, guild, actor, service):
    permitted = [name for name in MODULES if service.allowed(guild, actor, name)]
    history = [
        name
        for name, (scope, _) in RECORDS.items()
        if service.allowed(guild, actor, scope)
    ]
    if req.method != "POST":
        page = req.query.get("history")
        if page == "timeline":
            from dashboard.tools import timeline_response

            return await timeline_response(service.bot, guild, actor, service)
        if page == "leaderboard":
            if not service.allowed(guild, actor, "staff_read"):
                raise web.HTTPForbidden()
            rows = await service.stats(guild, actor)
            if not service.allowed(guild, actor, "staff_read"):
                raise web.HTTPForbidden()
            return web.json_response(
                {
                    "leaderboard": [
                        {
                            "member": str(uid),
                            "display_name": (
                                member.display_name
                                if (member := guild.get_member(int(uid)))
                                else "Former or unavailable member"
                            ),
                            "actions": count,
                            "cases": cases,
                        }
                        for uid, count, cases in rows
                    ]
                }
            )
        if page == "verification_reviews":
            from security.web_verification import RULES
            from security.web_verification_store import reviews

            if not service.allowed(guild, actor, "verification"):
                raise web.HTTPForbidden()
            rows = await asyncio.to_thread(reviews, service.root, guild.id)
            return web.json_response({"reviews": [
                {"member": str(member), "name": (m.display_name if (m := guild.get_member(member)) else "Member"),
                 "reasons": [RULES[r] for r in reasons if r in RULES], "created": created}
                for member, reasons, created in rows]})
        if page:
            if page not in history:
                raise web.HTTPForbidden()
            result = await service.list_records(guild, actor, page)
            if not service.allowed(guild, actor, RECORDS[page][0]):
                raise web.HTTPForbidden()

            def named(number):
                member = guild.get_member(int(number)) if str(number or "").isdigit() else None
                return member.display_name if member else None

            return web.json_response({"records": [
                {**row, "actor_name": named(row.get("actor")), "subject_name": named(row.get("subject"))} for row in result]})
        config = service.config(guild)
        modules = {
            name: {"enabled": False, **config.get(name, {})} for name in permitted
        }
        if "automation" in modules:
            modules["automation"]["rules"] = aliases(
                modules["automation"].get("rules", [])
            )
        return web.json_response(
            {
                "name": guild.name,
                "modules": modules,
                "revisions": {
                    name: config_revision(config.get(name, {})) for name in permitted
                },
                "fields": {name: sorted(FIELDS[name]) for name in permitted},
                "history": history,
                "channels": [
                    {"id": str(channel.id), "name": channel.name}
                    for channel in getattr(guild, "text_channels", ())
                    if channel.permissions_for(actor).view_channel
                ],
                "roles": [
                    {"id": str(role.id), "name": role.name}
                    for role in getattr(guild, "roles", ())
                    if role != guild.default_role and not role.managed
                ],
                "feed": (
                    service.feed.health(
                        datetime.now(timezone.utc),
                        os.getenv("ACTUALIC_OPENPHISH") == "1",
                        guild_enabled=bool(config.get("scam", {}).get("enabled")),
                    )
                    if "scam" in permitted and getattr(service, "feed", None)
                    else None
                ),
                "timeline": any(service.allowed(guild, actor, scope) for scope in ("mod_cases", "incidents", "audit")),
                "leaderboard": service.allowed(guild, actor, "staff_read"),
                "scopes": list(SCOPES),
                "templates": TEMPLATES if "automation" in permitted else {},
                "owner": guild.owner_id == actor.id,
                "retention": (
                    service.config(guild).get("retention", 90)
                    if guild.owner_id == actor.id
                    else None
                ),
                "can_review": service.allowed(guild, actor, "appeals"),
                "can_staff": service.allowed(guild, actor, "staff_write"),
                "can_verify": service.allowed(guild, actor, "verification"),
                "website": website_ready(),
            }
        )
    try:
        data = await req.json()
    except (ValueError, TypeError):
        raise web.HTTPBadRequest(text="Send a valid JSON object.") from None
    if not isinstance(data, dict):
        raise web.HTTPBadRequest()
    action = data.get("action")
    try:
        if action == "configure":
            section, value = data.get("section"), data.get("value")
            if section == "automation":
                revision = data.get("revision")

                def edit(current):
                    if revision != config_revision(current):
                        raise web.HTTPConflict(
                            text="Automation changed. Reload this page before applying edits."
                        )
                    return value

                await service.configure(guild, actor, section, edit=edit)
                updated = service.config(guild).get(section, {})
                return web.json_response(
                    {"message": "Saved.", "revision": config_revision(updated)}
                )
            await service.configure(guild, actor, section, value)
            cog = service.bot.get_cog("WebVerification") if section == "verification" and "panel" in value else None
            if cog is not None:
                return web.json_response({"message": await cog.refresh_message(guild)})
        elif action == "review":
            await service.review(
                guild,
                actor,
                snowflake(data.get("id")),
                data.get("decision"),
                data.get("reason"),
            )
            return web.json_response(
                {
                    "message": "Review recorded. Use the existing unban command for approved appeals."
                }
            )
        elif action == "verification_review":
            cog = service.bot.get_cog("WebVerification")
            if cog is None or data.get("decision") not in ("approve", "deny"):
                raise web.HTTPBadRequest()
            created = data.get("created")
            if created is not None and (not isinstance(created, int) or isinstance(created, bool)):
                raise web.HTTPBadRequest()
            message = await cog.decide(guild, actor.id, snowflake(data.get("member")), data["decision"] == "approve",
                                       created)
            return web.json_response({"message": message})
        elif action in ("note", "infraction"):
            subject = snowflake(data.get("subject"))
            target = await guild.fetch_member(subject)
            await service.staff_action(guild, actor, action, target, data.get("reason"))
        elif action == "purge":
            if data.get("confirmation") != "DELETE":
                raise web.HTTPBadRequest(text="Type DELETE to confirm removal.")
            count = await service.purge(guild, actor, snowflake(data.get("subject")))
            return web.json_response(
                {"message": f"Deleted {count} staff-operation records."}
            )
        else:
            raise web.HTTPBadRequest()
    except discord.NotFound:
        raise web.HTTPBadRequest(
            text="That member is unavailable in this server."
        ) from None
    except (UsageError, ValueError, TypeError) as exc:
        raise web.HTTPBadRequest(
            text=with_names(guild, str(exc)) if not isinstance(exc, TypeError) else "Invalid request."
        ) from None
    return web.json_response({"message": "Saved."})
