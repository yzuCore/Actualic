"""Shared configuration, incidents, staff records and appeal workflows."""

import asyncio
import json
import logging
import time

import discord
from core.command_ui import UsageError
from core.permissions import has_permission
from database import cases
from database.ops_store import OpsStore, event
from security.ops_policy import (
    SCOPES,
    access,
    normalize,
    require,
    message,
)

LOG = logging.getLogger(__name__)
SAVED = object()  # Use what the server has saved.
OWNER_ONLY = {"role": None, "gates": None, "extra": [], "lobby": None, "unverified": None, "server": False}
RECORDS = {
    "staff": ("staff_read", ("note", "infraction")),
    "appeals": ("appeals", ("appeal_open", "appeal_review")),
    "incidents": ("incidents", ("incident",)),
    "audit": ("audit", ("audit",)),
    "verification": ("verification", ("verification",)),
}
PRIVATE_ACTIONS = {
    "note",
    "infraction",
    "staff",
    "appeals",
    "review",
    "incidents",
    "audit",
    "verification",
}


class Operations:
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.store = OpsStore(root)
        self.configure_lock = asyncio.Lock()
        self.departed = set()
        self.pending_cleanup = set()

    def config(self, guild):
        return self.store.settings.get(guild.id, {})

    def enabled(self, guild, module):
        return self.config(guild).get(module, {}).get("enabled", False)

    def allowed(self, guild, actor, scope):
        return access(guild, actor, scope, self.config(guild))

    def delegated(self, guild, actor):
        return self.enabled(guild, "delegation") and any(
            self.allowed(guild, actor, scope) for scope in SCOPES
        )

    @staticmethod
    def private(guild, channel):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            raise UsageError("Choose a text channel in this server.")
        everyone = channel.permissions_for(guild.default_role)
        bot = channel.permissions_for(guild.me)
        if everyone.view_channel or not (bot.view_channel and bot.send_messages):
            raise UsageError(
                "Choose a channel that only staff can see, and where Actualic can read and send messages."
            )
        for target, overwrite in channel.overwrites.items():
            if overwrite.view_channel is True and target.id != guild.me.id:
                if isinstance(target, discord.Role):
                    if not (
                        target.permissions.administrator
                        or target.permissions.view_audit_log
                    ):
                        raise UsageError(
                            "A role that isn't staff can see that channel. Remove its access first."
                        )
                elif not isinstance(target, discord.Member) or not (
                    has_permission(target, "administrator")
                    or has_permission(target, "view_audit_log")
                ):
                    raise UsageError(
                        "Someone who isn't staff can see that channel. Remove their access first."
                    )
        # Guild role View Channel alone cannot bypass the explicit everyone deny.
        if channel.overwrites_for(guild.default_role).view_channel is not False:
            raise UsageError(
                "In that channel's permissions, turn **View Channel** off for @everyone first."
            )
        return channel

    def protected_channels(self, guild):
        """Staff, log, ticket and quarantine channels and categories, by ID. Verification never opens these."""
        protection = self.bot.protection
        cfg = self.bot.community.config(guild.id)
        resources = protection.quarantine.state.data.get(str(guild.id), {})
        protected = set(resources.get("category_ids", [])) | set(
            resources.get("room_ids", [])
        )
        protected.add(protection.config(guild.id).get("alert_channel"))
        protected.add(cfg.get("eventlog", {}).get("channel"))
        protected.update(int(key) for key in cfg.get("tickets", {}))
        protected.update(
            panel.get("category")
            for panel in cfg.get("panels", {}).values()
            if panel.get("kind") == "ticket"
        )
        protected.update(
            int(policy["channel"])
            for policy in self.config(guild).values()
            if isinstance(policy, dict) and policy.get("channel")
        )
        return protected - {None, 0}

    def role(self, guild, actor, role_id, *, verification=False, gates=None, unverified=SAVED):
        role = guild.get_role(role_id)
        if (
            role is None
            or role == guild.default_role
            or role.managed
            or role >= guild.me.top_role
            or (actor.id != guild.owner_id and role >= actor.top_role)
        ):
            raise UsageError(
                "Choose a role that's below both your highest role and Actualic's."
            )
        cfg = self.bot.community.config(guild.id)
        exposed = {int(r) for r in cfg.get("rewards", {}).values()}
        for panel in cfg.get("panels", {}).values():
            exposed.update(panel.get("roles", []))
        if role.id in exposed:
            raise UsageError(
                "Members can get that role by levelling up or from a role panel. Remove it from there first."
            )
        if verification:
            protection = self.bot.protection
            security = protection.config(guild.id)
            privileged = set(security["staff_roles"]) | protection.exemption_ids(guild.id, "roles")
            privileged.update(
                panel.get("staff") for panel in cfg.get("panels", {}).values()
            )
            privileged.update(
                ticket.get("staff") for ticket in cfg.get("tickets", {}).values()
            )
            if unverified is SAVED:
                unverified = self.config(guild).get("verification", {}).get("unverified")
            staff_role = role.id in privileged or str(role.id) in self.config(guild).get("delegation", {}).get("grants", {})
            if unverified:
                # With an Unverified role, Verified is an ordinary member role, so it may open any public channel.
                from community.auto_role import role_problem

                problem = role_problem(guild, None, role, access=getattr(self.bot, "fake_permissions", None))
                if problem or staff_role:
                    raise UsageError(problem or f"@{role.name} is a staff role, so it can't be the verified role.")
                protected = self.protected_channels(guild)
                for channel in guild.channels:
                    if (channel.overwrites_for(role).view_channel is True
                            and (channel.id in protected or getattr(channel, "category_id", None) in protected)
                            and not channel.permissions_for(guild.default_role).view_channel):
                        raise UsageError(
                            f"@{role.name} can open {channel.mention}, which is a staff, log, ticket or quarantine "
                            "channel. Remove the role from that channel's permissions first."
                        )
                return role
            if role.permissions.value or staff_role:
                raise UsageError(
                    "Choose a role that gives no permissions and isn't used for staff."
                )
            gates = set(
                gates
                if gates is not None
                else self.config(guild).get("verification", {}).get("gates", [])
            )
            if not gates:
                raise UsageError("Choose at least one channel that opens once someone is verified.")
            channels = {str(channel.id): channel for channel in guild.channels}
            for gate in gates:
                channel = channels.get(gate)
                if (
                    not isinstance(channel, discord.TextChannel)
                    or channel.overwrites_for(role).view_channel is not True
                    or not channel.permissions_for(role).view_channel
                ):
                    raise UsageError(
                        "The verified role can't see one of the channels you chose, or the channel was deleted. Give the role **View Channel** there first."
                    )
            protected = self.protected_channels(guild)
            forbidden = int(discord.Permissions(view_channel=True).value)
            for channel in guild.channels:
                granted = channel.overwrites_for(role).pair()[0].value
                if not granted:
                    continue
                other_grant = any(
                    target != role
                    and target.id != guild.me.id
                    and overwrite.view_channel is True
                    for target, overwrite in channel.overwrites.items()
                )
                if (
                    granted != forbidden
                    or str(channel.id) not in gates
                    or channel.id in protected
                    or getattr(channel, "category_id", None) in protected
                    or not isinstance(channel, discord.TextChannel)
                    or other_grant
                    or channel.overwrites_for(guild.default_role).view_channel
                    is not False
                ):
                    raise UsageError(
                        "The verified role can only open the text channels you choose for it. Turn **View Channel** off for @everyone in those channels, don't let other roles or members into them, and remove any other permission the role has in channels."
                    )
        return role

    def extra_problem(self, guild, actor, role, verification_role=None):
        """Why an extra verification role can't be given, or None. Used at setup and at every grant."""
        from community.auto_role import role_problem

        problem = role_problem(guild, actor, role)
        if problem:
            return problem
        security = self.bot.protection.config(guild.id)
        staff = set(security["staff_roles"]) | self.bot.protection.exemption_ids(guild.id, "roles")
        if (role.id in staff or str(role.id) in self.config(guild).get("delegation", {}).get("grants", {})
                or (verification_role is not None and role.id == int(verification_role))
                or str(role.id) == self.config(guild).get("verification", {}).get("unverified")):
            return f"@{role.name} is a staff or verification role, so it can't be an extra role."
        return None

    def unverified_problem(self, guild, role, cfg):
        """Why this can't be the Unverified role, or None. Used at setup and for every new member."""
        from community.auto_role import role_problem

        problem = role_problem(guild, None, role, access=getattr(self.bot, "fake_permissions", None))
        if problem:
            return problem
        staff = set(self.bot.protection.config(guild.id)["staff_roles"]) | self.bot.protection.exemption_ids(guild.id, "roles")
        if role.id in staff or str(role.id) in self.config(guild).get("delegation", {}).get("grants", {}):
            return f"@{role.name} is a staff role, so it can't be the Unverified role."
        if str(role.id) == cfg.get("role") or str(role.id) in cfg.get("extra", []):
            return f"Members get @{role.name} when they verify, so it can't be the Unverified role too."
        return None

    def verification_roles(self, guild, role, cfg):
        """The verification role plus whichever extra roles are still safe to give."""
        roles = [role]
        for rid in cfg.get("extra", []):
            extra = guild.get_role(int(rid))
            if extra is not None and self.extra_problem(guild, None, extra, cfg.get("role")) is None:
                roles.append(extra)
        return roles

    @staticmethod
    def lobby_problem(guild, channel, gates, unverified=None):
        if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
            return "Choose a text channel in this server for the verify channel."
        if str(channel.id) in gates:
            return "The verify channel can't also be a gate channel."
        if not (channel.permissions_for(guild.default_role).view_channel
                or (unverified is not None and channel.permissions_for(unverified).view_channel)):
            return f"New members can't see {channel.mention}. Let @everyone view it first."
        if not channel.permissions_for(guild.me).manage_roles:
            return f"Actualic needs Manage Permissions in {channel.mention} to hide it from verified members."
        return None

    async def sync_lobby(self, guild, before, after):
        """Hide the verify channel from the verification role; on a change, put back only what Actualic changed."""
        from security.web_verification_store import lobby_save, lobby_take, PRIOR_VALUE

        old = (before.get("lobby"), before.get("role"))
        new = (after.get("lobby"), after.get("role"))
        if old == new:
            return
        try:
            if all(old):
                prior = await asyncio.to_thread(lobby_take, self.root, guild.id, int(old[0]), int(old[1]))
                channel, role = guild.get_channel(int(old[0])), guild.get_role(int(old[1]))
                # Undo only Actualic's own deny, and only while it's still there.
                if (prior is not None and prior != "deny" and channel is not None and role is not None
                        and channel.overwrites_for(role).view_channel is False):
                    overwrite = channel.overwrites_for(role)
                    overwrite.view_channel = PRIOR_VALUE[prior]
                    await channel.set_permissions(role, overwrite=None if overwrite.is_empty() else overwrite,
                                                  reason="Actualic verify channel changed")
            if all(new):
                channel, role = guild.get_channel(int(new[0])), guild.get_role(int(new[1]))
                if channel is not None and role is not None:
                    overwrite = channel.overwrites_for(role)
                    await asyncio.to_thread(lobby_save, self.root, guild.id, channel.id, role.id, overwrite.view_channel)
                    if overwrite.view_channel is not False:
                        overwrite.view_channel = False
                        await channel.set_permissions(role, overwrite=overwrite,
                                                      reason="Actualic: verified members don't need the verify channel")
        except discord.HTTPException:
            raise UsageError("Settings saved, but Actualic couldn't change the verify channel's permissions. "
                             "Check it has Manage Permissions there.") from None

    async def configure(self, guild, actor, section, values=None, *, edit=None):
        require(guild, actor, section, self.config(guild))

        def guard(current):
            require(guild, actor, section, current)
            if section == "retention" or patch == {"enabled": False}:
                return
            policy = dict(current.get(section, {}), **patch)
            if section == "verification" and actor.id != guild.owner_id:
                before = current.get(section, {})
                changed = {key for key, default in OWNER_ONLY.items()
                           if key in patch and patch[key] != before.get(key, default)}
                if changed:
                    raise UsageError("Only the server owner can choose the verified role, and what it opens.")
            if section == "verification" and patch.get("enabled") is False and not any(patch.values()):
                return  # Turning it off has to work even when a role or channel has gone.
            channel = policy.get("channel")
            if channel:
                self.private(guild, guild.get_channel(int(channel)))
            if (section == "scam" and "punish" in patch
                    and patch["punish"] != current.get(section, {}).get("punish", "alert")
                    and not has_permission(actor, "administrator")):
                raise UsageError("Only the server owner or an administrator can change automatic punishments.")
            if section in ("scam", "appeals") and policy.get("enabled") and not channel:
                raise UsageError(
                    "Choose a private staff channel for this first."
                )
            if section == "verification":
                if patch.get("method") == "web":
                    from security.web_verification import configured

                    if not configured():
                        raise UsageError("Website verification isn't set up on this copy of Actualic yet.")
                role = policy.get("role")
                if policy.get("enabled") and not role:
                    raise UsageError(
                        "Choose the verified role first, with `?verification setup`."
                    )
                if role:
                    self.role(
                        guild,
                        actor,
                        int(role),
                        verification=True,
                        gates=policy.get("gates", []),
                        unverified=policy.get("unverified"),
                    )
                waiting = policy.get("unverified")
                if waiting:
                    problem = self.unverified_problem(guild, guild.get_role(int(waiting)), policy)
                    if problem:
                        raise UsageError(problem)
                    self.role(guild, actor, int(waiting))
                before = current.get(section, {})
                for rid in set(patch.get("extra", [])) - set(before.get("extra", [])):
                    problem = self.extra_problem(guild, actor, guild.get_role(int(rid)), role)
                    if problem:
                        raise UsageError(problem)
                if patch.get("lobby") and (patch["lobby"] != before.get("lobby") or "role" in patch or "gates" in patch):
                    if not role:
                        raise UsageError("Choose the verified role first, with `?verification setup`.")
                    problem = self.lobby_problem(guild, guild.get_channel(int(patch["lobby"])),
                                                 set(policy.get("gates", [])),
                                                 # A whole-server setup opens the verify channel to Unverified itself.
                                                 guild.me if policy.get("server") else
                                                 guild.get_role(int(waiting)) if waiting else None)
                    if problem:
                        raise UsageError(problem)
            if section == "delegation":
                for role in policy.get("grants", {}):
                    self.role(guild, actor, int(role))
                    if role == current.get("verification", {}).get("role"):
                        raise UsageError(
                            "The verified role can't be given staff access."
                        )
            if section == "automation":
                existing_names = {
                    rule["match"]
                    for rule in current.get("automation", {}).get("rules", ())
                    if rule["trigger"] == "command"
                }
                for rule in policy.get("rules", []):
                    if (
                        rule["trigger"] == "command"
                        and rule["match"] not in existing_names
                        and self.bot.get_command(rule["match"])
                    ):
                        raise UsageError(
                            "Actualic already has a command with that name. Choose another name."
                        )
                    if rule["action"] == "send":
                        destination = guild.get_channel(int(rule["channel"]))
                        if (
                            not isinstance(destination, discord.TextChannel)
                            or not destination.permissions_for(actor).view_channel
                            or not destination.permissions_for(actor).send_messages
                        ):
                            raise UsageError(
                                "You need to be able to read and send messages in that channel yourself."
                            )
                    if rule["action"] == "alert":
                        destination = self.private(
                            guild, guild.get_channel(int(rule["channel"]))
                        )
                        if not destination.permissions_for(actor).view_channel:
                            raise UsageError(
                                "You can't see the private alert channel, so you can't change this."
                            )

        # Discord objects are validated on the event loop. The commit guard only
        # touches the policy and snapshots the actor's current Discord permissions.
        async with self.configure_lock:
            if guild.id in self.departed:
                raise UsageError("Actualic has left this server.")
            current = self.config(guild)
            require(guild, actor, section, current)
            patch = normalize(
                section, edit(current.get(section, {})) if edit else values
            )
            guard(current)
            await self.store.configure(
                guild.id, actor.id, section, patch, lambda _: None
            )
            if section == "verification":
                before, after = current.get(section, {}), self.config(guild).get(section, {})
                if after.get("enabled") and after.get("unverified") and not (
                        before.get("enabled") and before.get("unverified")):
                    from security.web_verification_store import joins_seen

                    # Only people who join from now on are held. Everyone already here keeps their access.
                    await asyncio.to_thread(joins_seen, self.root, guild.id, int(time.time()))
                await self.sync_lobby(guild, before, after)

    async def record(
        self, guild, kind, actor=None, subject=None, details=None, *, days=None
    ):
        return await self.store.write(
            lambda db: event(
                db,
                guild.id,
                kind,
                actor,
                subject,
                details or {},
                days if days is not None else self.config(guild).get("retention", 90),
            )
        )

    async def optional_record(self, guild, kind, **kwargs):
        try:
            await self.record(guild, kind, **kwargs)
        except (OSError, RuntimeError):
            LOG.warning("Unable to persist an optional staff event.")

    async def incident(self, guild, label, *, actor=None, subject=None, context=None):
        if self.enabled(guild, "incidents"):
            await self.optional_record(
                guild,
                "incident",
                actor=actor,
                subject=subject,
                details={"event": label, **(context or {})},
            )

    async def protection_incident(self, guild, reference, actor, details, record_id=None):
        if not self.enabled(guild, "incidents"):
            return "disabled", record_id

        def write(db):
            if not self.enabled(guild, "incidents"):
                return "disabled", record_id
            if record_id is None:
                row = db.execute(
                    """SELECT id FROM ops_records WHERE guild=? AND kind='incident' AND actor=?
                       AND json_extract(value,'$.reference')=? LIMIT 1""",
                    (guild.id, actor, reference),
                ).fetchone()
                if row is None:
                    return "saved", event(db, guild.id, "incident", actor, None,
                                          {"reference": reference, **details}, self.config(guild).get("retention", 90))
                incident_id = row[0]
            else:
                incident_id = record_id
            scope = (guild.id, incident_id, actor, reference)
            identity = "guild=? AND id=? AND actor=? AND kind='incident' AND json_extract(value,'$.reference')=?"
            now = int(time.time())
            updated = db.execute(
                f"""UPDATE ops_records SET value=json_patch(value, ?)
                   WHERE {identity}
                     AND (expires IS NULL OR expires>?)""",
                (json.dumps(details), *scope, now),
            )
            if updated.rowcount == 1:
                return "saved", incident_id
            row = db.execute(f"SELECT expires FROM ops_records WHERE {identity}", scope).fetchone()
            if row is None:
                return "missing", incident_id
            if row[0] is not None and row[0] <= now:
                return "expired", incident_id
            raise RuntimeError("Incident update did not affect its record.")

        return await self.store.write(write)

    async def leave(self, guild):
        async with self.configure_lock:
            self.departed.add(guild.id)
            self.pending_cleanup.add(guild.id)
            self.store.settings.pop(guild.id, None)
            await self.store.write(
                lambda db: db.execute(
                    "DELETE FROM ops_settings WHERE guild=?", (guild.id,)
                )
            )
            self.pending_cleanup.discard(guild.id)

    async def clean_departed(self, connected):
        async with self.configure_lock:
            absent = self.store.settings.keys() - connected
            for guild_id in absent:
                self.departed.add(guild_id)
                self.pending_cleanup.add(guild_id)
                self.store.settings.pop(guild_id, None)
            pending = list(self.pending_cleanup)
            if pending:
                await self.store.write(
                    lambda db: db.executemany(
                        "DELETE FROM ops_settings WHERE guild=?",
                        [(gid,) for gid in pending],
                    )
                )
                self.pending_cleanup.difference_update(pending)
                self.departed.difference_update(connected.intersection(pending))

    async def list_records(self, guild, actor, page, *, record_id=None):
        scope, kinds = RECORDS[page]
        require(guild, actor, scope, self.config(guild))
        return await self.store.records(guild.id, kinds, record_id=record_id)

    def check_target(self, guild, actor, target):
        require(guild, actor, "staff_write", self.config(guild))
        if (
            target is None
            or target.guild.id != guild.id
            or target.id in (guild.owner_id, actor.id)
            or (actor.id != guild.owner_id and target.top_role >= actor.top_role)
        ):
            raise UsageError("Choose a different member below your highest role.")

    async def staff_action(self, guild, actor, action, target, text, *, outcome=None):
        if action not in ("note", "infraction"):
            raise UsageError("Choose note or infraction.")
        if not self.enabled(guild, "staff"):
            raise UsageError("Staff records are turned off in this server. Turn them on from `?staff`.")
        self.check_target(guild, actor, target)
        details = {"text": message(text)}
        if outcome is not None:
            if action != "infraction" or outcome not in {"strike", "suspension", "termination"}:
                raise UsageError("Choose strike, suspension or termination.")
            details["outcome"] = outcome
        return await self.record(
            guild,
            action,
            actor.id,
            target.id,
            details,
            days=(
                self.config(guild).get("staff", {}).get("infraction_days", 0)
                if action == "infraction"
                else None
            ),
        )

    async def stats(self, guild, actor):
        require(guild, actor, "staff_read", self.config(guild))

        def query(db):
            cases.prepare(db)
            return db.execute(
                """WITH activity AS (
                    SELECT actor,0 AS cases
                      FROM ops_records WHERE guild=? AND kind IN ('note','infraction','appeal_review','verification')
                      AND (expires IS NULL OR expires>?) AND actor IS NOT NULL
                    UNION ALL
                    SELECT CAST(json_extract(payload,'$.moderator_id') AS INTEGER),1
                      FROM moderation_cases WHERE guild=? AND json_extract(payload,'$.moderator_id') IS NOT NULL
                ) SELECT actor,count(*),sum(cases)
                    FROM activity GROUP BY actor ORDER BY count(*) DESC,actor LIMIT 20""",
                (guild.id, int(time.time()), str(guild.id)),
            ).fetchall()

        return await self.store.read(query)

    async def submit_appeal(self, guild, user, text):
        config = self.config(guild).get("appeals", {})
        if not config.get("enabled"):
            raise UsageError("That server isn't taking appeals through Actualic.")
        self.private(guild, guild.get_channel(int(config["channel"])))
        if not guild.me.guild_permissions.ban_members:
            raise UsageError("Actualic can't check who is banned in that server, so it can't take your appeal.")
        try:
            await guild.fetch_ban(user)
        except discord.NotFound:
            raise UsageError("You do not have an active ban in that server.") from None
        text = message(text)
        records = await asyncio.to_thread(cases.read, self.root, guild.id, user.id)
        case = next(
            (row["case_id"] for row in reversed(records) if row.get("action") == "ban"),
            None,
        )

        def commit(db):
            db.execute(
                "DELETE FROM ops_records WHERE guild=? AND subject=? AND kind='appeal_open' AND expires<=?",
                (guild.id, user.id, int(time.time())),
            )
            if db.execute(
                "SELECT 1 FROM ops_records WHERE guild=? AND subject=? AND kind='appeal_open'",
                (guild.id, user.id),
            ).fetchone():
                raise UsageError("An appeal is already pending.")
            if db.execute(
                "SELECT 1 FROM ops_records WHERE guild=? AND subject=? AND kind='appeal_review' AND created>?",
                (guild.id, user.id, int(time.time()) - 86400),
            ).fetchone():
                raise UsageError("Wait 24 hours after your last review.")
            return event(
                db,
                guild.id,
                "appeal_open",
                user.id,
                user.id,
                {"text": text, "case": case},
                self.config(guild).get("retention", 90),
            )

        return await self.store.write(commit)

    async def appeal_status(self, guild, user_id):
        row = await self.store.read(
            lambda db: db.execute(
                """SELECT id,kind,value FROM ops_records WHERE guild=? AND subject=?
               AND kind IN ('appeal_open','appeal_review') AND expires>? ORDER BY id DESC LIMIT 1""",
                (guild.id, user_id, int(time.time())),
            ).fetchone()
        )
        if not row:
            return "No current appeal was found for your account."
        if row[1] == "appeal_open":
            return f"Appeal #{row[0]} is pending administrator review."
        import json

        details = json.loads(row[2])
        return f"Appeal #{details['appeal']} decision: {details['decision']}. An approved decision still requires administrator action on the ban."

    async def review(self, guild, actor, number, decision, reason):
        require(guild, actor, "appeals", self.config(guild))
        if (
            not self.enabled(guild, "appeals")
            or not has_permission(actor, "ban_members")
        ):
            raise UsageError("You need Ban Members to review appeals, and appeals have to be turned on.")
        if decision not in ("approve", "deny"):
            raise UsageError("Use approve or deny.")
        reason = message(reason)

        def commit(db):
            row = db.execute(
                "SELECT subject,value FROM ops_records WHERE guild=? AND id=? AND kind='appeal_open' AND expires>?",
                (guild.id, number, int(time.time())),
            ).fetchone()
            if not row:
                raise UsageError("No open appeal with that ID in this server.")
            import json

            details = json.loads(row[1])
            details.update(decision=decision, reason=reason, appeal=number)
            db.execute("DELETE FROM ops_records WHERE id=?", (number,))
            event(
                db,
                guild.id,
                "appeal_review",
                actor.id,
                row[0],
                details,
                self.config(guild).get("retention", 90),
            )

        await self.store.write(commit)

    async def purge(self, guild, actor, subject):
        require(guild, actor, "purge", self.config(guild))

        def commit(db):
            cursor = db.execute(
                "DELETE FROM ops_records WHERE guild=? AND (actor=? OR subject=?)",
                (guild.id, subject, subject),
            )
            event(
                db,
                guild.id,
                "audit",
                actor.id,
                None,
                {"setting": "record deletion", "count": cursor.rowcount},
                self.config(guild).get("retention", 90),
            )
            return cursor.rowcount

        return await self.store.write(commit)
