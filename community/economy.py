import asyncio
import os
import logging
import random
import re
import time

import discord
from discord.ext import commands

from community import economy_rules as rules, economy_store as store
from community.economy_world import CHOICES, CRIMES, ITEMS, JOBS, MILESTONES, SECTIONS, SHOW_OFF
from community.families import Ask
from community.roles import role_problems
from community.settings import single_emoji
from core import access, theme
from core.command_input import is_server_owner, MemberReference, RoleReference, duration_label, duration_seconds
from core.command_ui import BriefUsageError, OwnedView, PagesView, UsageError, avatar_url, card, field, safe
from core.modules import Module
from core.paths import RUNTIME
from core.permissions import has_permission
from utilities.fun_games import LOBBY_SECONDS, Lobby

log = logging.getLogger(__name__)
CREW = 8
MOST_ROLES = 20
LONGEST_WAIT = 30 * rules.DAY
quick = commands.cooldown(4, 10, commands.BucketType.user)
admin = commands.has_guild_permissions(administrator=True)


def shown(result):
    lines = [result.text, *(f"-# {note}" for note in result.notes)]
    if result.choice:
        lines.append("\n" + CHOICES[result.choice].text)
    return card(None, "\n".join(lines), colour={True: theme.SUCCESS, False: theme.ERROR}.get(result.good))


def when(ready, now):
    return "**ready**" if ready <= now else f"<t:{ready}:R>"


class SurpriseView(OwnedView):
    def __init__(self, ctx, cog, result):
        super().__init__(ctx)
        self.timeout = 60
        self.cog, self.result, self.answered = cog, result, False
        choice = CHOICES[result.choice]
        for yes, words in ((True, choice.yes[0]), (False, choice.no[0])):
            button = discord.ui.Button(label=words, style=discord.ButtonStyle.primary if yes else discord.ButtonStyle.secondary)
            button.callback = self.answer(yes)
            self.add_item(button)

    def answer(self, yes):
        async def callback(interaction):
            if self.answered:
                await interaction.response.defer()
                return
            self.answered = True
            self.stop()
            await interaction.response.defer()
            ending = await self.cog.play(self.ctx.guild, interaction.user, lambda me, turn: rules.choose(me, turn, self.result.choice, yes))
            ending.text = f"{self.result.text}\n\n{ending.text}"
            await interaction.edit_original_response(embed=shown(ending), view=None)
        return callback


class CrimeView(OwnedView):
    def __init__(self, ctx, cog, offers):
        super().__init__(ctx)
        self.timeout = 60
        self.cog, self.chosen = cog, False
        for key in offers:
            button = discord.ui.Button(label=CRIMES[key].name, emoji=CRIMES[key].emoji)
            button.callback = self.commit(key)
            self.add_item(button)

    def commit(self, key):
        async def callback(interaction):
            if self.chosen:
                await interaction.response.defer()
                return
            self.chosen = True
            self.stop()
            await interaction.response.defer()
            try:
                embed = shown(await self.cog.play(self.ctx.guild, interaction.user, lambda me, turn: rules.crime(me, turn, key)))
            except UsageError as error:
                embed = card(None, str(error))
            await interaction.edit_original_response(embed=embed, view=None)
        return callback


class HomeView(OwnedView):
    ACTIONS = {"claim": ("Claim", "📅"), "work": ("Work", "👟"), "fish": ("Fish", "🎣"), "dig": ("Dig", "⛏️")}

    def __init__(self, ctx, cog, account, now):
        super().__init__(ctx)
        self.cog, self.buttons = cog, {}
        for name, (label, emoji) in self.ACTIONS.items():
            button = discord.ui.Button(label=label, emoji=emoji)
            button.callback = self.press(name)
            self.buttons[name] = button
            self.add_item(button)
        self.refresh(account, now)

    def refresh(self, account, now):
        times = timers(account, now)
        for name, button in self.buttons.items():
            button.disabled = min((times[key] for key in ("daily", "weekly", "monthly")), default=0) > now if name == "claim" else \
                times.get(name, now + 1) > now
            button.style = discord.ButtonStyle.secondary if button.disabled else discord.ButtonStyle.success

    def press(self, name):
        async def callback(interaction):
            await interaction.response.defer()
            try:
                access.require(self.cog.bot, interaction.guild, interaction.user, interaction.channel, name)
                result = await self.cog.do(name, interaction.guild, interaction.user)
            except UsageError as error:
                await interaction.followup.send(str(error), ephemeral=True)
                return
            embed, account, now = await self.cog.home(self.ctx.guild, interaction.user, self.ctx.clean_prefix)
            self.refresh(account, now)
            await interaction.edit_original_response(embed=embed, view=self)
            await self.cog.reply(self.ctx, result, interaction.followup.send)
        return callback


def chosen(member):
    return str(member.id) in os.getenv("ACTUALIC_UNIVERSE_OWNERS", "").replace(",", " ").split()


