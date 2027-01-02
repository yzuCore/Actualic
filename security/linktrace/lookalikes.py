import re
import unicodedata

from .links import REGISTRIES, SECOND_LEVEL, SHORTENERS, WELL_KNOWN, shared, site

BRANDS = {
    "Discord": ("discord", "discord.com discord.gg discord.gift discord.gifts discord.media discord.new discord.dev discord.co "
                           "discordapp.com discordapp.net discordstatus.com discordmerch.com discord-activities.com "
                           "discordsays.com"),
    "Steam": ("steamcommunity", "steamcommunity.com"),
    "Steam store": ("steampowered", "steampowered.com"),
    "Steam sign-in": ("steam", "steampowered.com steamcommunity.com steamgames.com steamstatic.com steam-chat.com s.team"),
    "Roblox": ("roblox", "roblox.com rbxcdn.com rbx.com robloxlabs.com"),
    "Epic Games": ("epicgames", "epicgames.com epicgames.dev"),
    "Fortnite": ("fortnite", "fortnite.com"),
    "Minecraft": ("minecraft", "minecraft.net"),
    "Twitch": ("twitch", "twitch.tv twitch.com twitchcdn.net twitchsvc.net"),
    "YouTube": ("youtube", "youtube.com youtu.be youtube-nocookie.com youtubekids.com"),
    "Google": ("google", "google.com googleapis.com googleusercontent.com googleblog.com googlesource.com google.dev "
                         "googleadservices.com googletagmanager.com google-analytics.com"),
    "Gmail": ("gmail", "gmail.com"),
    "Microsoft": ("microsoft", "microsoft.com microsoftonline.com microsoftstore.com microsoft.net"),
    "Outlook": ("outlook", "outlook.com"),
    "Office 365": ("office365", "office365.com"),
    "Apple": ("apple", "apple.com apple.news"),
    "iCloud": ("icloud", "icloud.com icloud-content.com"),
    "Amazon": ("amazon", "amazon.com amazon.dev amazon.jobs amazonaws.com amazontrust.com"),
    "PayPal": ("paypal", "paypal.com paypal.me paypalobjects.com paypal-community.com"),
    "Netflix": ("netflix", "netflix.com netflix.net netflix.dev"),
    "Spotify": ("spotify", "spotify.com spotifycdn.com spotify.design spotify.link"),
    "Facebook": ("facebook", "facebook.com fb.com fb.me facebook.net facebookmail.com facebook.dev"),
    "Instagram": ("instagram", "instagram.com"),
    "WhatsApp": ("whatsapp", "whatsapp.com whatsapp.net"),
    "Telegram": ("telegram", "telegram.org telegram.me telegram.dog t.me telegra.ph"),
    "TikTok": ("tiktok", "tiktok.com tiktokcdn.com tiktokv.com"),
    "Snapchat": ("snapchat", "snapchat.com"),
    "GitHub": ("github", "github.com github.io github.dev github.blog githubusercontent.com githubassets.com githubstatus.com"),
    "Dropbox": ("dropbox", "dropbox.com dropboxusercontent.com dropbox.tech"),
    "LinkedIn": ("linkedin", "linkedin.com"),
    "Coinbase": ("coinbase", "coinbase.com"),
    "Binance": ("binance", "binance.com binance.us binance.org"),
    "MetaMask": ("metamask", "metamask.io"),
    "OpenSea": ("opensea", "opensea.io"),
    "Ledger": ("ledger", "ledger.com"),
    "DHL": ("dhl", "dhl.com dhl.de"),
    "USPS": ("usps", "usps.com"),
    "Royal Mail": ("royalmail", "royalmail.com"),
}
WORDS = {word: brand for brand, (word, _) in BRANDS.items()}
OFFICIAL = {domain: brand for brand, (_, domains) in BRANDS.items() for domain in domains.split()}
ONE_HOME = frozenset("discord steamcommunity steampowered roblox epicgames metamask coinbase opensea".split())
CHEAP = frozenset("""
bond buzz cam cfd click cyou icu lat lol monster online quest rest sbs shop site store support top vip xyz
""".split())
OPEN = frozenset("cc cf ga gq ml pw su tk ws".split())
EVERYDAY = frozenset("amazon apple icloud ledger outlook steam".split())
ORDINARY = frozenset("discards finance goggle goggles papal paypay switch telegraf twitchy".split())
UNRELATED = frozenset("discord.bio discord.id discord.me steamgifts.com".split())
BAIT = frozenset("""
account accounts airdrop app auth bill billing bonus center claim confirm free gift gifts giveaway help kyc login logins
mint nitro nitros offer pay payment prize promo promotion recover recovery refund reward rewards secure security service
sign signin support unlock update validate verify verification verified wallet
""".split())
GAME_BAIT = frozenset("skins trade tradeoffer".split())
STEMS = ("center", "help", "login", "secur", "signin", "suport", "support", "verif")
CONFUSED = str.maketrans({
    "а": "a", "в": "b", "с": "c", "ԁ": "d", "е": "e", "һ": "h", "і": "i", "ј": "j", "к": "k", "ӏ": "l", "м": "m", "о": "o",
    "р": "p", "ԛ": "q", "г": "r", "ѕ": "s", "т": "t", "ѵ": "v", "ԝ": "w", "х": "x", "у": "y",
    "α": "a", "β": "b", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p", "τ": "t", "υ": "u", "χ": "x", "ω": "w",
    "ı": "i", "ł": "l", "ø": "o", "đ": "d", "ɡ": "g", "ո": "n", "ս": "u",
    "0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "8": "b",
})


