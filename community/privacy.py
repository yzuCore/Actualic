import asyncio
import io
import json

import discord
from discord.ext import commands
from core.command_input import TextChannelReference
from discord.ext.commands.view import StringView
from core.paths import RUNTIME
from core.command_ui import OwnedView
from database.storage import _connection, update_record
from lastfm.listening import clear_index
from security.recovery_store import prepare as prepare_message_recovery
from security.chat_backup import author_counts as chat_backup_counts, author_messages as chat_backup_messages
from security.chat_backup import forget_author as forget_chat_backup
from security.web_verification import forget_member as forget_verification_reviews
from core.modules import known_modules


def erase_profile(root, uid):
    with _connection(root) as db:
        db.execute("BEGIN IMMEDIATE")
        clear_index(db, uid)
        prepare_message_recovery(db)
        db.execute("DELETE FROM recovery_messages WHERE author=?", (uid,))
        db.execute("DELETE FROM recovery_message_consent WHERE author=?", (uid,))
        forget_chat_backup(db, uid)
        forget_verification_reviews(db, uid)
        for module in known_modules():
            if module.forget_member:
                module.forget_member(db, uid)
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='ops_records'").fetchone():
            db.execute("DELETE FROM ops_records WHERE subject=? AND kind IN ('application_pending','application_decided')", (uid,))
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='scam_reports'").fetchone():
            db.execute("DELETE FROM scam_reports WHERE reporter=?", (uid,))
            db.execute("UPDATE scam_reports SET decided_by=NULL WHERE decided_by=?", (uid,))
            db.execute("UPDATE scam_links SET actor=NULL WHERE actor=?", (uid,))
            db.execute("UPDATE scam_allow SET actor=NULL WHERE actor=?", (uid,))
        db.execute("DELETE FROM activity WHERE member=?", (uid,))
        if db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
        ).fetchone():
            db.execute("DELETE FROM activity_daily WHERE member=?", (uid,))
        db.execute(
            """DELETE FROM state WHERE record_key=? AND collection IN
                   ('user_data.json','.lastfm_sessions.json','lastfm_settings.json','music_library.json','passport.json','operator_badges.json','birthdays.json')""",
            (str(uid),),
        )
        # Confessions stay posted, but the link to their author goes.
        db.execute(
            """UPDATE state SET value=json_set(value, '$.author', NULL)
               WHERE collection='confessions.json' AND record_key LIKE 'entry:%'
               AND json_extract(value, '$.author')=?""",
            (uid,),
        )


def profile_summary(root, uid):
    from security.recovery_store import prepare
    from time import time

    with _connection(root) as db:
        prepare(db)
        collections = {
            name
            for (name,) in db.execute(
                """SELECT collection FROM state WHERE record_key=? AND collection IN
                  ('user_data.json','.lastfm_sessions.json','lastfm_settings.json','music_library.json','passport.json','operator_badges.json','birthdays.json')""",
                (str(uid),),
            )
        }
        activity = (
            db.execute(
                "SELECT count(*) FROM activity WHERE member=?", (uid,)
            ).fetchone()[0]
            if db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='activity' AND type='table'"
            ).fetchone()
            else 0
        )
        saved = db.execute(
            "SELECT count(*) FROM recovery_messages WHERE author=? AND expires>?",
            (uid, int(time())),
        ).fetchone()[0]
        backed_up = sum(count for _, count in chat_backup_counts(db, uid))
    return collections, activity, saved, backed_up


