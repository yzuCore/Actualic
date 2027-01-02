import asyncio
import io
import json
from time import time

import discord
from discord import app_commands
from discord.ext import commands
from core.command_input import RoleReference, TextChannelReference, list_suggestions
from discord.ext.commands.view import StringView
from core.paths import RUNTIME
from core.command_ui import OwnedView, UsageError, card, field, safe
from core.theme import COMMUNITY
from database.storage import _connection, update_record
from lastfm.listening import clear_index
from security.recovery_store import prepare as prepare_message_recovery
from security.chat_backup_store import (
    author_counts as chat_backup_counts,
    author_messages as chat_backup_messages,
)
from security.chat_backup_store import forget_author as forget_chat_backup, prepare as prepare_chat_backup
from community.economy_store import export as export_economy
from community.server_backup_store import owned as owned_server_backups
from community.stats_fm import linked_profile as stats_fm_profile, saved_zone
from security.file_checks import reported_by as reported_files
from security.web_verification_store import forget_member as forget_verification_reviews
from utilities.quotes import saved_style
from core.modules import known_modules
from core.permissions import has_permission


def can_snipe(member, access):
    if access in (None, "everyone"):
        return True
    permissions = member.guild_permissions
    if permissions.administrator:
        return True
    if access == "mods":
        return permissions.manage_messages or permissions.moderate_members
    return bool(set(access) & {role.id for role in member.roles})


def access_text(access):
    if access in (None, "everyone"):
        return "everyone"
    return "moderators" if access == "mods" else " ".join(f"<@&{role}>" for role in access) + " and administrators"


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
        db.execute(
            """UPDATE state SET value=json_set(value, '$.author', NULL)
               WHERE collection='confessions.json' AND record_key LIKE 'entry:%'
               AND json_extract(value, '$.author')=?""",
            (uid,),
        )


def profile_summary(root, uid):
    with _connection(root) as db:
        prepare_message_recovery(db)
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

    from lastfm.lastfm_features import DEFAULT_SETTINGS
    from lastfm.music_games import saved_scores
    from moderation.member_roles import saved_roles
    from utilities.polls import member_plans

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
        opted_out = [guild for (guild,) in db.execute(
            "SELECT guild FROM chat_backup_optout WHERE author=? ORDER BY guild", (uid,),
        )] if "chat_backup_optout" in tables else []
        server_backups = owned_server_backups(db, uid)
        economy, file_reports = export_economy(db, uid), reported_files(db, uid)
        nonsense_out = "nonsense_optout" in tables and db.execute(
            "SELECT 1 FROM nonsense_optout WHERE member=?", (uid,)).fetchone() is not None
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
        stats_fm, stats_fm_zone = stats_fm_profile(db, uid), saved_zone(db, uid)
        quote_style = sorted(saved_style(db, uid))
        away = db.execute(
            "SELECT guild,reason,since,expires FROM afk WHERE member=? ORDER BY guild", (uid,),
        ).fetchall() if "afk" in tables else []
        plans = {**member_plans(db, uid), "sticky_roles": saved_roles(db, uid), "music_games": saved_scores(db, int(uid))}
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
        "chat_backup_opted_out": opted_out,
        "nonsense_opted_out": nonsense_out,
        "server_backups": server_backups,
        "economy": economy,
        "file_reports": file_reports,
        "xp": [{"guild_id": guild, "xp": points, "last_activity": last} for guild, points, last in xp],
        "recovery_consent": [{"guild_id": guild, "enabled_since": since} for guild, since in consents],
        "recovery_storage": [
            {"guild_id": guild, "unexpired": total, "confirmed_channel_loss": confirmed}
            for guild, total, confirmed in recovery
        ],
        "lastfm_account": account,
        "lastfm_preferences": selected("lastfm_settings.json", DEFAULT_SETTINGS),
        "lastfm_index": dict(zip(("username", "indexed_through", "last_update", "partial"), indexed)) if indexed else None,
        "stats_fm_profile": stats_fm,
        "stats_fm_time_zone": stats_fm_zone,
        "quote_settings": quote_style,
        "passport": selected("passport.json", ("bio", "fm_bio", "colour", "banner", "private", "lastfm", "favourites")),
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
        **plans,
        "away_statuses": [{"guild_id": guild, "message": reason, "since": since, "expires": expires}
                          for guild, reason, since, expires in away],
        "playlists": {
            name: [entry[1] for entry in tracks]
            for name, tracks in library.get("queues", {}).items()
        },
        "favourites": [entry[1] for entry in library.get("favourites", [])],
        "voice_intro": library["intro"][1] if library.get("intro") else None,
        "keep_playback_history": bool(library.get("keep_history")),
        "playback_history": library.get("history", []),
    }


