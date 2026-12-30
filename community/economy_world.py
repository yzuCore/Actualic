from dataclasses import dataclass
from math import inf, nan


@dataclass(frozen=True)
class Job:
    name: str
    emoji: str
    shifts: int
    low: int
    high: int
    good: tuple
    great: tuple
    bad: tuple


JOBS = {
    "dogwalker": Job("Dog walker", "🐕", 0, 120, 220, (
        "Four dogs, one lead, no survivors. Your arms hurt. {pay}",
        "Biscuit only stopped to smell 41 lamp posts today. {pay}",
        "The poodle has a better coat than you and it knows it. {pay}",
    ), ("A greyhound's owner turned out to be very rich and very grateful. {pay}",
        "You found a lost dog on the way. The reward was real! {pay}"),
        ("You walked the wrong dog. It enjoyed itself, at least. {pay}",
         "It rained sideways and Biscuit refused to leave the porch. {pay}")),
    "barista": Job("Barista", "☕", 10, 150, 270, (
        "You spelled \"Steve\" right on the first try. {pay}",
        "Someone ordered a decaf triple shot. You didn't ask. {pay}",
        "Your latte art was meant to be a swan. They said \"nice potato\". {pay}",
    ), ("A film crew bought coffee for sixty people. {pay}",
        "Someone paid with a big note and said \"keep it\". {pay}"),
        ("The milk steamer won today. {pay}",
         "You gave a customer oat milk instead of oat milk. They could tell. {pay}")),
    "busker": Job("Busker", "🎸", 10, 40, 480, (
        "You played the same four chords for three hours. People loved it. {pay}",
        "A pigeon danced. The pigeon got more applause. {pay}",
        "Somebody asked for a song you don't know, so you made one up. {pay}",
    ), ("Your set went viral. The hat overflowed! {pay}",
        "A wedding party adopted you for the afternoon. {pay}"),
        ("Someone tipped you in buttons. {pay}",
         "The bagpiper across the road is louder than you. {pay}")),
    "courier": Job("Courier", "🚲", 25, 200, 340, (
        "Every parcel arrived. Most of them at the right house. {pay}",
        "You delivered a sofa by bike. Nobody saw it, but you did it. {pay}",
        "\"Leave it with a neighbour.\" The neighbour was a goose. {pay}",
    ), ("Express delivery across town in nine minutes. Bonus! {pay}",
        "The last parcel was for you. It was full of tips. {pay}"),
        ("Flat tyre. Uphill. Both ways. {pay}",
         "The address was \"the blue door\". The whole street is blue doors. {pay}")),
    "chef": Job("Chef", "🍳", 50, 260, 420, (
        "You shouted \"behind!\" 200 times and nobody was hurt. {pay}",
        "Table six sent compliments. Table seven sent the soup back. {pay}",
        "You garnished a garnish. {pay}",
    ), ("A food critic cried into the risotto. In a good way. {pay}",
        "The queue went round the block for your dumplings. {pay}"),
        ("Someone swapped the salt and the sugar. It was you. {pay}",
         "The kitchen ran out of plates. Everything was served in mugs. {pay}")),
    "dj": Job("DJ", "🎧", 90, 120, 780, (
        "Somebody asked for the same song six times. You played it once, slowly. {pay}",
        "You pressed one button and pointed at the sky. They went wild. {pay}",
        "The dance floor filled up the moment you went to the toilet. {pay}",
    ), ("The headliner missed their flight. You were magnificent. {pay}",
        "A label owner was in the crowd tonight. {pay}"),
        ("You played your shopping list podcast by mistake. {pay}",
         "The fog machine set off the sprinklers. {pay}")),
    "astronaut": Job("Astronaut", "🚀", 200, 480, 800, (
        "You fixed a satellite by turning it off and on again. {pay}",
        "Lunch floated away. You caught it twenty minutes later. {pay}",
        "You waved at Earth. Nobody waved back, but still. {pay}",
    ), ("You named an asteroid after your cat and got a bonus for finding it. {pay}",
        "The rover you were sent to rescue had found gold. {pay}"),
        ("You dropped a spanner. It's a moon now. {pay}",
         "Mission control was on mute the whole time. {pay}")),
}


@dataclass(frozen=True)
class Crime:
    name: str
    emoji: str
    chance: int
    low: int
    high: int
    fine: int
    win: tuple
    lose: tuple


