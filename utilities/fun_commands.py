"""Silly social commands: shipping, petting, hugging, roasting, quote pictures and the shared vape."""

import asyncio
import hashlib
import random
from datetime import datetime, timezone
from time import time

import discord
from discord.ext import commands

from core import theme
from core.command_input import MemberReference
from core.command_ui import BriefUsageError, UsageError, card, field, safe
from core.modules import Module
from database.storage import _connection
from utilities.message_effects import reply_message

VAPE_HOLD = 30  # Seconds the holder has before anyone can steal it.
FLAVOURS = ("blue razz", "strawberry ice", "watermelon", "mango", "cola", "mint", "banana milk", "grape",
            "toilet water", "wet dog", "printer ink", "grandma's carpet", "unseasoned chicken", "the void")
ACTIONS = {
    "hug": ("hugged", "🤗", ("That's adorable.", "Squeezed a bit too hard.", "Nobody is crying, you're crying.")),
    "slap": ("slapped", "🖐️", ("You could hear it from here.", "Deserved? Probably.", "The whole chat felt that.")),
    "bonk": ("bonked", "🔨", ("Straight on the head.", "A clean hit.", "Their last brain cell is gone.")),
}
ALONE = {
    "hug": "gave themselves a hug. We've all been there.",
    "slap": "slapped themselves. Why?",
    "bonk": "bonked themselves. Very self-aware.",
}
ROASTS = (
    "You're the reason shampoo has instructions.", "Your Wi-Fi has a stronger personality.",
    "You have the energy of a phone on 2%.", "Even autocorrect has given up on you.",
    "You'd lose a staring contest with a photo.", "You bring everyone so much joy when you go offline.",
    "Your search history is just 'how to'.", "You're a human loading screen.",
    "You type like your keyboard is on fire.", "If you were a spice, you'd be flour.",
    "You're the 'before' picture.", "Your group chat has a group chat without you.",
    "You clap when the plane lands, and you weren't even on it.", "You're proof that lag exists in real life.",
    "You'd get stuck on a tutorial level.", "Your alarm clock presses snooze on you.",
    "You're like a cloud. When you disappear, it's a lovely day.", "You use light mode and it shows.",
    "You've been buffering since 2014.", "Your best angle is the mute button.",
)
COMPLIMENTS = (
    "You make this server better by being in it.", "You're funnier than you think you are.",
    "Your taste is immaculate.", "You explain things without making anyone feel daft.",
    "You'd be the first person people call with good news.", "You have main character energy, the good kind.",
    "People feel calmer when you turn up.", "You remember the little things, and people notice.",
    "You're the human version of a good playlist.", "You'd survive a zombie apocalypse and bring snacks.",
    "You make boring chats worth reading.", "You're someone's favourite notification.",
    "You've got better at so much this year.", "Your laugh is contagious, even in text.",
    "You're kind even when nobody's looking.", "You deserve the last slice.",
)
VERDICTS = (
    (95, "Soulmates. Someone book a venue."), (80, "Get a room, you two."), (60, "There's definitely something there."),
    (40, "Could work, with snacks."), (20, "Better as friends."), (5, "Keep them in separate channels."),
    (0, "Not in this lifetime."),
)


def prepare(db):
    db.execute("""CREATE TABLE IF NOT EXISTS fun_counts (
        guild INTEGER, kind TEXT, actor INTEGER, target INTEGER, count INTEGER NOT NULL,
        PRIMARY KEY(guild, kind, actor, target)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS vapes (
        guild INTEGER PRIMARY KEY, holder INTEGER, flavour TEXT NOT NULL, since INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS vape_puffs (
        guild INTEGER, member INTEGER, puffs INTEGER NOT NULL, PRIMARY KEY(guild, member)) WITHOUT ROWID""")


