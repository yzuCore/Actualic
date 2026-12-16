import json
import time

import discord
from discord import app_commands
from discord.ext import commands

from core import application_emojis
from core.command_input import matching_choices
from core.command_ui import BriefUsageError, OwnedView, card, field, safe
from core.permissions import confirm_permission, has_permission
from database.ops_store import event

PENDING = "application_pending"
DECIDED = "application_decided"


def form_questions(text):
    values = [value.strip() for value in text.split("|")]
    if not 1 <= len(values) <= 5 or any(not 1 <= len(value) <= 45 for value in values):
        raise BriefUsageError("Enter 1–5 questions, separated by |. Each can be up to 45 characters.")
    if len({value.casefold() for value in values}) != len(values):
        raise BriefUsageError("Give each question a different label.")
    return values


def recent_for(db, guild, applicant):
    return db.execute("""SELECT id,kind FROM ops_records WHERE guild=? AND subject=?
        AND kind IN (?,?) AND expires>? ORDER BY id DESC LIMIT 1""",
        (guild, applicant, PENDING, DECIDED, int(time.time()))).fetchone()


def load_application(db, guild, reference):
    row = db.execute("""SELECT subject,kind,value FROM ops_records
        WHERE guild=? AND id=? AND kind IN (?,?) AND expires>?""",
        (guild, reference, PENDING, DECIDED, int(time.time()))).fetchone()
    return (row[0], row[1], json.loads(row[2])) if row else None


def apply_record(db, guild, applicant, expected, answers):
    row = db.execute("SELECT value FROM ops_settings WHERE guild=?", (guild,)).fetchone()
    settings = json.loads(row[0]) if row else {}
    form = settings.get("applications", {})
    if not form.get("enabled") or form.get("questions") != expected:
        raise BriefUsageError("The form changed. Open it again before submitting.")
    existing = recent_for(db, guild, applicant)
    if existing and existing[1] == PENDING:
        raise BriefUsageError("You already have a pending application in this server.")
    return event(db, guild, PENDING, applicant, applicant, {"answers": list(zip(expected, answers))},
                 min(30, settings.get("retention", 30)))


def decide_record(db, guild, reference, reviewer, decision, note):
    record = load_application(db, guild, reference)
    if not record or record[1] != PENDING:
        raise BriefUsageError("That application has already been reviewed, or it has expired.")
    applicant, _, data = record
    if applicant == reviewer:
        raise BriefUsageError("A different administrator must review your application.")
    data.update(decision=decision, reviewer=reviewer, note=note)
    db.execute("UPDATE ops_records SET kind=?,value=? WHERE guild=? AND id=?",
               (DECIDED, json.dumps(data), guild, reference))
    event(db, guild, "audit", reviewer, applicant,
          {"setting": "staff application", "decision": decision, "reference": reference}, 30)


async def private_reply(ctx, **kwargs):
    if ctx.interaction:
        return await ctx.send(ephemeral=True, **kwargs)
    try:
        return await ctx.author.send(**kwargs)
    except discord.Forbidden:
        raise BriefUsageError("Enable DMs or use the slash command for a private reply.") from None


