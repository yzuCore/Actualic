import datetime as dt
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

from community import giveaways as g
from core.command_ui import UsageError


def member(uid, *, roles=(), days=400, joined=400, bot=False):
    now = dt.datetime.now(dt.timezone.utc)
    return NS(id=uid, bot=bot, roles=[NS(id=r) for r in roles], mention=f"<@{uid}>",
              created_at=now - dt.timedelta(days=days), joined_at=now - dt.timedelta(days=joined))


class GiveawayTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.members = {uid: member(uid) for uid in (1, 2, 3, 4)}
        self.channel = NS(id=20, send=AsyncMock(), get_partial_message=lambda mid: NS(
            id=mid, edit=AsyncMock(), delete=AsyncMock(), to_reference=lambda **_: None))
        find = lambda cid: self.channel if cid == 20 else None  # noqa: E731
        self.guild = NS(id=10, owner_id=99, get_member=self.members.get, get_channel=find, get_channel_or_thread=find)
        self.bot = NS(get_guild=lambda gid: self.guild if gid == 10 else None, add_view=MagicMock())
        self.cog = g.Giveaways(self.bot, root=self.root)
        self.cog.level = AsyncMock(return_value=0)

    def add(self, key="1500000000000000500", **extra):
        record = {"guild": 10, "channel": 20, "host": 99, "prize": "Nitro", "winners": 1,
                  "ends": time.time() - 1, "entrants": [], "message": int(key), **extra}
        self.cog.store.put(key, record)
        return record

    def click(self, user, key="1500000000000000500"):
        return NS(message=NS(id=int(key)), user=user, response=NS(send_message=AsyncMock()))

    async def test_clicking_enters_and_clicking_again_asks_before_leaving(self):
        self.add(ends=time.time() + 600)
        first = self.click(self.members[1])
        await self.cog.toggle(first)
        self.assertEqual(self.cog.store.data["1500000000000000500"]["entrants"], [1])
        self.assertIn("You're in", first.response.send_message.await_args.args[0])
        again = self.click(self.members[1])
        await self.cog.toggle(again)
        self.assertEqual(self.cog.store.data["1500000000000000500"]["entrants"], [1])
        asked = again.response.send_message.await_args
        self.assertIn("want to leave", asked.args[0])
        self.assertTrue(asked.kwargs["ephemeral"])
        await self.press(asked.kwargs["view"], "Leave")
        self.assertEqual(self.cog.store.data["1500000000000000500"]["entrants"], [])

    async def press(self, view, label):
        press = NS(user=self.members[1], response=NS(edit_message=AsyncMock()))
        await next(button for button in view.children if button.label == label).callback(press)
        self.assertIsNone(press.response.edit_message.await_args.kwargs["view"])
        return press.response.edit_message.await_args.kwargs["content"]

    async def test_several_entries_update_the_card_once_with_the_new_count(self):
        self.add(ends=time.time() + 600)
        card = NS(edit=AsyncMock())
        self.channel.get_partial_message = lambda _: card
        with patch.object(g, "REFRESH", 0):
            for uid in (1, 2, 3):
                await self.cog.toggle(self.click(self.members[uid]))
            while self.cog.refreshing:
                await next(iter(self.cog.refreshing.values()))
        shown = card.edit.await_args.kwargs["embed"]
        self.assertEqual({part.name: part.value for part in shown.fields}["Entries"], "**3**")
        self.assertNotIn("view", card.edit.await_args.kwargs)

    async def test_an_ended_card_is_never_changed_by_a_late_update(self):
        record = self.add(ended=True, entrants=[1])
        card = NS(edit=AsyncMock())
        self.channel.get_partial_message = lambda _: card
        with patch.object(g, "REFRESH", 0):
            await self.cog.refresh("1500000000000000500")
        card.edit.assert_not_awaited()
        self.assertIn("**Won by** <@1>", self.cog.embed(record, [1]).description)
        self.assertIn("Nobody could win", self.cog.embed(record).description)

    async def test_staying_or_not_answering_keeps_the_entry(self):
        record = self.add(ends=time.time() + 600, entrants=[1, 2])
        view = g.LeaveView(self.cog, "1500000000000000500", NS(edit_original_response=AsyncMock()))
        self.assertIn("still in", await self.press(view, "Stay in"))
        await view.on_timeout()
        self.assertIn("still in", view.interaction.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(self.cog.store.data["1500000000000000500"], record)

    async def test_leaving_twice_or_after_the_draw_changes_nothing_else(self):
        key = "1500000000000000500"
        self.add(ends=time.time() + 600, entrants=[1, 2])
        for _ in range(2):
            self.assertIn("You left", await self.press(g.LeaveView(self.cog, key, None), "Leave"))
            self.assertEqual(self.cog.store.data[key]["entrants"], [2])
        self.add(ended=True, entrants=[1, 2])
        self.assertIn("has ended", await self.press(g.LeaveView(self.cog, key, None), "Leave"))
        self.assertEqual(self.cog.store.data[key]["entrants"], [1, 2])

    async def test_requirements_are_checked_on_entry(self):
        self.add(ends=time.time() + 600, role=7, age=30)
        attempt = self.click(member(5, roles=(), days=400))
        await self.cog.toggle(attempt)
        self.assertIn("role", attempt.response.send_message.await_args.args[0])
        young = self.click(member(6, roles=(7,), days=2))
        await self.cog.toggle(young)
        self.assertIn("30 days old", young.response.send_message.await_args.args[0])
        self.assertEqual(self.cog.store.data["1500000000000000500"]["entrants"], [])

    async def test_list_leaves_out_channels_the_person_cannot_see(self):
        self.add(ends=time.time() + 600)
        ctx = NS(guild=self.guild, author=self.members[1], send=AsyncMock(), clean_prefix="?")
        for visible, title_count in ((True, 1), (False, 0)):
            self.channel.permissions_for = lambda _member, visible=visible: NS(view_channel=visible)
            await g.Giveaways.list_giveaways.callback(self.cog, ctx)
            self.assertEqual(str(ctx.send.await_args.kwargs["embed"].to_dict()).count("Nitro"), title_count)

    async def test_odd_digits_in_a_requirement_are_explained(self):
        self.add(ends=time.time() + 600)
        self.cog.managed = AsyncMock(return_value=("1500000000000000500", {}))
        with self.assertRaisesRegex(UsageError, "whole number"):
            await g.Giveaways.require.callback(self.cog, NS(guild=self.guild), "1", "level", value="²")

    async def test_failing_to_remove_an_old_giveaway_does_not_stop_the_draws(self):
        self.add("1500000000000000400", ended=True, ended_at=1)
        self.add()
        self.cog.finish = AsyncMock()
        with patch.object(self.cog.store, "remove", side_effect=OSError("busy")), self.assertLogs(g.log, "WARNING"):
            await self.cog.expire.coro(self.cog)
        self.cog.finish.assert_awaited_once_with("1500000000000000500")

    async def test_level_requirement_uses_the_member_level(self):
        record = self.add(ends=time.time() + 600, level=5)
        self.assertIsNotNone(g.unmet(record, self.members[1], 4))
        self.assertIsNone(g.unmet(record, self.members[1], 5))

    async def test_a_busy_database_delays_the_draw_instead_of_dropping_entrants(self):
        key = "1500000000000000500"
        self.add(entrants=[1, 2], winners=2, level=5)
        self.cog.level = AsyncMock(side_effect=OSError("busy"))
        with self.assertLogs(g.log, "ERROR"):
            await self.cog.expire.coro(self.cog)
        self.assertFalse(self.cog.store.data[key].get("ended"))
        self.channel.send.assert_not_awaited()
        self.cog.level = AsyncMock(return_value=5)
        await self.cog.expire.coro(self.cog)
        self.assertEqual(self.cog.store.data[key]["won"], [1, 2])

    async def test_a_busy_database_asks_the_member_to_enter_again(self):
        self.add(ends=time.time() + 600, level=5)
        self.cog.level = AsyncMock(side_effect=OSError("busy"))
        attempt = self.click(self.members[1])
        with self.assertLogs(g.log, "WARNING"):
            await self.cog.toggle(attempt)
        self.assertIn("Click Enter again", attempt.response.send_message.await_args.args[0])

    async def test_levels_never_used_here_count_as_level_zero(self):
        self.assertEqual(await g.Giveaways(self.bot, root=self.root).level(10, 1), 0)

    async def test_the_draw_skips_members_who_left_and_announces_winners(self):
        self.add(entrants=[1, 2, 404], winners=5)
        winners = await self.cog.finish("1500000000000000500")
        self.assertEqual(sorted(winners), [1, 2])
        record = self.cog.store.data["1500000000000000500"]
        self.assertTrue(record["ended"])
        text = self.channel.send.await_args.args[0]
        self.assertIn("<@1>", text)
        self.assertIn("Nitro", text)
        pinged = {user.id for user in self.channel.send.await_args.kwargs["allowed_mentions"].users}
        self.assertEqual(pinged, {1, 2})
        self.assertIsNone(await self.cog.finish("1500000000000000500"))

    async def test_only_winners_are_pinged_even_if_the_prize_names_someone(self):
        self.add(entrants=[1], prize="Nitro from <@4>")
        await self.cog.finish("1500000000000000500")
        pinged = {user.id for user in self.channel.send.await_args.kwargs["allowed_mentions"].users}
        self.assertEqual(pinged, {1})

    async def test_announces_even_when_the_card_was_deleted(self):
        import discord
        failing = NS(id=1, edit=AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "gone")),
                     to_reference=lambda **_: None)
        self.channel.get_partial_message = lambda _m: failing
        self.add(entrants=[1])
        await self.cog.finish("1500000000000000500")
        self.assertIn("<@1>", self.channel.send.await_args.args[0])

    async def test_a_refused_announcement_is_retried_a_few_times(self):
        import discord
        self.channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "busy")
        self.add(entrants=[1])
        key = "1500000000000000500"
        await self.cog.finish(key)
        self.assertEqual(self.cog.store.data[key]["announce"]["tries"], 1)
        await self.cog.retry_announcement(key)
        self.assertEqual(self.channel.send.await_count, 1)
        self.cog.store.data[key]["announce"]["next"] = 0
        self.channel.send.side_effect = None
        await self.cog.retry_announcement(key)
        self.assertIn("<@1>", self.channel.send.await_args.args[0])
        self.assertNotIn("announce", self.cog.store.data[key])

    async def test_announcement_retries_stop_at_the_limit(self):
        import discord
        self.channel.send.side_effect = discord.HTTPException(MagicMock(status=500), "busy")
        self.add(entrants=[1])
        key = "1500000000000000500"
        await self.cog.finish(key)
        for _ in range(g.ANNOUNCE_TRIES + 2):
            if "announce" in self.cog.store.data[key]:
                self.cog.store.data[key]["announce"]["next"] = 0
            await self.cog.retry_announcement(key)
        self.assertEqual(self.channel.send.await_count, g.ANNOUNCE_TRIES)
        self.assertNotIn("announce", self.cog.store.data[key])
        self.assertTrue(self.cog.store.data[key]["ended"])

    async def test_an_unavailable_server_keeps_the_giveaway(self):
        self.add(entrants=[1], guild=77)
        self.assertIsNone(await self.cog.finish("1500000000000000500"))
        self.assertIn("1500000000000000500", self.cog.store.data)

    async def test_reroll_prefers_new_winners(self):
        self.add(entrants=[1, 2], winners=1)
        first = await self.cog.finish("1500000000000000500")
        second = await self.cog.finish("1500000000000000500", reroll=True)
        self.assertNotEqual(first, second)

    async def test_nobody_eligible_is_announced_not_crashed(self):
        self.add(entrants=[404])
        self.assertEqual(await self.cog.finish("1500000000000000500"), [])
        self.assertIn("Nobody could win", self.channel.send.await_args.args[0])

    async def test_due_giveaways_are_drawn_by_the_timer_after_a_restart(self):
        self.add(entrants=[3])
        restarted = g.Giveaways(self.bot, root=self.root)
        restarted.level = AsyncMock(return_value=0)
        await restarted.expire.coro(restarted)
        self.assertTrue(restarted.store.data["1500000000000000500"]["ended"])

    async def test_giveaway_refuses_bad_durations_winner_counts_and_long_prizes(self):
        ctx = NS(guild=self.guild, channel=self.channel, author=NS(id=99), message=NS(delete=AsyncMock()),
                 clean_prefix="?")
        for duration, winners, prize in (("10s", 1, "x"), ("1d", 0, "x"), ("1d", 21, "x"), ("1d", 1, "x" * 201)):
            with self.assertRaises(UsageError):
                await g.Giveaways.start.callback(self.cog, ctx, duration, winners, prize=prize)

    async def test_managers_need_manage_server_rechecked_from_discord(self):
        self.add(ends=time.time() + 600)
        no_rights = NS(id=5, guild=NS(owner_id=99))
        self.channel.permissions_for = lambda _m: NS(manage_guild=False)
        ctx = NS(guild=NS(id=10, fetch_member=AsyncMock(return_value=no_rights),
                          get_channel_or_thread=lambda _c: self.channel), author=NS(id=5), channel=self.channel)
        from discord.ext import commands
        with self.assertRaises(commands.MissingPermissions):
            await self.cog.managed(ctx, "1500000000000000500")
        other = NS(guild=NS(id=11), author=NS(id=5))
        with self.assertRaises(UsageError):
            await self.cog.managed(other, "https://discord.com/channels/11/20/500500500500500500")

    def test_secure_draw_respects_count(self):
        with patch.object(g.secrets, "SystemRandom", wraps=g.secrets.SystemRandom) as rng:
            picked = g.draw([1, 2, 3], 2)
        rng.assert_called()
        self.assertEqual(len(set(picked)), 2)

    def test_giveaway_is_registered_with_its_aliases(self):
        import bot as actualic  # noqa: F401
        from core.help_catalogue import CATEGORIES

        self.assertIn("giveaway", CATEGORIES["Community"])