def run(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        return work(db)


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM fun_counts WHERE actor=? OR target=?", (member, member))
    db.execute("DELETE FROM vape_puffs WHERE member=?", (member,))
    db.execute("UPDATE vapes SET holder=NULL WHERE holder=?", (member,))


def forget_guild(root, guild):
    def work(db):
        for table in ("fun_counts", "vapes", "vape_puffs"):
            db.execute(f"DELETE FROM {table} WHERE guild=?", (guild,))
    run(root, work)


def percent(*parts):
    """A score from 0 to 100 that's always the same for the same things."""
    return int.from_bytes(hashlib.sha256("|".join(map(str, parts)).encode()).digest()[:4]) % 101


def ship_name(first, second):
    return (first[:(len(first) + 1) // 2] + second[len(second) // 2:]).strip() or "???"


def ship_verdict(score):
    return next(text for needed, text in VERDICTS if score >= needed)


def count_action(root, guild, kind, actor, target):
    def work(db):
        db.execute("""INSERT INTO fun_counts VALUES (?,?,?,?,1)
            ON CONFLICT(guild,kind,actor,target) DO UPDATE SET count=count+1""", (guild, kind, actor, target))
        return db.execute("SELECT count FROM fun_counts WHERE guild=? AND kind=? AND actor=? AND target=?",
                          (guild, kind, actor, target)).fetchone()[0]
    return run(root, work)


def vape_state(root, guild):
    def work(db):
        db.execute("INSERT OR IGNORE INTO vapes VALUES (?,NULL,?,0)", (guild, FLAVOURS[0]))
        return db.execute("SELECT holder,flavour,since FROM vapes WHERE guild=?", (guild,)).fetchone()
    return run(root, work)


def take_vape(root, guild, member, present, now):
    """The previous holder, or an error if it can't be stolen yet. `present` says whether someone's still here."""
    vape_state(root, guild)

    def work(db):
        holder, since = db.execute("SELECT holder,since FROM vapes WHERE guild=?", (guild,)).fetchone()
        if holder == member:
            raise BriefUsageError("You already have the vape.")
        left = since + VAPE_HOLD - now
        if holder and left > 0 and present(holder):
            raise BriefUsageError(f"They only just got it. Try again in {left} seconds.")
        db.execute("UPDATE vapes SET holder=?,since=? WHERE guild=?", (member, now, guild))
        return holder
    return run(root, work)


def puff(root, guild, member):
    """(flavour, this member's puffs, the server's puffs), or None if they don't have the vape."""
    def work(db):
        row = db.execute("SELECT holder,flavour FROM vapes WHERE guild=?", (guild,)).fetchone()
        if not row or row[0] != member:
            return None
        db.execute("""INSERT INTO vape_puffs VALUES (?,?,1)
            ON CONFLICT(guild,member) DO UPDATE SET puffs=puffs+1""", (guild, member))
        mine = db.execute("SELECT puffs FROM vape_puffs WHERE guild=? AND member=?", (guild, member)).fetchone()[0]
        total = db.execute("SELECT sum(puffs) FROM vape_puffs WHERE guild=?", (guild,)).fetchone()[0]
        return row[1], mine, total
    return run(root, work)


def set_flavour(root, guild, member, flavour):
    return run(root, lambda db: db.execute("UPDATE vapes SET flavour=? WHERE guild=? AND holder=?",
                                           (flavour, guild, member)).rowcount > 0)


def top_vapers(root, guild):
    return run(root, lambda db: db.execute(
        "SELECT member,puffs FROM vape_puffs WHERE guild=? ORDER BY puffs DESC,member LIMIT 50", (guild,)).fetchall())


def name_in(guild, member_id):
    member = guild.get_member(member_id)
    return safe(member.display_name, 40) if member else "someone who left"


class FunCommands(commands.Cog, name="Fun extras"):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root
        self.slots = asyncio.Semaphore(2)

    async def picture(self, make, members, *args):
        """Download avatars and draw away from the main loop, two pictures at a time."""
        if self.slots.locked():
            raise BriefUsageError("Two other pictures are being made. Try again in a moment.")
        async with self.slots:
            try:
                async with asyncio.timeout(10):
                    avatars = [await member.display_avatar.replace(size=512, static_format="png").read()
                               for member in members]
                return await asyncio.to_thread(make, *avatars, *args)
            except (discord.HTTPException, TimeoutError, ValueError, OSError):
                raise BriefUsageError("Actualic couldn't make that picture. Try again in a moment.") from None

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(3, 15, commands.BucketType.user)
    async def ship(self, ctx, first: MemberReference, second: MemberReference = None):
        """See how compatible two people are. The same pair always gets the same score."""
        from utilities.fun_images import ship_card

        if second is None:
            first, second = ctx.author, first
        same = first.id == second.id
        score = 100 if same else percent("ship", *sorted((first.id, second.id)))
        output = await self.picture(lambda a, b: ship_card(a, b, score), (first, second))
        embed = card(f"💞 {safe(ship_name(first.display_name, second.display_name), 80)}",
                     f"**{safe(first.display_name, 60)}** and **{safe(second.display_name, 60)}** are "
                     f"**{score}%** compatible.\n{'Self-love is important.' if same else ship_verdict(score)}",
                     colour=theme.COMMUNITY)
        embed.set_image(url="attachment://ship.png")
        await ctx.send(embed=embed, file=discord.File(output, "ship.png"))

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(2, 12, commands.BucketType.user)
    async def petpet(self, ctx, member: MemberReference = None):
        """Pat someone's avatar, as a GIF."""
        from utilities.fun_images import petpet

        output = await self.picture(petpet, (member or ctx.author,))
        await ctx.send(file=discord.File(output, "petpet.gif"))

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(2, 12, commands.BucketType.user)
    async def quotepic(self, ctx):
        """Reply to a message to turn it into a moody black and white picture."""
        from utilities.fun_images import drawable, quote_picture

        source = await reply_message(ctx)
        text = source.clean_content.strip() if source else ""
        if not drawable(text):
            raise BriefUsageError("Reply to a message with some text in it.")
        if len(text) > 300:
            raise BriefUsageError("That's too long for a picture. Choose a message of up to 300 characters.")
        author = source.author
        output = await self.picture(lambda a: quote_picture(a, text, author.display_name, author.name), (author,))
        await ctx.send(file=discord.File(output, "quote.png"))

    @commands.command()
    async def rate(self, ctx, *, thing: str):
        """Get an honest rating out of 10 for anything."""
        if len(thing) > 150:
            raise BriefUsageError("Choose something up to 150 characters.")
        score = percent("rate", thing.casefold().strip()) / 10
        mood = ("Elite." if score >= 9 else "Solid." if score >= 7 else "Fine, I suppose." if score >= 4
                else "Absolutely not.")
        await ctx.send(embed=card("Rating", f"**{safe(thing, 300)}**\n## {score:g}/10\n{mood}", colour=theme.COMMUNITY),
                       allowed_mentions=discord.AllowedMentions.none())

    @commands.command(aliases=["cooked"])
    @commands.guild_only()
    async def howcooked(self, ctx, member: MemberReference = None):
        """Find out how cooked someone is today."""
        member = member or ctx.author
        score = percent("cooked", member.id, datetime.now(timezone.utc).date())
        state = ("Charcoal." if score >= 95 else "Well done." if score >= 75 else "Medium." if score >= 50
                 else "Rare." if score >= 20 else "Still frozen.")
        filled = round(score / 10)
        await ctx.send(embed=card(f"{safe(member.display_name, 80)} is {score}% cooked",
                                  f"{'🟧' * filled}{'⬛' * (10 - filled)}\n{state}", colour=theme.WARNING))

    async def act(self, ctx, kind, member):
        done, emoji, lines = ACTIONS[kind]
        actor = safe(ctx.author.display_name, 60)
        if member.id == ctx.author.id:
            text = f"{emoji} **{actor}** {ALONE[kind]}"
        else:
            count = await asyncio.to_thread(count_action, self.root, ctx.guild.id, kind, ctx.author.id, member.id)
            times = "for the first time" if count == 1 else f"{count:,} times"
            text = (f"{emoji} **{actor}** has {done} **{safe(member.display_name, 60)}** {times}.\n"
                    f"-# {random.choice(lines)}")
        await ctx.send(embed=card(None, text, colour=theme.COMMUNITY))

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(4, 15, commands.BucketType.user)
    async def hug(self, ctx, member: MemberReference):
        """Hug someone. Actualic keeps count."""
        await self.act(ctx, "hug", member)

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(4, 15, commands.BucketType.user)
    async def slap(self, ctx, member: MemberReference):
        """Slap someone. Actualic keeps count."""
        await self.act(ctx, "slap", member)

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(4, 15, commands.BucketType.user)
    async def bonk(self, ctx, member: MemberReference):
        """Bonk someone. Actualic keeps count."""
        await self.act(ctx, "bonk", member)

    @commands.command()
    @commands.guild_only()
    async def roast(self, ctx, member: MemberReference = None):
        """Roast someone, gently."""
        member = member or ctx.author
        await ctx.send(embed=card(f"🔥 {safe(member.display_name, 80)}", random.choice(ROASTS), colour=theme.WARNING))

    @commands.command()
    @commands.guild_only()
    async def compliment(self, ctx, member: MemberReference = None):
        """Say something nice about someone."""
        member = member or ctx.author
        await ctx.send(embed=card(f"💐 {safe(member.display_name, 80)}", random.choice(COMPLIMENTS),
                                  colour=theme.SUCCESS))

    @commands.group(invoke_without_command=True, case_insensitive=True)
    @commands.guild_only()
    async def vape(self, ctx):
        """See who has the server's one shared vape."""
        holder, flavour, _ = await asyncio.to_thread(vape_state, self.root, ctx.guild.id)
        present = ctx.guild.get_member(holder) if holder else None
        p = ctx.clean_prefix
        embed = card("The server vape", f"**{safe(present.display_name, 60)}** has it." if present
                     else "It's on the floor. Anyone can grab it.", colour=theme.COMMUNITY)
        field(embed, "Flavour", flavour.capitalize())
        field(embed, "Commands", f"`{p}vape steal` · `{p}vape hit` · `{p}vape flavour` · `{p}vape top`", inline=False)
        await ctx.send(embed=embed)

    @vape.command(aliases=["take", "grab"])
    @commands.guild_only()
    @commands.cooldown(2, 10, commands.BucketType.user)
    async def steal(self, ctx):
        """Steal the vape from whoever has it."""
        holder = await asyncio.to_thread(take_vape, self.root, ctx.guild.id, ctx.author.id,
                                         lambda member: ctx.guild.get_member(member) is not None, int(time()))
        source = f"from **{name_in(ctx.guild, holder)}**" if holder else "off the floor"
        await ctx.send(embed=card("Yoink", f"**{safe(ctx.author.display_name, 60)}** took the vape {source}.",
                                  colour=theme.COMMUNITY))

    @vape.command(aliases=["puff"])
    @commands.guild_only()
    @commands.cooldown(3, 10, commands.BucketType.user)
    async def hit(self, ctx):
        """Take a puff, if you have the vape."""
        result = await asyncio.to_thread(puff, self.root, ctx.guild.id, ctx.author.id)
        if result is None:
            raise BriefUsageError(f"You don't have the vape. Try `{ctx.clean_prefix}vape steal`.")
        flavour, mine, total = result
        embed = card(None, f"💨 **{safe(ctx.author.display_name, 60)}** blew a huge cloud of **{flavour}**.",
                     colour=theme.COMMUNITY)
        embed.set_footer(text=f"{mine:,} of your puffs · {total:,} in this server")
        await ctx.send(embed=embed)

    @vape.command(name="flavour", aliases=["flavor"])
    @commands.guild_only()
    async def flavour(self, ctx, *, flavour: str = None):
        """See the flavours, or change it if you have the vape."""
        options = ", ".join(FLAVOURS)
        if flavour is None:
            _, current, _ = await asyncio.to_thread(vape_state, self.root, ctx.guild.id)
            await ctx.send(embed=card("Vape flavours", f"Now: **{current}**\n\n{options}", colour=theme.COMMUNITY))
            return
        flavour = flavour.casefold().strip()
        if flavour not in FLAVOURS:
            raise UsageError(f"Choose a flavour: {options}.")
        if not await asyncio.to_thread(set_flavour, self.root, ctx.guild.id, ctx.author.id, flavour):
            raise BriefUsageError("Only the person with the vape can change its flavour.")
        await ctx.send(embed=card("New flavour", f"The vape is now **{flavour}**. Enjoy.", colour=theme.COMMUNITY))

    @vape.command(name="top", aliases=["leaderboard"])
    @commands.guild_only()
    async def vape_top(self, ctx):
        """See who's had the most puffs."""
        rows = [(member, puffs) for member, puffs in await asyncio.to_thread(top_vapers, self.root, ctx.guild.id)
                if ctx.guild.get_member(member)][:10]
        text = "\n".join(f"`{n:>2}.` **{name_in(ctx.guild, member)}** · {puffs:,} puff{'s' * (puffs != 1)}"
                         for n, (member, puffs) in enumerate(rows, 1))
        await ctx.send(embed=card("Biggest vapers", text or "Nobody has had a puff yet.", colour=theme.COMMUNITY))


MODULE = Module(
    name="fun-extras",
    optional=True,
    title="Fun extras",
    summary="Shipping, petting, hugging, roasting, quote pictures and a shared vape.",
    category="Fun",
    cogs=(lambda ctx: FunCommands(ctx.bot, ctx.runtime),),
    files=("utilities/fun_commands.py", "utilities/fun_images.py"),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
