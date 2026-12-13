import asyncio
import logging
import secrets
import sqlite3
import json
from weakref import WeakValueDictionary
import time
from datetime import datetime, timezone, timedelta
from collections import Counter
from discord.ext import tasks

import discord
from discord.ext import commands
from core.application_emojis import prefix
from core.theme import COMMUNITY, WARNING
from core.command_input import MemberReference, RoleReference
from core.command_ui import OwnedView, PagesView, safe, avatar_url, card, field, UsageError
from database.storage import _connection
from community.settings import owner, render, validate
from community.roles import role_problems, safe_role

log = logging.getLogger(__name__)
# A reward Actualic cannot grant right now (missing Manage Roles, role hierarchy,
# or a role that is currently unsafe) waits this long before the next attempt
# instead of retrying on every message. It stays queued until it can be granted.
REWARD_BACKOFF_SECONDS = 3600
# XP roles: bounds for the dashboard and commands. Existing mappings outside
# these bounds keep working; the limits apply only when one is added.
MAX_REWARD_LEVEL = 5000
MAX_REWARDS = 50
# Backfill grants queued rewards for members already past a level. It needs a
# separate preview and confirmation, and runs slowly in the background.
PREVIEW_SECONDS = 300
BACKFILL_BATCH = 25
BACKFILL_LIMIT = 1000
BACKFILL_DELAY = 0.5


class RewardAccessError(UsageError):
    """The actor is no longer allowed to change XP roles."""


def activity_summary(root, guild_id, day=None):
    day = int(time.time()) // 86400 if day is None else day
    with _connection(root) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
        ).fetchone():
            return {"periods": [], "daily": []}
        rows = dict(
            db.execute(
                """SELECT day,sum(xp)/10 FROM activity_daily
            WHERE guild=? AND day BETWEEN ? AND ? GROUP BY day""",
                (guild_id, day - 89, day),
            )
        )
        periods = [
            {"days": days, "members": members, "awards": awards}
            for days in (7, 30, 90)
            for members, awards in [
                db.execute(
                    """SELECT count(DISTINCT member),coalesce(sum(xp)/10,0)
                FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?""",
                    (guild_id, day - days + 1, day),
                ).fetchone()
            ]
        ]
    return {
        "periods": periods,
        "daily": [
            {"day": stamp, "awards": rows.get(stamp, 0)}
            for stamp in range(day - 89, day + 1)
        ],
    }


def activity_insights(root, guild, *, now=None):
    end = int(time.time() if now is None else now) // 3600
    with _connection(root) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='community_insights'").fetchone():
            return None
        totals = {}
        for days in (7, 30):
            rows = db.execute(
                "SELECT kind,sum(count) FROM community_insights WHERE guild=? AND hour>=? GROUP BY kind",
                (guild, end - days * 24 + 1),
            )
            totals[str(days)] = dict(rows)
        peak = db.execute(
            """SELECT hour % 24, SUM(count) AS total FROM community_insights
               WHERE guild=? AND hour>=? AND kind='messages' GROUP BY hour % 24 ORDER BY total DESC LIMIT 1""",
            (guild, end - 719),
        ).fetchone()
        channels = db.execute(
            """SELECT channel,SUM(count) AS total FROM community_insights
               WHERE guild=? AND hour>=? AND kind='messages' GROUP BY channel ORDER BY total DESC LIMIT 20""",
            (guild, end - 719),
        ).fetchall()
    return {"periods": totals, "peak_hour": peak[0] if peak else None, "channels": channels}


def member_xp(root, guild, member):
    with _connection(root) as db:
        row = db.execute("SELECT xp FROM activity WHERE guild=? AND member=?", (guild, member)).fetchone()
        return row[0] if row else 0