class ShopView(PagesView):
    def __init__(self, ctx, cog, sections):
        self.cog, self.sections, self.menu = cog, sections, None
        super().__init__(ctx, [page for _, page, _ in sections])

    def refresh_buttons(self):
        self.clear_items()
        if keys := self.sections[self.page][2]:
            self.menu = discord.ui.Select(placeholder="Buy something", row=0, options=[
                discord.SelectOption(label=ITEMS[key].name, value=key, emoji=ITEMS[key].emoji, description=ITEMS[key].costs) for key in keys])
            self.menu.callback = self.buy
            self.add_item(self.menu)
        for number, (name, *_) in enumerate(self.sections):
            here = number == self.page
            button = discord.ui.Button(label=name, disabled=here, row=1 + number // 5,
                                       style=discord.ButtonStyle.primary if here else discord.ButtonStyle.secondary)
            button.callback = self.turn_to(number)
            self.add_item(button)

    def turn_to(self, number):
        async def callback(interaction):
            self.page = number
            self.refresh_buttons()
            await self.edit_page(interaction)
        return callback

    async def buy(self, interaction):
        key = self.menu.values[0]
        await interaction.response.defer()
        try:
            access.require(self.cog.bot, interaction.guild, interaction.user, interaction.channel, "buy")
            result = await self.cog.play(interaction.guild, interaction.user, lambda me, turn: rules.buy(me, turn, key, chosen=chosen(interaction.user)))
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.followup.send(embed=shown(result), ephemeral=True)


class Crew(Lobby):
    limit = CREW

    def __init__(self, ctx, cog):
        super().__init__(ctx.author)
        self.ctx, self.cog = ctx, cog

    async def interaction_check(self, interaction):
        try:
            self.cog.need(self.ctx.guild)
            access.require(self.cog.bot, self.ctx.guild, interaction.user, interaction.channel, "heist")
            await asyncio.to_thread(self.cog.can_join, self.ctx.guild.id, interaction.user.id)
        except UsageError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return False
        return True

    def embed(self):
        embed = card("🏦 A heist is being planned", f"It costs {self.cog.symbol(self.ctx.guild.id, rules.STAKE)} to join. More people, better odds.\n\n"
                     + "\n".join(f"🥷 {player.mention}" for player in self.players))
        embed.set_footer(text=f"{rules.heist_chance(len(self.players))}% chance · Starts in {LOBBY_SECONDS} seconds")
        return embed


def timers(account, now):
    daily = now if account.data.get("daily") != now // rules.DAY else (now // rules.DAY + 1) * rules.DAY
    names = ["weekly", "monthly", "work", "crime", "rob", "heist"]
    names += [name for name, tool in (("fish", "rod"), ("dig", "shovel")) if account.items.get(tool)]
    return {"daily": daily} | {name: account.ready.get(name, 0) for name in names}


