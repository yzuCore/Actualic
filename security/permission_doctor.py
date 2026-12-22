"""Permission scan, and fixes the member reviews and confirms first."""

import asyncio
import logging

import discord
from discord.ext import commands

from core import theme
from core.application_emojis import icon
from core.command_ui import OwnedView, PagesView, UsageError, card, clipped, embed_limits, field

# Permissions that let a member damage the server or take it over.
POWERFUL = (
    "administrator",
    "manage_guild",
    "manage_roles",
    "manage_channels",
    "manage_webhooks",
    "ban_members",
    "kick_members",
    "moderate_members",
)
# Channel overrides worth flagging when granted to someone without them server-wide.
CHANNEL_RISKS = ("manage_roles", "manage_webhooks", "manage_channels", "mention_everyone")
LABELS = {
    "administrator": "Administrator",
    "manage_guild": "Manage Server",
    "manage_roles": "Manage Roles",
    "manage_channels": "Manage Channels",
    "manage_webhooks": "Manage Webhooks",
    "ban_members": "Ban Members",
    "kick_members": "Kick Members",
    "moderate_members": "Timeout Members",
    "mention_everyone": "Mention @everyone",
}
CHANNEL_LABELS = dict(LABELS, manage_roles="Manage Permissions")
# Actualic needs these to quarantine, restore and read the audit log.
NEEDED = ("manage_roles", "manage_channels", "view_audit_log", "manage_webhooks")
LEVELS = ("high", "medium", "low")
LIST_LIMIT = 8
FIX_LIMIT = 25  # One select menu.
log = logging.getLogger(__name__)


def names(items, prefix="@"):
    items = list(items)
    shown = ", ".join(prefix + item for item in items[:LIST_LIMIT])
    return shown + (f" and {len(items) - LIST_LIMIT} more" if len(items) > LIST_LIMIT else "")


def granted(permissions, flags):
    return [flag for flag in flags if getattr(permissions, flag, False)]


def finding(level, title, detail, fix):
    return {"level": level, "title": title, "detail": detail, "fix": fix}


def channel_overrides(guild):
    """(channel, target, its server-wide permissions, override) for each role and member still in the server.

    Discord keeps overrides for people who left, as a bare ID with no permissions to compare against.
    """
    for channel in guild.channels:
        for target, overwrite in channel.overwrites.items():
            base = getattr(target, "guild_permissions", getattr(target, "permissions", None))
            if base is not None and not base.administrator:
                yield channel, target, base, overwrite


