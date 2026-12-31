import discord
from discord.ext import commands

from core import application_emojis as icons, theme
from core.command_input import MemberOrRoleReference, require_server_owner
from core.command_ui import card
from security.permission_doctor import LABELS, POWERFUL, granted
from security.protection_rules import exemption_command
from security.security_setup import StaffView, show_security

PAGE = 20


class TrustBots(StaffView):
    def __init__(self, ctx, service):
        super().__init__(ctx)
        self.service, self.page, self.note = service, 0, ""
        self.rebuild()

    def bots(self):
        guild = self.ctx.guild
        return sorted((member for member in guild.members if member.bot and member.id != guild.me.id),
                      key=lambda bot: (-len(self.powers(bot)), bot.name.casefold()))

    @staticmethod
    def powers(bot):
        rights = bot.guild_permissions
        return ["administrator"] if rights.administrator else granted(rights, POWERFUL)

    def shown(self):
        return self.bots()[self.page * PAGE:(self.page + 1) * PAGE]

    def rebuild(self):
        self.clear_items()
        bots, trusted = self.bots(), self.service.exemption_ids(self.ctx.guild.id, "users")
        last = max(0, (len(bots) - 1) // PAGE)
        self.page = min(self.page, last)
        found = self.shown()
        if not found:
            return
        menu = discord.ui.Select(placeholder="Choose the bots you trust", min_values=0, max_values=len(found), options=[
            discord.SelectOption(label=bot.display_name[:100], value=str(bot.id), default=bot.id in trusted) for bot in found])
        offered = {bot.id for bot in found}

        async def chosen(interaction):
            await self.save(interaction, offered, {int(value) for value in menu.values})

        menu.callback = chosen
        self.add_item(menu)
        for label, step, off in (("Back", -1, self.page == 0), ("Next", 1, self.page == last)) if last else ():
            button = discord.ui.Button(label=label, disabled=off)

            async def turn(interaction, step=step):
                self.page, self.note = max(0, self.page + step), ""
                self.rebuild()
                await interaction.response.edit_message(embed=self.embed(), view=self)

            button.callback = turn
            self.add_item(button)

    async def save(self, interaction, offered, picked):
        await interaction.response.defer()
        guild, trusted = self.ctx.guild, self.service.exemption_ids(self.ctx.guild.id, "users")
        added = removed = 0
        for bot in [guild.get_member(number) for number in offered]:
            if bot is None or (bot.id in picked) == (bot.id in trusted):
                continue
            await self.service.change_exemption(guild, interaction.user, "add" if bot.id in picked else "remove", bot)
            added, removed = added + (bot.id in picked), removed + (bot.id not in picked)
        changed = [text for count, text in ((added, f"trusted {added}"), (removed, f"stopped trusting {removed}")) if count]
        self.note = f"Saved: {' and '.join(changed)}." if changed else "Nothing changed."
        self.rebuild()
        await interaction.edit_original_response(embed=self.embed(), view=self)

    def embed(self):
        guild, bots = self.ctx.guild, self.bots()
        if not bots:
            return card("Trusted bots", "There are no other bots in this server.")
        trusted, rows = self.service.exemption_ids(guild.id, "users"), []
        for bot in self.shown():
            powers = self.powers(bot)
            can = ", ".join(LABELS.get(name, name.replace("_", " ").title()) for name in powers[:3]) + (
                f" and {len(powers) - 3} more" if len(powers) > 3 else "")
            role = bot.id not in trusted and self.service.exempt(guild, bot.id, bot)
            rows.append(f"{'✅' if bot.id in trusted or role else '▫️'} {bot.mention}" + (f" · {can}" if can else "")
                        + (" · trusted through a role" if role else ""))
        embed = card(icons.prefix("mod_lock", "Trusted bots"), "\n".join(rows), colour=theme.PRIMARY)
        embed.add_field(name="What trusting does", value="Anti-nuke and spam checks ignore that bot completely, so only pick ones you "
                                                          "rely on. Bots you don't pick can be quarantined.", inline=False)
        pages = (len(bots) - 1) // PAGE + 1
        note = " · ".join(filter(None, (self.note, f"Page {self.page + 1} of {pages}" if pages > 1 else "")))
        if note:
            embed.set_footer(text=note)
        return embed


@commands.command(name="trustbots", aliases=["trustedbots"], help="Server owner: pick which bots anti-nuke leaves alone.")
@commands.guild_only()
async def trust_bots(ctx):
    require_server_owner(ctx.guild, ctx.author)
    view = TrustBots(ctx, ctx.bot.protection)
    view.message = await ctx.send(embed=view.embed(), view=view, allowed_mentions=discord.AllowedMentions.none())


@commands.command(name="wl", help="Manage the whitelist (add/remove users or roles).")
@commands.has_permissions(administrator=True)
async def whitelist(ctx, action: str, target: MemberOrRoleReference):
    await exemption_command(ctx, ctx.bot.protection, action, target)


@commands.command(name="setup-antinuke", help="Setup anti-nuke settings for your server.")
@commands.has_permissions(administrator=True)
async def setup_antinuke(ctx):
    await show_security(ctx, ctx.bot.protection, "antinuke")


@commands.command(name="antinuke-status", help="Show the anti-nuke status.")
@commands.has_permissions(administrator=True)
async def antinuke_status(ctx):
    await show_security(ctx, ctx.bot.protection, "antinuke")


@commands.command(name="setguild-antinuke", help="Setup anti-nuke for your server.")
@commands.has_permissions(administrator=True)
async def setup_guild_antinuke(ctx):
    await setup_antinuke.callback(ctx)


def install(bot):
    for command in (trust_bots, whitelist, setup_antinuke, antinuke_status, setup_guild_antinuke):
        bot.add_command(command)