class Economy(commands.Cog):
    def __init__(self, bot, root=RUNTIME, rng=None):
        self.bot, self.root = bot, root
        self.rng = rng or random.SystemRandom()
        self.planning = set()

    def on(self, guild_id):
        return self.bot.community.enabled(guild_id, "economy")

    def settings(self, guild_id):
        return self.bot.community.config(guild_id).get("economy") or {}

    def need(self, guild):
        if not self.on(guild.id):
            raise UsageError(f"The economy is off in this server. The server owner can turn it on with `{self.bot.community.guild_prefix(guild.id)}modules economy on`.")

    async def cog_check(self, ctx):
        if ctx.guild is None:
            raise commands.NoPrivateMessage()
        self.need(ctx.guild)
        return True

    async def change_settings(self, guild, **values):
        def change(current):
            current = current or {}
            current["economy"] = {**(current.get("economy") or {}), **values}
            return current
        await asyncio.to_thread(self.bot.community.state.mutate, guild.id, change)

    def turn(self, guild_id):
        settings = self.settings(guild_id)
        return rules.Turn(guild_id, int(time.time()), self.rng, settings.get("emoji", "🪙"), self.bot.community.guild_prefix(guild_id),
                          settings.get("waits") or {}, settings.get("gambling") is not False)

    def symbol(self, guild_id, amount):
        return self.turn(guild_id).money(amount)

    async def play(self, guild, member, rule, *others, open_others=True):
        self.need(guild)
        turn = self.turn(guild.id)

        def work(accounts):
            return rules.finish(accounts[0], turn, rule(*accounts, turn))
        return await asyncio.to_thread(store.change, self.root, guild.id, [member.id, *(other.id for other in others)], work, open_others=open_others)

    async def do(self, name, guild, member):
        if name in {"claim", "daily"}:
            married = await asyncio.to_thread(store.married, self.root, guild.id, member.id)
            return await self.play(guild, member, lambda me, turn: getattr(rules, name)(me, turn, married))
        if name == "work":
            return await self.play(guild, member, rules.work)
        return await self.play(guild, member, lambda me, turn: (rules.gather if name in {"fish", "dig"} else rules.regular)(me, turn, name))

    async def reply(self, ctx, result, send=None):
        view = SurpriseView(ctx, self, result) if result.choice else None
        extra = {"view": view} if view else {}
        if send is None:
            message = await ctx.send(embed=shown(result), as_written=True, **extra)
        else:
            message = await send(embed=shown(result), wait=True, allowed_mentions=discord.AllowedMentions.none(), **extra)
        if view:
            view.message = message

    async def run(self, ctx, rule, *others, **options):
        await self.reply(ctx, await self.play(ctx.guild, ctx.author, rule, *others, **options))

    async def account(self, guild, member):
        return await asyncio.to_thread(store.look, self.root, guild.id, member.id)

    async def theirs(self, ctx, member):
        member = member or ctx.author
        if member.bot:
            raise BriefUsageError("Bots don't have pockets.")
        found = await self.account(ctx.guild, member)
        if found is None and member.id != ctx.author.id:
            raise BriefUsageError(f"{safe(member.display_name, 60)} hasn't used the economy yet.")
        return member, found or store.Account(member.id)

    async def places(self, guild):
        return [(member, amount) for number, amount in await asyncio.to_thread(store.richest, self.root, guild.id) if (member := guild.get_member(number))]

    def pay_existing(self, guild_id, member_id, work):
        turn = self.turn(guild_id)

        def paid(accounts):
            return None if accounts[0] is None else work(accounts[0], turn)
        return store.change(self.root, guild_id, [member_id], paid, open_first=False)

    async def game_won(self, guild, member, amount):
        if guild is None or not self.on(guild.id):
            return ""
        paid = await asyncio.to_thread(self.pay_existing, guild.id, member.id, lambda me, turn: rules.won_game(me, turn, amount))
        return f"\n-# +{paid:,} {self.turn(guild.id).symbol}" if paid else ""

    async def level_reached(self, guild, member, level):
        if self.on(guild.id):
            await asyncio.to_thread(self.pay_existing, guild.id, member.id, lambda me, turn: rules.levelled_up(me, turn, level))

    async def home(self, guild, member, prefix):
        account, turn = await self.account(guild, member) or store.Account(member.id), self.turn(guild.id)
        times = timers(account, turn.now)
        names = {"daily": "📅 Daily", "weekly": "🗓️ Weekly", "monthly": "🧾 Monthly", "work": f"{JOBS[rules.job_of(account)].emoji} Work",
                 "fish": "🎣 Fish", "dig": "⛏️ Dig", "crime": "🕶️ Crime", "rob": "🧤 Rob", "heist": "🏦 Heist"}
        embed = card(f"{safe(member.display_name, 80)}'s money", f"### {turn.money(account.worth)}\n👛 {account.wallet:,} · 🏦 {account.bank:,}")
        field(embed, "Ready", "\n".join(f"{names[key]} · {when(ready, turn.now)}" for key, ready in times.items()))
        field(embed, "Spend it", f"`{prefix}shop`\n`{prefix}inventory`\n`{prefix}gamble`\n`{prefix}pay`\n`{prefix}milestones`\n`{prefix}rich`")
        if turn.golden:
            embed.set_footer(text="☀️ It's golden hour. Work pays half as much again.")
        return embed, account, turn.now

    @commands.group(invoke_without_command=True, case_insensitive=True, aliases=["eco", "money", "cooldowns"])
    @quick
    async def economy(self, ctx):
        """Your money, what's ready and buttons for the quick things."""
        embed, account, now = await self.home(ctx.guild, ctx.author, ctx.clean_prefix)
        view = HomeView(ctx, self, account, now)
        view.message = await ctx.send(embed=embed, view=view, as_written=True)

    @commands.command(aliases=["bal", "wallet", "cash"])
    @quick
    async def balance(self, ctx, *, member: MemberReference = None):
        """See what you or someone else has."""
        member, account = await self.theirs(ctx, member)
        turn = self.turn(ctx.guild.id)
        place = next((number for number, (person, _) in enumerate(await self.places(ctx.guild), 1) if person.id == member.id), None)
        embed = card(None, f"**{safe(member.display_name, 80)}** has {turn.money(account.worth)}\n👛 {account.wallet:,} · 🏦 {account.bank:,} of {account.room:,}"
                     + (f"\n-# #{place:,} in this server" if place else ""))
        await ctx.send(embed=embed, as_written=True)

    @commands.command(aliases=["moneystats"])
    @quick
    async def wealth(self, ctx, *, member: MemberReference = None):
        """Someone's money story: earned, lost, shifts, crimes and streaks."""
        member, account = await self.theirs(ctx, member)
        turn, counts = self.turn(ctx.guild.id), account.counts
        crimes, caught = counts.get("crime", 0) + counts.get("rob", 0), counts.get("caught", 0)
        job = JOBS[rules.job_of(account)]
        embed = card(f"{safe(member.display_name, 80)}'s money story", f"### {turn.money(account.worth)}\n{job.emoji} {job.name}")
        field(embed, "Money", f"Earned **{counts.get('earned', 0):,}**\nLost **{counts.get('lost', 0):,}**\nSpent **{counts.get('spent', 0):,}**\n"
                              f"Given away **{counts.get('gave', 0):,}**")
        field(embed, "Life", f"Shifts **{counts.get('work', 0):,}**\nBest streak **{account.data.get('best', 0):,}**\n"
                             f"Crimes **{crimes:,}** · Caught **{caught:,}**\nMilestones **{len(account.data.get('milestones', {}))}/{len(MILESTONES)}**")
        if prized := [f"{ITEMS[key].emoji} {ITEMS[key].name}" for key in SHOW_OFF if account.items.get(key)]:
            field(embed, "On the shelf", " · ".join(prized), inline=False)
        if avatar_url(member):
            embed.set_thumbnail(url=avatar_url(member))
        await ctx.send(embed=embed, as_written=True)

    @commands.command(aliases=["richest", "baltop"])
    @quick
    async def rich(self, ctx):
        """The richest people in this server."""
        rows, turn = await self.places(ctx.guild), self.turn(ctx.guild.id)
        if not rows:
            raise BriefUsageError(f"Nobody has any money yet. Try `{ctx.clean_prefix}claim`.")
        mine = next((number for number, (member, _) in enumerate(rows, 1) if member.id == ctx.author.id), None)
        pages = []
        for start in range(0, min(100, len(rows)), 10):
            lines = [f"{ {1: '🥇', 2: '🥈', 3: '🥉'}.get(number, f'`{number}`') } **{safe(member.display_name, 60)}** · {amount:,} {turn.symbol}"
                     for number, (member, amount) in enumerate(rows[start:start + 10], start + 1)]
            pages.append(card(f"Richest in {safe(ctx.guild.name, 100)}", "\n".join(lines) + (f"\n-# You're #{mine:,}" if mine else "")))
        if len(pages) == 1:
            await ctx.send(embed=pages[0])
            return
        view = PagesView(ctx, pages)
        view.message = await ctx.send(embed=view.embed(), view=view)

    @commands.command(aliases=["achievements"])
    @quick
    async def milestones(self, ctx, *, member: MemberReference = None):
        """Things to aim for, and what each one pays."""
        member, account = await self.theirs(ctx, member)
        reached, turn, pages = account.data.get("milestones", {}), self.turn(ctx.guild.id), []
        rows = sorted(MILESTONES.items(), key=lambda pair: pair[0] not in reached)
        for start in range(0, len(rows), 7):
            lines = []
            for key, one in rows[start:start + 7]:
                far = min(rules.progress(account, one), one.goal)
                lines.append(f"{one.emoji} **{one.name}** · {one.text}\n-# " + (f"✅ <t:{reached[key]}:D>" if key in reached else
                             f"{far:,} of {one.goal:,} · pays {one.reward:,} {turn.symbol}"))
            pages.append(card(f"{safe(member.display_name, 80)}'s milestones · {len(reached)} of {len(MILESTONES)}", "\n".join(lines)))
        view = PagesView(ctx, pages)
        view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)

    @commands.command()
    @quick
    async def daily(self, ctx):
        """Your daily money. It grows with every day in a row."""
        await self.reply(ctx, await self.do("daily", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def weekly(self, ctx):
        """A bigger reward, once a week."""
        await self.reply(ctx, await self.do("weekly", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def monthly(self, ctx):
        """The biggest reward, every 30 days."""
        await self.reply(ctx, await self.do("monthly", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def claim(self, ctx):
        """Take every reward that's ready."""
        await self.reply(ctx, await self.do("claim", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def work(self, ctx):
        """Do a shift. Some go better than others."""
        await self.reply(ctx, await self.do("work", ctx.guild, ctx.author))

    @commands.command(aliases=["jobs"])
    @quick
    async def job(self, ctx, *, name: str = ""):
        """See the jobs, or take one. Better ones open up as you work."""
        if name:
            await self.run(ctx, lambda me, turn: rules.take_job(me, turn, name))
            return
        _, account = await self.theirs(ctx, None)
        shifts, lines = account.counts.get("work", 0), []
        for key, job in JOBS.items():
            state = "your job" if key == rules.job_of(account) else f"`{ctx.clean_prefix}job {key}`" if shifts >= job.shifts else f"🔒 {job.shifts - shifts} more shifts"
            lines.append(f"{job.emoji} **{job.name}** · {job.low:,}–{job.high:,} · {state}")
        await ctx.send(embed=card(f"Jobs · {shifts:,} shift{'s' * (shifts != 1)} worked", "\n".join(lines)), as_written=True)

    @commands.command()
    @quick
    async def fish(self, ctx):
        """Catch something to sell. You need a fishing rod."""
        await self.reply(ctx, await self.do("fish", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def dig(self, ctx):
        """Dig up something to sell. You need a shovel."""
        await self.reply(ctx, await self.do("dig", ctx.guild, ctx.author))

    @commands.command()
    @quick
    async def crime(self, ctx):
        """Pick one of three bad ideas."""
        _, account = await self.theirs(ctx, None)
        turn = self.turn(ctx.guild.id)
        rules.wait(account, "crime", turn, "Lie low for a bit. You can try something else")
        keys = list(CRIMES)
        offers = [self.rng.choice(keys[:3]), self.rng.choice(keys[3:6]), self.rng.choice(keys[6:])]
        lines = [f"{plan.emoji} **{plan.name}**\n-# {round(rules.odds(account, turn, plan.chance))}% chance · {plan.low:,}–{plan.high:,} {turn.symbol} · "
                 f"up to {plan.fine:,} if you're caught" for plan in (CRIMES[key] for key in offers)]
        view = CrimeView(ctx, self, offers)
        view.message = await ctx.send(embed=card("What's the plan?", "\n".join(lines)), view=view, as_written=True)

    @commands.command(aliases=["steal"])
    @quick
    async def rob(self, ctx, *, member: MemberReference):
        """Try to take some of what someone's carrying. The bank is safe."""
        if self.settings(ctx.guild.id).get("robbing") is False:
            raise BriefUsageError("Robbing is off in this server.")
        if member.bot or member.id == ctx.author.id:
            raise BriefUsageError("Bots don't have pockets." if member.bot else "You check your own pockets. Still there.")
        await self.run(ctx, lambda me, them, turn: rules.rob(me, them, turn, f"**{safe(member.display_name, 60)}**"), member, open_others=False)

    def betting(self, ctx):
        if self.settings(ctx.guild.id).get("gambling") is False:
            raise BriefUsageError("Betting is off in this server.")

    @commands.command(aliases=["bet"])
    @quick
    async def gamble(self, ctx, amount: str):
        """Two dice each. Highest wins, and a draw costs a tenth."""
        self.betting(ctx)
        await self.run(ctx, lambda me, turn: rules.gamble(me, turn, amount))

    @commands.command()
    @quick
    async def slots(self, ctx, amount: str):
        """Three reels. A pair gives your bet back, three of a kind pays."""
        self.betting(ctx)
        await self.run(ctx, lambda me, turn: rules.slots(me, turn, amount))

    def can_join(self, guild_id, member_id):
        account, turn = store.look(self.root, guild_id, member_id) or store.Account(member_id), self.turn(guild_id)
        rules.wait(account, "heist", turn, "You're still washing the ink off. You can join one")
        if account.worth < rules.STAKE:
            raise BriefUsageError(f"You need {turn.money(rules.STAKE)} to join.")

    @commands.command()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def heist(self, ctx):
        """Plan a robbery together. More people, better odds."""
        await asyncio.to_thread(self.can_join, ctx.guild.id, ctx.author.id)
        if ctx.guild.id in self.planning:
            raise BriefUsageError("Someone's already planning one. Find it and press Join.")
        self.planning.add(ctx.guild.id)
        try:
            crew = Crew(ctx, self)
            message = await ctx.send(embed=crew.embed(), view=crew, as_written=True)
            await crew.wait()
            await message.edit(view=None)
            self.need(ctx.guild)
            turn = self.turn(ctx.guild.id)
            won, words, made = await asyncio.to_thread(
                store.change, self.root, ctx.guild.id, [player.id for player in crew.players], lambda accounts: rules.heist(accounts, turn))
        finally:
            self.planning.discard(ctx.guild.id)
        if won is None:
            await ctx.send(embed=card(None, "🏦 You need at least two people. Nobody paid anything."), as_written=True)
            return
        lines = []
        for player in crew.players:
            change = made[player.id]
            lines.append(f"{player.mention} " + ("couldn't pay their share" if change is None else "got away with their share" if change == 0 and not won
                                                 else turn.moved(change)))
        await ctx.send(embed=card(f"🏦 {'You did it!' if won else 'Busted'}", f"{words}\n\n" + "\n".join(lines),
                                  colour=theme.SUCCESS if won else theme.ERROR), as_written=True)

    @commands.command(aliases=["dep"])
    @quick
    async def deposit(self, ctx, amount: str):
        """Put money in the bank, where nobody can rob it."""
        await self.run(ctx, lambda me, turn: rules.deposit(me, turn, amount))

    @commands.command(aliases=["with"])
    @quick
    async def withdraw(self, ctx, amount: str):
        """Take money out of the bank."""
        await self.run(ctx, lambda me, turn: rules.withdraw(me, turn, amount))

    @commands.command(aliases=["transfer"])
    @quick
    async def pay(self, ctx, member: MemberReference, amount: str):
        """Give someone some of your money."""
        if member.bot or member.id == ctx.author.id:
            raise BriefUsageError("Bots don't have pockets." if member.bot else "You move it to your other hand.")
        await self.run(ctx, lambda me, them, turn: rules.send(me, them, turn, amount, member.mention), member)

    def roles_for_sale(self, guild):
        prices = self.settings(guild.id).get("roles") or {}
        return [(role, price) for number, price in prices.items() if (role := guild.get_role(int(number)))]

    @commands.command()
    @quick
    async def shop(self, ctx):
        """Tools, boosts, protection, pets and things to show off."""
        turn, p = self.turn(ctx.guild.id), ctx.clean_prefix

        def page(title, keys):
            return card(f"Shop · {title}", "\n".join(f"{ITEMS[key].emoji} **{ITEMS[key].name}** · {ITEMS[key].costs} {turn.symbol}\n-# {rules.plain_text(ITEMS[key].text)}"
                                         for key in keys)).set_footer(text=f"{p}buy <name>")
        sections = []
        for title, keys in SECTIONS.items():
            keys = [key for key in keys if key != "scratch" or turn.betting]
            sections.append((title, page(title, keys), keys))
        if roles := self.roles_for_sale(ctx.guild):
            sections.append(("Roles", card("Shop · Roles", "\n".join(f"{role.mention} · {price:,} {turn.symbol}" for role, price in roles)).set_footer(text=f"{p}buy <role>"), ()))
        view = ShopView(ctx, self, sections)
        view.message = await ctx.send(embed=view.embed(), view=view, as_written=True)

    @commands.command()
    @quick
    async def buy(self, ctx, *, item: str):
        """Buy something from the shop."""
        name, number = split_number(item)
        for role, price in self.roles_for_sale(ctx.guild):
            if item.strip().lstrip("@").casefold() in (role.name.casefold(), role.mention.lstrip("@")):
                await self.buy_role(ctx, role, price)
                return
        key = rules.item_of(name)
        await self.run(ctx, lambda me, turn: rules.buy(me, turn, key, number or 1, chosen(ctx.author)))

    async def buy_role(self, ctx, role, price):
        if role in ctx.author.roles:
            raise BriefUsageError("You already have that role.")
        if role_problems(ctx.guild, role, self.bot.community):
            raise BriefUsageError("Actualic can't give out that role right now. An administrator can check it.")

        def charge(me, turn):
            if me.wallet < price:
                raise BriefUsageError(f"That's {price:,}, and you're carrying {me.wallet:,}.")
            me.wallet -= price
            me.add("spent", price)
            return rules.Result(f"🎨 {role.mention} is yours for {turn.money(price)}.", True)
        result = await self.play(ctx.guild, ctx.author, charge)
        try:
            await ctx.author.add_roles(role, reason="Bought in the shop")
        except discord.HTTPException:
            def refund(me, turn):
                me.wallet += price
                me.add("spent", -price)
                return rules.Result(f"Actualic couldn't give you {role.mention}, so you got your {turn.money(price)} back.", False)
            result = await self.play(ctx.guild, ctx.author, refund)
        await self.reply(ctx, result)

    @commands.command()
    @quick
    async def sell(self, ctx, *, item: str):
        """Sell something, or everything you've found."""
        name, number = split_number(item)
        everything = name.casefold().endswith(" all")
        await self.run(ctx, lambda me, turn: rules.sell(me, turn, name[:-4] if everything else name, None if everything else number or 1))

    @commands.command()
    @quick
    async def use(self, ctx, *, item: str):
        """Use something you have."""
        key = rules.item_of(item)
        await self.run(ctx, lambda me, turn: rules.use(me, turn, key))

    @commands.command(aliases=["inv", "bag"])
    @quick
    async def inventory(self, ctx, *, member: MemberReference = None):
        """What you have, and what it's worth today."""
        member, account = await self.theirs(ctx, member)
        turn, total, lines = self.turn(ctx.guild.id), 0, []
        for key, item in ITEMS.items():
            if count := account.items.get(key, 0):
                worth = rules.price(turn, key) * count
                total += worth
                lines.append(f"{item.emoji} **{item.name}** × {count:,}" + (f" · {worth:,}" if worth else ""))
        await ctx.send(embed=card(f"{safe(member.display_name, 80)}'s bag", "\n".join(lines) + f"\n-# Sells for {total:,} {turn.symbol} today" if lines else
                                  "Empty, apart from some lint."), as_written=True)

    @commands.command()
    @quick
    async def market(self, ctx):
        """What fish and finds sell for today."""
        turn, lines = self.turn(ctx.guild.id), []
        for key, item in ITEMS.items():
            if item.market:
                now = rules.price(turn, key)
                lines.append(f"{item.emoji} **{item.name}** · {now:,}" + (" 📈" if now > item.worth * 1.1 else " 📉" if now < item.worth * 0.9 else ""))
        await ctx.send(embed=card("Today's prices", "\n".join(lines) + f"\n-# New prices <t:{(turn.day + 1) * rules.DAY}:R>"), as_written=True)

    @economy.command(name="peace")
    @quick
    async def peace(self, ctx, choice: str):
        """Stop anyone robbing you. You can't rob anyone either."""
        on = switch(choice)

        def change(me, turn):
            if bool(me.data.get("peace")) == on:
                raise BriefUsageError("It's already like that.")
            rules.wait(me, "peace", turn, "You changed this not long ago. You can change it again")
            me.ready["peace"] = turn.now + rules.DAY
            me.data["peace"] = on
            return rules.Result("🕊️ A quiet life. Nobody can rob you, and you can't rob them." if on else "🧤 Back in the game. Lock your wallet.", True)
        await self.run(ctx, change)

    @economy.command(name="currency")
    @admin
    async def currency(self, ctx, emoji: str):
        """Choose the emoji this server uses for money."""
        if not single_emoji(emoji):
            raise BriefUsageError("Choose one emoji.")
        await self.change_settings(ctx.guild, emoji=emoji)
        await ctx.send(f"✅ Money now looks like this: **1,000** {emoji}")

    @economy.command(name="robbing")
    @admin
    async def robbing(self, ctx, choice: str):
        """Allow or stop robbing in this server."""
        on = switch(choice)
        await self.change_settings(ctx.guild, robbing=on)
        await ctx.send(f"✅ Robbing is {'on' if on else 'off'}.")

    @economy.command(name="gambling")
    @admin
    async def gambling(self, ctx, choice: str):
        """Allow or stop slots and bets in this server."""
        on = switch(choice)
        await self.change_settings(ctx.guild, gambling=on)
        await ctx.send(f"✅ Slots and bets are {'on' if on else 'off'}.")

    @economy.command(name="give")
    @admin
    async def give(self, ctx, member: MemberReference, amount: str):
        """Add money to someone's wallet."""
        await self.adjust(ctx, member, amount, 1)

    @economy.command(name="take")
    @admin
    async def take(self, ctx, member: MemberReference, amount: str):
        """Take money from someone."""
        await self.adjust(ctx, member, amount, -1)

    async def adjust(self, ctx, member, text, way):
        if member.bot:
            raise BriefUsageError("Bots don't have pockets.")
        turn = self.turn(ctx.guild.id)

        def change(accounts):
            them = accounts[0]
            amount = rules.amount_of(text, them.worth)
            if way > 0:
                before = them.wallet
                them.wallet += min(amount, store.MOST - them.worth)
                return them.wallet - before
            return them.pay(amount)
        amount = await asyncio.to_thread(store.change, self.root, ctx.guild.id, [member.id], change)
        await ctx.send(f"✅ {turn.money(amount)} {'given to' if way > 0 else 'taken from'} {member.mention}.")

    @economy.command(name="role")
    @admin
    async def role(self, ctx, role: RoleReference, price: str):
        """Sell a role in the shop, or use off to stop selling it."""
        roles = dict(self.settings(ctx.guild.id).get("roles") or {})
        if price.casefold() == "off":
            if roles.pop(str(role.id), None) is None:
                raise BriefUsageError("That role isn't in the shop.")
            await self.change_settings(ctx.guild, roles=roles)
            await ctx.send(f"✅ {role.mention} isn't for sale any more.")
            return
        if problems := role_problems(ctx.guild, role, self.bot.community):
            raise UsageError(" ".join(problems))
        if not role < ctx.author.top_role and not is_server_owner(ctx.guild, ctx.author):
            raise BriefUsageError("Choose a role below your own.")
        amount = rules.amount_of(price, 0)
        if str(role.id) not in roles and len(roles) >= MOST_ROLES:
            raise BriefUsageError(f"The shop can sell {MOST_ROLES} roles.")
        await self.change_settings(ctx.guild, roles=roles | {str(role.id): amount})
        await ctx.send(f"✅ {role.mention} is in the shop for {self.symbol(ctx.guild.id, amount)}.")

    async def on_theirs(self, guild, member, work):
        if member.bot:
            raise BriefUsageError("Bots don't have pockets.")
        turn = self.turn(guild.id)
        return await asyncio.to_thread(store.change, self.root, guild.id, [member.id], lambda accounts: work(accounts[0], turn))

    @economy.command(name="set")
    async def set_money(self, ctx, member: MemberReference, amount: str, place: str = "wallet"):
        """Server owner: set how much someone has in their wallet or bank."""
        place = place.casefold()
        if place not in {"wallet", "bank"}:
            raise BriefUsageError("Choose wallet or bank.")
        if amount.casefold() == "nan" and not member.bot:
            await ctx.send(f"✅ {member.mention} now has {self.turn(ctx.guild.id).symbol} **NaN** in their {place}. 😉")
            return
        now = await self.on_theirs(ctx.guild, member, lambda them, turn: rules.set_money(them, turn, amount, place))
        await ctx.send(f"✅ {member.mention} now has {self.symbol(ctx.guild.id, now)} in their {place}.")

    @economy.command(name="item")
    async def set_item(self, ctx, member: MemberReference, *, item: str):
        """Server owner: set how many of something someone has. 0 takes it away."""
        name, number = split_number(item)
        key, number = rules.item_of(name), 1 if number is None else number
        await self.on_theirs(ctx.guild, member, lambda them, turn: rules.set_item(them, key, number, chosen(member)))
        await ctx.send(f"✅ {member.mention} now has {number} × {ITEMS[key].emoji} **{ITEMS[key].name}**.")

    @economy.command(name="payall")
    async def payall(self, ctx, amount: str):
        """Server owner: give everyone who uses the economy the same amount."""
        turn, each = self.turn(ctx.guild.id), rules.amount_of(amount, 0)

        def work(them):
            them.wallet += min(each, max(0, store.MOST - them.worth))
            them.tell(f"🎉 The server owner gave everyone {turn.money(each)}.")
        count = await asyncio.to_thread(store.change_all, self.root, ctx.guild.id, work)
        if not count:
            raise BriefUsageError("Nobody uses the economy here yet.")
        await ctx.send(f"✅ {turn.money(each)} each for {count:,} {'person' if count == 1 else 'people'}.")

    @economy.command(name="cooldown")
    async def cooldown(self, ctx, thing: str = "", *, time: str = ""):
        """Server owner: change how long a cooldown is for everyone. Leave it empty to see them."""
        waits = dict(self.settings(ctx.guild.id).get("waits") or {})
        if not thing:
            lines = [f"**{name.title()}** · {length(waits.get(name, usual))}" + (f"\n-# Usually {length(usual)}" if name in waits else "")
                     for name, usual in rules.WAITS.items()]
            await ctx.send(embed=card("Cooldowns", "\n".join(lines) + "\n-# The daily reward always comes back at midnight UTC"), as_written=True)
            return
        if thing.casefold() == "reset":
            await self.change_settings(ctx.guild, waits={})
            await ctx.send("✅ Every cooldown is back to its usual length.")
            return
        name = timed(thing)
        if time.casefold() in {"default", "reset", "normal"}:
            waits.pop(name, None)
        else:
            waits[name] = seconds_of(time)
        await self.change_settings(ctx.guild, waits=waits)
        await ctx.send(f"✅ {name.title()}: {length(waits.get(name, rules.WAITS[name]))}. It counts from the next time someone does it.")

    @economy.command(name="wait")
    async def set_wait(self, ctx, member: MemberReference, thing: str, *, time: str):
        """Server owner: make someone wait before they can do something again."""
        name, seconds = timed(thing), seconds_of(time)

        def work(them, turn):
            them.ready[name] = turn.now + seconds
            return them.ready[name]
        until = await self.on_theirs(ctx.guild, member, work)
        await ctx.send(f"✅ {member.mention} can {name} again <t:{until}:R>." if name in DOING else f"✅ {member.mention}'s next {name} is <t:{until}:R>.")

    @economy.command(name="ready", aliases=["clearcooldown", "clearcooldowns", "resetcooldown"])
    async def clear_waits(self, ctx, who: str, thing: str = "all"):
        """Server owner: remove cooldowns for someone, or for everyone."""
        thing = thing.casefold()
        names = ("daily", *rules.WAITS, "peace") if thing == "all" else ("daily",) if thing == "daily" else (timed(thing),)
        what = "Every cooldown" if thing == "all" else f"The {names[0]} cooldown"
        if who.casefold().lstrip("@") in {"everyone", "all"}:
            turn = self.turn(ctx.guild.id)
            count = await asyncio.to_thread(store.change_all, self.root, ctx.guild.id, lambda them: rules.clear_waits(them, turn, names))
            await ctx.send(f"✅ {what} is cleared for {count:,} {'person' if count == 1 else 'people'}.")
            return
        member = await MemberReference().convert(ctx, who)
        await self.on_theirs(ctx.guild, member, lambda them, turn: rules.clear_waits(them, turn, names))
        await ctx.send(f"✅ {what} is cleared for {member.mention}.")

    @economy.command(name="reset")
    @admin
    async def reset(self, ctx, member: MemberReference = None):
        """Delete one person's money and items, or everyone's."""
        who = member.mention if member else "**everyone** in this server"

        async def accepted():
            if not has_permission(ctx.guild.get_member(ctx.author.id), "administrator"):
                return card(None, "⚠️ You're not an administrator any more, so nothing changed.")
            count = await asyncio.to_thread(store.erase, self.root, ctx.guild.id, member.id if member else None)
            log.info("Economy reset")
            return card(None, f"✅ Reset. {count:,} account{'s' * (count != 1)} deleted.")
        view = Ask(ctx.author, accepted, "Nothing was changed.", yes="Reset", no="Cancel", style=discord.ButtonStyle.danger)
        view.message = await ctx.send(embed=card(None, f"⚠️ This deletes the money, items and milestones of {who}. It can't be undone."), view=view)


def switch(choice):
    word = choice.casefold()
    if word not in {"on", "off"}:
        raise BriefUsageError("Use on or off.")
    return word == "on"


DOING = {"work", "fish", "dig", "rob"}


def timed(text):
    if text.casefold() not in rules.WAITS:
        extra = " The daily reward always comes back at midnight UTC." if text.casefold() == "daily" else ""
        raise BriefUsageError(f"Choose {', '.join(list(rules.WAITS)[:-1])} or {list(rules.WAITS)[-1]}.{extra}")
    return text.casefold()


def seconds_of(text):
    if text.casefold() in {"0", "none", "off"}:
        return 0
    seconds = duration_seconds(text, maximum=LONGEST_WAIT)
    if seconds is None:
        raise BriefUsageError("Use a time up to 30 days, such as `10m`, `2h` or `none`.")
    return seconds


def length(seconds):
    return duration_label(seconds) if seconds else "none"


def split_number(text):
    text = text.strip()
    if found := re.fullmatch(r"(.+?)\s+x?(\d{1,6})", text):
        return found[1], int(found[2])
    if found := re.fullmatch(r"x?(\d{1,6})\s+(.+)", text):
        return found[2], int(found[1])
    return text, None


async def game_won(bot, guild, member, amount):
    cog = bot.get_cog("Economy") if bot is not None else None
    if cog is None:
        return ""
    try:
        return await cog.game_won(guild, member, amount)
    except OSError:
        log.warning("Could not pay for a game")
        return ""


MODULE = Module(
    name="economy", title="Economy", category="Economy", summary="Pretend money to earn, risk and spend, separate in every server.",
    cogs=(lambda ctx: Economy(ctx.bot, ctx.runtime),), configurable=False, optional=True,
    files=("community/economy.py", "community/economy_rules.py", "community/economy_store.py", "community/economy_world.py"),
    forget_member=store.forget_member, forget_guild=store.forget_guild,
)