CRIMES = {
    "biscuits": Crime("Raid the biscuit tin", "🍪", 75, 90, 190, 130,
                      ("You got away with eleven biscuits and sold ten. {pay}",), ("The tin had an alarm. Who puts an alarm on biscuits? {pay}",)),
    "parking": Crime("Sell someone else's parking space", "🅿️", 70, 120, 240, 160,
                     ("\"Yes, it comes with the lamp post.\" {pay}",), ("You sold it to its owner. {pay}",)),
    "gnome": Crime("Kidnap a garden gnome", "🧙", 65, 150, 300, 210,
                   ("The ransom note was in crayon and it worked. {pay}",), ("The other gnomes saw everything. {pay}",)),
    "wifi": Crime("Resell your neighbour's wifi", "📶", 60, 200, 380, 280,
                  ("Three subscribers and a five-star review. {pay}",), ("They changed the password to your full name. {pay}",)),
    "statue": Crime("Pose as a statue and pick pockets", "🗿", 50, 380, 700, 430,
                    ("Eight hours without blinking. Worth it. {pay}",), ("You sneezed. {pay}",)),
    "painting": Crime("Swap a museum painting for your own", "🖼️", 45, 480, 850, 470,
                      ("Nobody has noticed. The reviews have actually improved. {pay}",), ("You signed yours. {pay}",)),
    "casino": Crime("Count cards at the casino", "🃏", 40, 600, 1_050, 510,
                    ("You counted all 52. Turns out that helps. {pay}",), ("You counted them out loud. {pay}",)),
    "bank": Crime("Rob the bank", "🏛️", 25, 1_500, 2_700, 660,
                  ("You held the door for the police on your way out. {pay}",), ("You queued for forty minutes and the till was closed. {pay}",)),
    "moonheist": Crime("Steal the moon", "🌑", 12, 4_000, 6_500, 720,
                       ("It fits in the garage if you tilt it. {pay}",), ("The tides gave you away. {pay}",)),
}


@dataclass(frozen=True)
class Item:
    name: str
    emoji: str
    text: str
    price: int | None = None
    worth: int = 0
    most: int = 99
    market: bool = False
    used: tuple = ()
    stays: bool = True

    @property
    def priceless(self):
        return self.price != self.price

    @property
    def costs(self):
        return "NaN" if self.priceless else f"{self.price:,}"