def scan(guild, protection=None):
    """Return the scan as plain data, shared by ?permissiondoctor and the dashboard."""
    found = []
    everyone = guild.default_role
    me = guild.me
    roles = [r for r in guild.roles if r != everyone]

    risky = granted(everyone.permissions, POWERFUL)
    if risky:
        found.append(finding(
            "high", "@everyone has powerful permissions",
            f"Every member can use {', '.join(LABELS[f] for f in risky)}.",
            "Server Settings → Roles → @everyone: turn these off and give them to a staff role."))
    if everyone.permissions.mention_everyone:
        found.append(finding(
            "medium", "Anyone can mention @everyone",
            "Every member can ping the whole server, which raiders and compromised accounts use for spam.",
            "Turn off Mention @everyone, @here and All Roles for @everyone."))

    admin_roles = [r for r in roles if r.permissions.administrator and not r.managed]
    admins = {m.id for r in admin_roles for m in r.members if not m.bot and m.id != guild.owner_id}
    if admin_roles:
        found.append(finding(
            "medium" if len(admins) > 5 else "low",
            f"{len(admins)} member{' has' if len(admins) == 1 else 's have'} Administrator",
            f"Through {names(r.name for r in admin_roles)}. Administrator skips every channel permission and "
            "can't be limited.",
            "Give staff roles only the permissions they use, such as Manage Messages or Timeout Members."))

    bots = [m for m in guild.members if m.bot and m.id != me.id and m.guild_permissions.administrator]
    if bots:
        found.append(finding(
            "medium", f"{len(bots)} other bot{' has' if len(bots) == 1 else 's have'} Administrator",
            f"{names(m.display_name for m in bots)}. If a bot's token leaks, whoever has it controls your server.",
            "Remove Administrator from bot roles and grant only what each bot's documentation asks for."))

    unused = [r for r in roles if not r.managed and not r.members and granted(r.permissions, POWERFUL)]
    if unused:
        found.append(finding(
            "low", "Powerful roles nobody has",
            f"{names(r.name for r in unused)}. Anyone given one later gets its permissions straight away.",
            "Delete these roles, or remove their powerful permissions."))

    above = [r for r in roles if not r.managed and r.position >= me.top_role.position and granted(r.permissions, POWERFUL)]
    if above:
        found.append(finding(
            "medium", "Powerful roles above Actualic",
            f"{names(r.name for r in above)}. Actualic can't quarantine members who have these roles.",
            "Server Settings → Roles: drag Actualic's role above them."))
    if not me.guild_permissions.administrator:
        missing = [f for f in NEEDED if not getattr(me.guild_permissions, f)]
        if missing:
            found.append(finding(
                "medium", "Actualic is missing permissions",
                f"Without {', '.join(CHANNEL_LABELS.get(f, f.replace('_', ' ').title()) for f in missing)}, "
                "anti-nuke and deletion recovery can't fully work.",
                "Give Actualic's role these permissions."))

    if protection is not None:
        cfg = protection.config(guild.id)
        if cfg.get("antinuke") == "off":
            found.append(finding(
                "medium", "Anti-nuke is off",
                "Nobody is stopped if they mass-delete channels or roles, or ban members in bulk.",
                "Turn it on with `protection antinuke on`, or from the Protection settings."))
        exempt_roles = [r for r in roles if r.id in protection.exemption_ids(guild.id, "roles", cfg)
                        and granted(r.permissions, POWERFUL)]
        if exempt_roles:
            found.append(finding(
                "medium", "Anti-nuke ignores powerful roles",
                f"{names(r.name for r in exempt_roles)}. Members with these can delete channels and roles without "
                "being quarantined, and deleted channels won't come back automatically.",
                "Remove the exemption, or keep it for as few people as possible. Chat backup's automatic restore "
                "still brings backed-up channels back."))

    overrides = {}
    for channel, target, base, overwrite in channel_overrides(guild):
        role = not hasattr(target, "guild_permissions")
        for flag, value in overwrite:
            if value is True and flag in CHANNEL_RISKS and not getattr(base, flag, False):
                key = ("@everyone" if target == everyone else "@" + target.name if role else target.display_name, flag)
                overrides.setdefault(key, []).append(channel.name)
    for (who, flag), channels in sorted(overrides.items(), key=lambda item: (item[0][0] != "@everyone", item[0])):
        public = who == "@everyone"
        level = ("high" if public and flag != "mention_everyone" else
                 "medium" if public or flag in ("manage_roles", "manage_webhooks") else "low")
        effect = {
            "manage_roles": "can change who sees and talks in",
            "manage_webhooks": "can create webhooks that post as anyone in",
            "manage_channels": "can edit or delete",
            "mention_everyone": "can ping everyone in",
        }[flag]
        found.append(finding(
            level, f"{who} has {CHANNEL_LABELS[flag]} in {len(channels)} channel{'s' if len(channels) != 1 else ''}",
            f"{who} {effect} {names(channels, '#')}.",
            f"Edit those channels' permissions and remove {CHANNEL_LABELS[flag]} for {who}."))

    if guild.mfa_level == discord.MFALevel.disabled:
        found.append(finding(
            "medium", "Two-factor isn't required for moderators",
            "A moderator whose password leaks can be used to ban members and delete channels.",
            "Server owner: Server Settings → Safety Setup → turn on Require 2FA for moderator actions."))
    if guild.verification_level in (discord.VerificationLevel.none, discord.VerificationLevel.low):
        found.append(finding(
            "low", "Low verification level",
            "Brand-new accounts can post straight away, which makes raids easier.",
            "Server Settings → Safety Setup: choose Medium or higher."))
    if guild.explicit_content_filter == discord.ContentFilter.disabled:
        found.append(finding(
            "low", "Explicit image filter is off",
            "Discord doesn't scan images posted by members.",
            "Server Settings → Safety Setup: filter content from all members."))

    found.sort(key=lambda item: LEVELS.index(item["level"]))
    return {
        "findings": found,
        "counts": {level: sum(f["level"] == level for f in found) for level in LEVELS},
        "checked": {"roles": len(roles), "channels": len(guild.channels)},
    }