def export_profile(root, uid):
    collections, activity, saved, backed_up = profile_summary(root, uid)
    from database.storage import get_record

    from time import time
    from lastfm.lastfm_features import DEFAULT_SETTINGS

    def selected(collection, keys):
        record = get_record(root / collection, uid) or {}
        return {key: record[key] for key in keys if key in record}

    now = int(time())
    with _connection(root) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        consents = db.execute(
            "SELECT guild,since FROM recovery_message_consent WHERE author=? ORDER BY guild", (uid,)
        ).fetchall()
        recovery = db.execute(
            "SELECT guild,count(*),sum(epoch='') FROM recovery_messages WHERE author=? AND expires>? GROUP BY guild",
            (uid, now),
        ).fetchall()
        activity_fields = {row[1] for row in db.execute("PRAGMA table_info(activity)")}
        xp = db.execute("SELECT guild,xp,last FROM activity WHERE member=? ORDER BY guild", (uid,)).fetchall() if {
            "guild", "xp", "last", "member"
        } <= activity_fields else []
        indexed = db.execute(
            "SELECT username,through,refreshed,partial FROM fm_participants WHERE member=?", (str(uid),)
        ).fetchone() if "fm_participants" in tables else None
        applications = db.execute(
            """SELECT id,guild,created,expires,value FROM ops_records WHERE subject=?
               AND kind IN ('application_pending','application_decided') AND (expires IS NULL OR expires>?)
               ORDER BY created,id LIMIT 100""", (uid, now),
        ).fetchall() if "ops_records" in tables else []
        chat_backup = chat_backup_messages(db, uid) if "chat_backup_channels" in tables else []
        verification_reviews = db.execute(
            "SELECT guild,reasons,created FROM verification_reviews WHERE member=? ORDER BY guild", (uid,),
        ).fetchall() if "verification_reviews" in tables else []
        milestone_servers = db.execute(
            "SELECT guild,since FROM fm_milestone_members WHERE member=? ORDER BY guild", (str(uid),),
        ).fetchall() if "fm_milestone_members" in tables else []
        milestone_marks = db.execute(
            "SELECT artist,mark FROM fm_milestone_marks WHERE member=? ORDER BY artist", (str(uid),),
        ).fetchall() if "fm_milestone_marks" in tables else []
        scam_reports = db.execute(
            """SELECT id,guild,url,created,status FROM scam_reports
               WHERE reporter=? ORDER BY created,id""", (uid,),
        ).fetchall() if "scam_reports" in tables else []
    library = get_record(root / "music_library.json", uid) or {}
    account = selected("user_data.json", ("lastfm_username", "verified"))
    if account:
        profile = get_record(root / "passport.json", uid) or {}
        account["allow_linked_comparison"] = bool(
            account.get("lastfm_username") and profile.get("compare") == account["lastfm_username"].casefold()
        )
    return {
        "stored_categories": sorted(collections),
        "xp_server_count": activity,
        "unexpired_recovery_count": saved,
        "chat_backup_count": backed_up,
        "verification_reviews": [{"guild_id": guild, "matched_rules": reasons.split(","), "held_since": created}
                                 for guild, reasons, created in verification_reviews],
        "listening_milestones": {
            "servers": [{"guild_id": guild, "opted_in": since} for guild, since in milestone_servers],
            "reached": [{"artist": artist or "(all scrobbles)", "milestone": mark} for artist, mark in milestone_marks],
        },
        "chat_backup": [{"guild_id": guild, "channel_id": channel, "sent": created, "text": text}
                        for guild, channel, created, text in chat_backup],
        "xp": [{"guild_id": guild, "xp": points, "last_activity": last} for guild, points, last in xp],
        "recovery_consent": [{"guild_id": guild, "enabled_since": since} for guild, since in consents],
        "recovery_storage": [
            {"guild_id": guild, "unexpired": total, "confirmed_channel_loss": confirmed}
            for guild, total, confirmed in recovery
        ],
        "lastfm_account": account,
        "lastfm_preferences": selected("lastfm_settings.json", DEFAULT_SETTINGS),
        "lastfm_index": dict(zip(("username", "indexed_through", "last_update", "partial"), indexed)) if indexed else None,
        "passport": selected("passport.json", ("bio", "colour", "banner", "private", "lastfm", "favourites")),
        "birthday": selected("birthdays.json", ("day", "month")) or None,
        "applications": [
            {"id": ref, "guild_id": guild, "created": created, "expires": expires,
             "answers": data.get("answers", []), "decision": data.get("decision", "pending")}
            for ref, guild, created, expires, value in applications for data in (json.loads(value),)
        ],
        "scam_reports": [
            {"id": ref, "guild_id": guild, "url": url, "created": created, "status": status}
            for ref, guild, url, created, status in scam_reports
        ],
        "playlists": {
            name: [entry[1] for entry in tracks]
            for name, tracks in library.get("queues", {}).items()
        },
        "favourites": [entry[1] for entry in library.get("favourites", [])],
        "keep_playback_history": bool(library.get("keep_history")),
        "playback_history": library.get("history", []),
    }


class ConfirmProfileDeletion(discord.ui.Modal, title="Delete your Actualic profile"):
    confirmation = discord.ui.TextInput(label="Type DELETE to confirm", max_length=6)

    def __init__(self, owner_id, privacy):
        super().__init__(timeout=90)
        self.owner_id, self.privacy = owner_id, privacy

    async def on_submit(self, interaction):
        if interaction.user.id != self.owner_id or self.confirmation.value != "DELETE":
            await interaction.response.send_message(
                "Deletion cancelled.", ephemeral=True
            )
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await self.privacy.delete_profile(self.owner_id)
        await interaction.followup.send(
            "Your Actualic profile was deleted.", ephemeral=True
        )