def member_choices(root, guild, uid):
    with _connection(root) as db:
        prepare_message_recovery(db)
        prepare_chat_backup(db)
        library = db.execute("SELECT value FROM state WHERE collection='music_library.json' AND record_key=?",
                             (str(uid),)).fetchone()
        indexed = db.execute("SELECT 1 FROM sqlite_master WHERE name='fm_participants'").fetchone() and db.execute(
            "SELECT 1 FROM fm_participants WHERE member=?", (str(uid),)).fetchone()
        choices = {"history": bool(library and json.loads(library[0]).get("keep_history")), "listening": bool(indexed), "economy": len(export_economy(db, uid))}
        if guild is not None:
            choices["opted_out"] = bool(db.execute(
                "SELECT 1 FROM chat_backup_optout WHERE guild=? AND author=?", (guild, uid)).fetchone())
            choices["auto_save"] = bool(db.execute(
                "SELECT 1 FROM recovery_message_consent WHERE guild=? AND author=?", (guild, uid)).fetchone())
        return choices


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
        self.choices = {}

    async def embed(self):
        ctx, uid = self.ctx, self.ctx.author.id
        collections, activity, saved, backed_up = await asyncio.to_thread(profile_summary, RUNTIME, uid)
        self.choices = await asyncio.to_thread(member_choices, RUNTIME, ctx.guild.id if ctx.guild else None, uid)
        self.fill_menu()
        p = ctx.clean_prefix

        def stored(name):
            return "Stored" if name in collections else "None"

        embed = card("Your data and privacy", colour=COMMUNITY)
        field(embed, "Messages", f"Chat backup copies · {backed_up:,}\nSaved messages · {saved:,}")
        field(embed, "Last.fm", f"Account link · {stored('user_data.json')}\nAuthorisation · {stored('.lastfm_sessions.json')}\n"
              f"Preferences · {stored('lastfm_settings.json')}")
        field(embed, "Everything else", f"XP · {activity:,} {'server' if activity == 1 else 'servers'}\n"
              f"Economy · {self.choices['economy']:,} {'server' if self.choices['economy'] == 1 else 'servers'}\n"
              f"Music library · {stored('music_library.json')}\nBirthday · {stored('birthdays.json')}")
        if ctx.guild:
            field(embed, f"Your choices in {safe(ctx.guild.name, 80)}",
                  f"**Chat backup** · {self.backup_state()}\nRecent messages, kept so they can be put back if a channel is deleted.\n"
                  f"**Saved messages** · {'On' if self.choices['auto_save'] else 'Off'}\n"
                  "Copies only you can get back, by direct message.", inline=False)
        else:
            field(embed, "Your choices in a server", f"Use `{p}mydata` in the server to see and change them.", inline=False)
        field(embed, "Your choices everywhere",
              f"**Listening history** · {'On' if self.choices['listening'] else f'Off · turn on with `{p}fmindex on`'}\n"
              f"**Playback history** · {'On' if self.choices['history'] else f'Off · turn on with `{p}library history on`'}", inline=False)
        field(embed, "Erase everything", f"Use **Delete profile** below or `{p}forgetprofile DELETE`. Chat backup and nonsense opt-outs stay, "
              "so nothing new is kept. Moderation records and backups are kept separately.", inline=False)
        embed.timestamp = None
        return embed

    def backup_state(self):
        if self.choices["opted_out"]:
            return "Opted out"
        backup = self.privacy.bot.get_cog("ChatBackup")
        guild = self.ctx.guild.id
        starts = backup.servers.get(guild) if backup else None
        if starts and starts > time():
            return f"Starts <t:{starts}:R>"
        return "On" if starts or backup and any(key[0] == guild for key in backup.enabled) else "Not used in this server"

    def fill_menu(self):
        options = []
        if "opted_out" in self.choices:
            if self.choices["opted_out"]:
                options.append(("allow_backup", "Allow chat backup", "Your new messages can be kept in this server again."))
            else:
                options.append(("opt_out", "Keep my messages out", "Deletes your copies in this server and saves no more."))
            if self.choices["auto_save"]:
                options.append(("stop_saving", "Turn saved messages off", "Deletes the copies you saved in this server."))
            elif self.privacy.bot.intents.message_content:
                options.append(("start_saving", "Turn saved messages on", "Saves your new messages where the server allows it."))
        if self.choices["listening"]:
            options.append(("stop_listening", "Delete my listening history", "Also removes milestones, crowns and leaderboards."))
        self.change.options = [discord.SelectOption(value=value, label=label, description=text) for value, label, text in options]
        self.change.disabled = not options
        if not options:
            self.change.options = [discord.SelectOption(label="Nothing to change")]
        self.clear_history.disabled = not self.choices["history"]

    @discord.ui.select(placeholder="Change a choice", options=[discord.SelectOption(label="Loading")], row=0)
    async def change(self, interaction, select):
        await interaction.response.defer()
        done = await self.privacy.change_choice(self.ctx.guild, interaction.user.id, select.values[0])
        await interaction.edit_original_response(embed=await self.embed(), view=self)
        await interaction.followup.send(done, ephemeral=True)

    @discord.ui.button(label="Export data", row=1)
    async def export(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        data = await asyncio.to_thread(export_profile, RUNTIME, interaction.user.id)
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode()
        await interaction.followup.send(
            "Your profile export. Get the text of your saved messages with `recovermessages` in that server.",
            file=discord.File(io.BytesIO(payload), filename="actualic-profile.json"),
            ephemeral=True,
        )

    @discord.ui.button(label="Clear playback history", row=1)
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

    @discord.ui.button(label="Delete profile", style=discord.ButtonStyle.danger, row=1)
    async def delete(self, interaction, button):
        await interaction.response.send_modal(
            ConfirmProfileDeletion(interaction.user.id, self.privacy)
        )


class SnipeAccess(OwnedView):
    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog
        self.refresh()

    def access(self):
        return self.cog.bot.community.config(self.ctx.guild.id).get("snipe_access")

    def refresh(self):
        access = self.access()
        self.everyone.disabled = access in (None, "everyone")
        self.mods.disabled = access == "mods"
        self.roles.default_values = [discord.Object(role) for role in access
                                     if self.ctx.guild.get_role(role)] if isinstance(access, list) else []

    def embed(self):
        on = self.cog.bot.snipe_enabled(self.ctx.guild.id)
        embed = card("Snipe access", f"**{access_text(self.access()).capitalize()}** can bring back the last deleted message.",
                     colour=COMMUNITY)
        field(embed, "Snipe", "On" if on else "Off. Turn it on with `/enable_snipe`.", inline=False)
        field(embed, "Always allowed", "Administrators", inline=False)
        return embed

    async def save(self, interaction, access):
        if not has_permission(interaction.user, "administrator"):
            await interaction.response.send_message("You need Administrator to change this.", ephemeral=True)
            return
        await self.cog.set_snipe_access(self.ctx.guild, access)
        self.refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.select(cls=discord.ui.RoleSelect, placeholder="Only these roles", min_values=1, max_values=10, row=0)
    async def roles(self, interaction, select):
        await self.save(interaction, [role.id for role in select.values])

    @discord.ui.button(label="Moderators only", row=1)
    async def mods(self, interaction, button):
        await self.save(interaction, "mods")

    @discord.ui.button(label="Everyone", row=1)
    async def everyone(self, interaction, button):
        await self.save(interaction, "everyone")


async def suggest_roles(interaction, current):
    roles = interaction.guild.roles[:0:-1] if interaction.guild else ()
    return list_suggestions([role.name for role in roles], current, words=("everyone", "mods"))


async def suggest_channels(interaction, current):
    channels = interaction.guild.text_channels if interaction.guild else ()
    return list_suggestions(
        [f"#{channel.name}" for channel in channels if channel.permissions_for(interaction.user).view_channel], current)


class Privacy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(
        description="Enable or disable deleted-message capture in this server."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(enabled="True keeps deleted messages for snipe. False stops and clears them")
    async def snipecapture(self, ctx, enabled: bool):
        if enabled:
            await self.bot.start_snipe(ctx.guild.id)
        else:
            await self.bot.write_snipe_policy(ctx.guild.id, True)
        await ctx.send(
            f"Snipe capture enabled. Choose who can use it with `{ctx.clean_prefix}snipeaccess`."
            if enabled
            else "Snipe capture disabled and cached messages cleared."
        )

    @commands.hybrid_command(
        description="Choose who can use snipe: everyone, mods, or up to 10 roles."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(who="everyone, mods, or role names. Leave it empty to see or change the choice")
    @app_commands.autocomplete(who=suggest_roles)
    async def snipeaccess(self, ctx, *, who: str = ""):
        if who:
            await self.set_snipe_access(ctx.guild, await self.parse_access(ctx, who))
        view = SnipeAccess(ctx, self)
        view.message = await ctx.send(embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none())

    async def parse_access(self, ctx, who):
        word = who.strip().casefold()
        if word in {"everyone", "mods"}:
            return word
        roles, words = [], StringView(who)
        while True:
            words.skip_ws()
            if words.eof:
                break
            roles.append(await RoleReference().convert(ctx, words.get_quoted_word()))
        return [role.id for role in roles]

    async def set_snipe_access(self, guild, access):
        if isinstance(access, list):
            access = sorted(set(access))
            if not 1 <= len(access) <= 10:
                raise UsageError("Choose 1 to 10 roles, or use everyone or mods.")
            if guild.default_role.id in access:
                access = "everyone"
        await asyncio.to_thread(self.bot.community.change, guild.id, snipe_access=access)

    @commands.hybrid_command(
        description="Set snipe retention and excluded channels. Enable capture separately with /enable_snipe."
    )
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(
        seconds="How long a deleted message can be sniped, from 60 to 3600 seconds",
        excluded_channels="Channels where snipe never works. Leave it empty for none",
    )
    @app_commands.autocomplete(excluded_channels=suggest_channels)
    async def snipepolicy(self, ctx, seconds: commands.Range[int, 60, 3600], *, excluded_channels: str = ""):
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
            f"✅ Retention set to {seconds} seconds, with {len(ids)} excluded channels."
        )

    async def change_choice(self, guild, uid, choice):
        if choice == "stop_listening":
            await self.bot.lastfm_service.index.participation(uid, False)
            return "Your listening history was deleted and won't be collected."
        backup, saved = self.bot.get_cog("ChatBackup"), self.bot.get_cog("MessageRecovery")
        if backup is None or saved is None:
            raise UsageError("Message copies aren't available right now. Try again later.")
        if choice == "opt_out":
            removed = await backup.opt_out(guild.id, uid, True)
            await saved.erase_member(guild.id, uid)
            return f"Your messages won't be kept in this server. {removed:,} chat backup copies and any saved messages were deleted."
        if choice == "allow_backup":
            await backup.opt_out(guild.id, uid, False)
            return "Your new messages can be kept in this server's chat backup again."
        if choice == "stop_saving":
            await saved.erase_member(guild.id, uid)
            return "Saved messages are off, and your copies in this server were deleted."
        if guild.get_member(uid) is None:
            raise UsageError("Join that server again before turning this on.")
        await saved.set_auto(guild.id, uid, True)
        return "Your new messages can be saved for you in this server. Your chat backup choice hasn't changed."

    @commands.hybrid_command(
        aliases=["privacy"], description="See what Actualic stores about you, and change your privacy choices."
    )
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def mydata(self, ctx):
        if ctx.interaction:
            await ctx.defer(ephemeral=True)
        view = DataView(ctx, self)
        try:
            view.message = await ctx.author.send(
                embed=await view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none(),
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
    @app_commands.describe(confirmation="Type DELETE to erase it. Leave it empty to see what would go")
    async def forgetprofile(self, ctx, confirmation: str = ""):
        if confirmation != "DELETE":
            await ctx.send(
                "Use forgetprofile DELETE to erase your Last.fm account link, preferences, music library, saved message copies, chat backup copies, server backups you saved, suggestion votes, roles saved for when you rejoin and XP from Actualic. Suggestions you posted stay, without your name, and chat backup and nonsense opt-outs stay so nothing new is kept. Moderation records and rotating backups have separate retention."
            )
            return
        await self.delete_profile(ctx.author.id)
        await ctx.send("✅ Your Actualic profile was deleted.")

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
            away = self.bot.get_cog("Community")
            if away is not None:
                away.forget_away(user_id)
            nonsense = self.bot.get_cog("Nonsense")
            if nonsense is not None:
                nonsense.forget(user_id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild):
        self.bot.clear_snipes(guild.id, None)

        def purge():
            with _connection(RUNTIME) as db:
                db.execute("DELETE FROM activity WHERE guild=?", (guild.id,))
                if db.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='activity_daily'"
                ).fetchone():
                    db.execute("DELETE FROM activity_daily WHERE guild=?", (guild.id,))

        await asyncio.to_thread(purge)
        for module in known_modules():
            if hook := module.left_guild or module.forget_guild:
                await asyncio.to_thread(hook, RUNTIME, guild.id)

    async def forget_server(self, guild):
        await self.bot.forget_snipe_policy(guild.id)
        for state in (self.bot.community.state, self.bot.protection.state, self.bot.honeypot.settings):
            await asyncio.to_thread(state.remove, guild.id)
        for module in known_modules():
            if module.forget_guild:
                await asyncio.to_thread(module.forget_guild, RUNTIME, guild.id)
