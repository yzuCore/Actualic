import re
from dataclasses import dataclass, field
from random import Random

from community.economy_store import MOST
from community.economy_world import (
    CHOICES, CRIMES, DAILY, DIRT, FISH, HEIST_LOSE, HEIST_WIN, ITEMS, JOBS, MILESTONES, MONTHLY, NO_BITE, NO_FIND, PETS, REELS,
    ROB_LOSE, ROB_WIN, SECTIONS, SHOP, SURPRISES, WEEKLY,
)
from core.command_ui import BriefUsageError

MINUTE, HOUR, DAY = 60, 3600, 86400
WAITS = {"work": 30 * MINUTE, "crime": 45 * MINUTE, "fish": 10 * MINUTE, "dig": 10 * MINUTE, "rob": 3 * HOUR, "heist": HOUR,
         "weekly": 7 * DAY, "monthly": 30 * DAY}
SHIELD = 6 * HOUR
LUCK = 1.25
SURPRISE = 0.1
BIGGEST_BET = 10_000
SENDING = 25_000
GAMES = 500
A_DAY = {"coffee": 3, "energy": 3, "disguise": 2}
TRAP = 300
SCRATCH = ((60, 0), (25, 200), (10, 500), (4, 1_000), (1, 5_000))
BY_ITSELF = {*SECTIONS["Tools"], *SECTIONS["Staying safe"], "bait", "map"} - {"vault"}
STAKE = 500
WORDS = {"k": 1_000, "m": 1_000_000}


@dataclass
class Turn:
    guild: int
    now: int
    rng: Random
    symbol: str = "🪙"
    prefix: str = "?"
    waits: dict = field(default_factory=dict)
    betting: bool = True

    def after(self, name):
        return self.now + self.waits.get(name, WAITS[name])

    @property
    def day(self):
        return self.now // DAY

    @property
    def golden(self):
        return Random(f"golden {self.guild} {self.day}").randrange(24) == self.now % DAY // HOUR

    def money(self, amount):
        return f"**{amount:,}** {self.symbol}"

    def moved(self, amount):
        return f"**{'+' if amount >= 0 else '-'}{abs(amount):,}** {self.symbol}"


@dataclass
class Result:
    text: str
    good: bool | None = None
    notes: list = field(default_factory=list)
    choice: str | None = None


def amount_of(text, have):
    word = text.casefold().replace(",", "").strip()
    if word in {"all", "max"}:
        amount = have
    elif word == "half":
        amount = have // 2
    elif found := re.fullmatch(r"(\d{1,3})%", word):
        amount = have * min(100, int(found[1])) // 100
    elif found := re.fullmatch(r"(\d{1,13}(?:\.\d{1,3})?)([km]?)", word):
        amount = int(float(found[1]) * WORDS.get(found[2], 1))
    else:
        raise BriefUsageError("Type an amount, such as `500`, `2.5k`, `half` or `all`.")
    if amount < 1:
        raise BriefUsageError("You don't have any to use." if have < 1 else "Use at least 1.")
    if amount > MOST:
        raise BriefUsageError("That's more money than there is.")
    return amount


def wait(me, name, turn, words):
    ready = me.ready.get(name, 0)
    if ready > turn.now:
        raise BriefUsageError(f"{words} <t:{ready}:R>.")


def lucky(me, turn):
    return LUCK if me.data.get("luck", 0) > turn.now else 1


def odds(me, turn, chance):
    return min(100, chance * lucky(me, turn) * (1.1 if me.items.get("mask") else 1))


def today(me, name, turn):
    day, used = me.data.get(name, (0, 0))
    return used if day == turn.day else 0


def spend_today(me, name, turn, amount):
    me.data[name] = [turn.day, today(me, name, turn) + amount]


