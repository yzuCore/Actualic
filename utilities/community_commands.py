import asyncio
from collections import OrderedDict, deque
from time import monotonic, time
import html
import logging
import re
from urllib.parse import quote
import random
from urllib.parse import urlencode

import aiohttp
import discord
from discord.ext import commands
from discord.ui import Button, View

from core import theme
from core.application_emojis import prefix
from core.command_input import MemberReference
from core.command_ui import BriefUsageError, avatar_url, card, field, safe
from database.storage import _connection

AFK_SECONDS = 7 * 86400
AFK_LIMIT = 10_000

log = logging.getLogger(__name__)

TRIVIA_FALLBACK = (
    ("Which planet is known as the Red Planet?", "Mars"),
    ("How many sides does an octagon have?", "Eight"),
    ("What is the largest ocean on Earth?", "Pacific Ocean"),
    ("Which element has the chemical symbol Au?", "Gold"),
    ("What instrument typically has 88 keys?", "Piano"),
)


FACTS = (
    ("A long day on Venus", "Venus takes longer to rotate once than it takes to orbit the Sun.",
     "https://science.nasa.gov/venus/facts/"),
    ("Moonlight", "The Moon shines by reflecting sunlight.",
     "https://science.nasa.gov/moon/facts/"),
    ("A giant among planets", "Jupiter is bigger than all the other planets in our solar system combined.",
     "https://science.nasa.gov/jupiter/facts/"),
    ("The only star in our solar system", "The Sun holds about 99.8% of our solar system’s mass.",
     "https://science.nasa.gov/sun/facts/"),
)


async def public_json(url, *, params=None):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5), headers={
        "User-Agent": "Actualic/1.0 (https://github.com/yzuCore/Actualic)",
    }) as session:
        async with session.get(url, params=params, allow_redirects=False) as response:
            response.raise_for_status()
            return await response.json()


async def send_passage(ctx, title, text, translation, source):
    if not isinstance(title, str) or not isinstance(text, str) or not text.strip():
        raise BriefUsageError("Nothing was found for that. Check the book, chapter and verse.")
    if len(text) > 3500:
        raise BriefUsageError("That passage is too long for one card. Try fewer verses.")
    embed = card(safe(title, 200), safe(text.strip(), 4000), ctx=ctx)
    field(embed, "Translation", translation, inline=False)
    view = View()
    view.add_item(Button(label="Source", url=source))
    await ctx.send(embed=embed, view=view)


