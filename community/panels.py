"""Persistent ticket and self-service role controls, bound to published message IDs."""

import asyncio
import io
import re
from weakref import WeakValueDictionary
import discord
from discord.ext import commands
from community.settings import owner
from core import application_emojis as icons, theme
from core.command_input import CategoryReference, MemberReference, RoleReference
from community.roles import safe_role
from core.command_ui import UsageError, card, safe
from core.permissions import has_permission


def ticket_visibility(
    guild, overwrites, record, action, quarantined, restore_member=None
):
    """Keep all non-visibility permissions and restore only suspended grants."""
    result = {
        target: discord.PermissionOverwrite.from_pair(*overwrite.pair())
        for target, overwrite in overwrites.items()
    }
    everyone = result.get(guild.default_role, discord.PermissionOverwrite())
    if everyone.view_channel is not False:
        raise UsageError(
            "Everyone can see this ticket. Turn off **View Channel** for @everyone here first, then try again."
        )
    staff = guild.get_role(record["staff"])
    if staff is None or staff == guild.default_role:
        raise UsageError("Actualic can't find this ticket's staff role. It may have been deleted.")
    for target, overwrite in result.items():
        if target in (guild.default_role, staff, guild.me):
            continue
        if action == "close" and overwrite.view_channel is True:
            overwrite.view_channel = False
        elif (
            action == "reopen"
            and restore_member is not None
            and target.id == restore_member.id
            and str(target.id) in record.get("suspended_view", [])
            and overwrite.view_channel is False
            and not quarantined(target)
        ):
            overwrite.view_channel = True
    if action == "reopen" and restore_member is not None:
        if restore_member.guild.id != guild.id or quarantined(restore_member):
            raise UsageError("That member has left the server or is in quarantine.")
        if (
            "suspended_view" not in record
            and restore_member.id == record["user"]
            and restore_member not in result
        ):
            result[restore_member] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
        if (
            restore_member not in result
            or result[restore_member].view_channel is not True
        ):
            raise UsageError(
                "That member didn't have access to this ticket before it closed. Check the channel's permissions first."
            )
    return result


def restore_ticket_access(guild, overwrites, record, members, quarantined):
    """Validate the entire reviewed batch before returning any grants."""
    suspended = set(record.get("suspended_view", ()))
    selected = {str(member.id): member for member in members}
    if not 1 <= len(selected) <= 10:
        raise UsageError("Choose 1 to 10 members who had access to this ticket before it closed.")
    if not selected.keys() <= suspended or any(
        member.bot for member in selected.values()
    ):
        raise UsageError(
            "One of those members didn't have access to this ticket before it closed. Check the channel's permissions first."
        )
    for member in selected.values():
        overwrites = ticket_visibility(
            guild, overwrites, record, "reopen", quarantined, restore_member=member
        )
    return overwrites, sorted(suspended - selected.keys())


class RoleSelect(discord.ui.Select):
    def __init__(self, roles):
        super().__init__(
            custom_id="actualic:roles:select",
            placeholder="Toggle a role",
            options=[
                discord.SelectOption(label=r.name[:100], value=str(r.id)) for r in roles
            ],
        )

    async def callback(self, interaction):
        await self.view.role(interaction, int(self.values[0]))


def role_locks(service):
    if not hasattr(service, "role_locks"):
        service.role_locks = WeakValueDictionary()
    return service.role_locks


TICKET_TYPES = (2, 10)  # how many types a panel can offer
TYPE_LENGTH = 40


def ticket_slug(choice):
    """A channel-name prefix for a ticket type: "Bug report" -> "bug-report"."""
    slug = re.sub(r"[^a-z0-9]+", "-", (choice or "").casefold()).strip("-")[:24].strip("-")
    return slug or "ticket"


def parse_ticket_types(text):
    chosen = list(dict.fromkeys(item.strip()[:TYPE_LENGTH] for item in text.split(",") if item.strip()))
    low, high = TICKET_TYPES
    if not low <= len(chosen) <= high:
        raise UsageError(f"List between {low} and {high} ticket types, separated by commas.")
    if len({ticket_slug(item) for item in chosen}) != len(chosen):
        raise UsageError("Give each ticket type a clearly different name.")
    return chosen