ITEMS = {
    "rod": Item("Fishing rod", "🎣", "Lets you `fish`.", 500, 250, 1),
    "shovel": Item("Shovel", "⛏️", "Lets you `dig`.", 500, 250, 1),
    "net": Item("Fishing net", "🥅", "One catch in four brings up a second thing.", 6_000, 3_000, 1),
    "detector": Item("Metal detector", "📡", "One dig in four turns up a second thing.", 6_000, 3_000, 1),
    "piggy": Item("Piggy bank", "🐷", "Adds 100 to your daily reward.", 8_000, 4_000, 1),
    "shoes": Item("Comfy shoes", "👟", "Work pays 10% more.", 10_000, 5_000, 1),
    "mask": Item("Balaclava", "🥷", "Crimes and robberies go a bit better.", 15_000, 7_500, 1),
    "boat": Item("Rowing boat", "🛶", "Fish again in half the time.", 20_000, 10_000, 1),
    "drill": Item("Drill", "🔩", "Dig again in half the time.", 20_000, 10_000, 1),
    "suit": Item("Business suit", "👔", "Work pays 15% more. Goes well with comfy shoes.", 40_000, 20_000, 1),
    "coffee": Item("Coffee", "☕", "Use it to work again straight away. Three a day, for your heart.", 300, 0, 10),
    "energy": Item("Energy drink", "🥤", "Use it to fish and dig again straight away. Three a day.", 250, 0, 10),
    "bait": Item("Worm bait", "🪱", "Your next cast can't come up empty, and you keep the better of two.", 80, 0, 25),
    "map": Item("Treasure map", "🗺️", "Your next dig can't come up empty, and you keep the better of two.", 90, 0, 25),
    "clover": Item("Four-leaf clover", "🍀", "Use it for an hour of better luck.", 600, 300, 5),
    "horseshoe": Item("Lucky horseshoe", "🧲", "Use it for six hours of better luck.", 2_500, 1_250, 3),
    "disguise": Item("Disguise", "🥸", "Use it to do another crime straight away. Two a day.", 800, 400, 5),
    "mystery": Item("Mystery box", "🎁", "Use it to find out.", 1_000, 0, 20),
    "crate": Item("Heavy crate", "📦", "A mystery box that needs two people to lift it.", 5_000, 0, 10),
    "scratch": Item("Scratch card", "🎟️", "Use it to win up to 5,000. Mostly you won't.", 200, 0, 25),
    "cookie": Item("Fortune cookie", "🥠", "Use it to hear your future.", 50, 0, 25, used=(
        "It says: \"You will soon eat a cookie.\" Spooky.", "It says: \"Someone is thinking of you.\" It's the bank.",
        "It says: \"Do not trust the duck.\"", "It's empty. You have no future. You do have crumbs.",
        "It says: \"Help, I'm stuck in a cookie factory.\"", "It says: \"Big money is coming.\" It doesn't say to whom."), stays=False),
    "fireworks": Item("Fireworks", "🎆", "Use them to make a scene.", 1_000, 500, 10, used=(
        "Whoosh. Bang. Everyone goes \"ooh\".", "They spelled your name. Nearly.", "All of them went off at once. Best four seconds of the year."), stays=False),
    "padlock": Item("Padlock", "🔒", "Stops one robbery, then breaks.", 750, 375, 5),
    "trap": Item("Mousetrap", "🪤", "Stops one robbery, and the robber pays you 300.", 1_400, 700, 3),
    "chain": Item("Wallet chain", "⛓️", "Robbers only get half as much.", 9_000, 4_500, 1),
    "dog": Item("Guard dog", "🐕‍🦺", "Chases off one robber in four. Doesn't need walking.", 25_000, 12_500, 1),
    "lawyer": Item("Lawyer's card", "💼", "Halves your next fine.", 1_000, 500, 3),
    "alibi": Item("Alibi", "📝", "The next crime you're caught for costs nothing.", 1_500, 750, 3),
    "snooze": Item("Snooze button", "⏰", "Saves your daily streak if you miss a day.", 1_200, 600, 3),
    "vault": Item("Vault upgrade", "🏦", "Use it for 10,000 more room in the bank.", 2_500, 1_250, 10),
    "goldfish": Item("Goldfish", "🐠", "Remembers you. Probably.", 1_500, 750, 1, used=(
        "It swims in a circle. Then the other way, to impress you.", "It's delighted to meet you. Again.")),
    "tortoise": Item("Tortoise", "🐢", "Fast, for a tortoise.", 6_000, 3_000, 1, used=(
        "It blinks. That's today's exercise.", "It set off to greet you this morning. It should be here by Friday.")),
    "cat": Item("Cat", "🐈", "You work for it now.", 12_000, 6_000, 1, used=(
        "It lets you stroke it twice. The third one was a trap.", "It pushes your mug off the table and keeps eye contact.", "It purrs. You're forgiven, for now.")),
    "parrot": Item("Parrot", "🦜", "Repeats everything. Everything.", 18_000, 9_000, 1, used=(
        "It says your bank balance out loud.", "It does a perfect impression of your alarm. It's 4am.")),
    "alpaca": Item("Alpaca", "🦙", "Great hair, bad attitude.", 45_000, 22_500, 1, used=(
        "It hums at you. That's either love or a warning.", "It looks at your haircut and spits.")),
    "dragon": Item("Dragon", "🐉", "House-trained. Mostly.", 500_000, 250_000, 1, used=(
        "It toasts your bread, your toaster and your kitchen.", "It has counted your money. It thinks it's its money.")),
    "duck": Item("Rubber duck", "🦆", "Does nothing. Perfect.", 2_500, 1_250),
    "gnome": Item("Garden gnome", "🧙", "Not stolen. This one's legal.", 4_000, 2_000),
    "shades": Item("Sunglasses", "😎", "You can't see, but you look great.", 7_500, 3_750),
    "disco": Item("Disco ball", "🪩", "For your profile. Somebody has to shine.", 15_000, 7_500),
    "statue": Item("Statue of yourself", "🗿", "The nose is generous.", 35_000, 17_500),
    "trophy": Item("Unearned trophy", "🏆", "Says \"Winner\". Doesn't say of what.", 75_000, 37_500),
    "toilet": Item("Golden toilet", "🚽", "Very cold in the mornings.", 120_000, 60_000),
    "racecar": Item("Racing car", "🏎️", "No boot space at all.", 200_000, 100_000),
    "yacht": Item("Yacht", "🛥️", "For your rubber duck.", 350_000, 175_000),
    "castle": Item("Castle", "🏰", "Draughty. Comes with one ghost.", 750_000, 375_000),
    "moon": Item("The moon", "🌙", "The whole thing. Buyer collects.", 1_000_000, 500_000, 1),
    "rocket": Item("Rocket", "🚀", "To go and collect the moon.", 2_500_000, 1_250_000, 1),
    "sun": Item("The sun", "☀️", "Do not touch. Do not look at. Do not lose.", 10_000_000, 5_000_000, 1),
    "universe": Item("The Universe", "🌌", "I don't think anyone can do it...", nan, 0, 1),
    "boot": Item("Soggy boot", "🥾", "Size 9. Left foot.", None, 10, market=True),
    "sardine": Item("Sardine", "🐟", "Small, but tries hard.", None, 45, market=True),
    "mackerel": Item("Mackerel", "🐠", "Holy.", None, 90, market=True),
    "puffer": Item("Pufferfish", "🐡", "Don't eat it. Don't hug it either.", None, 200, market=True),
    "bottled": Item("Message in a bottle", "🍾", "It says \"send more bottles\".", None, 320, market=True),
    "koi": Item("Golden koi", "🎏", "It judges you.", None, 1_500, market=True),
    "cap": Item("Bottle cap", "🔘", "Vintage, if anyone asks.", None, 15, market=True),
    "bone": Item("Old bone", "🦴", "Biscuit would like this back.", None, 50, market=True),
    "coin": Item("Ancient coin", "🏺", "Can't be spent. Can be sold.", None, 100, market=True),
    "fossil": Item("Fossil", "🦕", "A very late dinosaur.", None, 240, market=True),
    "gem": Item("Gemstone", "💎", "Shiny. Suspiciously clean.", None, 600, market=True),
    "crown": Item("Tiny crown", "👑", "A mole is looking for this.", None, 2_000, market=True),
}
SECTIONS = {
    "Tools": ("rod", "shovel", "net", "detector", "piggy", "shoes", "mask", "boat", "drill", "suit"),
    "Boosts and boxes": ("coffee", "energy", "bait", "map", "clover", "horseshoe", "disguise", "mystery", "crate", "scratch", "cookie", "fireworks"),
    "Staying safe": ("padlock", "trap", "chain", "dog", "lawyer", "alibi", "snooze", "vault"),
    "Pets": ("goldfish", "tortoise", "cat", "parrot", "alpaca", "dragon"),
    "Showing off": ("duck", "gnome", "shades", "disco", "statue", "trophy", "toilet", "racecar", "yacht", "castle", "moon", "rocket", "sun", "universe"),
}
SHOP = tuple(key for keys in SECTIONS.values() for key in keys)
PETS = SECTIONS["Pets"]
SHOW_OFF = tuple(sorted(PETS + SECTIONS["Showing off"], key=lambda key: -inf if ITEMS[key].priceless else -ITEMS[key].price))