def label_list(flags, labels=LABELS):
    return ", ".join(labels[f] for f in flags)


def has(permissions, flag):
    return permissions.administrator or getattr(permissions, flag, False)


def can_edit_role(guild, actor, role):
    """Why Actualic or the member can't edit this role's permissions, or None."""
    me = guild.me
    if not has(me.guild_permissions, "manage_roles"):
        return "Actualic needs Manage Roles."
    if role != guild.default_role and role.position >= me.top_role.position:
        return "The role is above Actualic's highest role."
    if actor.id != guild.owner_id and role != guild.default_role and role.position >= actor.top_role.position:
        return "The role is above your highest role."
    return None


def plan(guild, actor, protection=None):
    """Every change the doctor could make now, and the problems it can't fix itself."""
    everyone, me = guild.default_role, guild.me
    roles = [r for r in guild.roles if r != everyone]
    fixes, manual = [], []

    def add(fid, text, kind, reason=None, **data):
        fixes.append({"id": fid, "text": text, "kind": kind, "reason": reason, **data})

    flags = granted(everyone.permissions, POWERFUL + ("mention_everyone",))
    if flags:
        add("everyone", f"Remove {label_list(flags)} from @everyone", "role", can_edit_role(guild, actor, everyone),
            role=everyone.id, flags=flags)
    for role in roles:
        flags = granted(role.permissions, POWERFUL)
        if flags and not role.managed and not role.members:
            add(f"unused:{role.id}", f"Remove {label_list(flags)} from @{role.name}, which nobody has", "role",
                can_edit_role(guild, actor, role), role=role.id, flags=flags)

    if protection is not None:
        exempt = protection.exemption_ids(guild.id, "roles", protection.config(guild.id))
        for role in roles:
            if role.id in exempt and granted(role.permissions, POWERFUL):
                add(f"exempt:{role.id}", f"Stop anti-nuke ignoring @{role.name}", "exemption",
                    None if actor.id == guild.owner_id else "Only the server owner can change anti-nuke exemptions.",
                    role=role.id)

    overrides = {}
    for channel, target, base, overwrite in channel_overrides(guild):
        for flag, value in overwrite:
            if value is True and flag in CHANNEL_RISKS and not getattr(base, flag, False):
                overrides.setdefault((target, flag), []).append(channel)
    for (target, flag), channels in overrides.items():
        who = "@everyone" if target == everyone else "@" + target.name if not hasattr(target, "guild_permissions") \
            else target.display_name
        blocked = [c for c in channels if not (has(c.permissions_for(me), "manage_roles")
                                                and has(c.permissions_for(actor), "manage_roles"))]
        add(f"override:{target.id}:{flag}",
            f"Remove {CHANNEL_LABELS[flag]} for {who} in {names((c.name for c in channels), '#')}", "override",
            "Actualic or you can't manage permissions in "
            + names((c.name for c in blocked), "#") + "." if blocked else None,
            target=target.id, flag=flag, channels=[c.id for c in channels])

    server_reason = None if has(me.guild_permissions, "manage_guild") and has(actor.guild_permissions, "manage_guild") \
        else "Actualic and you both need Manage Server."
    if guild.verification_level in (discord.VerificationLevel.none, discord.VerificationLevel.low):
        add("verification", "Raise the verification level to Medium", "guild", server_reason,
            setting="verification_level", value="medium")
    if guild.explicit_content_filter == discord.ContentFilter.disabled:
        add("filter", "Turn on the explicit image filter for all members", "guild", server_reason,
            setting="explicit_content_filter", value="all_members")

    admin_roles = [r for r in roles if r.permissions.administrator and not r.managed]
    if admin_roles:
        manual.append(("Administrator on " + names(r.name for r in admin_roles),
                       "Only you know which permissions your staff need. Replace Administrator with those."))
    if any(m.bot and m.id != me.id and m.guild_permissions.administrator for m in guild.members):
        manual.append(("Other bots with Administrator",
                       "Removing it could break those bots. Check what each one needs first."))
    if any(not r.managed and r.position >= me.top_role.position and granted(r.permissions, POWERFUL) for r in roles):
        manual.append(("Powerful roles above Actualic", "Actualic can't move its own role. Drag it up in Server Settings → Roles."))
    if not me.guild_permissions.administrator and any(not getattr(me.guild_permissions, f) for f in NEEDED):
        manual.append(("Actualic's missing permissions", "Actualic can't give itself permissions."))
    if protection is not None and protection.config(guild.id).get("antinuke") == "off":
        manual.append(("Anti-nuke is off", "It needs an alert channel and a strength you choose. The owner can set "
                                            "an alert channel with protection alerts, then turn on protection antinuke."))
    if guild.mfa_level == discord.MFALevel.disabled:
        manual.append(("Two-factor for moderators", "Discord only lets the server owner change this."))
    return {"fixes": fixes[:FIX_LIMIT], "manual": manual}