def shown(host):
    def letters(label):
        try:
            return label.encode("ascii").decode("idna") if label.startswith("xn--") else label
        except UnicodeError:
            pass
        try:
            return label[4:].encode("ascii").decode("punycode")
        except UnicodeError:
            return label
    return ".".join(map(letters, host.split(".")))


def plain(text):
    text = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return text.translate(CONFUSED).replace("rn", "m").replace("vv", "w")


def one_apart(a, b):
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    start = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), min(len(a), len(b)))
    a, b = a[start:], b[start:]
    return a[1:] == b[1:] or a[1:] == b or a == b[1:] or (a[:2] == b[1::-1] and a[2:] == b[2:] and len(a) > 1)


def owner(host):
    labels = host.split(".")
    if shared(host):
        return None
    for start in range(len(labels) - 1):
        if brand := OFFICIAL.get(".".join(labels[start:])):
            return brand
    name, *ending = site(host).split(".")
    national = len(ending[-1]) == 2 and (len(ending) == 1 or ending[0] in SECOND_LEVEL) if ending else False
    if name in ONE_HOME or ".".join(ending) in REGISTRIES or (ending[-1:] and ending[-1] in OPEN and name != "google"):
        return None
    return WORDS.get(name) if national else None


def well_known(host):
    return bool(owner(host)) or shared(host) or site(host) in WELL_KNOWN | SHORTENERS


def lookalike(host):
    if owner(host) or site(host) in UNRELATED:
        return None
    owned = site(host)
    name, _, ending = shown(owned).partition(".")
    simple = plain(name)
    parts = [part for part in simple.split("-") if part]
    joined = "".join(parts)
    for word, brand in WORDS.items():
        look = plain(word)
        if name == word:
            cheap = ending in CHEAP or ending in REGISTRIES or (ending in OPEN and word not in EVERYDAY)
            if not shared(host) and (word in ONE_HOME or cheap):
                return brand, f"the real site doesn't end in .{ending}"
        elif simple == look:
            return brand, "the name uses characters that look alike"
        elif joined == look:
            return brand, "the name is split up"
        elif len(look) >= 6 and word not in EVERYDAY and name not in ORDINARY and one_apart(joined, look):
            return brand, "the name is one letter off"
    labels = host.removesuffix(owned).rstrip(".")
    for domain, brand in OFFICIAL.items():
        if f".{domain}." in f".{labels}.":
            return brand, f"the site is really {owned}"
    for word, brand in sorted(WORDS.items(), key=lambda pair: -len(pair[0])):
        if baited(word, parts, joined):
            return brand, "its name is mixed with words scams often use"
        if shared(host) and borrowed(word, name):
            return brand, "it's a free page using the name"
    return None


def baited(word, parts, joined):
    look, bait = plain(word), BAIT_PLAIN | (GAME_BAIT_PLAIN if word.startswith("steam") else set())
    if look in parts:
        extra = [part for part in parts if part != look]
        return bool(extra) and (all if word in EVERYDAY else any)(part in bait for part in extra)
    return len(look) >= 5 and look in joined and (joined.removeprefix(look) in bait or joined.removesuffix(look) in bait)


def borrowed(word, name):
    rest = name.replace("-", "").removeprefix(word)
    if len(word) < 5 or rest == name.replace("-", ""):
        return False
    return rest.startswith(STEMS) or bool(re.fullmatch(r"(?=.*[0-9])[0-9a-f]{4,}", rest))


BAIT_PLAIN, GAME_BAIT_PLAIN = frozenset(map(plain, BAIT)), frozenset(map(plain, GAME_BAIT))


def mixed_letters(host):
    for label in shown(host).split("."):
        kinds = {unicodedata.name(c, "?").split()[0] for c in label if c.isalpha()}
        if len(kinds & {"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE"}) > 1:
            return True
    return False