def fined(me, turn, most):
    amount, notes = turn.rng.randint(most // 2, most), []
    if me.take("lawyer"):
        amount //= 2
        notes.append("Your lawyer got it halved.")
    paid = me.pay(amount)
    me.add("lost", paid)
    return paid, notes


def job_of(me):
    return me.data.get("job", "dogwalker")


def work(me, turn):
    wait(me, "work", turn, "You've just finished a shift. You can work again")
    job, rng = JOBS[job_of(me)], turn.rng
    luck, pay = rng.random(), rng.randint(job.low, job.high)
    lines = job.great if luck < 0.1 else job.bad if luck < 0.25 else job.good
    pay = pay * 2 if lines is job.great else pay * 2 // 5 if lines is job.bad else pay
    pay += pay * (10 * bool(me.items.get("shoes")) + 15 * bool(me.items.get("suit"))) // 100
    result = Result("", True)
    if turn.golden:
        pay = pay * 3 // 2
        result.notes.append("☀️ Golden hour: work pays half as much again.")
    me.ready["work"] = turn.after("work")
    me.add("work")
    result.text = f"{job.emoji} " + rng.choice(lines).replace("{pay}", turn.moved(me.earn(pay)))
    for key, offered in JOBS.items():
        if offered.shifts and offered.shifts == me.counts["work"]:
            result.notes.append(f"{offered.emoji} New job: {offered.name}. Take it with {turn.prefix}job {key}")
    return surprise(me, turn, result)


def take_job(me, turn, name):
    key = next((key for key, job in JOBS.items() if name.casefold().replace(" ", "") in {key, job.name.casefold().replace(" ", "")}), None)
    if key is None:
        raise BriefUsageError("There's no job called that.")
    job, shifts = JOBS[key], me.counts.get("work", 0)
    if shifts < job.shifts:
        raise BriefUsageError(f"{job.name} needs {job.shifts} shifts, and you've worked {shifts}.")
    if job_of(me) == key:
        raise BriefUsageError(f"That's already your job. Try `{turn.prefix}work`.")
    me.data["job"] = key
    return Result(f"{job.emoji} You start as a **{job.name}** today.", True)


def daily(me, turn, married=False):
    last = me.data.get("daily")
    if last == turn.day:
        raise BriefUsageError(f"You've had today's. The next one is <t:{(turn.day + 1) * DAY}:R>.")
    result, missed = Result("", True), turn.day - last - 1 if last is not None else None
    if missed == 1 and me.data.get("streak", 0) > 1 and me.take("snooze"):
        missed = 0
        result.notes.append("⏰ Your snooze button saved your streak.")
    streak = me.data.get("streak", 0) + 1 if missed == 0 else 1
    me.data |= {"daily": turn.day, "streak": streak, "best": max(streak, me.data.get("best", 0))}
    amount = 400 + 50 * min(streak - 1, 12) + 100 * bool(me.items.get("piggy"))
    if married:
        amount += amount // 10
        result.notes.append("💍 Your spouse chipped in 10%.")
    result.text = f"📅 {turn.rng.choice(DAILY)} {turn.moved(me.earn(amount))}"
    if streak > 1:
        result.notes.insert(0, f"🔥 {streak} days in a row")
    if streak % 7 == 0:
        me.give("mystery")
        result.notes.append(f"🎁 A mystery box for the week. Open it with {turn.prefix}use mystery")
    return result


def regular(me, turn, name):
    line, emoji, amount = (WEEKLY, "🗓️", 3_000) if name == "weekly" else (MONTHLY, "🧾", 12_000)
    wait(me, name, turn, f"You've had your {name} one. The next is")
    me.ready[name] = turn.after(name)
    return Result(f"{emoji} {line} {turn.moved(me.earn(amount))}", True)


def claim(me, turn, married=False):
    done = []
    for take in (lambda: daily(me, turn, married), lambda: regular(me, turn, "weekly"), lambda: regular(me, turn, "monthly")):
        try:
            done.append(take())
        except BriefUsageError:
            pass
    if not done:
        raise BriefUsageError(f"Nothing to claim yet. The next one is <t:{min((turn.day + 1) * DAY, me.ready['weekly'], me.ready['monthly'])}:R>.")
    return Result("\n".join(result.text for result in done), True, [note for result in done for note in result.notes])


def pull(turn, table):
    roll = turn.rng.random() * 100
    for chance, key in table:
        roll -= chance
        if roll < 0:
            return key
    return None


def gather(me, turn, name):
    tool, table, empty, done, lure, second, faster = (
        ("rod", FISH, NO_BITE, "caught", "bait", "net", "boat") if name == "fish" else
        ("shovel", DIRT, NO_FIND, "dug up", "map", "detector", "drill"))
    if not me.items.get(tool):
        raise BriefUsageError(f"You need a {ITEMS[tool].name.lower()} first. Get one with `{turn.prefix}buy {tool}`.")
    wait(me, name, turn, "The fish need a minute. Try again" if name == "fish" else "Your back needs a rest. Dig again")
    me.ready[name] = turn.now + (turn.after(name) - turn.now) // (2 if me.items.get(faster) else 1)
    found, notes = pull(turn, table), []
    if me.take(lure):
        found = max(found or table[1][1], pull(turn, table) or table[1][1], key=lambda key: ITEMS[key].worth)
        notes.append(f"{ITEMS[lure].emoji} Your {ITEMS[lure].name.lower()} helped.")
    if found is None and lucky(me, turn) > 1:
        found = pull(turn, table)
    if found is None:
        return surprise(me, turn, Result(f"{ITEMS[tool].emoji} {turn.rng.choice(empty)}"))
    item = ITEMS[found]
    me.give(found)
    me.add(name)
    result = Result(f"{item.emoji} You {done} **{an(item.name)}**. {item.text}", True, notes)
    if me.items.get(second) and turn.rng.random() < 0.25 and (extra := pull(turn, table)):
        me.give(extra)
        result.notes.append(f"{ITEMS[second].emoji} Your {ITEMS[second].name.lower()} found {an(ITEMS[extra].name)} too.")
    if me.counts[name] == 1:
        result.notes.append(f"Sell what you find with {turn.prefix}sell all")
    return surprise(me, turn, result)


def an(name):
    if name.casefold().startswith("the "):
        return name[0].lower() + name[1:]
    return f"{'an' if name[0] in 'AEIOU' else 'a'} {name.lower()}"


def crime(me, turn, key):
    wait(me, "crime", turn, "Lie low for a bit. You can try something else")
    plan = CRIMES[key]
    me.ready["crime"] = turn.after("crime")
    if turn.rng.random() * 100 < odds(me, turn, plan.chance):
        me.add("crime")
        if key == "moonheist":
            me.add("moonheist")
        return Result(f"{plan.emoji} " + turn.rng.choice(plan.win).replace("{pay}", turn.moved(me.earn(turn.rng.randint(plan.low, plan.high)))), True)
    me.add("caught")
    if me.take("alibi"):
        return Result(f"{plan.emoji} You were caught, but your alibi held up. Nobody asked why it was laminated.")
    paid, notes = fined(me, turn, plan.fine)
    if not paid:
        notes.append("You had nothing for them to take.")
    return Result(f"{plan.emoji} " + turn.rng.choice(plan.lose).replace("{pay}", turn.moved(-paid)), False, notes)


def rob(me, them, turn, name):
    if them is None or them.wallet < 200:
        raise BriefUsageError(f"{name} isn't carrying enough to be worth it.")
    if me.data.get("peace"):
        raise BriefUsageError(f"You've chosen a quiet life. Change that with `{turn.prefix}economy peace off`.")
    if them.data.get("peace"):
        raise BriefUsageError(f"{name} has chosen a quiet life, so they can't be robbed.")
    if me.worth < 250:
        raise BriefUsageError(f"Have at least {turn.money(250)} first, in case you have to pay it back.")
    wait(me, "rob", turn, "They're still looking for you. You can rob someone")
    wait(them, "robbed", turn, f"{name} was robbed not long ago. Leave them alone until")
    me.ready["rob"] = turn.after("rob")
    if them.take("padlock"):
        them.tell("🔒 Somebody tried to rob you. Your padlock stopped them and broke.")
        return Result(f"🔒 {name} has a padlock. **Had** a padlock, it's broken now, but you got nothing.", False)
    if them.take("trap"):
        paid = me.pay(TRAP)
        me.add("lost", paid)
        them.wallet += paid
        them.tell(f"🪤 Somebody tried to rob you and found your mousetrap. They paid you {turn.money(paid)}.")
        return Result(f"🪤 Snap. {name} keeps a mousetrap in there. You paid them {turn.money(paid)} to let go.", False)
    if them.items.get("dog") and turn.rng.random() < 0.25:
        them.tell("🐕‍🦺 Somebody tried to rob you. Your dog saw them off.")
        return Result(f"🐕‍🦺 {name} has a dog. You left quickly, with nothing.", False)
    if turn.rng.random() * 100 < odds(me, turn, 40):
        amount = min(10_000, them.wallet * turn.rng.randint(10, 35) // 100) // (2 if them.items.get("chain") else 1)
        them.wallet -= amount
        them.add("lost", amount)
        them.ready["robbed"] = turn.now + SHIELD
        them.tell(f"🧤 Somebody robbed you of {turn.money(amount)}. The bank is safer.")
        me.add("rob")
        return Result("🧤 " + say(turn, ROB_WIN, name, turn.moved(me.earn(amount))), True)
    paid, notes = fined(me, turn, min(5_000, 300 + me.wallet // 20))
    them.wallet += paid
    them.tell(f"💪 Somebody tried to rob you and ended up paying you {turn.money(paid)}.")
    me.add("caught")
    return Result("🚔 " + say(turn, ROB_LOSE, name, turn.money(paid)), False, notes)


def say(turn, lines, target, pay):
    return turn.rng.choice(lines).replace("{target}", target).replace("{pay}", pay)


def bet_of(me, text):
    amount = amount_of(text, min(me.wallet, BIGGEST_BET))
    if amount > BIGGEST_BET:
        raise BriefUsageError(f"The most you can bet at once is {BIGGEST_BET:,}.")
    if amount > me.wallet:
        raise BriefUsageError(f"You only have {me.wallet:,} in your wallet.")
    return amount


def settle(me, back, bet):
    me.wallet -= bet
    if back > bet:
        me.wallet += bet
        me.earn(back - bet)
    else:
        me.wallet += back
        me.add("lost", bet - back)
    me.add("bets")
    return back - bet


def gamble(me, turn, text):
    bet = bet_of(me, text)
    yours, mine = ([turn.rng.randint(1, 6) for _ in range(2)] for _ in range(2))
    rolls = f"🎲 You rolled **{sum(yours)}**, Actualic rolled **{sum(mine)}**."
    if sum(yours) == sum(mine):
        fee = -(-bet // 10)
        return Result(f"{rolls} A draw, so Actualic keeps a tenth. {turn.moved(settle(me, bet - fee, bet))}")
    won = sum(yours) > sum(mine)
    return Result(f"{rolls} {turn.moved(settle(me, bet * 2 if won else 0, bet))}", won)


def spin(rng):
    return rng.choices([symbol for symbol, *_ in REELS], [weight for _, weight, _ in REELS], k=3)


def slots_pay(reels):
    if len(set(reels)) == 1:
        return next(pays for symbol, _, pays in REELS if symbol == reels[0])
    return 1 if len(set(reels)) == 2 else 0


def slots(me, turn, text):
    bet = bet_of(me, text)
    reels = spin(turn.rng)
    pays = slots_pay(reels)
    change = settle(me, bet * pays, bet)
    ending = {0: "Nothing. The machine hums.", 1: "A pair. You get your bet back."}.get(pays, f"Three in a row! That pays **{pays}×**.")
    if pays > 1:
        me.add("jackpot")
    return Result(f"### {' '.join(reels)}\n{ending}" + (f" {turn.moved(change)}" if change else ""), None if pays == 1 else pays > 1)


def heist_chance(size):
    return min(75, 35 + 8 * (size - 1))


def heist(accounts, turn):
    crew = [person for person in accounts if person.worth >= STAKE and person.ready.get("heist", 0) <= turn.now]
    made = {person.member: None for person in accounts}
    if len(crew) < 2:
        return None, "", made
    won = turn.rng.random() * 100 < heist_chance(len(crew))
    for person in crew:
        person.ready["heist"] = turn.after("heist")
        person.pay(STAKE)
        back = turn.rng.randint(900, 1_800) if won else STAKE if turn.rng.random() < 0.25 else 0
        if back > STAKE:
            person.wallet += STAKE
            person.earn(back - STAKE)
            person.add("heist")
        else:
            person.wallet += back
            person.add("lost", STAKE - back)
        made[person.member] = back - STAKE
    return won, turn.rng.choice(HEIST_WIN if won else HEIST_LOSE), made


def surprise(me, turn, result):
    if turn.rng.random() >= SURPRISE:
        return result
    if turn.rng.random() < 0.4:
        result.choice = turn.rng.choice(list(CHOICES))
        return result
    result.notes.append("✨ " + happen(me, turn, turn.rng.choice(SURPRISES)))
    return result


def happen(me, turn, ending):
    words, low, high, item = ending
    amount = turn.rng.randint(low, high)
    if amount > 0:
        me.earn(amount)
    elif amount < 0:
        amount = -me.pay(-amount)
        me.add("lost", -amount)
    if item:
        me.give(item)
    return words.replace("{pay}", turn.moved(amount))


def choose(me, turn, key, yes):
    _, chance, first, second = CHOICES[key].yes if yes else CHOICES[key].no
    ending = first if turn.rng.random() * 100 < chance else second
    if key == "trenchcoat" and yes and me.worth < -ending[1]:
        return Result("🕵️ You can't afford it. They sigh and close the coat.")
    if key == "wallet" and yes:
        me.add("honest")
    before, had = me.worth, sum(me.items.values())
    text = happen(me, turn, ending)
    better = me.worth > before or sum(me.items.values()) > had
    return Result(f"{CHOICES[key].text.split()[0]} {text}", True if better else False if me.worth < before else None)


def deposit(me, turn, text):
    amount, space = amount_of(text, me.wallet), max(0, me.room - me.bank)
    if amount > me.wallet:
        raise BriefUsageError(f"You only have {me.wallet:,} in your wallet.")
    if not space:
        raise BriefUsageError(f"Your bank is full. A `{turn.prefix}buy vault` makes more room.")
    amount = min(amount, space)
    me.wallet -= amount
    me.bank += amount
    return Result(f"🏦 {turn.money(amount)} put away. The bank has {turn.money(me.bank)} of {me.room:,}.", True)


def withdraw(me, turn, text):
    amount = amount_of(text, me.bank)
    if amount > me.bank:
        raise BriefUsageError(f"You only have {me.bank:,} in the bank.")
    me.bank -= amount
    me.wallet += amount
    return Result(f"👛 {turn.money(amount)} taken out. You're carrying {turn.money(me.wallet)}.", True)


def send(me, them, turn, text, name):
    amount = amount_of(text, me.wallet)
    if amount > me.wallet:
        raise BriefUsageError(f"You only have {me.wallet:,} in your wallet.")
    if today(me, "sent", turn) + amount > SENDING:
        raise BriefUsageError(f"You can send {SENDING:,} a day, and you have {SENDING - today(me, 'sent', turn):,} left today.")
    if today(them, "got", turn) + amount > SENDING:
        raise BriefUsageError(f"{name} can't be sent that much more today. The limit is {SENDING:,} a day.")
    spend_today(me, "sent", turn, amount)
    spend_today(them, "got", turn, amount)
    me.wallet -= amount
    me.add("gave", amount)
    them.wallet += amount
    them.tell(f"💌 Somebody sent you {turn.money(amount)}.")
    return Result(f"💸 You sent {name} {turn.money(amount)}.", True)


def item_of(text):
    word = re.sub(r"[^a-z0-9]", "", text.casefold())
    names = {key: re.sub(r"[^a-z0-9]", "", item.name.casefold()) for key, item in ITEMS.items()}
    for key, name in names.items():
        if word in {key, name, name + "s", name.removeprefix("the")}:
            return key
    close = [key for key, name in names.items() if len(word) > 2 and word in name]
    if len(close) == 1:
        return close[0]
    raise BriefUsageError("There's nothing called that.")


def price(turn, key):
    item = ITEMS[key]
    if not item.market:
        return item.worth
    return max(1, round(item.worth * Random(f"price {turn.guild} {turn.day} {key}").uniform(0.75, 1.35)))


def buy(me, turn, key, number=1, chosen=False):
    item = ITEMS[key]
    if key not in SHOP:
        raise BriefUsageError("That isn't for sale. You have to find one.")
    if key == "scratch":
        need_betting(turn)
    if number < 1:
        raise BriefUsageError("Buy at least 1.")
    if me.items.get(key, 0) + number > item.most:
        raise BriefUsageError(f"You can have {item.most} of those at once." if item.most > 1 else "You only need one of those.")
    if item.priceless and chosen:
        me.give(key)
        return Result(f"{item.emoji} **{item.name}** for **NaN** {turn.symbol}.", True, ["You actually did it."])
    if item.priceless:
        raise BriefUsageError(f"That's {item.costs}, and you're carrying {me.wallet:,}.\n-# Nice try!")
    cost = item.price * number
    if cost > me.wallet:
        more = " Take some out of the bank first." if cost <= me.worth else ""
        raise BriefUsageError(f"That's {cost:,}, and you're carrying {me.wallet:,}.{more}")
    me.wallet -= cost
    me.add("spent", cost)
    me.give(key, number)
    many = f"{number} × {item.name}" if number > 1 else item.name
    return Result(f"{item.emoji} **{many}** for {turn.money(cost)}.", True, [plain_text(item.text)])


def plain_text(text):
    return text.replace("`", "")


def sell(me, turn, text, number=None):
    if text.casefold() in {"all", "everything", "loot"}:
        sold = {key: count for key, count in me.items.items() if ITEMS[key].market}
        if not sold:
            raise BriefUsageError("You haven't found anything to sell yet.")
    else:
        key = item_of(text)
        have = me.items.get(key, 0)
        number = have if number is None else number
        if not have or number > have:
            raise BriefUsageError(f"You have {have} of those." if have else "You don't have one of those.")
        if number < 1:
            raise BriefUsageError("Sell at least 1.")
        if not price(turn, key):
            raise BriefUsageError("Nobody wants to buy that second-hand.")
        sold = {key: number}
    total = sum(price(turn, key) * count for key, count in sold.items())
    for key, count in sold.items():
        me.take(key, count)
    total = me.earn(total)
    many = ", ".join(f"{ITEMS[key].emoji} {count}" for key, count in sold.items())
    return Result(f"🤝 Sold {many} for {turn.money(total)}.", True)


def need_betting(turn):
    if not turn.betting:
        raise BriefUsageError("Betting is off in this server.")


def again(me, turn, key, *names):
    waiting = [name for name in names if me.ready.get(name, 0) > turn.now]
    if not waiting:
        raise BriefUsageError("You don't have to wait for anything it helps with. Save it for later.")
    if any(me.ready[name] > turn.now + max(WAITS[name], turn.waits.get(name, 0)) for name in waiting):
        raise BriefUsageError("That won't help. The server owner set this wait.")
    if today(me, key, turn) >= A_DAY[key]:
        raise BriefUsageError("Your hands are shaking. No more today." if key != "disguise" else "They know your face now. No more today.")
    spend_today(me, key, turn, 1)
    for name in waiting:
        me.ready[name] = 0


def use(me, turn, key):
    item = ITEMS[key]
    if not me.items.get(key):
        raise BriefUsageError("You don't have one of those.")
    if key == "coffee":
        again(me, turn, key, "work")
        words = "Your eyes are open. All of them. You can work again."
    elif key == "energy":
        again(me, turn, key, "fish", "dig")
        words = "It tastes of blue. You can fish and dig again."
    elif key == "disguise":
        again(me, turn, key, "crime")
        words = "Nobody recognises you. Not even your mum. You can try another crime."
    elif key == "scratch":
        need_betting(turn)
        prize = turn.rng.choices([pays for _, pays in SCRATCH], [weight for weight, _ in SCRATCH], k=1)[0]
        words = f"Three in a row! {turn.moved(me.earn(prize))}" if prize else "Scratch, scratch. Nothing. You've got silver under your nails."
    elif key in {"clover", "horseshoe"}:
        if lucky(me, turn) > 1:
            raise BriefUsageError(f"You're already lucky until <t:{me.data['luck']}:t>.")
        me.data["luck"] = turn.now + HOUR * (6 if key == "horseshoe" else 1)
        words = f"You feel lucky until <t:{me.data['luck']}:t>."
    elif key == "vault":
        me.add("vault")
        words = f"Your bank now has room for {turn.money(me.room)}."
    elif key == "mystery":
        words = open_box(me, turn)
    elif key == "crate":
        words = open_crate(me, turn)
    elif key in {"rod", "shovel"}:
        raise BriefUsageError(f"Try `{turn.prefix}{'fish' if key == 'rod' else 'dig'}`.")
    elif key in BY_ITSELF:
        raise BriefUsageError("That works by itself when you need it.")
    elif item.used:
        words = turn.rng.choice(item.used)
        if item.stays:
            return Result(f"{item.emoji} {words}")
    else:
        raise BriefUsageError("You look at it for a while. Nice.")
    me.take(key)
    return Result(f"{item.emoji} {words}", True)


def open_box(me, turn):
    roll = turn.rng.random()
    if roll < 0.45:
        return f"Inside: money! {turn.moved(me.earn(turn.rng.randint(200, 900)))}"
    if roll < 0.70:
        key = turn.rng.choice(("padlock", "clover", "coffee", "lawyer", "snooze"))
    elif roll < 0.85:
        key = "duck"
    elif roll < 0.95:
        return f"Inside: a LOT of money! {turn.moved(me.earn(turn.rng.randint(1_500, 2_500)))}"
    else:
        return "Inside: packing peanuts. You eat one. Mistake."
    me.give(key)
    return f"Inside: **{an(ITEMS[key].name)}** {ITEMS[key].emoji}"


def open_crate(me, turn):
    roll = turn.rng.random()
    if roll < 0.45:
        return f"Inside: money, in very small coins! {turn.moved(me.earn(turn.rng.randint(2_500, 4_500)))}"
    if roll < 0.55:
        return f"Inside: somebody's life savings! {turn.moved(me.earn(turn.rng.randint(8_000, 12_000)))}"
    if roll > 0.95:
        return "Inside: a smaller crate. Inside that: a note saying \"sorry\"."
    key = turn.rng.choice(("horseshoe", "alibi", "trap", "vault", "gnome"))
    me.give(key)
    return f"Inside: **{an(ITEMS[key].name)}** {ITEMS[key].emoji}"


def set_money(me, turn, text, place):
    have = getattr(me, place)
    amount = 0 if text.strip() == "0" else amount_of(text, have)
    if me.worth - have + amount > MOST:
        raise BriefUsageError("That's more money than there is.")
    setattr(me, place, amount)
    return amount


def set_item(me, key, number, chosen=False):
    if number and ITEMS[key].priceless and not chosen:
        raise BriefUsageError(f"Nobody can have {ITEMS[key].name}.\n-# Nice try!")
    if number > ITEMS[key].most:
        raise BriefUsageError(f"Someone can have {ITEMS[key].most} of those at most.")
    me.items.pop(key, None)
    if number:
        me.give(key, number)


def clear_waits(me, turn, names):
    for name in names:
        if name != "daily":
            me.ready.pop(name, None)
        elif me.data.get("daily") == turn.day:
            me.data["daily"] = turn.day - 1


def progress(me, milestone):
    if milestone.count == "worth":
        return me.worth
    if milestone.count == "streak":
        return me.data.get("best", 0)
    if milestone.count == "kinds":
        return len(me.items)
    if milestone.count == "pets":
        return sum(pet in me.items for pet in PETS)
    return me.counts.get(milestone.count, 0)


def reach(me, turn):
    badges, lines = me.data.setdefault("milestones", {}), []
    for key, milestone in MILESTONES.items():
        if key not in badges and progress(me, milestone) >= milestone.goal:
            badges[key] = turn.now
            lines.append(f"{milestone.emoji} Milestone: **{milestone.name}** {turn.moved(me.earn(milestone.reward))}")
    return lines


def finish(me, turn, result):
    result.notes += reach(me, turn)
    result.notes += me.data.pop("news", [])
    return result


def won_game(me, turn, amount):
    me.add("games")
    amount = min(amount, GAMES - today(me, "games_paid", turn))
    if amount <= 0:
        return 0
    spend_today(me, "games_paid", turn, amount)
    return me.earn(amount)


def levelled_up(me, turn, level):
    amount = min(500, 50 + 10 * level)
    me.earn(amount)
    me.tell(f"⬆️ You got {turn.money(amount)} for reaching level {level:,}.")