async def apply(bot, guild, actor_id, chosen, protection=None):
    """Apply the chosen fixes after rechecking the member and the server. Shared by Discord and the dashboard."""
    try:
        actor = await guild.fetch_member(actor_id)
    except discord.HTTPException:
        raise UsageError("You're no longer in this server.") from None
    if not actor.guild_permissions.administrator:
        raise UsageError("You need Administrator to fix permissions.")
    changed, failed, gone = [], [], []
    reason = f"Permission doctor, confirmed by {actor} ({actor.id})"

    def admin():
        # The member cache follows role changes, so this sees a lost Administrator mid-apply.
        member = guild.get_member(actor_id) or actor
        return member if member.guild_permissions.administrator else None

    for fid in chosen:
        current = admin()
        if current is None:
            failed.append(("Remaining changes", "You no longer have Administrator, so Actualic stopped."))
            break
        # Re-plan before every change, so each write is justified by the server as it is now.
        fix = {f["id"]: f for f in plan(guild, current, protection)["fixes"]}.get(fid)
        if fix is None:
            gone.append(fid)
            continue
        if fix["reason"]:
            failed.append((fix["text"], fix["reason"]))
            continue
        try:
            if fix["kind"] == "role":
                role = guild.get_role(fix["role"])
                if role is None:
                    gone.append(fid)
                    continue
                permissions = discord.Permissions(role.permissions.value)
                permissions.update(**dict.fromkeys(fix["flags"], False))
                await role.edit(permissions=permissions, reason=reason)
            elif fix["kind"] == "override":
                target = guild.get_role(fix["target"]) or guild.get_member(fix["target"])
                done = 0
                for cid in fix["channels"]:
                    channel = guild.get_channel(cid)
                    current = admin()
                    if current is None:
                        break
                    if channel is None or target is None:
                        continue
                    overwrite = channel.overwrites_for(target)
                    # Skip a channel whose override staff changed since the plan, such as to a deliberate deny.
                    if (getattr(overwrite, fix["flag"]) is not True
                            or not has(channel.permissions_for(guild.me), "manage_roles")
                            or not has(channel.permissions_for(current), "manage_roles")):
                        continue
                    setattr(overwrite, fix["flag"], None)
                    await channel.set_permissions(target, overwrite=None if overwrite.is_empty() else overwrite,
                                                  reason=reason)
                    done += 1
                if current is None:
                    failed.append((fix["text"], f"Applied to {done} channel{'s' * (done != 1)}, then you no longer "
                                                "had Administrator, so Actualic stopped.") if done
                                  else ("Remaining changes", "You no longer have Administrator, so Actualic stopped."))
                    break
                if not done:
                    gone.append(fid)
                    continue
            elif fix["kind"] == "guild":
                value = getattr(discord.VerificationLevel if fix["setting"] == "verification_level"
                                else discord.ContentFilter, fix["value"])
                await guild.edit(**{fix["setting"]: value}, reason=reason)
            elif fix["kind"] == "exemption":
                role = guild.get_role(fix["role"])
                if role is None:
                    gone.append(fid)
                    continue
                await protection.change_exemption(guild, current, "remove", role)
            changed.append(fix["text"])
        except discord.Forbidden:
            failed.append((fix["text"], "Discord refused: Actualic lacks the permission or role position."))
        except discord.HTTPException:
            failed.append((fix["text"], "Discord didn't accept the change. Try again later."))
        except (UsageError, commands.CheckFailure) as error:
            failed.append((fix["text"], str(error)))
        await asyncio.sleep(0)
    ops = getattr(bot.get_cog("StaffOperations"), "ops", None) if hasattr(bot, "get_cog") else None
    if ops is not None and changed:
        # actor_id, not the current member: losing Administrator mid-apply must not lose the audit of what changed.
        await ops.optional_record(guild, "audit", actor=actor_id,
                                  details={"setting": "permission doctor", "after": changed[:25]})
    return {"changed": changed, "failed": failed, "gone": len(gone)}


