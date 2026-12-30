import random
import threading
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from community import economy, economy_rules as rules, economy_store as store, privacy
from community.economy_store import Account
from community.economy_world import CHOICES, CRIMES, ITEMS, JOBS, MILESTONES, REELS, SECTIONS, SHOP, SURPRISES
from community.levels import LevelStore
from core.command_input import owner_settings_only
from core.command_ui import BriefUsageError, UsageError
from database.storage import _connection
from tests.fixtures import CommunityCase, TempFolderCase

NOW = 1_800_000_000


class Always:
    def __init__(self, roll):
        self.roll = roll

    def random(self):
        return self.roll

    def randint(self, low, high):
        return round(low + (high - low) * self.roll)

    def choice(self, options):
        return options[0]

    def choices(self, options, weights, k):
        return [options[0]] * k


def turn(roll=0.5, now=NOW):
    return rules.Turn(1, now, Always(roll) if isinstance(roll, float) else roll)


def rich(money=1_000, **data):
    return Account(1, money, 0, data)


class RuleTests(TempFolderCase):
    def test_amounts_can_be_typed_the_way_people_type_them(self):
        for text, amount in (("500", 500), ("1,000", 1_000), ("2.5k", 2_500), ("1m", 1_000_000), ("all", 800), ("half", 400), ("25%", 200)):
            with self.subTest(text=text):
                self.assertEqual(rules.amount_of(text, 800), amount)
        for text in ("-5", "0", "lots", "1e9", "", "nan", "9" * 13):
            with self.subTest(text=text), self.assertRaises(BriefUsageError):
                rules.amount_of(text, 800)

    def test_work_pays_waits_and_opens_better_jobs(self):
        me = rich(0, counts={"work": 9})
        result = rules.work(me, turn())
        self.assertGreater(me.wallet, 0)
        self.assertTrue(any("Barista" in note for note in result.notes))
        with self.assertRaisesRegex(BriefUsageError, "work again"):
            rules.work(me, turn(now=NOW + 60))
        rules.work(me, turn(now=NOW + rules.WAITS["work"]))
        rules.take_job(me, turn(), "Barista")
        self.assertEqual(rules.job_of(me), "barista")
        with self.assertRaisesRegex(BriefUsageError, "200 shifts"):
            rules.take_job(me, turn(), "astronaut")

    def test_a_daily_streak_grows_breaks_and_can_be_saved(self):
        me, day = rich(0), rules.DAY
        for number in range(3):
            rules.daily(me, turn(now=NOW + number * day))
        self.assertEqual((me.data["streak"], me.wallet), (3, 400 + 450 + 500))
        with self.assertRaisesRegex(BriefUsageError, "today"):
            rules.daily(me, turn(now=NOW + 2 * day))
        me.give("snooze")
        rules.daily(me, turn(now=NOW + 4 * day))
        self.assertEqual((me.data["streak"], me.items), (4, {}))
        rules.daily(me, turn(now=NOW + 6 * day))
        self.assertEqual((me.data["streak"], me.data["best"]), (1, 4))

    def test_claim_takes_only_what_is_ready(self):
        me = rich(0)
        rules.claim(me, turn())
        self.assertEqual(me.wallet, 400 + 3_000 + 12_000)
        with self.assertRaisesRegex(BriefUsageError, "Nothing to claim"):
            rules.claim(me, turn())
        rules.claim(me, turn(now=NOW + rules.DAY))
        self.assertEqual(me.wallet, 15_400 + 450)

    def test_getting_caught_never_leaves_anyone_in_debt(self):
        for money, bank in ((0, 0), (10, 0), (0, 10_000), (50, 10_000)):
            for key in CRIMES:
                me = Account(1, money, bank)
                result = rules.crime(me, turn(0.99), key)
                self.assertFalse(result.good)
                self.assertGreaterEqual(min(me.wallet, me.bank), 0)
        with_lawyer, without = rich(5_000, items={"lawyer": 1}), rich(5_000)
        for me in (with_lawyer, without):
            rules.crime(me, turn(0.99), "bank")
        self.assertEqual(5_000 - with_lawyer.wallet, (5_000 - without.wallet) // 2)
        self.assertEqual(with_lawyer.items, {})

    def test_robbing_moves_money_and_leaves_the_bank_alone(self):
        me, them = rich(), Account(2, 1_000, 5_000)
        rules.rob(me, them, turn(0.1), "Ben")
        self.assertEqual((me.worth + them.worth, them.bank), (7_000, 5_000))
        self.assertGreater(me.wallet, 1_000)
        self.assertNotIn("1", them.data["news"][0].split("robbed")[0])
        with self.assertRaisesRegex(BriefUsageError, "robbed not long ago"):
            rules.rob(rich(), them, turn(0.1), "Ben")
        me, them = rich(), Account(2, 1_000)
        rules.rob(me, them, turn(0.9), "Ben")
        self.assertEqual(me.worth + them.worth, 2_000)
        self.assertLess(me.wallet, 1_000)

    def test_padlocks_and_a_quiet_life_stop_robberies(self):
        them = Account(2, 1_000, 0, {"items": {"padlock": 1}})
        rules.rob(rich(), them, turn(0.1), "Ben")
        self.assertEqual((them.wallet, them.items), (1_000, {}))
        for me, target in ((rich(), Account(2, 1_000, 0, {"peace": True})), (rich(peace=True), Account(2, 1_000)), (rich(), None),
                           (rich(), Account(2, 50, 9_000)), (rich(100), Account(2, 1_000))):
            with self.assertRaises(BriefUsageError):
                rules.rob(me, target, turn(0.1), "Ben")

    def test_sending_money_has_a_daily_limit_each_way(self):
        me, them = rich(60_000), Account(2, 0)
        rules.send(me, them, turn(), "25k", "Ben")
        self.assertEqual((me.wallet, them.wallet), (35_000, 25_000))
        with self.assertRaisesRegex(BriefUsageError, "left today"):
            rules.send(me, Account(3, 0), turn(), "1", "Cy")
        with self.assertRaisesRegex(BriefUsageError, "limit"):
            rules.send(rich(), them, turn(), "1", "Ben")
        rules.send(me, them, turn(now=NOW + rules.DAY), "1", "Ben")

    def test_the_bank_has_room_for_only_so_much(self):
        me = rich(15_000)
        rules.deposit(me, turn(), "all")
        self.assertEqual((me.wallet, me.bank), (5_000, 10_000))
        with self.assertRaisesRegex(BriefUsageError, "full"):
            rules.deposit(me, turn(), "1")
        rules.buy(me, turn(), "vault")
        rules.use(me, turn(), "vault")
        self.assertEqual(me.room, 20_000)
        rules.withdraw(me, turn(), "half")
        self.assertEqual((me.wallet, me.bank), (7_500, 5_000))

    def test_buying_using_and_selling_things(self):
        me = rich(2_000)
        with self.assertRaisesRegex(BriefUsageError, "need a fishing rod"):
            rules.gather(me, turn(), "fish")
        rules.buy(me, turn(), rules.item_of("fishing rod"))
        with self.assertRaisesRegex(BriefUsageError, "only need one"):
            rules.buy(me, turn(), "rod")
        rules.gather(me, turn(0.3), "fish")
        before = me.wallet
        rules.sell(me, turn(), "all")
        self.assertGreater(me.wallet, before)
        self.assertEqual(me.items, {"rod": 1})
        for text in ("sword", "koi"):
            with self.assertRaises(BriefUsageError):
                rules.buy(me, turn(), rules.item_of(text))
        with self.assertRaises(BriefUsageError):
            rules.sell(me, turn(), "rubber duck", 2)

    def test_coffee_lets_you_work_again_three_times_a_day(self):
        me = rich(items={"coffee": 5})
        for _ in range(3):
            me.ready["work"] = NOW + 100
            rules.use(me, turn(), "coffee")
            self.assertEqual(me.ready["work"], 0)
        me.ready["work"] = NOW + 100
        with self.assertRaisesRegex(BriefUsageError, "No more today"):
            rules.use(me, turn(), "coffee")
        self.assertEqual(me.items, {"coffee": 2})

    def test_better_tools_help_with_what_they_say(self):
        plain, kitted = rich(0), rich(0, items={"shoes": 1, "suit": 1})
        for me in (plain, kitted):
            rules.work(me, turn())
        self.assertEqual(kitted.wallet, plain.wallet * 125 // 100)
        me = rich(items={"rod": 1, "net": 1, "boat": 1, "bait": 1})
        result = rules.gather(me, turn(0.2), "fish")
        self.assertEqual((me.items["sardine"], me.ready["fish"]), (2, NOW + rules.WAITS["fish"] // 2))
        self.assertNotIn("bait", me.items)
        self.assertIn("net", " ".join(result.notes))
        lured = rich(items={"shovel": 1, "map": 1})
        self.assertTrue(rules.gather(lured, turn(0.99), "dig").good)
        self.assertEqual(rules.odds(rich(items={"mask": 1}), turn(), 50), 55.00000000000001)

    def test_traps_dogs_chains_and_alibis_protect_people(self):
        me, them = rich(), Account(2, 1_000, 0, {"items": {"trap": 1}})
        rules.rob(me, them, turn(0.1), "Ben")
        self.assertEqual((me.wallet, them.wallet, them.items), (700, 1_300, {}))
        them = Account(2, 1_000, 0, {"items": {"dog": 1}})
        rules.rob(rich(), them, turn(0.1), "Ben")
        self.assertEqual((them.wallet, them.items), (1_000, {"dog": 1}))
        taken = []
        for items in ({}, {"chain": 1}):
            them = Account(2, 1_000, 0, {"items": items})
            rules.rob(rich(), them, turn(0.1), "Ben")
            taken.append(1_000 - them.wallet)
        self.assertEqual(taken[1], taken[0] // 2)
        me = rich(items={"alibi": 1})
        rules.crime(me, turn(0.99), "bank")
        self.assertEqual((me.wallet, me.items), (1_000, {}))

    def test_boosts_have_daily_limits_and_respect_the_owners_waits(self):
        for key, name, most in (("energy", "fish", 3), ("disguise", "crime", 2)):
            me = rich(items={key: 9})
            for _ in range(most):
                me.ready[name] = NOW + 100
                rules.use(me, turn(), key)
                self.assertEqual(me.ready[name], 0)
            me.ready[name] = NOW + 100
            with self.assertRaisesRegex(BriefUsageError, "No more today"):
                rules.use(me, turn(), key)
        me = rich(items={"coffee": 1}, ready={"work": NOW + 2 * rules.DAY})
        with self.assertRaisesRegex(BriefUsageError, "server owner set"):
            rules.use(me, turn(), "coffee")

    def test_everything_in_the_shop_can_be_bought_and_used_or_explains_itself(self):
        self.assertEqual(sorted(SHOP), sorted(key for key, item in ITEMS.items() if item.price))
        self.assertLessEqual(max(map(len, SECTIONS.values())), 25)
        for key in SHOP:
            if ITEMS[key].priceless:
                continue
            me = rich(20_000_000)
            with self.subTest(key=key):
                rules.buy(me, turn(), key)
                try:
                    self.assertTrue(rules.use(me, turn(), key).text)
                except BriefUsageError as error:
                    self.assertEqual(me.items.get(key), 1, error)
        me = rich(items={"cat": 1, "cookie": 1})
        rules.use(me, turn(), "cat")
        rules.use(me, turn(), "cookie")
        self.assertEqual(me.items, {"cat": 1})

    def test_only_chosen_people_can_have_the_universe(self):
        me = rich(20_000_000)
        for attempt in (lambda: rules.buy(me, turn(), "universe"), lambda: rules.set_item(me, "universe", 1)):
            with self.assertRaisesRegex(BriefUsageError, "\n-# Nice try!$"):
                attempt()
        self.assertEqual((me.wallet, me.items), (20_000_000, {}))
        self.assertIn("NaN", rules.buy(me, turn(), rules.item_of("The Universe"), chosen=True).text)
        self.assertEqual((me.wallet, me.items), (20_000_000, {"universe": 1}))
        for attempt in (lambda: rules.buy(me, turn(), "universe", chosen=True), lambda: rules.sell(me, turn(), "universe")):
            with self.assertRaises(BriefUsageError):
                attempt()

    def test_scratch_cards_follow_the_betting_setting(self):
        off = turn()
        off.betting = False
        for act in (rules.buy, rules.use):
            with self.assertRaisesRegex(BriefUsageError, "Betting is off"):
                act(rich(items={"scratch": 1}), off, "scratch")

    def test_milestones_are_given_once(self):
        me = rich(0, counts={"work": 1})
        self.assertEqual(len(rules.reach(me, turn())), 1)
        self.assertEqual((rules.reach(me, turn()), me.wallet), ([], MILESTONES["firstshift"].reward))

    def test_a_game_only_pays_so_much_a_day(self):
        me = rich(0)
        paid = [rules.won_game(me, turn(), 150) for _ in range(5)]
        self.assertEqual(paid, [150, 150, 150, 50, 0])
        self.assertEqual(rules.won_game(me, turn(now=NOW + rules.DAY), 150), 150)


class BalanceTests(TempFolderCase):
    def average(self, make, action, times=4_000):
        rng, total = random.Random(7), 0
        for number in range(times):
            me = make()
            before = me.worth
            action(me, turn(rng, NOW + number * 3_600))
            total += me.worth - before + sum(ITEMS[key].worth * count for key, count in me.items.items() if ITEMS[key].market)
        return total / times

    def test_better_jobs_pay_more_and_crime_never_beats_them(self):
        with patch.object(rules, "SURPRISE", 0):
            pay = [self.average(lambda key=key: Account(1, 0, 0, {"job": key}), rules.work) for key in JOBS]
            self.assertEqual(pay, sorted(pay))
            for key in CRIMES:
                gain = self.average(lambda: Account(1, 0, 50_000), lambda me, now, key=key: rules.crime(me, now, key))
                self.assertTrue(0 < gain < pay[3], (key, gain))

    def test_betting_loses_a_little_and_slots_are_fair(self):
        chances = [weight / 100 for _, weight, _ in REELS]
        self.assertAlmostEqual(sum(chances), 1)
        returns = sum(chance**3 * pays for chance, (*_, pays) in zip(chances, REELS)) + sum(3 * chance**2 * (1 - chance) for chance in chances)
        self.assertTrue(0.93 < returns < 0.98, returns)
        self.assertTrue(-40 < self.average(lambda: rich(1_000), lambda me, now: rules.gamble(me, now, "1000"), 60_000) < 20)

    def test_nothing_in_the_shop_sells_for_more_than_it_costs(self):
        for key, item in ITEMS.items():
            if item.price and not item.priceless:
                self.assertLessEqual(item.worth, item.price // 2, key)
        with patch.object(rules, "SURPRISE", 0):
            box = self.average(lambda: Account(1, 0, 0, {"items": {"mystery": 1}}), lambda me, now: rules.use(me, now, "mystery"))
            crate = self.average(lambda: Account(1, 0, 0, {"items": {"crate": 1}}), lambda me, now: rules.use(me, now, "crate"))
        self.assertLess(box + 0.4 * ITEMS["duck"].worth, ITEMS["mystery"].price)
        self.assertLess(crate + 0.4 * ITEMS["gnome"].worth, ITEMS["crate"].price)
        self.assertEqual(sum(chance for chance, _ in rules.SCRATCH), 100)
        self.assertLess(sum(chance * pays for chance, pays in rules.SCRATCH) / 100, ITEMS["scratch"].price)

    def test_bait_maps_and_energy_drinks_are_not_free_money(self):
        kit = {"rod": 1, "net": 1, "shovel": 1, "detector": 1}
        with patch.object(rules, "SURPRISE", 0):
            for name, lure in (("fish", "bait"), ("dig", "map")):
                plain, lured = (self.average(lambda items=items: Account(1, 0, 0, {"items": kit | items}), lambda me, now: rules.gather(me, now, name))
                                for items in ({}, {lure: 1}))
                self.assertTrue(0 < lured - plain < 1.6 * ITEMS[lure].price, (lure, plain, lured))

    def test_every_ending_and_surprise_can_happen(self):
        for ending in SURPRISES:
            rules.happen(rich(0), turn(), ending)
        for key in CHOICES:
            for yes in (True, False):
                for roll in (0.0, 0.99):
                    me = rich(0)
                    self.assertTrue(rules.choose(me, turn(roll), key, yes).text)
                    self.assertGreaterEqual(me.wallet, 0)


class StoreTests(TempFolderCase):
    def test_two_payments_at_once_cannot_spend_the_same_money(self):
        store.change(self.root, 1, [1], lambda accounts: setattr(accounts[0], "wallet", 1_000))
        failures = []

        def pay(target):
            try:
                store.change(self.root, 1, [1, target], lambda accounts: rules.send(*accounts, turn(), "700", "them"))
            except BriefUsageError:
                failures.append(target)
        threads = [threading.Thread(target=pay, args=(target,)) for target in range(2, 8)]
        [thread.start() for thread in threads]
        [thread.join() for thread in threads]
        self.assertEqual(len(failures), 5)
        self.assertEqual(store.look(self.root, 1, 1).wallet, 300)
        self.assertEqual(sum(store.look(self.root, 1, n).wallet for n in range(2, 8) if store.look(self.root, 1, n)), 700 + store.START)

    def test_a_refusal_saves_nothing_for_anyone(self):
        def broken(accounts):
            accounts[0].wallet = 5
            raise BriefUsageError("no")
        with self.assertRaises(BriefUsageError):
            store.change(self.root, 1, [1, 2], broken)
        self.assertIsNone(store.look(self.root, 1, 1))
        with self.assertRaises(ValueError):
            store.change(self.root, 1, [1], lambda accounts: setattr(accounts[0], "wallet", -1))

    def test_erasing_a_profile_deletes_the_account_and_the_export_includes_it(self):
        store.change(self.root, 1, [5], lambda accounts: None)
        exported = privacy.export_profile(self.root, 5)
        self.assertEqual((exported["economy"][0]["guild_id"], exported["economy"][0]["wallet"]), (1, store.START))
        LevelStore(self.root).create()
        privacy.erase_profile(self.root, 5)
        self.assertIsNone(store.look(self.root, 1, 5))

    def test_servers_are_separate_and_deleting_covers_everything(self):
        for guild in (1, 2):
            store.change(self.root, guild, [5, 6], lambda accounts: None)
        with _connection(self.root) as db:
            self.assertEqual([row["guild_id"] for row in store.export(db, 5)], [1, 2])
            store.forget_member(db, 5)
        self.assertIsNone(store.look(self.root, 1, 5))
        store.forget_guild(self.root, 1)
        self.assertEqual((store.richest(self.root, 1), store.richest(self.root, 2)), ([], [(6, store.START)]))


class CommandTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = economy.Economy(self.bot, self.root, Always(0.5))
        self.me, self.them = self.guild.members[5], self.guild.members[4]
        self.ctx = NS(guild=self.guild, author=self.me, channel=self.guild.channel("bots"), clean_prefix="?", bot=self.bot, send=AsyncMock())

    async def call(self, name, *args, **options):
        await getattr(economy.Economy, name).callback(self.cog, self.ctx, *args, **options)
        embed = self.ctx.send.await_args.kwargs.get("embed")
        return embed.description if embed else self.ctx.send.await_args.args[0]

    def press(self, member=None):
        return NS(user=member or self.me, guild=self.guild, channel=self.ctx.channel, response=NS(defer=AsyncMock(), send_message=AsyncMock()),
                  edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))

    async def test_a_new_member_can_claim_work_and_look_at_everything(self):
        self.assertIn("+3,000", await self.call("claim"))
        await self.call("work")
        for name in ("economy", "balance", "wealth", "rich", "milestones", "job", "shop", "inventory", "market"):
            with self.subTest(name=name):
                await self.call(name)
        self.assertIn("🥇", await self.call("rich"))

    async def test_an_owner_can_turn_it_off_and_admins_can_stop_robbing(self):
        await self.cog.change_settings(self.guild, robbing=False, gambling=False)
        with self.assertRaisesRegex(BriefUsageError, "Robbing is off"):
            await self.call("rob", member=self.them)
        with self.assertRaisesRegex(BriefUsageError, "Betting is off"):
            await self.call("slots", "10")
        self.svc.change(self.guild.id, modules={"economy": False})
        with self.assertRaisesRegex(UsageError, "modules economy on"):
            await self.cog.cog_check(self.ctx)
        self.assertEqual(await self.cog.game_won(self.guild, self.me, 50), "")

    async def test_games_and_levels_only_pay_people_who_already_joined_in(self):
        self.assertEqual(await self.cog.game_won(self.guild, self.me, 50), "")
        await self.cog.level_reached(self.guild, self.me, 4)
        self.assertIsNone(await self.cog.account(self.guild, self.me))
        await self.call("claim")
        self.assertIn("+50", await self.cog.game_won(self.guild, self.me, 50))
        await self.cog.level_reached(self.guild, self.me, 4)
        self.assertIn("level 4", await self.call("work"))

    async def test_a_surprise_can_only_be_answered_once(self):
        await self.call("claim")
        before = (await self.cog.account(self.guild, self.me)).worth
        view = economy.SurpriseView(self.ctx, self.cog, rules.Result("👟 Worked.", choice="vending"))
        press = self.press()
        await view.children[0].callback(press)
        await view.children[0].callback(press)
        await view.children[1].callback(press)
        after = (await self.cog.account(self.guild, self.me)).worth
        self.assertEqual(after - before, 250)
        press.edit_original_response.assert_awaited_once()

    async def test_a_crime_can_only_be_picked_once(self):
        await self.call("claim")
        await self.call("crime")
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertEqual(len(view.children), 3)
        press = self.press()
        for button in view.children:
            await button.callback(press)
        account = await self.cog.account(self.guild, self.me)
        self.assertEqual(account.counts.get("crime", 0) + account.counts.get("caught", 0), 1)

    async def test_buttons_follow_the_servers_access_limits(self):
        await self.call("economy")
        view, press = self.ctx.send.await_args.kwargs["view"], self.press()
        with patch.object(economy.access, "require", side_effect=UsageError("limited here")):
            await view.buttons["work"].callback(press)
        press.followup.send.assert_awaited_once_with("limited here", ephemeral=True)
        self.assertIsNone(await self.cog.account(self.guild, self.me))
        press = self.press()
        await view.buttons["work"].callback(press)
        self.assertTrue(view.buttons["work"].disabled)
        self.assertEqual((await self.cog.account(self.guild, self.me)).counts["work"], 1)

    async def test_a_role_that_cannot_be_given_is_refunded(self):
        role = self.guild.mod
        await self.call("claim")
        await self.cog.change_settings(self.guild, roles={str(role.id): 1_000})
        before = (await self.cog.account(self.guild, self.me)).wallet
        self.me.roles, self.me.add_roles = [], AsyncMock(side_effect=discord.HTTPException(NS(status=403, reason="no"), "no"))
        with patch.object(economy, "role_problems", return_value=[]):
            self.assertIn("back", await self.call("buy", item=role.name))
            self.assertEqual((await self.cog.account(self.guild, self.me)).wallet, before)
            self.me.add_roles = AsyncMock()
            await self.call("buy", item=role.name)
        self.me.add_roles.assert_awaited_once()
        self.assertEqual((await self.cog.account(self.guild, self.me)).wallet, before - 1_000)

    async def test_a_heist_needs_a_crew_and_everyone_pays_their_share(self):
        with self.assertRaisesRegex(BriefUsageError, "to join"):
            await self.call("heist")
        for member in (self.me, self.them):
            await self.cog.do("claim", self.guild, member)
        before = (await self.cog.account(self.guild, self.me)).worth
        with patch.object(economy.Crew, "wait", AsyncMock()):
            self.assertIn("at least two", await self.call("heist"))
        self.assertEqual((await self.cog.account(self.guild, self.me)).worth, before)
        with patch.object(economy.Crew, "wait", autospec=True, side_effect=self.join):
            self.assertIn(self.them.mention, await self.call("heist"))
        self.assertGreater((await self.cog.account(self.guild, self.them)).ready["heist"], NOW - 10**9)
        self.assertEqual(self.cog.planning, set())

    async def join(self, crew):
        crew.players.append(self.them)

    async def test_the_owner_can_set_money_items_and_cooldowns(self):
        them = self.them
        await self.call("set_money", them, "5000")
        await self.call("set_money", them, "0", "bank")
        await self.call("set_item", them, item="coffee 3")
        await self.call("set_wait", them, "work", time="2h")
        account = await self.cog.account(self.guild, them)
        self.assertEqual((account.wallet, account.bank, account.items), (5_000, 0, {"coffee": 3}))
        with self.assertRaisesRegex(BriefUsageError, "work again"):
            await self.cog.do("work", self.guild, them)
        with patch.object(economy.MemberReference, "convert", AsyncMock(return_value=them)):
            await self.call("clear_waits", "someone", "work")
        await self.cog.do("work", self.guild, them)
        await self.call("set_item", them, item="coffee 0")
        self.assertEqual((await self.cog.account(self.guild, them)).items.get("coffee", 0), 0)
        for name, args, options in (("set_money", (them, "5", "pocket"), {}), ("set_item", (them,), {"item": "moon 2"}),
                                    ("set_wait", (them, "sleep"), {"time": "2h"}), ("set_wait", (them, "work"), {"time": "90d"})):
            with self.subTest(name=name), self.assertRaises(BriefUsageError):
                await self.call(name, *args, **options)

    async def test_setting_money_to_nan_only_pretends_to_work(self):
        await self.call("set_money", self.them, "500")
        said = await self.call("set_money", self.them, "NaN")
        self.assertTrue("**NaN**" in said and said.endswith("😉"), said)
        self.assertEqual((await self.cog.account(self.guild, self.them)).wallet, 500)

    async def test_the_universe_follows_the_setting_for_who_can_have_it(self):
        with patch.dict("os.environ", {"ACTUALIC_UNIVERSE_OWNERS": f"1, {self.me.id}"}):
            self.assertIn("The Universe", await self.call("buy", item="the universe"))
            with self.assertRaisesRegex(BriefUsageError, "Nice try"):
                await self.call("set_item", self.them, item="universe")
        self.assertEqual((await self.cog.account(self.guild, self.me)).items, {"universe": 1})
        await self.call("shop")
        pages = self.ctx.send.await_args.kwargs["view"].sections
        self.assertIn("🌌 **The Universe** · NaN", " ".join(page.description for _, page, _ in pages))

    async def test_the_owner_can_change_or_clear_cooldowns_for_everyone(self):
        await self.call("cooldown", "work", time="10m")
        self.assertIn("Usually", await self.call("cooldown"))
        await self.cog.do("work", self.guild, self.me)
        await self.cog.do("claim", self.guild, self.them)
        account = await self.cog.account(self.guild, self.me)
        self.assertTrue(0 < account.ready["work"] - self.cog.turn(self.guild.id).now <= 600)
        self.assertIn("2 people", await self.call("clear_waits", "everyone"))
        await self.cog.do("work", self.guild, self.me)
        await self.cog.do("claim", self.guild, self.them)
        self.assertEqual((await self.cog.account(self.guild, self.them)).data["streak"], 2)
        before = (await self.cog.account(self.guild, self.them)).wallet
        await self.call("payall", "1k")
        self.assertEqual((await self.cog.account(self.guild, self.them)).wallet, before + 1_000)
        await self.call("cooldown", "reset")
        self.assertEqual(self.cog.turn(self.guild.id).waits, {})

    def test_owner_commands_are_only_for_the_server_owner(self):
        for name in ("set", "item", "payall", "cooldown", "wait", "ready"):
            self.assertTrue(owner_settings_only(economy.Economy.economy.get_command(name)), name)
        self.assertFalse(owner_settings_only(economy.Economy.economy.get_command("peace")))

    async def test_the_shop_has_a_button_for_every_section(self):
        await self.call("shop")
        view = self.ctx.send.await_args.kwargs["view"]
        for number, (name, keys) in enumerate(SECTIONS.items()):
            press = NS(guild=None, channel=None, response=NS(edit_message=AsyncMock()))
            await view.turn_to(number)(press)
            self.assertEqual([option.value for option in view.menu.options], list(keys))
            labels = [item.label for item in view.children if isinstance(item, discord.ui.Button)]
            self.assertEqual(labels, list(SECTIONS))
            self.assertIn(name, press.response.edit_message.await_args.kwargs["embed"].title)

    async def test_resetting_asks_first_and_checks_the_person_is_still_an_administrator(self):
        await self.call("claim")
        self.ctx.author = self.guild.members[99]
        await self.call("reset", None)
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertIsNotNone(await self.cog.account(self.guild, self.me))
        with patch.object(economy, "has_permission", return_value=False):
            self.assertIn("nothing changed", (await view.on_accept()).description)
        with patch.object(economy, "has_permission", return_value=True):
            self.assertIn("1 account ", (await view.on_accept()).description)
        self.assertIsNone(await self.cog.account(self.guild, self.me))

    def test_settings_commands_are_for_administrators(self):
        for name in ("currency", "robbing", "gambling", "give", "take", "role", "reset"):
            command = economy.Economy.economy.get_command(name)
            self.assertTrue(any("has_guild_permissions" in check.__qualname__ for check in command.checks), name)

    def test_a_number_can_come_before_or_after_the_name(self):
        for text, parts in (("rubber duck 3", ("rubber duck", 3)), ("2 coffee", ("coffee", 2)), ("coffee x5", ("coffee", 5)), ("moon", ("moon", None))):
            self.assertEqual(economy.split_number(text), parts)