FISH = ((14, "boot"), (32, "sardine"), (24, "mackerel"), (10, "puffer"), (6, "bottled"), (1, "koi"))
DIRT = ((20, "cap"), (28, "bone"), (21, "coin"), (9, "fossil"), (4, "gem"), (1, "crown"))
NO_BITE = ("Nothing. The fish are on their lunch break.", "Something took the bait and left a note saying \"thanks\".",
           "You caught a cold.")
NO_FIND = ("A hole. A really good hole, though.", "You hit a pipe. You're leaving now.", "Someone dug here before you and wrote \"too slow\".")

ROB_WIN = ("You bumped into {target}, said sorry and left with {pay}", "{target} asked you to hold their wallet. {pay}",
           "You sold {target} their own shoes. {pay}")
ROB_LOSE = ("{target} was awake. And a wrestler. You paid them {pay}", "You robbed {target} while standing on their foot. You paid them {pay}",
            "You tripped over {target}'s cat. The cat pressed charges. You paid {pay}")

DAILY = ("The bank made a mistake in your favour.", "Your allowance, from absolutely nobody.", "You found this in yesterday's jeans.",
         "For services to turning up.")
WEEKLY = "A week's pay for a week of being you."
MONTHLY = "Your monthly cheque. Somebody signed it with a paw print."

SURPRISES = (
    ("You found money down the back of the sofa. {pay}", 50, 200, None),
    ("The tax office apologised. That's never happened before. {pay}", 100, 400, None),
    ("An old friend paid you back from 2014. {pay}", 60, 250, None),
    ("A pigeon took your lunch money. {pay}", -90, -20, None),
    ("You got a parking ticket. You don't have a car. {pay}", -150, -50, None),
    ("Someone made you a coffee.", 0, 0, "coffee"),
    ("A duck followed you home.", 0, 0, "duck"),
)


@dataclass(frozen=True)
class Choice:
    text: str
    yes: tuple
    no: tuple