class DataView(OwnedView):
    def __init__(self, ctx, privacy):
        super().__init__(ctx)
        self.privacy = privacy

    @discord.ui.button(label="Export data")
    async def export(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await asyncio.to_thread(export_profile, RUNTIME, interaction.user.id)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode()
        await interaction.followup.send(
            "Your profile export. Recoverable message text is available through channel recovery.",
            file=discord.File(io.BytesIO(payload), filename="actualic-profile.json"),
            ephemeral=True,
        )

    @discord.ui.button(label="Clear playback history")
    async def clear_history(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)

        def change(current):
            if not current:
                return None
            current.pop("history", None)
            current["keep_history"] = False
            return current

        await asyncio.to_thread(
            update_record, RUNTIME / "music_library.json", interaction.user.id, change
        )
        await interaction.followup.send(
            "Playback history disabled and cleared.", ephemeral=True
        )

    @discord.ui.button(label="Delete profile", style=discord.ButtonStyle.danger)
    async def delete(self, interaction, button):
        await interaction.response.send_modal(
            ConfirmProfileDeletion(interaction.user.id, self.privacy)
        )


class Privacy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(
        description="Enable or disable deleted-message capture in this server."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def snipecapture(self, ctx, enabled: bool):
        await self.bot.write_snipe_policy(ctx.guild.id, not enabled)
        await ctx.send(
            "Snipe capture enabled."
            if enabled
            else "Snipe capture disabled and cached messages cleared."
        )

    @commands.hybrid_command(
        description="Set snipe retention and excluded channels. Enable capture separately with /enable_snipe."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    async def snipepolicy(self, ctx, seconds: int, *, excluded_channels: str = ""):
        if not 60 <= seconds <= 3600:
            raise commands.BadArgument("Use 60–3600 seconds.")
        ids = []
        view = StringView(excluded_channels)
        while not view.eof:
            view.skip_ws()
            if view.eof:
                break
            channel = await TextChannelReference().convert(ctx, view.get_quoted_word())
            if channel.guild != ctx.guild:
                raise commands.BadArgument("Choose a local text channel.")
            ids.append(channel.id)
        await asyncio.to_thread(
            self.bot.community.change,
            ctx.guild.id,
            snipe_seconds=seconds,
            snipe_exclusions=ids,
        )
        self.bot.clear_snipes(ctx.guild.id, ids)
        await ctx.send(
            f"Retention set to {seconds} seconds, with {len(ids)} excluded channels."
        )

    @commands.hybrid_command(
        description="Get a private summary of your Actualic profile data."
    )
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def mydata(self, ctx):
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        collections, activity, saved, backed_up = await asyncio.to_thread(
            profile_summary, RUNTIME, ctx.author.id
        )

        labels = (
            ("user_data.json", "Last.fm account link"),
            (".lastfm_sessions.json", "Last.fm authorisation"),
            ("lastfm_settings.json", "Last.fm preferences"),
            ("music_library.json", "Music library"),
            ("birthdays.json", "Birthday"),
        )
        lines = [
            f"{label} · {'Stored' if name in collections else 'None'}"
            for name, label in labels
        ]
        lines += [
            f"XP records · {activity} servers",
            f"Unexpired recovery copies · {saved}",
            f"Chat backup copies · {backed_up}",
            f"Use `{ctx.clean_prefix}forgetprofile DELETE` to erase this profile data. Moderation records and backups have separate retention.",
        ]
        try:
            await ctx.author.send(
                "\n".join(lines),
                view=DataView(ctx, self),
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except discord.Forbidden:
            await ctx.send("Allow DMs to receive your private data summary.")
            return
        if ctx.guild or ctx.interaction:
            await ctx.send("Sent your data summary by DM.", ephemeral=True)

    @commands.hybrid_command(
        description="Delete your Actualic profile, including Last.fm, music library, recovery copies and XP."
    )
    @commands.cooldown(2, 60, commands.BucketType.user)
    async def forgetprofile(self, ctx, confirmation: str = ""):
        if confirmation != "DELETE":
            await ctx.send(
                "Use forgetprofile DELETE to erase your Last.fm account link, preferences, music library, saved message copies, chat backup copies, suggestion votes and XP from Actualic. Suggestions you posted stay, without your name. Moderation records and rotating backups have separate retention."
            )
            return
        await self.delete_profile(ctx.author.id)
        await ctx.send("Your Actualic profile was deleted.")

    async def delete_profile(self, user_id):
        service = self.bot.lastfm_service
        async with service.write_lock:
            service.pending.pop(user_id, None)
            service.invalidate_generation(user_id)
            users = service.users()
            key = str(user_id)
            old = users.pop(key, None)
            try:
                await asyncio.to_thread(erase_profile, RUNTIME, user_id)
            except OSError:
                if old is not None:
                    users.setdefault(key, old)
                raise
            await asyncio.to_thread(service.preferences.invalidate)
            service.client.invalidate()
            from database.configuration import Configuration

            for name in ("birthdays.json", "confessions.json"):
                await asyncio.to_thread(lambda path: Configuration(path).invalidate(), RUNTIME / name)
            self.bot.forget_user_snipes(user_id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.bot.clear_snipes(guild.id, None)
        # Clear opt-in community configuration and activity; moderation evidence is retained.
        await self.bot.forget_snipe_policy(guild.id)
        for state in (
            self.bot.community.state,
            self.bot.protection.state,
            self.bot.honeypot.settings,
        ):
            await asyncio.to_thread(state.remove, guild.id)

        def purge():
            with _connection(RUNTIME) as db:
                db.execute("DELETE FROM activity WHERE guild=?", (guild.id,))
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
                ).fetchone():
                    db.execute("DELETE FROM activity_daily WHERE guild=?", (guild.id,))

        await asyncio.to_thread(purge)
        for module in known_modules():
            if module.forget_guild:
                await asyncio.to_thread(module.forget_guild, RUNTIME, guild.id)
