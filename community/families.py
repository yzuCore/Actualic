"""Server families: marry, adopt and see the family tree. Everyone has to accept first."""

import asyncio
from time import time

import discord
from discord.ext import commands

from core import theme
from core.command_input import MemberReference
from core.command_ui import BriefUsageError, card, safe
from core.modules import Module
from database.storage import _connection

MAX_CHILDREN = 10


def prepare(db):
    # For a marriage, a is the lower ID. For an adoption, a is the parent and b the child.
    db.execute("""CREATE TABLE IF NOT EXISTS families (
        guild INTEGER, kind TEXT, a INTEGER, b INTEGER, since INTEGER NOT NULL,
        PRIMARY KEY(guild, kind, a, b)) WITHOUT ROWID""")


def run(root, work):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        prepare(db)
        return work(db)


def forget_member(db, member):
    prepare(db)
    db.execute("DELETE FROM families WHERE a=? OR b=?", (member, member))


def forget_guild(root, guild):
    run(root, lambda db: db.execute("DELETE FROM families WHERE guild=?", (guild,)))


class Family:
    """One server's marriages and adoptions."""

    def __init__(self, rows):
        self.spouse, self.parent, self.children, self.since = {}, {}, {}, {}
        for kind, a, b, since in rows:
            if kind == "marriage":
                self.spouse[a], self.spouse[b] = b, a
                self.since[a] = self.since[b] = since
            else:
                self.parent[b] = a
                self.children.setdefault(a, []).append(b)

    def parents(self, member):
        parent = self.parent.get(member)
        return [person for person in (parent, self.spouse.get(parent)) if person is not None]

    def kids(self, member):
        return [*self.children.get(member, ()), *self.children.get(self.spouse.get(member), ())]

    def ancestors(self, member):
        found, waiting = set(), self.parents(member)
        while waiting:
            current = waiting.pop()
            if current not in found:
                found.add(current)
                waiting += self.parents(current)
        return found

    def siblings(self, member):
        parents = self.parents(member)
        return [kid for kid in self.kids(parents[0]) if kid != member] if parents else []


def family(db, guild):
    return Family(db.execute("SELECT kind,a,b,since FROM families WHERE guild=? ORDER BY since,b", (guild,)).fetchall())


def marriage_problem(tree, a, b):
    if a in tree.spouse:
        return "You're already married."
    if b in tree.spouse:
        return "They're already married."
    if b in tree.ancestors(a) or a in tree.ancestors(b) or b in tree.siblings(a):
        return "You're already family."
    return None


def adoption_problem(tree, parent, child):
    if child in tree.parent:
        return "They already have a parent."
    couple = [person for person in (parent, tree.spouse.get(parent)) if person is not None]
    if child in couple:
        return "You can't adopt your own spouse."
    if any(child in tree.ancestors(person) for person in couple):
        return "They're already above you in the family tree."
    # Someone married to one of this couple's descendants would close a loop in the tree.
    spouse = tree.spouse.get(child)
    if spouse is not None and any(spouse in tree.ancestors(person) or person in tree.ancestors(spouse) for person in couple):
        return "They're already your family through marriage."
    if len(tree.kids(parent)) >= MAX_CHILDREN:
        return f"You already have {MAX_CHILDREN} children, which is the most allowed."
    return None


PROBLEMS = {"marriage": marriage_problem, "adoption": adoption_problem}


def pair(kind, a, b):
    return (min(a, b), max(a, b)) if kind == "marriage" else (a, b)


def join_family(root, guild, kind, a, b):
    """Save a marriage or adoption, checking again because things change while someone decides."""
    def work(db):
        problem = PROBLEMS[kind](family(db, guild), a, b)
        if problem is None:
            db.execute("INSERT INTO families VALUES (?,?,?,?,?)", (guild, kind, *pair(kind, a, b), int(time())))
        return problem
    return run(root, work)


