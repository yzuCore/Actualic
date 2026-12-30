import asyncio

from discord.ext import commands

from community.levels import member_xp
from core.badges import badge_labels, change_badges
from core.command_input import MemberReference
from core.command_ui import ProfileView, UsageError
from core.paths import RUNTIME
from database.storage import get_record, update_record
from lastfm.lastfm_client import LastFmError


async def send_profile(ctx, member):
    bot = ctx.bot
    target = member or ctx.author
    official_bot = isinstance(getattr(bot.user, "id", None), int) and target.id == bot.user.id
    is_owner = await bot.is_owner(target) if bot.user is not None and not official_bot else False
    custom = await asyncio.to_thread(change_badges, RUNTIME, target.id, "list")
    prefs, xp = await asyncio.gather(
        asyncio.to_thread(get_record, RUNTIME / "passport.json", target.id),
        asyncio.to_thread(member_xp, RUNTIME, ctx.guild.id, target.id)
        if bot.community.enabled(ctx.guild.id, "levels") else asyncio.sleep(0, result=None),
    )
    economy = bot.get_cog("Economy")
    account = await economy.account(ctx.guild, target) if economy and economy.on(ctx.guild.id) else None
    badges = badge_labels(custom, owner=is_owner, official_bot=official_bot)
    view = ProfileView(ctx, target, presences=bot.intents.presences, badges=badges, music=None if (prefs or {}).get("private") and ctx.author.id != target.id else prefs, xp=xp,
                       money=economy.symbol(ctx.guild.id, account.worth) if account else None)
    view.message = await ctx.send(embed=view.overview(), view=view)


@commands.command()
@commands.guild_only()
async def ui(ctx, member: MemberReference = None):
    await send_profile(ctx, member)


@commands.command(aliases=["passport", "whois"], help="View a member’s server profile, badges, roles and avatar.")
@commands.guild_only()
async def userinfo(ctx, member: MemberReference = None):
    await send_profile(ctx, member)


@commands.command(help="Share favourite music on your public Passport or use off to hide it. Example: .passportmusic Artist | Album")
@commands.guild_only()
@commands.cooldown(2, 15, commands.BucketType.user)
async def passportmusic(ctx, *, favourites: str = ""):
    value = favourites.strip()
    if not value:
        raise UsageError(f"Use {ctx.clean_prefix}passportmusic Artist | Album, or {ctx.clean_prefix}passportmusic off.")
    if value.casefold() == "off":
        def hide(current):
            remaining = dict(current or {})
            remaining.pop("artist", None)
            remaining.pop("album", None)
            return remaining or None
        await asyncio.to_thread(update_record, RUNTIME / "passport.json", ctx.author.id, hide)
        await ctx.send("✅ Music is hidden from your Passport.")
        return
    items = [item.strip() for item in value.split("|")]
    if len(items) > 2 or any(not item or len(item) > 100 for item in items):
        raise UsageError("Type an artist, and an album if you like, with up to 100 characters each.")
    await asyncio.to_thread(
        update_record, RUNTIME / "passport.json", ctx.author.id,
        lambda current: dict(current or {}, artist=items[0], album=items[1] if len(items) == 2 else ""),
    )
    await ctx.send("✅ Your favourites are now visible on your Passport.")


@commands.command(help="Opt in or out of linked-account comparisons when someone uses fmcompare with your Discord mention.")
@commands.guild_only()
@commands.cooldown(2, 15, commands.BucketType.user)
async def fmshare(ctx, mode: str = "status"):
    path = RUNTIME / "passport.json"
    mode = mode.casefold()
    if mode not in {"on", "off", "status"}:
        raise UsageError("Choose on, off or status.")
    account = None
    if mode == "on":
        try:
            account = ctx.bot.lastfm_features.account(ctx.author.id).casefold()
        except LastFmError as error:
            raise UsageError(str(error)) from None
    if mode != "status":
        def change(current):
            current = current or {}
            if mode == "on":
                current["compare"] = account
            else:
                current.pop("compare", None)
            return current or None
        record = await asyncio.to_thread(update_record, path, ctx.author.id, change)
    else:
        record = await asyncio.to_thread(get_record, path, ctx.author.id)
    await ctx.send("Linked-account comparisons are on." if (record or {}).get("compare") else "Linked-account comparisons are off.")


def install(bot):
    for command in (ui, userinfo, passportmusic, fmshare):
        bot.add_command(command)