def monthly_activity(root, guild, *, now=None):
    now = now or datetime.now(timezone.utc)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    previous = (start - timedelta(days=1)).replace(day=1)
    first, prior, today = (int(day.timestamp()) // 86400 for day in (start, previous, now))
    with _connection(root) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='activity_daily'").fetchone():
            return None
        members, awards = db.execute(
            "SELECT count(DISTINCT member), coalesce(sum(xp)/10,0) FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?",
            (guild, first, today),
        ).fetchone()
        before = db.execute(
            "SELECT coalesce(sum(xp)/10,0) FROM activity_daily WHERE guild=? AND day >= ? AND day < ?",
            (guild, prior, first),
        ).fetchone()[0]
        best = db.execute(
            """SELECT day, sum(xp)/10 AS awards FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?
               GROUP BY day ORDER BY awards DESC, day LIMIT 1""", (guild, first, today),
        ).fetchone()
        active_days = db.execute(
            "SELECT count(DISTINCT day) FROM activity_daily WHERE guild=? AND day BETWEEN ? AND ?",
            (guild, first, today),
        ).fetchone()[0]
    return dict(active_days=active_days, month=start.strftime("%B %Y"), members=members, awards=awards,
                previous=before, busiest=list(best) if best else None)



def install(bot, root):
    svc = bot.community
    with _connection(root) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS community_insights(
           guild INTEGER, hour INTEGER, kind TEXT, channel INTEGER, count INTEGER,
           PRIMARY KEY(guild,hour,kind,channel)) WITHOUT ROWID""")
        db.execute("CREATE INDEX IF NOT EXISTS community_insights_expiry ON community_insights(hour)")
        db.execute("""CREATE TABLE IF NOT EXISTS activity (
           guild INTEGER, member INTEGER, xp INTEGER NOT NULL, last INTEGER NOT NULL,
           PRIMARY KEY(guild,member)) WITHOUT ROWID""")

        db.execute("""CREATE TABLE IF NOT EXISTS pending_level_rewards (
           guild INTEGER, member INTEGER, level INTEGER, role INTEGER NOT NULL,
           PRIMARY KEY(guild,member,level)) WITHOUT ROWID""")
        db.execute("""CREATE TABLE IF NOT EXISTS activity_daily (
            guild INTEGER, day INTEGER, member INTEGER, xp INTEGER NOT NULL,
            PRIMARY KEY(guild,day,member)) WITHOUT ROWID""")
        db.execute(
            "CREATE INDEX IF NOT EXISTS activity_daily_member ON activity_daily(member)"
        )
        db.execute("""CREATE TABLE IF NOT EXISTS level_reward_attempts (
            guild INTEGER, member INTEGER, level INTEGER, attempted INTEGER NOT NULL,
            PRIMARY KEY(guild, member, level)) WITHOUT ROWID""")
        db.execute("""CREATE TRIGGER IF NOT EXISTS clear_level_reward_attempt
            AFTER DELETE ON pending_level_rewards BEGIN
            DELETE FROM level_reward_attempts
            WHERE guild=OLD.guild AND member=OLD.member AND level=OLD.level;
            END""")

        db.execute("""CREATE TRIGGER IF NOT EXISTS cleanup_level_rewards
           AFTER DELETE ON activity BEGIN
           DELETE FROM pending_level_rewards
           WHERE guild=OLD.guild AND member=OLD.member;
           END""")

    def award_points(guild_id, user_id, now, cooldown, rewards):
        with _connection(root) as db:
            # Messages inside the cooldown only read. A read needs no write
            # lock, so it never queues behind another writer; the guarded
            # upsert below still settles races between concurrent messages.
            last = db.execute(
                "SELECT last FROM activity WHERE guild=? AND member=?",
                (guild_id, user_id),
            ).fetchone()
            if last and last[0] > now - cooldown:
                return None, []
            row = db.execute(
                """INSERT INTO activity VALUES (?,?,10,?)
               ON CONFLICT(guild,member) DO UPDATE SET xp=xp+10,last=excluded.last
               WHERE activity.last<=excluded.last-? RETURNING xp""",
                (guild_id, user_id, now, cooldown),
            ).fetchone()
            if not row:
                return None, []
            db.execute(
                """INSERT INTO activity_daily VALUES (?,?,?,10)
                ON CONFLICT(guild,day,member) DO UPDATE SET xp=xp+10""",
                (guild_id, now // 86400, user_id),
            )
            xp = row[0]
            level = xp // 100
            reward = rewards.get(str(level))
            if xp % 100 == 0 and reward:
                db.execute(
                    "INSERT OR IGNORE INTO pending_level_rewards(guild,member,level,role) VALUES (?,?,?,?)",
                    (guild_id, user_id, level, reward),
                )
            pending = db.execute(
                """SELECT reward.level,reward.role FROM pending_level_rewards AS reward
                   LEFT JOIN level_reward_attempts AS attempt USING(guild,member,level)
                   WHERE reward.guild=? AND reward.member=? AND coalesce(attempt.attempted,0)<=?
                   ORDER BY coalesce(attempt.attempted,0),reward.level LIMIT 3""",
                (guild_id, user_id, now - 15),
            ).fetchall()
            db.executemany(
                "INSERT OR REPLACE INTO level_reward_attempts VALUES (?,?,?,?)",
                ((guild_id, user_id, level, now) for level, _ in pending),
            )
            return xp, pending

    def clear_reward(guild_id, user_id, level, role):
        with _connection(root) as db:
            db.execute(
                """DELETE FROM pending_level_rewards
                   WHERE guild=? AND member=? AND level=? AND role=?""",
                (guild_id, user_id, level, role),
            )

    def defer_reward(guild_id, user_id, level, until):
        # The pending query retries rows whose attempt time has passed, so a
        # future timestamp schedules the next attempt without a schema change.
        with _connection(root) as db:
            db.execute(
                """UPDATE level_reward_attempts SET attempted=?
                   WHERE guild=? AND member=? AND level=?""",
                (until, guild_id, user_id, level),
            )

    async def grant(guild, user, reward_level, reward_id, now):
        """Try one queued reward. Returns True once it is settled (granted or obsolete)."""
        cfg = svc.config(guild.id)
        role = guild.get_role(reward_id)
        if (
            cfg.get("rewards", {}).get(str(reward_level)) == reward_id
            and role is not None
            and role not in user.roles
        ):
            me = guild.me
            assignable = me.guild_permissions.manage_roles and role < me.top_role
            if not assignable or not safe_role(guild, role, svc):
                # Never grant a role while it is unsafe, but keep the
                # earned reward queued: an owner may correct the role.
                if assignable:
                    log.warning(
                        "Deferred an unsafe level reward guild=%s level=%s role=%s",
                        guild.id, reward_level, reward_id,
                    )
                await asyncio.to_thread(
                    defer_reward, guild.id, user.id, reward_level,
                    now + REWARD_BACKOFF_SECONDS,
                )
                return False
            try:
                await user.add_roles(
                    role, reason=f"Activity level {reward_level}"
                )
            except discord.Forbidden:
                await asyncio.to_thread(
                    defer_reward, guild.id, user.id, reward_level,
                    now + REWARD_BACKOFF_SECONDS,
                )
                return False
            except discord.HTTPException:
                return False
        await asyncio.to_thread(
            clear_reward, guild.id, user.id, reward_level, reward_id
        )
        return True

    async def award(message):
        guild, user = message.guild, message.author
        if (
            not guild
            or user.bot
            or not svc.enabled(guild.id, "levels")
            or not message.content.strip()
        ):
            return
        now = int(time.time())
        cfg = svc.config(guild.id)
        xp, pending = await asyncio.to_thread(
            award_points,
            guild.id,
            user.id,
            now,
            cfg.get("xp_cooldown", 60),
            cfg.get("rewards", {}),
        )
        if xp is None:
            return
        cfg = svc.config(guild.id)
        if pending and not bot.protection.quarantine.active(guild.id, user.id):
            for reward_level, reward_id in pending:
                await grant(guild, user, reward_level, reward_id, now)
        level = xp // 100
        if xp % 100:
            return
        await message.channel.send(
            render(
                cfg.get("level_message", "{user} reached level {level}!"),
                user,
                level=level,
            ),
            allowed_mentions=discord.AllowedMentions.none(),
        )

    bot.award_xp = award

    def retarget_level(guild_id, level, role_id):
        # Earned rewards for this level follow the corrected role and retry on
        # the member's next message instead of waiting out the backoff.
        with _connection(root) as db:
            if role_id:
                db.execute(
                    "UPDATE pending_level_rewards SET role=? WHERE guild=? AND level=?",
                    (role_id, guild_id, level),
                )
            db.execute(
                "DELETE FROM level_reward_attempts WHERE guild=? AND level=?",
                (guild_id, level),
            )

    def release_role(guild_id, role_id):
        with _connection(root) as db:
            db.execute(
                """DELETE FROM level_reward_attempts WHERE guild=? AND (member, level) IN (
                   SELECT member, level FROM pending_level_rewards WHERE guild=? AND role=?)""",
                (guild_id, guild_id, role_id),
            )

    def reward_counts(guild_id, now):
        with _connection(root) as db:
            return {
                level: (waiting, blocked or 0)
                for level, waiting, blocked in db.execute(
                    """SELECT reward.level, count(*), sum(coalesce(attempt.attempted, 0) > ?)
                       FROM pending_level_rewards AS reward
                       LEFT JOIN level_reward_attempts AS attempt USING(guild, member, level)
                       WHERE reward.guild=? GROUP BY reward.level""",
                    (now, guild_id),
                )
            }

    def members_at_level(guild_id, level):
        with _connection(root) as db:
            return {
                member
                for (member,) in db.execute(
                    "SELECT member FROM activity WHERE guild=? AND xp>=?",
                    (guild_id, level * 100),
                )
            }

    def queue_rewards(guild_id, level, role_id, members):
        with _connection(root) as db:
            before = db.total_changes
            db.executemany(
                "INSERT OR IGNORE INTO pending_level_rewards(guild,member,level,role) VALUES (?,?,?,?)",
                ((guild_id, member, level, role_id) for member in members),
            )
            return db.total_changes - before

    def due_rewards(guild_id, now, limit):
        with _connection(root) as db:
            rows = db.execute(
                """SELECT reward.member, reward.level, reward.role FROM pending_level_rewards AS reward
                   LEFT JOIN level_reward_attempts AS attempt USING(guild, member, level)
                   WHERE reward.guild=? AND coalesce(attempt.attempted, 0)<=?
                   ORDER BY reward.level, reward.member LIMIT ?""",
                (guild_id, now - 15, limit),
            ).fetchall()
            db.executemany(
                "INSERT OR REPLACE INTO level_reward_attempts VALUES (?,?,?,?)",
                ((guild_id, member, level, now) for member, level, _ in rows),
            )
            return rows

    class LevelRewards:
        """XP roles shared by the Discord commands and the dashboard."""

        def __init__(self):
            self.previews = {}
            self.workers = {}

        def require(self, guild, actor_id):
            if (
                guild is None
                or guild.unavailable
                or bot.get_guild(guild.id) is not guild
                or guild.owner_id != actor_id
            ):
                raise RewardAccessError("Only the server owner can change XP roles.")

        def status(self, guild, role_id):
            role = guild.get_role(role_id)
            problems = role_problems(guild, role, svc)
            return role, problems

        async def rows(self, guild, actor_id):
            self.require(guild, actor_id)
            counts = await asyncio.to_thread(reward_counts, guild.id, int(time.time()))
            self.require(guild, actor_id)
            rows = []
            for key, role_id in svc.config(guild.id).get("rewards", {}).items():
                if not str(key).isdecimal():
                    continue
                role, problems = self.status(guild, role_id)
                waiting, blocked = counts.get(int(key), (0, 0))
                rows.append(dict(
                    level=int(key), role=str(role_id),
                    role_name=role.name if role else "Deleted role",
                    ready=not problems, problems=problems,
                    waiting=waiting, blocked=blocked,
                ))
            return sorted(rows, key=lambda row: row["level"])

        def choices(self, guild):
            """Roles for the picker, most useful first, each with its fix-it notes."""
            rows = []
            for role in reversed(guild.roles):
                if role.is_default() or role.managed:
                    continue
                problems = role_problems(guild, role, svc)
                rows.append(dict(id=str(role.id), name=role.name, ready=not problems, problems=problems))
            return rows

        async def set(self, guild, actor_id, level, role):
            self.require(guild, actor_id)
            if type(level) is not int or not 1 <= level <= MAX_REWARD_LEVEL:
                raise UsageError(f"Choose a level from 1 to {MAX_REWARD_LEVEL}.")
            key = str(level)
            current = svc.config(guild.id).get("rewards", {})
            if role is not None:
                problems = role_problems(guild, role, svc)
                if problems:
                    raise UsageError("Actualic can't give " + role.name + " yet. " + " ".join(problems))
                if key not in current and len(current) >= MAX_REWARDS:
                    raise UsageError(f"Servers can have up to {MAX_REWARDS} XP roles. Remove one first.")
            self.require(guild, actor_id)
            await svc.change_entries(
                guild.id,
                "rewards",
                set_values={key: role.id} if role else None,
                remove=() if role else (key,),
            )
            await asyncio.to_thread(retarget_level, guild.id, level, role.id if role else 0)
            self.previews.pop(guild.id, None)
            return (
                f"Members who reach level {level} will get {role.name}."
                if role else f"Removed the XP role for level {level}."
            )

        def eligible(self, guild, level, role, members):
            for member_id in members:
                member = guild.get_member(member_id)
                if member is not None and not member.bot and role not in member.roles:
                    yield member

        async def preview(self, guild, actor_id, level):
            self.require(guild, actor_id)
            role_id = svc.config(guild.id).get("rewards", {}).get(str(level))
            role = guild.get_role(role_id) if role_id else None
            if role is None:
                raise UsageError(f"Level {level} has no XP role. Add one first.")
            problems = role_problems(guild, role, svc)
            if problems:
                raise UsageError("Fix the role before a backfill. " + " ".join(problems))
            members = await asyncio.to_thread(members_at_level, guild.id, level)
            self.require(guild, actor_id)
            chosen = list(self.eligible(guild, level, role, members))
            token = secrets.token_urlsafe(16)
            self.previews[guild.id] = dict(
                token=token, level=level, role=role.id, actor=actor_id,
                members=frozenset(m.id for m in chosen),
                expires=time.monotonic() + PREVIEW_SECONDS,
            )
            return dict(
                level=level, role=role.name, count=len(chosen), token=token,
                sample=[m.display_name for m in chosen[:10]],
                minutes=PREVIEW_SECONDS // 60,
            )

        async def confirm(self, guild, actor_id, token):
            self.require(guild, actor_id)
            preview = self.previews.get(guild.id)
            if (
                not preview
                or not isinstance(token, str)
                or not secrets.compare_digest(preview["token"], token)
                or preview["actor"] != actor_id
                or preview["expires"] < time.monotonic()
            ):
                raise UsageError("This preview expired or changed. Preview the backfill again.")
            level, role_id = preview["level"], preview["role"]
            role = guild.get_role(role_id)
            if svc.config(guild.id).get("rewards", {}).get(str(level)) != role_id or role is None:
                raise UsageError("The XP role for this level changed. Preview the backfill again.")
            problems = role_problems(guild, role, svc)
            if problems:
                raise UsageError("Fix the role before a backfill. " + " ".join(problems))
            current = await asyncio.to_thread(members_at_level, guild.id, level)
            self.require(guild, actor_id)
            if self.previews.get(guild.id) is not preview:
                raise UsageError("This preview expired or changed. Preview the backfill again.")
            del self.previews[guild.id]
            # Never grant to anyone who was not in the preview.
            members = [m.id for m in self.eligible(guild, level, role, current & preview["members"])]
            queued = await asyncio.to_thread(queue_rewards, guild.id, level, role_id, members)
            self.start(guild)
            return dict(level=level, role=role.name, queued=queued)

        def start(self, guild):
            worker = self.workers.get(guild.id)
            if worker is None or worker.done():
                self.workers[guild.id] = asyncio.create_task(self.drain(guild.id))

        async def drain(self, guild_id):
            handled = 0
            while handled < BACKFILL_LIMIT:
                guild = bot.get_guild(guild_id)
                if guild is None or guild.unavailable or not svc.enabled(guild_id, "levels"):
                    return
                now = int(time.time())
                rows = await asyncio.to_thread(due_rewards, guild_id, now, BACKFILL_BATCH)
                if not rows:
                    return
                for member_id, level, role_id in rows:
                    handled += 1
                    member = guild.get_member(member_id)
                    if member is None or bot.protection.quarantine.active(guild_id, member_id):
                        # Left queued: it is granted on the member's next message.
                        await asyncio.to_thread(
                            defer_reward, guild_id, member_id, level, now + REWARD_BACKOFF_SECONDS
                        )
                        continue
                    await grant(guild, member, level, role_id, now)
                    await asyncio.sleep(BACKFILL_DELAY)

    rewards_service = LevelRewards()
    bot.level_rewards = rewards_service

    async def role_corrected(before, after):
        # A role an owner fixed in Discord is retried at once, not after the backoff.
        if after.id in svc.config(after.guild.id).get("rewards", {}).values():
            await asyncio.to_thread(release_role, after.guild.id, after.id)

    bot.add_listener(role_corrected, "on_guild_role_update")

    def enabled(ctx):
        if not ctx.guild or not svc.enabled(ctx.guild.id, "levels"):
            raise UsageError("The levels module is disabled.")
        return True

    @bot.command(help="Show activity XP and level for a member.")
    @commands.check(enabled)
    async def rank(ctx, member: MemberReference = None):
        target = member or ctx.author
        if target.guild.id != ctx.guild.id:
            raise UsageError("Choose a server member.")

        def read_rank():
            with _connection(root) as db:
                xp = db.execute(
                    "SELECT xp FROM activity WHERE guild=? AND member=?",
                    (ctx.guild.id, target.id),
                ).fetchone()
                if xp is None:
                    return 0, None
                xp = xp[0]
                place = (
                    1
                    + db.execute(
                        "SELECT count(*) FROM activity WHERE guild=? AND (xp>? OR (xp=? AND member<?))",
                        (ctx.guild.id, xp, xp, target.id),
                    ).fetchone()[0]
                )
            return xp, place

        xp, place = await asyncio.to_thread(read_rank)
        progress = xp % 100
        bar = "▰" * (progress // 10) + "▱" * (10 - progress // 10)
        standing = f"Server rank `#{place:,}`" if place is not None else "Unranked"
        embed = card(
            prefix("starboard_star", f"Level {xp // 100}", limit=256),
            f"{target.mention} · {standing}\n\n"
            f"`{bar}`  **{progress}/100 XP** to level {xp // 100 + 1}\n"
            f"-# {xp:,} lifetime server XP",
            colour=COMMUNITY,
        )
        if avatar_url(target):
            embed.set_thumbnail(url=avatar_url(target))
        await ctx.send(embed=embed)

    pending = Counter()
    insight_workers = WeakValueDictionary()

    def count_insight(guild, kind, amount=1, channel=0):
        if svc.config(guild.id).get("insights") is True and len(pending) < 8192:
            pending[guild.id, int(time.time()) // 3600, kind, channel] += amount

    async def insight_message(message):
        guild, channel = message.guild, message.channel
        if guild and not message.author.bot and isinstance(channel, discord.TextChannel) and channel.permissions_for(guild.default_role).view_channel:
            count_insight(guild, "messages", channel=channel.id)

    async def insight_join(member):
        if not member.bot:
            count_insight(member.guild, "joins")

    async def insight_leave(member):
        if not member.bot:
            count_insight(member.guild, "leaves")

    def write_insights(rows):
        with _connection(root) as db:
            db.execute("BEGIN IMMEDIATE")
            enabled = {}
            def opted_in(guild):
                if guild not in enabled:
                    row = db.execute("SELECT value FROM state WHERE collection='community_settings.json' AND record_key=?",
                                     (str(guild),)).fetchone()
                    enabled[guild] = bool(row and json.loads(row[0]).get("insights") is True)
                return enabled[guild]
            db.executemany(
                """INSERT INTO community_insights VALUES(?,?,?,?,?)
                   ON CONFLICT(guild,hour,kind,channel) DO UPDATE SET count=count+excluded.count""",
                (row for row in rows if opted_in(row[0])),
            )
            db.execute("DELETE FROM community_insights WHERE hour<?", (int(time.time()) // 3600 - 744,))

    @tasks.loop(minutes=5)
    async def insight_flush():
        for guild in bot.guilds:
            if not guild.unavailable and svc.config(guild.id).get("insights") is True:
                voice = sum(not user.bot for ch in guild.voice_channels for user in ch.members
                            if ch.permissions_for(guild.default_role).view_channel)
                if voice:
                    count_insight(guild, "voice_minutes", voice * 5)
        snapshot = pending.copy()
        for key in snapshot:
            pending.pop(key, None)
        try:
            work = asyncio.create_task(asyncio.to_thread(
                write_insights, [(g, h, k, c, n) for (g,h,k,c),n in snapshot.items()
                                 if svc.config(g).get("insights") is True],
            ))
            await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            raise
        except (OSError, sqlite3.Error):
            for key, count in snapshot.items():
                if len(pending) < 8192:
                    pending[key] += count

    async def start_insights():
        if not insight_flush.is_running():
            insight_flush.start()

    async def clear_insights(guild):
        for key in list(pending):
            if key[0] == guild.id:
                pending.pop(key, None)
        def delete():
            with _connection(root) as db:
                db.execute("DELETE FROM community_insights WHERE guild=?", (guild.id,))
        await asyncio.to_thread(delete)

    bot.insight_flush = insight_flush
    bot.add_listener(start_insights, "on_ready")
    bot.add_listener(insight_message, "on_message")
    bot.add_listener(insight_join, "on_member_join")
    bot.add_listener(insight_leave, "on_member_remove")
    bot.add_listener(clear_insights, "on_guild_remove")

    @bot.command(help="Server owner: enable aggregate channel, member growth and approximate voice statistics, or turn them off and clear them.")
    @commands.guild_only()
    @commands.check(owner)
    async def insights(ctx, mode: str = "status"):
        mode = mode.casefold()
        if mode not in {"on", "off", "status"}:
            raise UsageError("Use on, off or status.")
        if mode != "status":
            async with insight_workers.setdefault(ctx.guild.id, asyncio.Lock()):
                if not owner(ctx):
                    raise commands.CheckFailure("Server owner access is required.")
                await asyncio.to_thread(svc.change, ctx.guild.id, insights=mode == "on")
                if mode == "off":
                    await clear_insights(ctx.guild)
        enabled = svc.config(ctx.guild.id).get("insights") is True
        await ctx.send("Insights are on. Counts from public channels and server join totals are kept for up to 31 days." if enabled
                       else "Insights are off.")

    @bot.command(help="See this month’s community activity milestones from the Levels module.")
    @commands.guild_only()
    @commands.cooldown(2, 15, commands.BucketType.user)
    async def serverwrapped(ctx):
        if not svc.enabled(ctx.guild.id, "levels"):
            raise UsageError("Enable Levels to collect activity for Server Wrapped.")
        stats = await asyncio.to_thread(monthly_activity, root, ctx.guild.id)
        title = prefix("starboard_featured", "Server Wrapped", limit=256)
        if not stats or not stats["awards"]:
            await ctx.send(embed=card(title, "No qualifying Levels activity this month yet.", colour=COMMUNITY))
            return
        awards, previous = stats["awards"], stats["previous"]
        embed = card(title, f"**{safe(ctx.guild.name, 100)}** · {stats['month']}\n\n"
                     f"**{awards:,} XP awards** across **{stats['members']:,} active members**"
                     f"\n-# {previous:,} awards last month", colour=COMMUNITY)
        if getattr(ctx.guild, "icon", None):
            embed.set_thumbnail(url=ctx.guild.icon.url)
        if stats["busiest"]:
            day, total = stats["busiest"]
            field(embed, "Peak day", f"<t:{day * 86400}:D> · `{total:,}` awards", inline=False)
        if active_days := stats.get("active_days", 0):
            embed.description += f" · {active_days:,} active days this month"
        await ctx.send(embed=embed)

    @bot.command(help="Compare aggregate server XP activity over 7, 30 and 90 days.")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.cooldown(1, 15, commands.BucketType.guild)
    async def serveractivity(ctx):
        if not svc.enabled(ctx.guild.id, "levels"):
            raise UsageError("Enable Levels to start counting activity.")
        summary = await asyncio.to_thread(activity_summary, root, ctx.guild.id)
        embed = card(
            prefix("diag_latency", "Server activity", limit=256),
            safe(ctx.guild.name, 100),
            colour=COMMUNITY,
        )
        for row in summary["periods"]:
            field(embed, f"{row['days']} days",
                  f"**{row['awards']:,}** XP awards\n**{row['members']:,}** active members")
        values = [row["awards"] for row in summary["daily"][-30:]]
        peak = max(values, default=0)
        if peak:
            graph = "".join(
                "·" if not value else "▁▂▃▄▅▆▇█"[min(7, value * 8 // peak)]
                for value in values
            )
            field(embed, "Daily XP awards · Past 30 days", f"`{graph}`\n-# UTC · Peak {peak:,} awards", inline=False)
        else:
            embed.description += "\n-# No qualifying XP activity in the past 30 days."
        await ctx.send(embed=embed)

    @bot.command(help="Browse the top 100 members in this server by XP.")
    @commands.check(enabled)
    async def leaderboard(ctx):
        guild = ctx.guild

        def read_board():
            with _connection(root) as db:
                return db.execute(
                    "SELECT member,xp FROM activity WHERE guild=? ORDER BY xp DESC,member LIMIT 100",
                    (guild.id,),
                ).fetchall()

        rows = await asyncio.to_thread(read_board)
        if not rows:
            await ctx.send(
                embed=card("Activity leaderboard", "No activity has been recorded yet.")
            )
            return
        pages = []
        for offset in range(0, len(rows), 10):
            lines = []
            for place, (uid, xp) in enumerate(rows[offset : offset + 10], offset + 1):
                member = guild.get_member(uid)
                name = (
                    safe(member.display_name, 70)
                    if member
                    else "Former or unavailable member"
                )
                if place == 1:
                    lines.append(f"**1 · {name}** · `{xp:,} XP`\n-# Level {xp // 100}")
                else:
                    lines.append(f"`{place:02}`  {name} · `{xp:,} XP` · Lvl {xp // 100}")
            embed = card(prefix("lastfm_top", "XP leaderboard", limit=256),
                         f"**{safe(guild.name, 100)}** · {offset + 1}–{offset + len(lines)} of {len(rows)}"
                         + "\n\n" + "\n".join(lines), colour=COMMUNITY)
            if offset == 0 and (leader := guild.get_member(rows[0][0])) and avatar_url(leader):
                embed.set_thumbnail(url=avatar_url(leader))
            pages.append(embed)
        if len(pages) == 1:
            await ctx.send(embed=pages[0])
            return
        view = PagesView(ctx, pages)
        view.message = await ctx.send(embed=view.embed(), view=view)

    @bot.command(
        help="Set the minimum time between XP awards per member (15–3600 seconds)."
    )
    @commands.check(owner)
    async def levelcooldown(ctx, seconds: int):
        if not 15 <= seconds <= 3600:
            raise UsageError("Choose 15–3600 seconds.")
        await asyncio.to_thread(svc.change, ctx.guild.id, xp_cooldown=seconds)
        await ctx.send(f"Members can earn XP once every {seconds} seconds.")

    @bot.command(help="Set the level-up message; supports {user} and {level}.")
    @commands.check(owner)
    async def levelmessage(ctx, *, message: str):
        await asyncio.to_thread(
            svc.change, ctx.guild.id, level_message=validate(message)
        )
        await ctx.send("Level-up message saved.")

    @bot.command(
        help="Set a cosmetic reward role for a level, or omit the role to remove it."
    )
    @commands.check(owner)
    async def levelreward(ctx, level: int, role: RoleReference = None):
        message = await rewards_service.set(ctx.guild, ctx.author.id, level, role)
        await ctx.send(message, allowed_mentions=discord.AllowedMentions.none())

    @bot.command(help="Show XP roles, whether Actualic can give each one, and how to fix any that it can't.")
    @commands.guild_only()
    @commands.check(owner)
    async def levelrewards(ctx):
        rows = await rewards_service.rows(ctx.guild, ctx.author.id)
        if not rows:
            await ctx.send(f"No XP roles yet. Add one with `{ctx.clean_prefix}levelreward <level> <role>`.")
            return
        embed = card("XP roles", colour=COMMUNITY)
        for row in rows[:25]:
            state = "Ready" if row["ready"] else "Needs fixing: " + " ".join(row["problems"])
            if row["waiting"]:
                state += f"\n{row['waiting']} earned, waiting" + (f" ({row['blocked']} blocked)" if row["blocked"] else "")
            embed.add_field(name=f"Level {row['level']} · {safe(row['role_name'])[:200]}", value=state[:1024], inline=False)
        await ctx.send(embed=embed)

    class ConfirmBackfill(OwnedView):
        def __init__(self, ctx, token):
            super().__init__(ctx)
            self.token = token

        @discord.ui.button(label="Give roles", style=discord.ButtonStyle.primary)
        async def give(self, interaction, button):
            self.stop()
            await interaction.response.defer()
            try:
                result = await rewards_service.confirm(self.ctx.guild, interaction.user.id, self.token)
                text = (f"Queued {result['queued']} members for {result['role']}. "
                        "Actualic gives the roles gradually in the background.")
            except UsageError as error:
                text = str(error)
            await interaction.followup.send(text, allowed_mentions=discord.AllowedMentions.none())
            if self.message:
                try:
                    await self.message.edit(view=None)
                except discord.HTTPException:
                    pass

    @bot.command(help="Preview giving a level's XP role to members who already reached it, then confirm.")
    @commands.guild_only()
    @commands.check(owner)
    @commands.cooldown(1, 30, commands.BucketType.guild)
    async def levelbackfill(ctx, level: int):
        preview = await rewards_service.preview(ctx.guild, ctx.author.id, level)
        if not preview["count"]:
            await ctx.send(f"Every member at level {level} or above already has {safe(preview['role'])}.")
            return
        names = ", ".join(safe(name) for name in preview["sample"])
        more = preview["count"] - len(preview["sample"])
        embed = card(
            "Give XP roles to existing members?",
            f"{preview['count']} members at level {level} or above don't have {safe(preview['role'])}.\n"
            f"{names}{f' and {more} more' if more > 0 else ''}.\n\n"
            f"This preview expires in {preview['minutes']} minutes.",
            colour=WARNING,
        )
        view = ConfirmBackfill(ctx, preview["token"])
        view.message = await ctx.send(embed=embed, view=view)
