import asyncio
import re
from types import SimpleNamespace

import discord
from discord.ext import commands

from community.settings import (
    COMMON_TITLES, MOD_RECEIPTS, PLACEHOLDERS, owner, receipt_fields, render, render_mention, single_emoji, validate,
)
from core import theme
from core.command_ui import OwnedView, UsageError, card, clipped, field, no_pings, with_names

ACTIONS = {"purge": "Deleted 12 messages.", "lock": "This channel is locked.", "unlock": "This channel is unlocked."}
EDITABLE = MOD_RECEIPTS | COMMON_TITLES.keys() | ACTIONS.keys()
STYLES = ("text", "embed", "title", "footer", "image", "colour", "fields", "emoji", "reaction", "dm", "reset")
LABELS = {"ban": "Banned", "kick": "Kicked", "warn": "Warned", "mute": "Timed out", "unmute": "Timeout removed",
          "unban": "Unbanned", "mw": "Warned and timed out"}


def saved(service, guild_id, name):
    if service is None or guild_id is None or not service.enabled(guild_id, "responses"):
        return {}
    found = service.config(guild_id).get("responses", {}).get(name, {})
    return found if isinstance(found, dict) else {}


def values_of(embed, name, channel):
    fields = {item.name: item.value for item in embed.fields}
    target = fields.get("Member ID", "")
    number = re.sub(r"\D", "", target)
    return dict(command=name, result=embed.description or "", target=target, reason=fields.get("Reason", ""),
                duration=fields.get("Duration", ""), case=fields.get("Case", ""), member=f"<@{number}>" if number else "",
                channel=getattr(channel, "mention", "") or "")


def reword(cfg, embed, member, name, channel, *, receipt=False):
    context = values_of(embed, name, channel)

    def words(text, limit):
        return with_names(member.guild, render(text, member, **context))[:limit]

    if receipt and "fields" in cfg:
        original = {item.name: item for item in embed.fields}
        embed.clear_fields()
        for label in cfg["fields"]:
            if label in original:
                embed.add_field(name=label, value=original[label].value, inline=original[label].inline)
    if "title" in cfg:
        embed.title = words(cfg["title"], 256)
    if "colour" in cfg:
        embed.colour = cfg["colour"]
    if "footer" in cfg:
        embed.set_footer(text=words(cfg["footer"], 300))
    if "image" in cfg:
        embed.set_image(url=cfg["image"])
    reaction = cfg.get("reaction")
    if "text" not in cfg:
        return None, embed, reaction
    if cfg["style"] == "emoji":
        return cfg["text"], None, None
    message = render(cfg["text"], member, **context)
    if cfg["style"] == "embed":
        embed.description = message
        return None, embed, reaction
    if receipt:
        details = "\n".join(f"**{item.name}:** {item.value}" for item in embed.fields)
        message = message[:max(0, 1999 - len(details))] + "\n" + details[:1999]
    return message, None, reaction


def direct_message(cfg, embed, member, guild, *, action, reason, duration, moderator):
    text = cfg.get("dm")
    if not text:
        return embed
    known = SimpleNamespace(display_name=getattr(member, "display_name", None) or getattr(member, "name", "you"),
                            mention=getattr(member, "mention", ""), guild=guild)
    message = no_pings(render(text, known, reason=reason or "No reason provided.", duration=duration or "",
                              member=known.mention, moderator=getattr(moderator, "display_name", "A moderator"), command=action.lower()))
    embed.description = clipped("\n\n".join(part for part in (embed.description, message) if part), 4000)
    unused = {label for label in ("Reason", "Duration") if "{" + label.lower() + "}" not in text}
    kept = [item for item in embed.fields if item.name in unused]
    embed.clear_fields()
    for item in kept:
        embed.add_field(name=item.name, value=item.value, inline=False)
    return embed


def sample(name, member, channel):
    if name in MOD_RECEIPTS:
        from moderation.moderation_notices import receipt

        return receipt(SimpleNamespace(author=member), member, LABELS[name], "An example reason.", "Delivered", case_id=12,
                       duration="1 hour" if name in {"mute", "mw"} else None), True
    if name in ACTIONS:
        return card(None, f"✅ {ACTIONS[name]}", colour=theme.SUCCESS), False
    return card(COMMON_TITLES[name], "What the command found goes here.", colour=theme.INFORMATION), False


def preview(service, name, member, channel):
    embed, receipt = sample(name, member, channel)
    cfg = service.config(member.guild.id).get("responses", {}).get(name, {})
    content, embed, reaction = reword(cfg, embed, member, name, channel, receipt=receipt) if cfg else (None, embed, None)
    if receipt and not cfg:
        embed.clear_fields()
        embed.title = None
    note = f"-# Then it reacts with {reaction}." if reaction else None
    return {"content": "\n".join(part for part in (content, note) if part) or None, "embed": embed}


def preview_dm(service, name, member, channel):
    from moderation.moderation_notices import dm_embed

    cfg = service.config(member.guild.id).get("responses", {}).get(name, {})
    if cfg.get("dm") == "":
        return {"content": "Members don't get a DM for this in your server.", "embed": None}
    duration = "1 hour" if name in {"mute", "mw"} else None
    ctx = SimpleNamespace(guild=member.guild, author=member)
    embed = direct_message(cfg, dm_embed(ctx, LABELS[name], "An example reason.", duration=duration, hint=not cfg.get("dm")), member, member.guild,
                           action=LABELS[name], reason="An example reason.", duration=duration, moderator=member)
    return {"content": None, "embed": embed}