def preview_embed(planned):
    ready = [f for f in planned["fixes"] if not f["reason"]]
    blocked = [f for f in planned["fixes"] if f["reason"]]
    embed = card(
        "Review permission fixes",
        f"`{len(ready)}` available · Choose the fixes you want, then select **Apply**."
        if ready else "Any remaining fixes need a manual change.",
        colour=theme.WARNING if ready else theme.PRIMARY,
    )
    if ready:
        field(embed, "Will change", clipped("\n".join("• " + discord.utils.escape_markdown(f["text"]) for f in ready), 1024),
              inline=False)
    cant = [(f["text"], f["reason"]) for f in blocked] + planned["manual"]
    if cant:
        field(embed, "Can't change", clipped("\n".join(
            f"• {discord.utils.escape_markdown(a)}: {discord.utils.escape_markdown(b)}" for a, b in cant), 1024),
            inline=False)
    return embed


def summary_embed(result):
    counts = [f"`{len(result['changed'])}` changed"]
    if result["failed"]:
        counts.append(f"`{len(result['failed'])}` need attention")
    embed = card("Permission fixes", " · ".join(counts),
                 colour=theme.WARNING if result["failed"] else theme.SUCCESS)
    if result["changed"]:
        field(embed, "Changed", clipped("\n".join("• " + discord.utils.escape_markdown(t) for t in result["changed"]), 1024),
              inline=False)
    if result["failed"]:
        field(embed, "Couldn't change", clipped("\n".join(
            f"• {discord.utils.escape_markdown(a)}: {discord.utils.escape_markdown(b)}" for a, b in result["failed"]), 1024),
            inline=False)
    if result["gone"]:
        field(embed, "Already fixed", f"{result['gone']} problem(s) had already gone when you confirmed.", inline=False)
    return embed