def ticket_welcome(member, choice, prefix="?"):
    heading = f"{choice} ticket" if choice else "Support ticket"
    embed = card(
        icons.prefix("ticket_open", safe(heading, 80), limit=256),
        f"{member.mention}, tell us what you need help with. Staff will reply here.",
        colour=theme.COMMUNITY,
    )
    embed.add_field(
        name="Staff controls",
        value=f"`{prefix}ticket claim` to take it · `{prefix}ticket transfer @Staff` to hand it over\n"
              f"`{prefix}ticket close` when it’s resolved · `{prefix}ticket transcript` to save a copy",
        inline=False,
    )
    return embed


class Panel(discord.ui.View):
    def __init__(self, service, kind, roles=(), types=()):
        super().__init__(timeout=None)
        self.service, self.kind = service, kind
        if kind == "dropdown":
            self.add_item(RoleSelect(roles))
        elif kind == "button":
            for r in roles:
                button = discord.ui.Button(
                    label=r.name[:80], custom_id=f"actualic:role:{r.id}"
                )

                async def click(interaction, rid=r.id):
                    await self.role(interaction, rid)

                button.callback = click
                self.add_item(button)
        elif kind == "ticket" and types:
            menu = discord.ui.Select(
                custom_id="actualic:ticket:type",
                placeholder="What do you need help with?",
                options=[discord.SelectOption(label=item[:100], value=item[:100]) for item in types],
            )

            async def chosen(interaction):
                await self.open_ticket(interaction, menu.values[0])

            menu.callback = chosen
            self.add_item(menu)
        elif kind == "ticket":
            button = discord.ui.Button(
                label="Open ticket", custom_id="actualic:ticket:open"
            )
            button.callback = self.open_ticket
            self.add_item(button)

    def record(self, interaction):
        if not interaction.guild or not interaction.message:
            return {}
        return (
            self.service.config(interaction.guild.id)
            .get("panels", {})
            .get(str(interaction.message.id), {})
        )

    async def role(self, interaction, rid):
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = interaction.guild
        if guild is None:
            await interaction.followup.send("That role was deleted, or it can't be given out any more.", ephemeral=True)
            return
        locks = role_locks(self.service)
        async with locks.setdefault(
            (guild.id, interaction.user.id, rid), asyncio.Lock()
        ):
            try:
                member = await guild.fetch_member(interaction.user.id)
                cfg = self.record(interaction)
                role = guild.get_role(rid)
                if (
                    cfg.get("kind") != self.kind
                    or rid not in cfg.get("roles", [])
                    or not self.service.enabled(guild.id, "reactionroles")
                    or not safe_role(guild, role, self.service)
                ):
                    reply = "That role was deleted, or it can't be given out any more."
                elif self.service.bot.protection.quarantine.active(guild.id, member.id):
                    reply = "Roles are unavailable during quarantine."
                else:
                    operation = (
                        member.remove_roles
                        if role in member.roles
                        else member.add_roles
                    )
                    await operation(role, reason="Member role panel")
                    reply = "Role updated."
            except discord.HTTPException:
                reply = (
                    "Could not update the role. Check Actualic’s role and permissions."
                )
        await interaction.followup.send(reply, ephemeral=True)

    async def open_ticket(self, interaction, choice=None):
        cfg = self.record(interaction)
        guild = interaction.guild
        if cfg.get("kind") != "ticket" or not self.service.enabled(guild.id, "tickets"):
            await interaction.response.send_message(
                "Tickets are turned off in this server. An administrator can turn them on with `?modules tickets on`.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        async with self.service.ticket_locks.setdefault(guild.id, asyncio.Lock()):
            cfg = self.record(interaction)
            if (
                cfg.get("kind") != "ticket"
                or not self.service.enabled(guild.id, "tickets")
                or self.service.bot.protection.quarantine.active(
                    guild.id, interaction.user.id
                )
            ):
                await interaction.followup.send(
                    "Tickets can't be opened from this panel any more. Ask staff to post a new one.", ephemeral=True
                )
                return
            category = guild.get_channel(cfg["category"])
            staff = guild.get_role(cfg["staff"])
            if (
                not isinstance(category, discord.CategoryChannel)
                or not staff
                or staff == guild.default_role
            ):
                await interaction.followup.send(
                    "Ticket setup needs a staff review.", ephemeral=True
                )
                return
            # The panel's types may have changed since this menu was drawn.
            offered = cfg.get("types") or []
            if (choice is None) != (not offered) or (choice is not None and choice not in offered):
                await interaction.followup.send(
                    "This panel changed. Choose again from the panel.", ephemeral=True
                )
                return
            tickets = dict(self.service.config(guild.id).get("tickets", {}))
            for cid, record in tickets.items():
                if (
                    record["user"] == interaction.user.id
                    and not record["closed"]
                    and guild.get_channel(int(cid))
                ):
                    await interaction.followup.send(
                        f"Your ticket: <#{cid}>", ephemeral=True
                    )
                    return
            access = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
            try:
                room = await guild.create_text_channel(
                    f"{ticket_slug(choice)}-{interaction.user.id}",
                    category=category,
                    reason="Member opened support ticket",
                    overwrites={
                        guild.default_role: discord.PermissionOverwrite(view_channel=False),
                        staff: access,
                        guild.me: access,
                        interaction.user: access,
                    },
                )
            except discord.Forbidden:
                await interaction.edit_original_response(content="Actualic couldn’t create a ticket here. Ask staff to check that Actualic has "
                    "**Manage Channels** in the ticket category.")
                return
            except discord.HTTPException:
                await interaction.edit_original_response(content="Discord couldn’t create your ticket. Try again in a moment.")
                return
            tickets[str(room.id)] = dict(
                user=interaction.user.id, staff=staff.id, closed=False, claimed=None
            )
            if choice is not None:
                tickets[str(room.id)]["type"] = choice
            try:
                save = asyncio.create_task(
                    self.service.change_entries(
                        guild.id,
                        "tickets",
                        set_values={str(room.id): tickets[str(room.id)]},
                    )
                )
                try:
                    await asyncio.shield(save)
                except asyncio.CancelledError:
                    await save
                    raise
            except OSError:
                try:
                    await room.delete(reason="Ticket record could not be saved")
                except discord.NotFound:
                    pass
                except discord.HTTPException:
                    await interaction.followup.send(
                        f"Ticket storage failed and the private channel {room.mention} could not be removed. Ask staff to review it.",
                        ephemeral=True,
                    )
                    return
                await interaction.followup.send(
                    "Tickets aren't working right now. Try again in a few minutes.",
                    ephemeral=True,
                )
                return
            await room.send(
                embed=ticket_welcome(
                    interaction.user, choice, self.service.config(guild.id).get("prefix") or "?"
                ),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await interaction.followup.send(
                f"Your ticket: {room.mention}", ephemeral=True
            )


def add_restoring(bot, svc):
    """Bring saved panels back after a restart."""
    async def restore_guild(guild):
        for mid, cfg in svc.config(guild.id).get("panels", {}).items():
            roles = [
                role for rid in cfg.get("roles", []) if (role := guild.get_role(rid))
            ]
            if cfg["kind"] == "ticket" or (
                roles and cfg["kind"] in ("button", "dropdown")
            ):
                bot.add_view(Panel(svc, cfg["kind"], roles, cfg.get("types", ())), message_id=int(mid))

    async def restore():
        for guild in bot.guilds:
            await restore_guild(guild)

    bot.add_listener(restore, "on_ready")
    bot.add_listener(restore_guild, "on_guild_available")


async def publish_ticket_panel(svc, guild_id, send, category, staff, text):
    """Post a ticket panel with `send` and save it, so its button works."""
    embed = card(icons.prefix("ticket_open", "Open a support ticket"), text, colour=theme.COMMUNITY)
    embed.add_field(name="What happens next", value="**Open ticket** creates a private channel for you and the support team.", inline=False)
    embed.remove_footer()
    embed.timestamp = None
    msg = await send(embed=embed, view=Panel(svc, "ticket"))
    await svc.change_entries(guild_id, "panels", set_values={
        str(msg.id): dict(kind="ticket", category=category.id, staff=staff.id)})


def add_tickets(bot, svc, persist):
    """Ticket panels, ticket types and the commands used inside a ticket."""
    @bot.command(
        help="Publish a ticket panel here: ?ticketpanel CATEGORY STAFF_ROLE Your panel text"
    )
    @commands.check(owner)
    async def ticketpanel(
        ctx, category: CategoryReference, staff: RoleReference, *, text: str
    ):
        if (
            category.guild != ctx.guild
            or staff.guild != ctx.guild
            or staff == ctx.guild.default_role
        ):
            raise UsageError("Choose a category in this server, and a role that only your staff have.")
        await publish_ticket_panel(svc, ctx.guild.id, ctx.send, category, staff, text)

    @bot.command(
        help="Offer ticket types on a panel in this channel: ?tickettypes PANEL_MESSAGE_ID Support, Bug report, Partnership. Use off for one button again."
    )
    @commands.check(owner)
    async def tickettypes(ctx, panel_id: int, *, types: str):
        cfg = svc.config(ctx.guild.id).get("panels", {}).get(str(panel_id))
        if not cfg or cfg.get("kind") != "ticket":
            raise UsageError("Use the message ID of a ticket panel in this server.")
        chosen = [] if types.strip().casefold() == "off" else parse_ticket_types(types)
        try:
            message = await ctx.channel.fetch_message(panel_id)
        except discord.NotFound:
            raise UsageError("Run this in the channel that has the panel.") from None
        updated = {key: value for key, value in cfg.items() if key != "types"}
        if chosen:
            updated["types"] = chosen
        view = Panel(svc, "ticket", types=chosen)
        await message.edit(view=view)
        await persist(ctx.guild.id, panel_id, updated)
        bot.add_view(view, message_id=panel_id)
        heading = "Ticket types updated" if chosen else "Ticket types removed"
        embed = card(icons.prefix("ticket_open", heading, limit=256),
                     "Members now choose a type from the panel's menu." if chosen
                     else "The panel has a single Open ticket button again.",
                     colour=theme.SUCCESS)
        if chosen:
            embed.add_field(name="Types", value="\n".join(f"• {safe(item, 40)}" for item in chosen), inline=False)
            embed.add_field(name="Channels", value=f"Named like `{ticket_slug(chosen[0])}-<member ID>`", inline=False)
        await ctx.send(embed=embed)

    @bot.command(
        help="Inside a ticket: claim, unclaim, transfer @Staff, reopen [@Member], access [@Member ...] (administrators), close or transcript."
    )
    @commands.guild_only()
    @commands.cooldown(4, 15, commands.BucketType.member)
    async def ticket(
        ctx, action: str, assignee: MemberReference = None, *members: MemberReference
    ):
        action = action.casefold()
        async with svc.ticket_locks.setdefault(ctx.guild.id, asyncio.Lock()):
            tickets = dict(svc.config(ctx.guild.id).get("tickets", {}))
            key = str(ctx.channel.id)
            if key not in tickets or not svc.enabled(ctx.guild.id, "tickets"):
                raise UsageError("This only works inside a ticket. Open one, then run it there.")
            record = dict(tickets[key])
            staff = (
                has_permission(ctx.author, "administrator")
                or ctx.guild.get_role(record["staff"]) in ctx.author.roles
            )
            if not staff:
                raise commands.CheckFailure()
            if action == "transcript":
                if not ctx.channel.permissions_for(ctx.author).read_message_history:
                    raise commands.MissingPermissions(["read_message_history"])
                lines = [
                    f"{m.created_at.isoformat()} {m.author.id}: {m.clean_content}"
                    async for m in ctx.channel.history(limit=1000)
                ]
                member = ctx.guild.get_member(ctx.author.id)
                if (
                    member is None
                    or not svc.enabled(ctx.guild.id, "tickets")
                    or not (
                        has_permission(member, "administrator")
                        or ctx.guild.get_role(record["staff"]) in member.roles
                    )
                ):
                    raise commands.CheckFailure()
                perms = ctx.channel.permissions_for(member)
                if not perms.view_channel or not perms.read_message_history:
                    raise commands.MissingPermissions(["read_message_history"])
                await ctx.author.send(
                    file=discord.File(
                        io.BytesIO("\n".join(reversed(lines)).encode()),
                        filename=f"ticket-{key}.txt",
                    )
                )
                return
            if record["closed"] and action != "reopen":
                raise UsageError(
                    "This ticket is closed. Use ticket reopen to restore access."
                )
            if (
                assignee is not None and action not in ("transfer", "reopen", "access")
            ) or (members and action != "access"):
                raise UsageError(
                    "Name a member only with `transfer`, `reopen` or `access`. Only `access` takes more than one."
                )
            original_overwrites = None
            if action == "claim":
                if record["claimed"] and record["claimed"] != ctx.author.id:
                    raise UsageError("Another staff member claimed this ticket.")
                record["claimed"] = ctx.author.id
            elif action == "unclaim":
                if (
                    record["claimed"] != ctx.author.id
                    and not has_permission(ctx.author, "administrator")
                ):
                    raise UsageError(
                        "Only the person handling this ticket, or an administrator, can give it up."
                    )
                record["claimed"] = None
            elif action == "transfer":
                if (
                    record["claimed"] != ctx.author.id
                    and not has_permission(ctx.author, "administrator")
                ):
                    raise UsageError(
                        "Only the person handling this ticket, or an administrator, can pass it on."
                    )
                if (
                    assignee is None
                    or assignee.bot
                    or assignee.guild.id != ctx.guild.id
                    or not (
                        has_permission(assignee, "administrator")
                        or ctx.guild.get_role(record["staff"]) in assignee.roles
                    )
                    or bot.protection.quarantine.active(ctx.guild.id, assignee.id)
                    or not ctx.channel.permissions_for(assignee).view_channel
                ):
                    raise UsageError(
                        "Choose an active staff member who can view this ticket."
                    )
                record["claimed"] = assignee.id
            elif action in ("close", "reopen", "access"):
                if action == "reopen" and not record["closed"]:
                    raise UsageError("This ticket is already open.")
                if action == "access":
                    if not has_permission(ctx.author, "administrator"):
                        raise commands.MissingPermissions(["administrator"])
                    channel = await ctx.guild.fetch_channel(ctx.channel.id)
                else:
                    channel = ctx.channel
                original_overwrites = channel.overwrites

                def quarantined(target):
                    return bot.protection.quarantine.active(ctx.guild.id, target.id)

                if action == "access":
                    actor = ctx.guild.get_member(ctx.author.id)
                    if actor is None or not has_permission(actor, "administrator"):
                        raise commands.MissingPermissions(["administrator"])
                    if not svc.enabled(ctx.guild.id, "tickets"):
                        raise UsageError("Tickets are turned off in this server. An administrator can turn them on with `?modules tickets on`.")
                    if assignee is None:
                        suspended = set(record.get("suspended_view", ()))
                        review = [
                            f"**{safe(target.display_name, 48)}** · `{target.id}`"
                            for uid in sorted(suspended)
                            if (target := ctx.guild.get_member(int(uid))) is not None
                            and not target.bot
                            and not quarantined(target)
                            and (overwrite := original_overwrites.get(target))
                            is not None
                            and overwrite.view_channel is False
                        ]
                        details = (
                            "\n".join(review[:18]) or "No eligible suspended members."
                        )
                        if len(review) > 18:
                            details += f"\n… and {len(review) - 18} more. Review channel permissions."
                        embed = card("Review ticket access", details)
                        embed.add_field(
                            name="Restore reviewed members",
                            value=f"`{ctx.clean_prefix}ticket access @Member1 @Member2` in {ctx.channel.mention}",
                            inline=False,
                        )
                        try:
                            await actor.send(
                                embed=embed,
                                allowed_mentions=discord.AllowedMentions.none(),
                            )
                        except discord.Forbidden:
                            raise UsageError(
                                "Actualic couldn't DM you. Allow DMs from this server, then try again."
                            ) from None
                        await ctx.send("I sent the private access review by DM.")
                        return
                    selected = (assignee, *members) if assignee else ()
                    selected = tuple(
                        ctx.guild.get_member(member.id) for member in selected
                    )
                    if any(member is None for member in selected):
                        raise UsageError(
                            "A selected member is no longer in this server."
                        )
                    overwrites, record["suspended_view"] = restore_ticket_access(
                        ctx.guild, original_overwrites, record, selected, quarantined
                    )
                else:
                    overwrites = ticket_visibility(
                        ctx.guild,
                        original_overwrites,
                        record,
                        action,
                        quarantined,
                        restore_member=assignee,
                    )
                if action == "close":
                    suspended = set(record.get("suspended_view", []))
                    suspended.update(
                        str(target.id)
                        for target, value in original_overwrites.items()
                        if value.view_channel is True
                        and overwrites[target].view_channel is False
                    )
                    record["suspended_view"] = sorted(suspended)
                    # Keep the restoration snapshot even if Discord or the final save fails.
                    await svc.change_entries(
                        ctx.guild.id, "tickets", set_values={key: dict(record)}
                    )
                await channel.edit(
                    overwrites=overwrites,
                    reason=f"Ticket {action} by staff ({ctx.author.id})",
                )
                record["closed"] = action == "close"
                if action == "reopen" and assignee and "suspended_view" in record:
                    record["suspended_view"] = [
                        uid
                        for uid in record["suspended_view"]
                        if uid != str(assignee.id)
                    ]
            else:
                raise UsageError(
                    "Choose claim, unclaim, transfer, reopen, access, close or transcript."
                )
            try:
                await svc.change_entries(
                    ctx.guild.id, "tickets", set_values={key: record}
                )
            except OSError:
                if original_overwrites is not None and action in ("reopen", "access"):
                    try:
                        await channel.edit(
                            overwrites=original_overwrites,
                            reason="Restore private ticket permissions after storage failure",
                        )
                    except discord.HTTPException:
                        raise UsageError(
                            "The ticket couldn't be saved, and its permissions may have changed. Ask an administrator to check who can see this channel."
                        ) from None
                # A failed close stays staff-only. Retrying close can save the current state.
                raise UsageError(
                    "The ticket couldn't be saved. Try again in a minute."
                ) from None
            labels = {
                "claim": "Ticket claimed",
                "close": "Ticket closed",
                "unclaim": "Ticket unclaimed",
                "transfer": "Ticket transferred",
                "reopen": "Ticket reopened",
                "access": "Ticket access restored",
            }
            detail = (
                f"Assigned to <@{record['claimed']}>."
                if action in ("claim", "transfer")
                else (
                    "Staff retain access to the channel and transcript."
                    if action == "close"
                    else (
                        (
                            "Restored access for the explicitly selected member."
                            if assignee
                            else "Reopened for staff. Suspended member access stays denied."
                        )
                        if action == "reopen"
                        else (
                            "Reviewed members can now view this ticket."
                            if action == "access"
                            else "No staff member is assigned."
                        )
                    )
                )
            )
            await ctx.send(embed=card(labels[action], detail, ctx=ctx))


def add_role_panels(bot, svc, persist):
    """Role panels, with buttons or reactions."""
    @bot.command(
        help="Publish cosmetic role controls: ?rolepanel button|dropdown @Role [@Role ...], or ?rolepanel reaction EMOJI @Role"
    )
    @commands.check(owner)
    async def rolepanel(ctx, kind: str, *items: str):
        kind = kind.casefold()
        emoji = items[0] if items and kind == "reaction" else None
        tokens = items[1:] if emoji else items
        if (
            kind not in ("button", "dropdown", "reaction")
            or not 1 <= len(tokens) <= 5
            or (kind == "reaction" and len(tokens) != 1)
        ):
            raise UsageError(
                "Start with `button` or `dropdown` and up to 5 roles, or `reaction` with one emoji and one role."
            )
        converter = RoleReference()
        roles = [await converter.convert(ctx, t) for t in tokens]
        if len(set(roles)) != len(roles) or not all(
            safe_role(ctx.guild, r, svc) for r in roles
        ):
            raise UsageError(
                "Choose different roles that are below Actualic's role and don't give any permissions."
            )
        payload = {} if emoji else {"view": Panel(svc, kind, roles)}
        guide = {
            "button": "Use a button to add or remove its role.",
            "dropdown": "Choose a role from the menu to add or remove it.",
            "reaction": f"React with {emoji} to add the role. Remove your reaction to remove it.",
        }
        embed = card(
            "Choose your roles",
            guide[kind] + "\n\n" + "\n".join(r.mention for r in roles),
        )
        embed.timestamp = None
        msg = await ctx.send(embed=embed, **payload)
        if emoji:
            await msg.add_reaction(emoji)
        await persist(
            ctx.guild.id,
            msg.id,
            dict(kind=kind, emoji=emoji, roles=[r.id for r in roles]),
        )

    async def reaction(payload, add):
        guild = bot.get_guild(payload.guild_id)
        if not guild or not svc.enabled(guild.id, "reactionroles"):
            return
        cfg = svc.config(guild.id).get("panels", {}).get(str(payload.message_id), {})
        if cfg.get("kind") != "reaction" or str(payload.emoji) != cfg["emoji"]:
            return
        member = guild.get_member(payload.user_id)
        role = guild.get_role(cfg["roles"][0])
        if (
            not member
            or member.bot
            or bot.protection.quarantine.active(guild.id, member.id)
            or not safe_role(guild, role, svc)
        ):
            return
        async with role_locks(svc).setdefault(
            (guild.id, member.id, role.id), asyncio.Lock()
        ):
            if (
                not svc.enabled(guild.id, "reactionroles")
                or svc.config(guild.id).get("panels", {}).get(str(payload.message_id))
                != cfg
                or bot.protection.quarantine.active(guild.id, member.id)
                or not safe_role(guild, role, svc)
            ):
                return
            await (member.add_roles if add else member.remove_roles)(
                role, reason="Reaction role"
            )

    async def added(p):
        await reaction(p, True)

    async def removed(p):
        await reaction(p, False)

    bot.add_listener(added, "on_raw_reaction_add")
    bot.add_listener(removed, "on_raw_reaction_remove")


def install(bot):
    svc = bot.community
    svc.ticket_locks = WeakValueDictionary()

    async def persist(gid, mid, cfg):
        await svc.change_entries(gid, "panels", set_values={str(mid): cfg})

    async def forget_panels(guild_id, message_ids):
        if guild_id is None:
            return
        records = svc.config(guild_id).get("panels", {})
        removed = {str(mid) for mid in message_ids}.intersection(records)
        if removed:
            await svc.change_entries(guild_id, "panels", remove=removed)

    async def deleted_panel(payload):
        await forget_panels(payload.guild_id, (payload.message_id,))

    async def deleted_panels(payload):
        await forget_panels(payload.guild_id, payload.message_ids)

    async def deleted_room(channel):
        guild_id = channel.guild.id
        key = str(channel.id)
        if key in svc.config(guild_id).get("tickets", {}):
            async with svc.ticket_locks.setdefault(guild_id, asyncio.Lock()):
                await svc.change_entries(guild_id, "tickets", remove=(key,))

    bot.add_listener(deleted_panel, "on_raw_message_delete")
    bot.add_listener(deleted_panels, "on_raw_bulk_message_delete")
    bot.add_listener(deleted_room, "on_guild_channel_delete")

    add_restoring(bot, svc)
    add_tickets(bot, svc, persist)
    add_role_panels(bot, svc, persist)