class PreviewView(OwnedView):
    def __init__(self, ctx, builders):
        super().__init__(ctx)
        for label, build in builders.items():
            button = discord.ui.Button(label=label, emoji="👀", style=discord.ButtonStyle.secondary)
            button.callback = self.showing(build)
            self.add_item(button)

    def showing(self, build):
        async def callback(interaction):
            shown = {key: value for key, value in build(interaction.user, interaction.channel).items() if value is not None}
            await interaction.response.send_message(ephemeral=True, allowed_mentions=discord.AllowedMentions.none(), **shown)
        return callback


def response_view(ctx, service, name):
    builders = {"Preview": lambda member, channel: preview(service, name, member, channel)}
    if name in MOD_RECEIPTS:
        builders["Preview the DM"] = lambda member, channel: preview_dm(service, name, member, channel)
    return PreviewView(ctx, builders)


def setting_for(command, style, value):
    value = value.strip()
    if style == "fields":
        if command not in MOD_RECEIPTS:
            raise UsageError("`fields` only works for moderation commands, such as ban or mute.")
        return {"fields": receipt_fields(value)}
    if style == "dm":
        if command not in MOD_RECEIPTS:
            raise UsageError("`dm` only works for moderation commands, such as ban or mute.")
        return {"dm": "" if value.casefold() == "off" else validate(value)}
    if style in ("emoji", "reaction"):
        if not single_emoji(value):
            raise UsageError("Choose one emoji.")
        return {"style": "emoji", "text": value} if style == "emoji" else {"reaction": value}
    if style in ("title", "footer"):
        return {style: validate(value)[:256]}
    if style == "image":
        from dashboard.studio import picture_link

        return {"image": picture_link(value)}
    if style == "colour":
        if not re.fullmatch("#?[0-9a-fA-F]{6}", value):
            raise UsageError("Use a colour code such as `#5865F2`.")
        return {"colour": int(value.lstrip("#"), 16)}
    return {"style": style, "text": validate(value)}


def overview(prefix):
    embed = card("💬 Your own wording", f"Change what Actualic says when it does something.\n\n`{prefix}response ban embed {{member}} is gone. {{reason}}`\n"
                 f"`{prefix}response ban dm You were banned from {{server}} for {{reason}}`")
    field(embed, "Commands", " ".join(f"`{name}`" for name in sorted(MOD_RECEIPTS | ACTIONS.keys())), inline=False)
    field(embed, "Also", " ".join(f"`{name}`" for name in sorted(COMMON_TITLES)), inline=False)
    field(embed, "What you can change", " ".join(f"`{style}`" for style in STYLES), inline=False)
    field(embed, "Filled in for you", " ".join(f"`{{{name}}}`" for name in PLACEHOLDERS), inline=False)
    return embed


def current(service, guild_id, name, prefix):
    cfg = service.config(guild_id).get("responses", {}).get(name, {})
    lines = []
    for key, value in cfg.items():
        if key == "style":
            continue
        shown = "off" if key == "dm" and value == "" else f"#{value:06X}" if key == "colour" else ", ".join(value) or "none" if key == "fields" else value
        lines.append(f"**{key.title() if key != 'dm' else 'DM'}** {clipped(shown, 200)}")
    embed = card(f"💬 {prefix}{name}", "\n".join(lines) or "It uses Actualic's own wording.")
    if cfg:
        embed.set_footer(text=f"{prefix}response {name} reset puts it back")
    return embed


def install(bot, root):
    service = bot.community

    @bot.command(
        help="Server owner: .response COMMAND text|embed|title|footer|image|colour|reaction|emoji VALUE. For moderation commands, dm changes what "
             "the member is sent, and fields takes all, none or a comma-separated list. .response COMMAND reset puts it back. "
             "Use {user}, {server}, {channel}, {member_count} and {date}."
    )
    @commands.guild_only()
    @commands.check(owner)
    async def response(ctx, command: str = "", style: str = "", *, value: str = ""):
        command, style, prefix = command.casefold(), style.casefold(), getattr(ctx, "clean_prefix", ".")
        if not command:
            await ctx.send(embed=overview(prefix))
            return
        if command not in EDITABLE:
            raise UsageError("You can change the reply for these commands: " + ", ".join(sorted(EDITABLE)))
        if not style:
            view = response_view(ctx, service, command)
            view.message = await ctx.send(embed=current(service, ctx.guild.id, command, prefix), view=view)
            return
        if style not in STYLES or not (value.strip() or style == "reset"):
            raise UsageError("Choose embed, text, title, footer, image, fields, colour, emoji, reaction, dm or reset, then what it should be.")
        setting = None if style == "reset" else setting_for(command, style, value)

        def update(saved):
            saved = saved or {}
            responses = saved.setdefault("responses", {})
            if setting is None:
                responses.pop(command, None)
            else:
                responses.setdefault(command, {}).update(setting)
            return saved

        await asyncio.to_thread(service.state.mutate, ctx.guild.id, update)
        text = f"✅ `{prefix}{command}` is back to Actualic's own wording." if setting is None else f"✅ Saved for `{prefix}{command}`."
        if setting is not None and not service.enabled(ctx.guild.id, "responses"):
            text += f"\n-# Custom replies are off. Turn them on with `{prefix}modules responses on`."
        view = response_view(ctx, service, command)
        view.message = await ctx.send(embed=card(None, text, colour=theme.SUCCESS), view=view)


def greeting_preview(service, event):
    def build(member, channel):
        cfg = service.config(member.guild.id).get(event) or {}
        return service.greeting_payload(cfg, member, event)
    return build


def level_preview(service):
    def build(member, channel):
        text = service.config(member.guild.id).get("level_message", "{user} reached level {level}!")
        return {"content": render_mention(text, member, level=5, channel=getattr(channel, "mention", ""))}
    return build