class FixView(OwnedView):
    def __init__(self, ctx, guild, planned, protection):
        super().__init__(ctx)
        self.guild, self.protection = guild, protection
        ready = [f for f in planned["fixes"] if not f["reason"]]
        if not ready:
            self.remove_item(self.apply_button)
            return
        self.choice = discord.ui.Select(
            placeholder="Changes to make", min_values=1, max_values=len(ready),
            options=[discord.SelectOption(label=clipped(f["text"], 100), value=f["id"], default=True) for f in ready])
        self.choice.callback = self.choose
        self.add_item(self.choice)
        self.chosen = [f["id"] for f in ready]

    async def choose(self, interaction):
        self.chosen = list(self.choice.values)
        for option in self.choice.options:
            option.default = option.value in self.chosen
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="Apply", style=discord.ButtonStyle.danger)
    async def apply_button(self, interaction, button):
        for item in self.children:
            item.disabled = True
        await interaction.response.edit_message(view=self)
        try:
            result = await apply(self.ctx.bot, self.guild, interaction.user.id, self.chosen, self.protection)
        except UsageError as error:
            await interaction.followup.send(str(error))
            return
        self.stop()
        await interaction.followup.send(embed=summary_embed(result))

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content="Nothing was changed.", embed=None, view=None)


class ReportView(PagesView):
    def __init__(self, ctx, pages, guild, protection):
        super().__init__(ctx, pages)
        self.guild, self.protection = guild, protection

    async def edit_page(self, interaction):
        # Address the existing DM directly instead of using a response to update its embed.
        await interaction.response.defer()
        await interaction.message.edit(
            embed=embed_limits(self.embed()),
            view=self,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    @discord.ui.button(label="Fix problems", style=discord.ButtonStyle.primary)
    async def fix(self, interaction, button):
        member = self.guild.get_member(interaction.user.id)
        if member is None or not member.guild_permissions.administrator:
            await interaction.response.send_message("You need Administrator to fix permissions.")
            return
        planned = plan(self.guild, member, self.protection)
        view = FixView(self.ctx, self.guild, planned, self.protection)
        await interaction.response.send_message(embed=preview_embed(planned), view=view)
        view.message = await interaction.original_response()


def pages(result, guild_name, prefix):
    marks = {
        "high": icon("reply_error"), "medium": icon("mod_warn"), "low": icon("reply_info"),
    }
    counts, findings = result["counts"], result["findings"]
    if not findings:
        summary = f"{icon('reply_success', '')} No problems found.".strip()
        colour = theme.SUCCESS
    else:
        summary = f"`{counts['high']}` high · `{counts['medium']}` medium · `{counts['low']}` low"
        colour = theme.CRITICAL if counts["high"] else theme.WARNING if counts["medium"] else theme.PRIMARY
    scanned = f"Scanned {result['checked']['roles']:,} roles and {result['checked']['channels']:,} channels."
    if findings:
        scanned += " Use **Fix problems** to preview available changes."
    out = []
    for start in range(0, max(len(findings), 1), 5):
        embed = card("Permission Doctor", f"**{clipped(guild_name, 100)}**\n{summary}\n-# {scanned}", colour=colour)
        embed.timestamp = None
        embed.remove_footer()
        for item in findings[start:start + 5]:
            value = (f"{discord.utils.escape_markdown(item['detail'])}\n"
                     f"-# Fix · {discord.utils.escape_markdown(item['fix'])}")
            level = item["level"]
            heading = f"{level.title()} · {item['title']}"
            if marks[level]:
                heading = f"{marks[level]} {heading}"
            field(embed, heading, value, inline=False)
        out.append(embed)
    return out


class PermissionDoctor(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command(name="permissiondoctor", aliases=["permdoctor", "permscan"])
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(1, 30, commands.BucketType.guild)
    async def permissiondoctor(self, ctx):
        """Scan roles, channels and safety settings for risky permissions. The report is sent by DM."""
        protection = getattr(self.bot, "protection", None)
        result = scan(ctx.guild, protection)
        embeds = pages(result, ctx.guild.name, ctx.clean_prefix)
        view = ReportView(ctx, embeds, ctx.guild, protection)
        view.fix.disabled = not result["findings"]
        try:
            view.message = await ctx.author.send(embed=view.embed(), view=view,
                                                 allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            raise UsageError("Turn on DMs from this server to get the permission report.") from None
        await ctx.send("📬 Sent the permission report by DM.")
