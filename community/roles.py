"""Reusable cosmetic role checks for XP and self-service panels."""


def restricted_roles(guild, svc):
    """Roles Actualic must never hand out as a cosmetic reward."""
    protection = svc.bot.protection
    cfg = protection.config(guild.id)
    restricted = protection.exemption_ids(guild.id, "roles") | set(cfg["staff_roles"])
    restricted.add(
        protection.quarantine.state.data.get(str(guild.id), {}).get("role_id")
    )
    restricted.update(
        panel.get("staff") for panel in svc.config(guild.id).get("panels", {}).values()
    )
    restricted.update(
        ticket.get("staff")
        for ticket in svc.config(guild.id).get("tickets", {}).values()
    )
    access = getattr(svc.bot, "fake_permissions", None)
    if access:
        restricted |= access.role_ids(guild.id)
    ops = getattr(svc.bot, "staff_ops", None)
    if ops:
        settings = ops.config(guild)
        restricted.update(map(int, settings.get("delegation", {}).get("grants", {})))
        verification = settings.get("verification", {})
        restricted.update(int(verification[key]) for key in ("role", "unverified") if verification.get(key))
    restricted.update(svc.config(guild.id).get("music_dj_roles", []))
    return restricted


def role_problems(guild, role, svc):
    """Explain, in fix-it terms, why Actualic cannot grant this role. Empty means safe."""
    if not role:
        return ["This role no longer exists. Choose another role."]
    # Same order as the original check: restricted roles are refused first.
    if role.id in restricted_roles(guild, svc):
        return ["This role is used for staff, protection exemptions, quarantine, verification, tickets or DJ access. Choose a cosmetic role."]
    if role.guild.id != guild.id:
        return ["Choose a role from this server."]
    if role == guild.default_role:
        return ["@everyone can't be a reward. Choose another role."]
    if role.managed:
        return ["A bot or integration manages this role. Choose a role you created."]
    problems = []
    me = guild.me
    if not me.guild_permissions.manage_roles:
        problems.append("Give Actualic the Manage Roles permission.")
    if not role < me.top_role:
        problems.append("In Server Settings → Roles, drag Actualic's role above this role.")
    if role.permissions.value:
        granted = [name.replace("_", " ").title() for name, value in role.permissions if value]
        shown = ", ".join(granted[:4]) + (f" and {len(granted) - 4} more" if len(granted) > 4 else "")
        problems.append(f"Turn off this role's permissions ({shown}). Rewards must be cosmetic.")
    overrides = [ch for ch in guild.channels if ch.overwrites_for(role).pair()[0].value]
    if overrides:
        names = ", ".join("#" + ch.name for ch in overrides[:3]) + (" and others" if len(overrides) > 3 else "")
        problems.append(f"Remove the channel overrides that grant this role permissions in {names}.")
    return problems


def safe_role(guild, role, svc):
    return bool(role) and not role_problems(guild, role, svc)
