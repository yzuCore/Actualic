"""Finding and fixing risky server permissions."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from security import permission_doctor as pd


class Obj(NS):
    __hash__ = object.__hash__
    __eq__ = object.__eq__


def perms(**flags):
    return discord.Permissions(**flags)


def role(rid, name, position, members=(), managed=False, **flags):
    return Obj(id=rid, name=name, position=position, members=list(members), managed=managed, permissions=perms(**flags))


def member(mid, name, bot=False, **flags):
    return Obj(id=mid, display_name=name, bot=bot, guild_permissions=perms(**flags))


def guild(roles=(), members=(), channels=(), everyone=None, me=None, **settings):
    everyone = everyone or role(1, "@everyone", 0, view_channel=True, send_messages=True)
    me = me or member(2, "Actualic", bot=True, administrator=True)
    me.top_role = role(3, "Actualic", 50)
    return NS(id=1, name="Test", owner_id=9, default_role=everyone, me=me,
              roles=[everyone, *roles], members=[me, *members], channels=list(channels),
              mfa_level=settings.get("mfa", discord.MFALevel.require_2fa),
              verification_level=settings.get("verification", discord.VerificationLevel.high),
              explicit_content_filter=settings.get("filter", discord.ContentFilter.all_members))


def titles(result):
    return [f["title"] for f in result["findings"]]


class ScanTests(unittest.TestCase):
    def test_a_tidy_server_has_no_findings(self):
        mod = member(5, "Mod", manage_messages=True)
        result = pd.scan(guild([role(4, "Mods", 10, [mod], manage_messages=True, moderate_members=True)], [mod]))
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["checked"], {"roles": 1, "channels": 0})

    def test_everyone_with_powerful_permissions_is_high(self):
        everyone = role(1, "@everyone", 0, ban_members=True, mention_everyone=True)
        result = pd.scan(guild(everyone=everyone))
        self.assertEqual(result["findings"][0]["level"], "high")
        self.assertIn("Ban Members", result["findings"][0]["detail"])
        self.assertIn("Anyone can mention @everyone", titles(result))

    def test_admins_bots_unused_and_roles_above_actualic(self):
        people = [member(10 + i, f"m{i}") for i in range(7)]
        other_bot = member(30, "Helper", bot=True, administrator=True)
        roles = [role(4, "Admin", 60, people, administrator=True),
                 role(5, "Ghost", 5, manage_guild=True),
                 role(6, "HelperRole", 4, [other_bot], managed=True, administrator=True)]
        result = pd.scan(guild(roles, [*people, other_bot]))
        by_title = {f["title"]: f for f in result["findings"]}
        self.assertEqual(by_title["7 members have Administrator"]["level"], "medium")
        self.assertIn("Helper", by_title["1 other bot has Administrator"]["detail"])
        self.assertIn("@Ghost", by_title["Powerful roles nobody has"]["detail"])
        self.assertIn("@Admin", by_title["Powerful roles above Actualic"]["detail"])
        self.assertNotIn("HelperRole", by_title["Powerful roles above Actualic"]["detail"])

    def test_antinuke_off_and_powerful_exempt_roles(self):
        admin = role(4, "Admin", 10, [member(5, "Mocha")], administrator=True)
        chill = role(7, "Chill", 2, [member(6, "x")])
        protection = NS(config=lambda gid: {"antinuke": "off"}, exemption_ids=lambda gid, kind, cfg: {4, 7})
        result = pd.scan(guild([admin, chill]), protection)
        exempt = next(f for f in result["findings"] if f["title"] == "Anti-nuke ignores powerful roles")
        self.assertIn("@Admin", exempt["detail"])
        self.assertNotIn("Chill", exempt["detail"])
        self.assertIn("Anti-nuke is off", titles(result))

    def test_channel_overrides_are_grouped_and_skip_people_who_already_have_it(self):
        everyone = role(1, "@everyone", 0)
        helpers = role(4, "Helpers", 5, [member(5, "h")])
        mods = role(8, "Mods", 6, [member(6, "m")], manage_webhooks=True)
        allow = discord.PermissionOverwrite(manage_webhooks=True)
        channels = [NS(name=n, overwrites={everyone: discord.PermissionOverwrite(manage_roles=True),
                                           helpers: allow, mods: allow}) for n in ("general", "media")]
        result = pd.scan(guild([helpers, mods], channels=channels, everyone=everyone))
        by_title = {f["title"]: f for f in result["findings"]}
        self.assertEqual(by_title["@everyone has Manage Permissions in 2 channels"]["level"], "high")
        self.assertIn("#general, #media", by_title["@Helpers has Manage Webhooks in 2 channels"]["detail"])
        self.assertFalse(any("Mods" in t for t in by_title))

    def test_safety_settings_and_missing_actualic_permissions(self):
        me = member(2, "Actualic", bot=True, manage_roles=True)
        result = pd.scan(guild(me=me, mfa=discord.MFALevel.disabled, verification=discord.VerificationLevel.none,
                               filter=discord.ContentFilter.disabled))
        self.assertEqual(set(titles(result)), {
            "Actualic is missing permissions", "Two-factor isn't required for moderators",
            "Low verification level", "Explicit image filter is off"})
        missing = next(f for f in result["findings"] if f["title"] == "Actualic is missing permissions")
        self.assertIn("View Audit Log", missing["detail"])
        self.assertEqual([f["level"] for f in result["findings"]], sorted(
            (f["level"] for f in result["findings"]), key=pd.LEVELS.index))

    def test_long_lists_are_cut_short(self):
        roles = [role(100 + i, f"r{i}", 1, manage_guild=True) for i in range(12)]
        detail = pd.scan(guild(roles))["findings"][0]["detail"]
        self.assertIn("and 4 more", detail)

    def test_pages_escape_names_and_keep_embed_limits(self):
        roles = [role(100 + i, f"*r{i}*", 1, manage_guild=True) for i in range(3)]
        people = [member(10 + i, f"m{i}") for i in range(6)]
        result = pd.scan(guild([role(4, "Admin", 60, people, administrator=True), *roles], people,
                               mfa=discord.MFALevel.disabled, verification=discord.VerificationLevel.low,
                               filter=discord.ContentFilter.disabled))
        embeds = pd.pages(result, "Test", "?")
        self.assertEqual(len(embeds), 2)
        self.assertIn("\\*r0\\*", "".join(f.value for f in embeds[0].fields + embeds[1].fields))
        self.assertTrue(all(len(e.fields) <= 5 for e in embeds))
        self.assertIn("No problems", pd.pages(pd.scan(guild()), "Test", "?")[0].description)


class FixTests(unittest.IsolatedAsyncioTestCase):
    def server(self, actor_flags=None, owner=False):
        everyone = role(1, "@everyone", 0, ban_members=True, mention_everyone=True)
        everyone.edit = AsyncMock()
        ghost = role(5, "Ghost", 5, manage_guild=True)
        ghost.edit = AsyncMock()
        high = role(6, "High", 70, manage_guild=True)
        helpers = role(7, "Helpers", 4, [member(50, "h")])
        channel = NS(id=40, name="media", set_permissions=AsyncMock(),
                     overwrites={helpers: discord.PermissionOverwrite(manage_webhooks=True, send_messages=True)},
                     permissions_for=lambda who: perms(manage_roles=True))
        channel.overwrites_for = lambda target: discord.PermissionOverwrite(**dict(
            (k, v) for k, v in channel.overwrites[target] if v is not None))
        actor = member(9 if owner else 8, "Owner" if owner else "Admin", **(actor_flags or {"administrator": True}))
        actor.top_role = role(11, "Top", 40)
        g = guild([ghost, high, helpers], [actor], [channel], everyone=everyone,
                  verification=discord.VerificationLevel.low, mfa=discord.MFALevel.disabled)
        g.me.guild_permissions = perms(administrator=True)
        g.get_role = lambda rid: next((r for r in g.roles if r.id == rid), None)
        g.get_member = lambda mid: actor if mid == actor.id else None
        g.get_channel = lambda cid: channel if cid == 40 else None
        g.fetch_member = AsyncMock(return_value=actor)
        g.edit = AsyncMock()
        return g, actor, channel

    def test_plan_lists_fixes_and_what_it_cant_do(self):
        g, actor, _ = self.server()
        planned = pd.plan(g, actor)
        by_id = {f["id"]: f for f in planned["fixes"]}
        self.assertEqual(by_id["everyone"]["flags"], ["ban_members", "mention_everyone"])
        self.assertIsNone(by_id["unused:5"]["reason"])
        self.assertIn("above Actualic", by_id["unused:6"]["reason"])
        self.assertIn("override:7:manage_webhooks", by_id)
        self.assertIn("verification", by_id)
        self.assertIn("Two-factor for moderators", [title for title, _ in planned["manual"]])
        self.assertIn("Powerful roles above Actualic", [title for title, _ in planned["manual"]])
        self.assertIn("Will change", [f.name for f in pd.preview_embed(planned).fields])

    def test_roles_above_the_member_are_blocked_for_non_owners(self):
        g, actor, _ = self.server()
        actor.top_role = role(11, "Top", 3)
        self.assertIn("above your highest role", {f["id"]: f for f in pd.plan(g, actor)["fixes"]}["unused:5"]["reason"])

    async def test_apply_changes_only_chosen_fixes_and_reports_back(self):
        g, actor, channel = self.server()
        result = await pd.apply(NS(), g, actor.id, ["everyone", "override:7:manage_webhooks", "verification",
                                                    "unused:6", "unused:99"])
        new = g.default_role.edit.await_args.kwargs["permissions"]
        self.assertFalse(new.ban_members or new.mention_everyone)
        overwrite = channel.set_permissions.await_args.kwargs["overwrite"]
        self.assertIsNone(overwrite.manage_webhooks)
        self.assertTrue(overwrite.send_messages)
        g.edit.assert_awaited_once()
        self.assertEqual(g.edit.await_args.kwargs["verification_level"], discord.VerificationLevel.medium)
        g.roles[1].edit.assert_not_awaited()
        self.assertEqual(len(result["changed"]), 3)
        self.assertIn("above Actualic", result["failed"][0][1])
        self.assertEqual(result["gone"], 1)
        self.assertIn("Changed", [f.name for f in pd.summary_embed(result).fields])

    async def test_apply_rechecks_administrator_and_handles_refusals(self):
        g, actor, _ = self.server()
        g.fetch_member.return_value = member(8, "Admin", manage_guild=True)
        with self.assertRaises(pd.UsageError):
            await pd.apply(NS(), g, actor.id, ["everyone"])
        g.fetch_member.return_value = actor
        g.default_role.edit.side_effect = discord.Forbidden(NS(status=403, reason="x"), "no")
        result = await pd.apply(NS(), g, actor.id, ["everyone"])
        self.assertEqual(result["changed"], [])
        self.assertIn("refused", result["failed"][0][1])

    async def test_losing_administrator_mid_apply_stops_the_rest(self):
        g, actor, channel = self.server()

        async def demote(**kwargs):
            actor.guild_permissions = perms(manage_guild=True)

        g.default_role.edit.side_effect = demote
        result = await pd.apply(NS(), g, actor.id, ["everyone", "override:7:manage_webhooks", "verification"])
        channel.set_permissions.assert_not_awaited()
        g.edit.assert_not_awaited()
        self.assertIn("no longer have Administrator", result["failed"][-1][1])

    async def test_partial_apply_is_audited_under_the_original_admin_after_losing_access(self):
        g, actor, channel = self.server()
        record = AsyncMock()
        bot = NS(get_cog=lambda name: NS(ops=NS(optional_record=record)) if name == "StaffOperations" else None)

        async def demote(**kwargs):
            actor.guild_permissions = perms(manage_guild=True)

        g.default_role.edit.side_effect = demote
        result = await pd.apply(bot, g, actor.id, ["everyone", "verification"])
        self.assertEqual(len(result["changed"]), 1)
        self.assertIn("no longer have Administrator", result["failed"][-1][1])
        record.assert_awaited_once()
        self.assertEqual(record.await_args.kwargs["actor"], actor.id)
        self.assertEqual(record.await_args.kwargs["details"]["after"], result["changed"])

    async def test_an_override_staff_changed_to_a_deny_is_left_alone(self):
        g, actor, channel = self.server()
        helpers = next(r for r in g.roles if r.id == 7)

        async def tighten(**kwargs):
            channel.overwrites[helpers] = discord.PermissionOverwrite(manage_webhooks=False, send_messages=True)

        g.default_role.edit.side_effect = tighten
        result = await pd.apply(NS(), g, actor.id, ["everyone", "override:7:manage_webhooks"])
        channel.set_permissions.assert_not_awaited()
        self.assertEqual(result["gone"], 1)

    async def test_exemptions_need_the_owner(self):
        protection = NS(config=lambda gid: {"antinuke": "quarantine"}, exemption_ids=lambda gid, kind, cfg: {5},
                        change_exemption=AsyncMock())
        g, actor, _ = self.server()
        self.assertIn("server owner", {f["id"]: f for f in pd.plan(g, actor, protection)["fixes"]}["exempt:5"]["reason"])
        g, owner, _ = self.server(owner=True)
        await pd.apply(NS(), g, owner.id, ["exempt:5"], protection)
        protection.change_exemption.assert_awaited_once()


class DepartedMemberTests(FixTests):
    """Discord keeps a member's channel overrides after they leave, as an ID without any permissions."""

    def server(self, *args, **kwargs):
        g, actor, channel = super().server(*args, **kwargs)
        left, deleted = (discord.Object(id=n, type=kind) for n, kind in ((60, discord.User), (61, discord.Role)))
        channel.overwrites = {left: discord.PermissionOverwrite(view_channel=True),
                              deleted: discord.PermissionOverwrite(manage_webhooks=True), **channel.overwrites}
        return g, actor, channel

    def test_scan_and_plan_skip_people_who_left(self):
        g, actor, _ = self.server()
        self.assertIn("@Helpers has Manage Webhooks in 1 channel", titles(pd.scan(g)))
        ids = [fix["id"] for fix in pd.plan(g, actor)["fixes"]]
        self.assertIn("override:7:manage_webhooks", ids)
        self.assertFalse([fid for fid in ids if fid.startswith(("override:60", "override:61"))])

    def test_a_member_with_no_server_wide_permissions_is_still_checked(self):
        g, actor, channel = self.server()
        channel.overwrites[member(62, "Newcomer")] = discord.PermissionOverwrite(manage_webhooks=True)
        self.assertIn("Newcomer has Manage Webhooks in 1 channel", titles(pd.scan(g)))
        self.assertIn("override:62:manage_webhooks", [fix["id"] for fix in pd.plan(g, actor)["fixes"]])

    async def test_fix_problems_and_apply_buttons_work(self):
        g, actor, _ = self.server()

        def press():
            return NS(user=NS(id=actor.id), response=NS(send_message=AsyncMock(), edit_message=AsyncMock()),
                      original_response=AsyncMock(), followup=NS(send=AsyncMock()))

        ctx = NS(author=NS(id=actor.id), bot=NS())
        report = pd.ReportView(ctx, pd.pages(pd.scan(g), "Test", "?"), g, None)
        self.addCleanup(report.stop)
        opened = press()
        await report.fix.callback(opened)
        fixes = opened.response.send_message.await_args.kwargs["view"]
        self.addCleanup(fixes.stop)
        applied = press()
        await fixes.apply_button.callback(applied)
        self.assertIn("Changed", [f.name for f in applied.followup.send.await_args.kwargs["embed"].fields])


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_goes_by_dm_and_closed_dms_get_a_clear_error(self):
        from core.command_ui import UsageError

        cog = pd.PermissionDoctor(NS(protection=None))
        author = NS(id=9, send=AsyncMock())
        ctx = NS(guild=guild(), author=author, clean_prefix="?", send=AsyncMock())
        await pd.PermissionDoctor.permissiondoctor.callback(cog, ctx)
        author.send.assert_awaited_once()
        self.assertIn("DM", ctx.send.await_args.args[0])
        author.send.side_effect = discord.Forbidden(NS(status=403, reason="x"), "closed")
        with self.assertRaises(UsageError):
            await pd.PermissionDoctor.permissiondoctor.callback(cog, ctx)

    async def test_report_pagination_edits_the_dm_from_the_first_click(self):
        ctx = NS(author=NS(id=9))
        message = NS(edit=AsyncMock())
        view = pd.ReportView(ctx, [discord.Embed(title=str(n)) for n in (1, 2, 3)], guild(), None)
        self.addCleanup(view.stop)
        view.message = message

        for button, title in ((view.next, "2"), (view.next, "3"), (view.previous, "2")):
            response = NS(defer=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock())
            interaction = NS(message=message, response=response, followup=NS(send=AsyncMock()))
            await button.callback(interaction)
            response.defer.assert_awaited_once()
            response.edit_message.assert_not_awaited()
            response.send_message.assert_not_awaited()
            interaction.followup.send.assert_not_awaited()
            self.assertEqual(message.edit.await_args.kwargs["embed"].title, title)

        self.assertEqual(message.edit.await_count, 3)

    def test_permission_doctor_needs_administrator(self):
        checks = [getattr(c, "__qualname__", "") for c in pd.PermissionDoctor.permissiondoctor.checks]
        self.assertTrue(any("has_guild_permissions" in q for q in checks))


if __name__ == "__main__":
    unittest.main()