def leave_family(root, guild, kind, a, b):
    return run(root, lambda db: db.execute("DELETE FROM families WHERE guild=? AND kind=? AND a=? AND b=?",
                                           (guild, kind, *pair(kind, a, b))).rowcount > 0)


def tree_text(tree, member, name):
    """The family around one member, as an indented list."""
    def couple(person):
        return name(person) + (f" 💍 {name(tree.spouse[person])}" if person in tree.spouse else "")

    lines, parents = [], tree.parents(member)
    if parents:
        lines.append("👪 " + " 💍 ".join(name(parent) for parent in parents))
    depth = 1 if parents else 0
    lines.append(" " * (depth - 1) + "┗ " * bool(depth) + f"**{name(member)}**"
                 + (f" 💍 {name(tree.spouse[member])}" if member in tree.spouse else ""))
    for kid in tree.kids(member):
        lines.append(" " * depth + f"┗ {couple(kid)}")
        lines += [" " * (depth + 1) + f"┗ {couple(grandkid)}" for grandkid in tree.kids(kid)]
    if siblings := tree.siblings(member):
        lines.append("\n**Siblings** · " + ", ".join(name(person) for person in siblings))
    return "\n".join(lines)


class Ask(discord.ui.View):
    """Two buttons that only the person being asked can press."""

    def __init__(self, target, on_accept, declined, *, yes="Accept", no="Decline", style=discord.ButtonStyle.success):
        super().__init__(timeout=120)
        self.target, self.on_accept, self.declined = target, on_accept, declined
        self.message = None
        self.accept.label, self.accept.style, self.decline.label = yes, style, no

    async def interaction_check(self, interaction):
        if interaction.user.id == self.target.id:
            return True
        await interaction.response.send_message("This one isn't for you.", ephemeral=True)
        return False

    @discord.ui.button()
    async def accept(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(content=None, embed=await self.on_accept(), view=None)

    @discord.ui.button()
    async def decline(self, interaction, button):
        self.stop()
        await interaction.response.edit_message(
            content=None, embed=card("Not this time", self.declined, colour=theme.NEUTRAL), view=None)

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(content=None, view=None, embed=card(
                    "No answer", "They didn't reply in time. Awkward.", colour=theme.NEUTRAL))
            except discord.HTTPException:
                pass


class Families(commands.Cog):
    def __init__(self, bot, root):
        self.bot, self.root = bot, root

    async def tree(self, guild):
        return await asyncio.to_thread(run, self.root, lambda db: family(db, guild.id))

    @staticmethod
    def names(guild):
        def name(member_id):
            member = guild.get_member(member_id)
            return safe(member.display_name, 40) if member else "someone who left"
        return name

    async def propose(self, ctx, target, kind, title, text, done, declined):
        if target.bot:
            raise BriefUsageError("Bots aren't ready for that kind of commitment.")
        if target.id == ctx.author.id:
            raise BriefUsageError("You'll need someone else for that.")
        if problem := PROBLEMS[kind](await self.tree(ctx.guild), ctx.author.id, target.id):
            raise BriefUsageError(problem)

        async def accepted():
            problem = await asyncio.to_thread(join_family, self.root, ctx.guild.id, kind, ctx.author.id, target.id)
            if problem:
                return card("Too late", "Something changed while you were deciding, so nothing was saved.",
                            colour=theme.WARNING)
            return card(title, done, colour=theme.SUCCESS)

        view = Ask(target, accepted, declined)
        view.message = await ctx.send(target.mention, embed=card(title, text, colour=theme.COMMUNITY), view=view,
                                      allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=[target]))

    @commands.command(aliases=["propose"])
    @commands.guild_only()
    @commands.cooldown(2, 30, commands.BucketType.user)
    async def marry(self, ctx, member: MemberReference):
        """Propose to someone. They have to accept."""
        me, them = safe(ctx.author.display_name, 60), safe(member.display_name, 60)
        await self.propose(ctx, member, "marriage", "💍 A proposal", f"**{them}**, will you marry **{me}**?",
                           f"**{me}** and **{them}** are married. Congratulations!", f"**{them}** said no to **{me}**.")

    @commands.command()
    @commands.guild_only()
    async def divorce(self, ctx):
        """End your marriage in this server."""
        tree, name = await self.tree(ctx.guild), self.names(ctx.guild)
        me, spouse = ctx.author.id, tree.spouse.get(ctx.author.id)
        if spouse is None:
            raise BriefUsageError("You aren't married here.")

        async def accepted():
            await asyncio.to_thread(leave_family, self.root, ctx.guild.id, "marriage", me, spouse)
            return card("💔 Divorced", f"**{name(me)}** and **{name(spouse)}** have gone their separate ways.",
                        colour=theme.NEUTRAL)

        view = Ask(ctx.author, accepted, "You stayed together.", yes="Divorce", no="Stay together",
                   style=discord.ButtonStyle.danger)
        view.message = await ctx.send(embed=card(
            "Divorce?", f"You've been married to **{name(spouse)}** since <t:{tree.since[me]}:D>.",
            colour=theme.WARNING), view=view)

    @commands.command()
    @commands.guild_only()
    @commands.cooldown(2, 30, commands.BucketType.user)
    async def adopt(self, ctx, member: MemberReference):
        """Ask to adopt someone. They have to accept."""
        me, them = safe(ctx.author.display_name, 60), safe(member.display_name, 60)
        await self.propose(ctx, member, "adoption", "🍼 Adoption papers",
                           f"**{them}**, would you like **{me}** to adopt you?", f"**{me}** adopted **{them}**.",
                           f"**{them}** turned down **{me}**'s adoption papers.")

    @commands.command()
    @commands.guild_only()
    async def disown(self, ctx, member: MemberReference):
        """Remove a child you adopted."""
        if not await asyncio.to_thread(leave_family, self.root, ctx.guild.id, "adoption", ctx.author.id, member.id):
            raise BriefUsageError("You haven't adopted them.")
        await ctx.send(embed=card("Disowned", f"**{safe(member.display_name, 60)}** is out of the will.",
                                  colour=theme.NEUTRAL))

    @commands.command()
    @commands.guild_only()
    async def runaway(self, ctx):
        """Leave the person who adopted you."""
        parent = (await self.tree(ctx.guild)).parent.get(ctx.author.id)
        if parent is None:
            raise BriefUsageError("Nobody has adopted you here.")
        await asyncio.to_thread(leave_family, self.root, ctx.guild.id, "adoption", parent, ctx.author.id)
        await ctx.send(embed=card("Ran away", f"**{safe(ctx.author.display_name, 60)}** packed a bag and left.",
                                  colour=theme.NEUTRAL))

    @commands.command(aliases=["family"])
    @commands.guild_only()
    async def familytree(self, ctx, member: MemberReference = None):
        """See someone's family in this server."""
        member = member or ctx.author
        tree, title = await self.tree(ctx.guild), f"{safe(member.display_name, 80)}'s family"
        if not (tree.parents(member.id) or tree.kids(member.id) or member.id in tree.spouse):
            p = ctx.clean_prefix
            await ctx.send(embed=card(title, f"No family yet. Try `{p}marry @someone` or `{p}adopt @someone`.",
                                      colour=theme.NEUTRAL))
            return
        await ctx.send(embed=card(title, tree_text(tree, member.id, self.names(ctx.guild))[:4000], colour=theme.COMMUNITY))


MODULE = Module(
    name="families",
    optional=True,
    title="Families",
    summary="Marry, adopt and see the server's family trees.",
    category="Fun",
    cogs=(lambda ctx: Families(ctx.bot, ctx.runtime),),
    files=("community/families.py",),
    forget_member=forget_member,
    forget_guild=forget_guild,
    configurable=False,
)