CHOICES = {
    "wallet": Choice("👛 There's a wallet on the pavement. Nobody's looking.",
                     ("Hand it in", 70, ("The owner cried a bit and gave you a reward. {pay}", 150, 350, None),
                      ("They said thanks and counted it in front of you.", 0, 0, None)),
                     ("Keep it", 50, ("Finders keepers. {pay}", 200, 500, None),
                      ("It belonged to a police officer. {pay}", -350, -200, None))),
    "redbutton": Choice("🔴 There's a big red button. The sign says **do not press**.",
                        ("Press it", 50, ("Confetti! And money? {pay}", 300, 700, None),
                         ("That was the fire alarm. {pay}", -300, -150, None)),
                        ("Walk away", 90, ("Probably wise.", 0, 0, None),
                         ("You walked away and tripped over a mystery box.", 0, 0, "mystery"))),
    "trenchcoat": Choice("🕵️ Someone in a trench coat opens it and whispers: \"Four-leaf clover. 200. No questions.\"",
                         ("Buy it", 60, ("It's real! {pay}", -200, -200, "clover"),
                          ("It's parsley. {pay}", -200, -200, None)),
                         ("Ask a question", 75, ("They ran.", 0, 0, None),
                          ("They panicked and paid you to go away. {pay}", 100, 250, None))),
    "vending": Choice("🥤 A vending machine is humming. It's never hummed before.",
                      ("Kick it", 55, ("It gave up its coins. {pay}", 120, 380, None),
                       ("It kicked back. {pay}", -220, -80, None)),
                      ("Say something nice", 50, ("It gave you a coffee.", 0, 0, "coffee"),
                       ("It hummed a bit louder.", 0, 0, None))),
}

HEIST_WIN = ("The plan was drawn on a napkin and it worked.", "The guard was on your side. You didn't know that. Neither did he.",
             "Everyone wore the same hat, so nobody could be told apart.")
HEIST_LOSE = ("The getaway car was a tandem.", "Somebody waved at the camera.", "The vault was a fridge.")

REELS = (("🍒", 30, 5), ("🍋", 25, 8), ("🔔", 20, 12), ("⭐", 15, 20), ("💎", 8, 60), ("🦆", 2, 400))


@dataclass(frozen=True)
class Milestone:
    name: str
    emoji: str
    text: str
    count: str
    goal: int
    reward: int


MILESTONES = {
    "firstshift": Milestone("First shift", "👟", "Work once", "work", 1, 100),
    "regular": Milestone("Regular", "📅", "Work 25 shifts", "work", 25, 750),
    "workhorse": Milestone("Workhorse", "🐴", "Work 200 shifts", "work", 200, 5_000),
    "streak7": Milestone("Creature of habit", "🔥", "Claim 7 days in a row", "streak", 7, 500),
    "streak30": Milestone("Part of the furniture", "🪑", "Claim 30 days in a row", "streak", 30, 4_000),
    "smooth": Milestone("Smooth criminal", "🕶️", "Get away with 10 crimes", "crime", 10, 600),
    "themoon": Milestone("Gravity problem", "🌑", "Steal the moon", "moonheist", 1, 2_000),
    "caught": Milestone("Known to the police", "🚔", "Get caught 25 times", "caught", 25, 500),
    "robber": Milestone("Light fingers", "🧤", "Rob 5 people", "rob", 5, 500),
    "crew": Milestone("Crew", "🏦", "Pull off 3 heists", "heist", 3, 1_000),
    "angler": Milestone("Angler", "🎣", "Catch 50 things", "fish", 50, 1_000),
    "mole": Milestone("Mole", "🕳️", "Dig up 50 things", "dig", 50, 1_000),
    "jackpot": Milestone("Jackpot", "🎰", "Match three on the slots", "jackpot", 1, 250),
    "generous": Milestone("Big heart", "💝", "Give away 10,000", "gave", 10_000, 500),
    "honest": Milestone("Honest", "👛", "Hand in 3 wallets", "honest", 3, 750),
    "gamer": Milestone("Quiz night", "🎲", "Win 25 games", "games", 25, 750),
    "collector": Milestone("Collector", "🗄️", "Own 10 different things at once", "kinds", 10, 1_000),
    "zookeeper": Milestone("Zookeeper", "🦓", "Own 5 different pets", "pets", 5, 5_000),
    "spender": Milestone("Big spender", "🛍️", "Spend 50,000", "spent", 50_000, 1_000),
    "comfy": Milestone("Comfortable", "🛋️", "Have 10,000", "worth", 10_000, 500),
    "loaded": Milestone("Loaded", "💰", "Have 100,000", "worth", 100_000, 5_000),
    "millionaire": Milestone("Millionaire", "🎩", "Have 1,000,000", "worth", 1_000_000, 25_000),
}