def prepare_afk(db):
    db.execute("""CREATE TABLE IF NOT EXISTS afk (
        guild INTEGER, member INTEGER, reason TEXT NOT NULL, since INTEGER NOT NULL, expires INTEGER NOT NULL,
        PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def load_afk(root, now):
    with _connection(root) as db:
        prepare_afk(db)
        db.execute("DELETE FROM afk WHERE expires<=?", (now,))
        return db.execute("SELECT guild,member,expires,since,reason FROM afk ORDER BY since").fetchall()


def store_afk(root, key, entry):
    with _connection(root) as db:
        prepare_afk(db)
        if entry is None:
            db.execute("DELETE FROM afk WHERE guild=? AND member=?", key)
        else:
            expires, since, reason = entry
            db.execute("INSERT OR REPLACE INTO afk VALUES (?,?,?,?,?)", (*key, reason, since, expires))


def forget_member(db, member):
    prepare_afk(db)
    db.execute("DELETE FROM afk WHERE member=?", (member,))


def forget_guild(root, guild):
    with _connection(root) as db:
        prepare_afk(db)
        db.execute("DELETE FROM afk WHERE guild=?", (guild,))


def spoiler_cards(emoji, title, question, label, answer):
    question, hidden = safe(" ".join(question.split()), 2000), "||" + safe(answer, 1000) + "||"
    classic = card(title, question)
    field(classic, label, hidden, inline=False)
    return card(None, f"### {emoji} {question}\n{hidden}", colour=theme.COMMUNITY), classic


def dice_card(results):
    embed = card(None, f"## 🎲 {sum(results):,}", colour=theme.COMMUNITY)
    if len(results) > 1:
        chips, shown = [], 0
        for value in results:
            chip = f"`{value:,}`"
            if shown + len(chip) + 1 > 1000:
                chips.append(f"+{len(results) - len(chips):,} more")
                break
            chips.append(chip)
            shown += len(chip) + 1
        embed.description += "\n" + " ".join(chips)
    return embed


class CommunityCommands(commands.Cog, name="Community"):
    def __init__(self, bot=None, root=None):
        self.bot = bot
        self.root = root
        self.afk_lock = asyncio.Lock()
        self.trivia_questions = deque()
        self.trivia_lock = asyncio.Lock()
        self.trivia_retry_at = 0.0
        self.away = OrderedDict()
        self.away_notices = OrderedDict()

    async def cog_load(self):
        if self.root is None:
            return
        try:
            rows = await asyncio.to_thread(load_afk, self.root, int(time()))
        except OSError:
            log.warning("Saved away statuses couldn't be loaded.")
            return
        for guild, member, *entry in rows[-AFK_LIMIT:]:
            self.away[guild, member] = tuple(entry)

    async def keep_afk(self, key):
        if self.root is None:
            return
        async with self.afk_lock:
            try:
                await asyncio.to_thread(store_afk, self.root, key, self.away.get(key))
            except OSError:
                log.warning("An away status couldn't be saved.")

    def forget_away(self, member):
        for key in [key for key in self.away if key[1] == member]:
            self.away.pop(key, None)

    async def next_trivia(self):
        async with self.trivia_lock:
            if not self.trivia_questions and monotonic() >= self.trivia_retry_at:
                try:
                    async with aiohttp.ClientSession(
                        timeout=aiohttp.ClientTimeout(total=5)
                    ) as session:
                        async with session.get(
                            "https://opentdb.com/api.php?amount=10"
                        ) as response:
                            response.raise_for_status()
                            data = await response.json()
                    if isinstance(data, dict) and data.get("response_code") == 0:
                        results = data.get("results")
                        if isinstance(results, list):
                            self.trivia_questions.extend(
                                (
                                    html.unescape(item["question"]),
                                    html.unescape(item["correct_answer"]),
                                )
                                for item in results[:10]
                                if isinstance(item, dict)
                                and all(
                                    isinstance(item.get(key), str) and item[key].strip()
                                    for key in ("question", "correct_answer")
                                )
                            )
                except (aiohttp.ClientError, TimeoutError, ValueError):
                    pass
                finally:
                    self.trivia_retry_at = monotonic() + (
                        5 if self.trivia_questions else 15
                    )
            if self.trivia_questions:
                return (*self.trivia_questions.popleft(), True)
            return (*random.choice(TRIVIA_FALLBACK), False)

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.member)
    async def afk(self, ctx, *, reason: str = ""):
        """Mark yourself away in this server until you send your next regular message."""
        key = (ctx.guild.id, ctx.author.id)
        now = int(time())
        self.away[key] = now + AFK_SECONDS, now, reason.strip()[:100]
        self.away.move_to_end(key)
        while len(self.away) > AFK_LIMIT:
            oldest, _ = self.away.popitem(last=False)
            await self.keep_afk(oldest)
        await self.keep_afk(key)
        text = "💤 You're away until your next message."
        if reason.strip():
            text += "\n> " + discord.utils.escape_mentions(safe(" ".join(reason.split())[:100]))
        await ctx.send(embed=card(None, text, colour=theme.COMMUNITY), allowed_mentions=discord.AllowedMentions.none())

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.guild is None or message.author.bot or not self.away:
            return
        guild_id = message.guild.id
        key = guild_id, message.author.id
        if key in self.away:
            context = await self.bot.get_context(message)
            if context.prefix is None:
                self.away.pop(key, None)
                await self.keep_afk(key)
        now = monotonic()
        lines = []
        for member in message.mentions[:10]:
            key = guild_id, member.id
            entry = self.away.get(key)
            if not entry:
                continue
            expiry, since, reason = entry
            if expiry <= time():
                self.away.pop(key, None)
                await self.keep_afk(key)
                continue
            notice = (guild_id, message.channel.id, member.id)
            if now - self.away_notices.get(notice, -60) < 30:
                continue
            self.away_notices[notice] = now
            self.away_notices.move_to_end(notice)
            while len(self.away_notices) > 2048:
                self.away_notices.popitem(last=False)
            reason = discord.utils.escape_mentions(safe(reason, 100)) if reason else ""
            lines.append(f"{member.mention} is away" + (f" · {reason}" if reason else "") + f" · <t:{since}:R>")
            if len(lines) == 3:
                break
        if lines:
            try:
                await message.channel.send("\n".join(lines), allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                pass

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        for collection in (self.away, self.away_notices):
            for key in list(collection):
                if key[0] == guild.id:
                    collection.pop(key, None)

    @commands.command()
    async def search(self, ctx, *, query: str):
        """Search Google for a query."""
        url = "https://www.google.com/search?" + urlencode({"q": query})
        if len(url) > 512:
            await ctx.send("Try a shorter search.")
            return
        view = View()
        view.add_item(Button(label="Open Google results", url=url))
        await ctx.send(embed=card(None, f"🔎 {safe(query, 2000)}"), classic=card("Web search", safe(query, 2000)), view=view)

    @commands.command(aliases=["wikiroll"])
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def randomwiki(self, ctx):
        """Open a random English Wikipedia article."""
        try:
            data = await public_json(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "random", "rnnamespace": 0,
                        "rnlimit": 1, "format": "json", "formatversion": 2},
            )
            item = data["query"]["random"][0]
            title = item["title"]
            if type(item["id"]) is not int or item["id"] < 1 or not isinstance(title, str) or not title.strip():
                raise ValueError("Invalid article")
            url = f"https://en.wikipedia.org/?curid={item['id']}"
            embed = card(f"📖 {safe(title, 240)}", colour=theme.INFORMATION)
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, IndexError):
            url = "https://en.wikipedia.org/wiki/Special:Random"
            embed = card(None, "Wikipedia didn't answer. Open a random article there instead.", colour=theme.WARNING)
        view = View()
        view.add_item(Button(label="Random article" if url.endswith("Special:Random") else "Read article", url=url))
        await ctx.send(embed=embed, view=view)

    @commands.command(aliases=["flip"])
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def coinflip(self, ctx):
        """Flip a coin and get heads or tails."""
        await ctx.send(embed=card(None, f"## 🪙 {random.choice(('Heads', 'Tails'))}", colour=theme.COMMUNITY))

    @commands.command()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def fact(self, ctx):
        """Get a short science or nature fact."""
        title, message, source = random.choice(FACTS)
        view = View()
        view.add_item(Button(label="Read the source", url=source))
        await ctx.send(embed=card(title, message, ctx=ctx), view=view)

    @commands.command()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def bible(self, ctx, *, reference: str):
        """Look up an English World English Bible passage, for example John 3:16–18."""
        reference = reference.strip().replace("–", "-")
        match = re.fullmatch(r"([1-3] ?)?([A-Za-z][A-Za-z ]{0,30}) ([1-9][0-9]{0,2}):([1-9][0-9]{0,2})(?:-([1-9][0-9]{0,2}))?", reference)
        if not match or (match[5] and not 0 <= int(match[5]) - int(match[4]) < 7):
            raise BriefUsageError(f"Use a verse or up to seven verses in one chapter, e.g. {ctx.clean_prefix}bible John 3:16-18.")
        try:
            data = await public_json("https://bible-api.com/" + quote(reference, safe=""), params={"translation": "web"})
        except aiohttp.ClientResponseError as error:
            if error.status == 404:
                raise BriefUsageError("Couldn’t find that Bible passage.") from None
            raise BriefUsageError("Bible lookup isn't working right now. Try again in a minute.") from None
        except (aiohttp.ClientError, TimeoutError, ValueError):
            raise BriefUsageError("Bible lookup isn't working right now. Try again in a minute.") from None
        if not isinstance(data, dict) or data.get("translation_id") != "web":
            raise BriefUsageError("That passage isn't available in this translation. Try another one.")
        await send_passage(ctx, data.get("reference"), data.get("text"),
                           "World English Bible (WEB) · Public domain", "https://ebible.org/eng-web/")

    @commands.command()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def quran(self, ctx, reference: str):
        """Look up an English Quran verse by surah and ayah, for example 2:255."""
        match = re.fullmatch(r"([1-9][0-9]{0,2}):([1-9][0-9]{0,2})", reference)
        if not match or int(match[1]) > 114:
            raise BriefUsageError(f"Use a surah and ayah, e.g. {ctx.clean_prefix}quran 2:255.")
        try:
            data = await public_json(f"https://api.alquran.cloud/v1/ayah/{reference}/en.pickthall")
            verse = data["data"]
            if (verse["edition"]["identifier"] != "en.pickthall" or
                    (verse["surah"]["number"], verse["numberInSurah"]) != tuple(map(int, match.groups()))):
                raise ValueError("Unexpected translation")
        except aiohttp.ClientResponseError as error:
            if error.status == 404:
                raise BriefUsageError("Couldn’t find that Quran verse.") from None
            raise BriefUsageError("Quran lookup isn't working right now. Try again in a minute.") from None
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            raise BriefUsageError("Quran lookup isn't working right now. Try again in a minute.") from None
        await send_passage(ctx, f"Quran {reference}", verse.get("text"),
                           "Marmaduke Pickthall · The Meaning of the Glorious Koran",
                           f"https://api.alquran.cloud/v1/ayah/{reference}/en.pickthall")

    @commands.command()
    async def joke(self, ctx):
        """Get a random joke."""
        fallback = (
            ("Why did the bicycle fall over?", "It was two-tired."),
            ("What do clouds wear under their shorts?", "Thunderwear."),
            ("What did the ocean say to the beach?", "Nothing. It just waved."),
        )
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=4)
            ) as session:
                async with session.get(
                    "https://official-joke-api.appspot.com/random_joke"
                ) as response:
                    response.raise_for_status()
                    data = await response.json()
            setup, punchline = data["setup"], data["punchline"]
            if not all(
                isinstance(value, str) and value.strip() for value in (setup, punchline)
            ):
                raise ValueError("Invalid joke")
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError):
            setup, punchline = random.choice(fallback)
        embed, classic = spoiler_cards("😄", "Joke", setup, "Punchline", punchline)
        await ctx.send(embed=embed, classic=classic)

    @commands.command()
    async def trivia(self, ctx):
        """Answer a trivia question."""
        question, answer, from_provider = await self.next_trivia()
        embed, classic = spoiler_cards("🧠", "Trivia", question, "Answer", answer)
        if from_provider:
            embed.set_footer(text="Open Trivia DB")
            classic.set_footer(text="Open Trivia DB")
        await ctx.send(embed=embed, classic=classic)

    @commands.command()
    async def roll(self, ctx, dice: str = "1d6"):
        """Roll dice, for example 2d6."""
        try:
            rolls, limit = map(int, dice.lower().split("d"))
        except ValueError:
            raise BriefUsageError(f"Write how many dice, then `d`, then how many sides each has. Two six-sided dice are `{ctx.clean_prefix}roll 2d6`.") from None
        if not 1 <= rolls <= 100 or not 1 <= limit <= 1000000:
            raise BriefUsageError("Roll 1 to 100 dice, with up to 1,000,000 sides each.")
        results = [random.randint(1, limit) for _ in range(rolls)]
        classic = card("Dice roll", f"**{rolls}d{limit}**")
        field(classic, "Results", ", ".join(map(str, results)), inline=False)
        field(classic, "Total", str(sum(results)))
        await ctx.send(embed=dice_card(results), classic=classic)

    @commands.command()
    async def eightball(self, ctx, *, question: str):
        """Ask the magic 8-ball a question."""
        responses = [
            "It is certain.",
            "It is decidedly so.",
            "Without a doubt.",
            "Yes – definitely.",
            "You may rely on it.",
            "As I see it, yes.",
            "Most likely.",
            "Outlook good.",
            "Yes.",
            "Signs point to yes.",
            "Reply hazy, try again.",
            "Ask again later.",
            "Better not tell you now.",
            "Cannot predict now.",
            "Concentrate and ask again.",
            "Don't count on it.",
            "My reply is no.",
            "My sources say no.",
            "Outlook not so good.",
            "Very doubtful.",
        ]
        pick = random.randrange(len(responses))
        colour = theme.SUCCESS if pick < 10 else theme.NEUTRAL if pick < 15 else theme.ERROR
        embed = card(None, f"> {safe(' '.join(question.split()), 1500)}\n### 🎱 {responses[pick]}", colour=colour)
        classic = card("Magic 8-ball", safe(question, 2000))
        field(classic, "Answer", responses[pick], inline=False)
        await ctx.send(embed=embed, classic=classic)

    async def animal(self, ctx, kind):
        cat = kind == "cat"
        try:
            data = await public_json("https://api.thecatapi.com/v1/images/search" if cat else
                                     "https://dog.ceo/api/breeds/image/random")
            url = data[0]["url"] if cat else data["message"]
            from urllib.parse import urlsplit

            parsed = urlsplit(url)
            if parsed.scheme != "https" or parsed.hostname != ("cdn2.thecatapi.com" if cat else "images.dog.ceo"):
                raise ValueError("Unexpected image source")
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            await ctx.send(f"Couldn’t fetch a {kind} picture right now.")
            return
        embed = card(None, "🐱 Meow." if kind == "cat" else "🐶 Woof.", colour=theme.COMMUNITY)
        classic = card(f"A {kind} for your day")
        embed.set_image(url=url)
        classic.set_image(url=url)
        await ctx.send(embed=embed, classic=classic)

    @commands.command()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def cat(self, ctx):
        """kitty cat"""
        await self.animal(ctx, "cat")

    @commands.command()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def dog(self, ctx):
        """Get a random dog photo."""
        await self.animal(ctx, "dog")

    @commands.command(aliases=["av", "pfp"])
    async def avatar(self, ctx, user: MemberReference = None):
        """View a member's avatar at full size."""
        user = user or ctx.author
        image = avatar_url(user)
        embed = card(prefix("reply_info", f"{safe(user.display_name, 80)}’s avatar"), colour=theme.COMMUNITY)
        if not image:
            embed.description = "There’s no avatar available for this member."
            await ctx.send(embed=embed)
            return
        await self.full_picture(ctx, embed, image)

    async def full_picture(self, ctx, embed, image):
        embed.set_image(url=image)
        view = View()
        view.add_item(Button(label="Open original", url=image))
        await ctx.send(embed=embed, view=view)

    @commands.command()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def banner(self, ctx, user: MemberReference = None):
        """View a member's profile banner at full size."""
        user = user or ctx.author
        image = getattr(user, "guild_banner", None)
        if image is None:
            try:
                image = (await ctx.bot.fetch_user(user.id)).banner
            except discord.HTTPException:
                raise BriefUsageError("Discord didn't answer. Try again in a moment.") from None
        if image is None:
            await ctx.send(f"{user.mention} doesn't have a profile banner.", allowed_mentions=discord.AllowedMentions.none())
            return
        title = prefix("reply_info", f"{safe(user.display_name, 80)}’s banner")
        await self.full_picture(ctx, card(title, colour=theme.COMMUNITY), image.with_size(4096).url)

    @commands.command(aliases=["sbanner"])
    @commands.guild_only()
    async def serverbanner(self, ctx):
        """View this server's banner at full size."""
        if ctx.guild.banner is None:
            await ctx.send("This server doesn't have a banner. Discord unlocks them with enough boosts.")
            return
        title = prefix("reply_info", f"{safe(ctx.guild.name, 80)}’s banner")
        await self.full_picture(ctx, card(title, colour=theme.COMMUNITY), ctx.guild.banner.with_size(4096).url)

    @commands.command(aliases=["sicon"])
    @commands.guild_only()
    async def servericon(self, ctx):
        """View this server's icon at full size."""
        if ctx.guild.icon is None:
            await ctx.send("This server doesn't have an icon.")
            return
        title = prefix("reply_info", f"{safe(ctx.guild.name, 80)}’s icon")
        await self.full_picture(ctx, card(title, colour=theme.COMMUNITY), ctx.guild.icon.with_size(4096).url)