class ApplicationForm(discord.ui.Modal, title="Staff application"):
    def __init__(self, service, guild_id, member_id, questions):
        # Applicants write several answers; the submit still rechecks the member and settings.
        super().__init__(timeout=600)
        self.service, self.guild_id, self.member_id = service, guild_id, member_id
        self.questions = questions
        for question in questions:
            self.add_item(discord.ui.TextInput(label=question, style=discord.TextStyle.paragraph, max_length=600))

    async def on_submit(self, interaction):
        if interaction.guild_id != self.guild_id or interaction.user.id != self.member_id:
            await interaction.response.send_message("Open your own application form.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            answers = [item.value.strip() for item in self.children]
            if not all(answers):
                raise BriefUsageError("Answer every question before submitting.")
            reference = await self.service.store.write(lambda db: apply_record(
                db, self.guild_id, self.member_id, self.questions, answers))
        except BriefUsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        except OSError:
            await interaction.followup.send("Your application could not be saved. Try again later.", ephemeral=True)
            return
        await interaction.followup.send(f"Application #{reference} submitted. Use Applications status to check the outcome.", ephemeral=True)


class ApplicationLaunch(OwnedView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service = service
        self.open_form.emoji = application_emojis.icon("ticket_open")

    @discord.ui.button(label="Open form", style=discord.ButtonStyle.primary)
    async def open_form(self, interaction, button):
        if interaction.guild_id != self.ctx.guild.id:
            return await interaction.response.send_message("Open the form in your server.", ephemeral=True)
        config = self.service.config(self.ctx.guild).get("applications", {})
        if not config.get("enabled") or not config.get("questions"):
            return await interaction.response.send_message("Applications are closed.", ephemeral=True)
        await interaction.response.send_modal(ApplicationForm(
            self.service, self.ctx.guild.id, interaction.user.id, config["questions"]))


class ReviewNote(discord.ui.Modal, title="Review application"):
    note = discord.ui.TextInput(label="Private reviewer note (optional)", required=False, max_length=500)

    def __init__(self, panel, decision):
        super().__init__(timeout=120)
        self.panel, self.decision = panel, decision

    async def on_submit(self, interaction):
        panel = self.panel
        if interaction.user.id != panel.ctx.author.id:
            return await interaction.response.send_message("Open a review under your own account.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        guild = panel.ctx.guild
        try:
            reviewer = await guild.fetch_member(interaction.user.id)
            if not has_permission(reviewer, "administrator") or guild.unavailable:
                raise BriefUsageError("You no longer have access to review applications.")
            await panel.service.store.write(lambda db: decide_record(
                db, guild.id, panel.reference, reviewer.id, self.decision, self.note.value.strip()))
        except BriefUsageError as error:
            return await interaction.followup.send(str(error), ephemeral=True)
        except (OSError, discord.HTTPException):
            return await interaction.followup.send("I couldn’t finish this review. Check the current application state.", ephemeral=True)
        panel.stop()
        if panel.message:
            try:
                await panel.message.edit(view=None)
            except discord.HTTPException:
                pass
        await interaction.followup.send(f"Application #{panel.reference} {self.decision}.", ephemeral=True)


class ReviewPanel(OwnedView):
    def __init__(self, ctx, service, reference):
        super().__init__(ctx)
        self.service, self.reference = service, reference

    @discord.ui.button(label="Accept", style=discord.ButtonStyle.success)
    async def accept(self, interaction, button):
        await interaction.response.send_modal(ReviewNote(self, "accepted"))

    @discord.ui.button(label="Deny", style=discord.ButtonStyle.danger)
    async def deny(self, interaction, button):
        await interaction.response.send_modal(ReviewNote(self, "denied"))


class Applications(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    def service(self):
        service = getattr(self.bot, "staff_ops", None)
        if service is None:
            raise BriefUsageError("Staff applications aren't working right now. Try again in a few minutes.")
        return service

    @commands.hybrid_group(invoke_without_command=True, fallback="apply")
    @commands.guild_only()
    @commands.cooldown(1, 10, commands.BucketType.member)
    async def applications(self, ctx):
        """Open a private staff application."""
        service = self.service()
        config = service.config(ctx.guild).get("applications", {})
        if not config.get("enabled") or not config.get("questions"):
            raise BriefUsageError("Applications are closed in this server.")
        details = "Administrators review your answers. Avoid sharing sensitive personal details. Applications expire within 30 days."
        view = ApplicationLaunch(ctx, service)
        view.message = await ctx.send(embed=card("Staff applications", details), view=view, ephemeral=bool(ctx.interaction))

    @applications.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @app_commands.describe(form="Up to five questions with | between them, or off to close applications")
    async def configure(self, ctx, *, form: str):
        """Enter up to five questions separated by |, or enter off."""
        service = self.service()
        config = {"enabled": False} if form.strip().casefold() == "off" else {"enabled": True, "questions": form_questions(form)}
        guild = ctx.guild
        actor = await confirm_permission(guild, ctx.author.id, "administrator",
                                         BriefUsageError("Administrator is required to change the form."))
        await service.store.configure(guild.id, actor.id, "applications", config, lambda _: None)
        await ctx.send("Staff applications are open." if config["enabled"] else "Staff applications are closed.",
                       ephemeral=bool(ctx.interaction))

    @applications.command()
    @commands.guild_only()
    async def status(self, ctx):
        """See the status of your most recent application privately."""
        service = self.service()
        record = await service.store.read(lambda db: recent_for(db, ctx.guild.id, ctx.author.id))
        status = "You have no recent application here."
        if record:
            loaded = await service.store.read(lambda db: load_application(db, ctx.guild.id, record[0]))
            if loaded:
                status = f"Application #{record[0]} · {loaded[2].get('decision', 'pending').title()}"
        await private_reply(ctx, content=status)

    @applications.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(2, 10, commands.BucketType.member)
    async def inbox(self, ctx):
        """See the 15 most recent pending and decided applications privately."""
        service = self.service()
        rows = await service.store.records(ctx.guild.id, (PENDING, DECIDED), limit=15)
        await confirm_permission(ctx.guild, ctx.author.id, "administrator",
                                 BriefUsageError("Administrator is required to read applications."))
        lines = [f"**#{row['id']}** · {row['details'].get('decision', 'pending').title()} · <t:{row['created']}:R>" for row in rows]
        await private_reply(ctx, embed=card("Application history", "\n".join(lines) or "No recent applications."))

    @applications.command()
    @commands.guild_only()
    @commands.has_guild_permissions(administrator=True)
    @commands.cooldown(2, 10, commands.BucketType.member)
    @app_commands.describe(reference="The application's number")
    async def review(self, ctx, reference: int):
        """Open an application and its human review controls privately."""
        service = self.service()
        if not 0 < reference < 2**63:
            raise BriefUsageError("That isn't an application reference. `?applications inbox` lists them.")
        loaded = await service.store.read(lambda db: load_application(db, ctx.guild.id, reference))
        actor = await ctx.guild.fetch_member(ctx.author.id)
        if not loaded or not has_permission(actor, "administrator"):
            raise BriefUsageError("There's no application with that reference here.")
        applicant, kind, record = loaded
        embed = card(f"Application #{reference}", f"<@{applicant}> · {record.get('decision', 'pending').title()}")
        for question, answer in record["answers"]:
            field(embed, safe(question, 60), safe(answer, 900), inline=False)
        if record.get("note"):
            field(embed, "Private reviewer note", safe(record["note"], 700), inline=False)
        view = ReviewPanel(ctx, service, reference) if kind == PENDING and applicant != actor.id else None
        message = await private_reply(ctx, embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())
        if view:
            view.message = message

    @review.autocomplete("reference")
    async def suggest_applications(self, interaction, current):
        # Discord doesn't run the command's own checks for suggestions, and these name applicants.
        if interaction.guild is None or not has_permission(interaction.user, "administrator"):
            return []
        rows = await self.service().store.records(interaction.guild.id, (PENDING, DECIDED), limit=100)
        options = []
        for row in rows:
            member = interaction.guild.get_member(row["subject"])
            options.append((f"#{row['id']} · {row['details'].get('decision', 'pending').title()} · "
                            f"{member.display_name if member else 'left the server'}", row["id"]))
        return matching_choices(options, str(current))
