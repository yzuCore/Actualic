"""The message with the Verify button: what it says, how staff change it, and where it's posted."""

import re
from urllib.parse import urlsplit

import discord

from core import application_emojis as icons, theme
from core.command_ui import OwnedView, UsageError, card

VERIFY_BUTTON = "actualic:verify"
LIMITS = {"title": 100, "text": 1500, "colour": 7, "image": 400, "button": 40}
DEFAULTS = {
    "title": "Verify to join in",
    "text": "Press the button for your own private link. You'll pass a quick check and sign in with Discord, "
            "so {server} knows you're a real person.\n"
            "-# Actualic never sees your password. It doesn't store your IP address or track your device.",
    "colour": f"#{theme.SUCCESS:06X}",
    "image": "",
    "button": "Verify",
}
# Where members are only checked by account age, the website isn't mentioned.
AGE_TEXT = ("Press the button to join in. {server} checks how old your Discord account is, then opens its channels.\n"
            "-# Actualic only looks at the date your account was made.")
PICTURE_HOSTS = {"cdn.discordapp.com", "media.discordapp.net"}


def clean(value):
    """The parts of the message a server has changed. Anything left as it was isn't stored."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - set(LIMITS):
        raise ValueError("You can change the title, text, colour, picture and button.")
    out = {}
    for name, limit in LIMITS.items():
        item = value.get(name) or ""
        if not isinstance(item, str) or len(item) > limit:
            raise ValueError(f"Keep the {'picture link' if name == 'image' else name} to {limit:,} characters.")
        item = item.strip()
        if name == "colour" and item:
            if not re.fullmatch(r"#?[0-9a-fA-F]{6}", item):
                raise ValueError("Use a colour code such as `#57F287`.")
            item = "#" + item.lstrip("#").upper()
        if name == "image" and item:
            try:
                link = urlsplit(item)
                good = link.scheme == "https" and link.hostname in PICTURE_HOSTS and not link.username and " " not in item
            except ValueError:
                good = False
            if not good:
                raise ValueError("Use a picture that's on Discord: post it in a channel, right-click it and choose Copy Link.")
        if item and item != DEFAULTS[name] and not (name == "text" and item == AGE_TEXT):
            out[name] = item
    return out or None


def wording(settings):
    """What the message says now: the server's own words over Actualic's."""
    from security.web_verification import uses_website

    return {**DEFAULTS, **({} if uses_website(settings) else {"text": AGE_TEXT}), **(settings.get("panel") or {})}


def message(guild, settings):
    """The embed and its button, ready to send. The button keeps working after a restart."""
    words = wording(settings)
    embed = card(words["title"].replace("{server}", guild.name), words["text"].replace("{server}", guild.name),
                 colour=int(words["colour"].lstrip("#"), 16))
    if words["image"]:
        embed.set_image(url=words["image"])
    if icon := getattr(guild, "icon", None):
        embed.set_thumbnail(url=icon.url)
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=words["button"], style=discord.ButtonStyle.success,
                                    emoji=icons.icon("reply_success"), custom_id=VERIFY_BUTTON))
    return embed, view


class EditMessage(discord.ui.Modal, title="Change the verify message"):
    def __init__(self, editor):
        super().__init__(timeout=600)
        self.editor = editor
        words = wording(editor.settings())
        self.inputs = {}
        for name, label, hint in (
            ("title", "Title", None),
            ("text", "Message", "{server} becomes your server's name."),
            ("colour", "Colour", "A colour code such as #57F287."),
            ("image", "Picture", "Optional. A link to a picture that's on Discord."),
            ("button", "Button", None),
        ):
            self.inputs[name] = discord.ui.TextInput(
                default=words[name], required=False, max_length=LIMITS[name],
                style=discord.TextStyle.paragraph if name == "text" else discord.TextStyle.short)
            self.add_item(discord.ui.Label(text=label, description=hint, component=self.inputs[name]))

    async def on_submit(self, interaction):
        await self.editor.save(interaction, {name: item.value for name, item in self.inputs.items()})


class MessageEditor(OwnedView):
    """A live preview with buttons to change the message, put it back or post it."""

    def __init__(self, ctx, cog):
        super().__init__(ctx)
        self.cog = cog

    def settings(self):
        return self.cog.settings(self.ctx.guild)

    def preview(self):
        embed, posted = message(self.ctx.guild, self.settings())
        self.sample.label, self.sample.emoji = posted.children[0].label, posted.children[0].emoji
        self.original.disabled = not self.settings().get("panel")
        return embed

    async def staff(self, interaction):
        member = await self.ctx.guild.fetch_member(interaction.user.id)
        self.cog.require_staff(self.ctx.guild, member)
        return member

    async def save(self, interaction, words):
        await interaction.response.defer()
        try:
            member = await self.staff(interaction)
            await self.cog.ops_cog.ops.configure(self.ctx.guild, member, "verification", {"panel": words})
            note = await self.cog.refresh_message(self.ctx.guild)
        except (UsageError, ValueError) as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.edit_original_response(content=note, embed=self.preview(), view=self)

    @discord.ui.button(label="Verify", style=discord.ButtonStyle.success, disabled=True)
    async def sample(self, interaction, button):
        pass

    @discord.ui.button(label="Change it", style=discord.ButtonStyle.primary)
    async def change(self, interaction, button):
        await interaction.response.send_modal(EditMessage(self))

    @discord.ui.button(label="Use the original", style=discord.ButtonStyle.secondary)
    async def original(self, interaction, button):
        await self.save(interaction, None)

    @discord.ui.select(cls=discord.ui.ChannelSelect, placeholder="Post it in a channel new members can see",
                       channel_types=[discord.ChannelType.text])
    async def post(self, interaction, select):
        await interaction.response.defer()
        try:
            member = await self.staff(interaction)
            channel = self.ctx.guild.get_channel(select.values[0].id)
            if channel is None:
                raise UsageError("That channel was deleted, or Actualic can't see it.")
            note = await self.cog.publish(self.ctx.guild, member, channel)
        except UsageError as error:
            await interaction.followup.send(str(error), ephemeral=True)
            return
        await interaction.edit_original_response(content=note, embed=self.preview(), view=self)
