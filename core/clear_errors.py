"""Replies for when a command goes wrong: what happened, what to do, and an example to copy."""

import re

import discord

from core import application_emojis as icons, theme
from core.command_examples import EXAMPLES
from core.command_ui import with_prefix

# What people call each option, where the name in the code isn't clear.
OPTION_NAMES = {
    "action": "action",
    "amount": "number of messages",
    "audit_entry": "audit log entry ID",
    "count": "number",
    "cooldown": "cooldown in seconds",
    "days": "number of days",
    "duration": "length of time",
    "enabled": "`on` or `off`",
    "giveaway": "giveaway's message ID",
    "guild_id": "server ID",
    "incident_id": "incident number",
    "items": "roles",
    "kind": "type",
    "lastfm_username": "Last.fm username",
    "member_id": "member",
    "min_days": "minimum account age in days",
    "mode": "`on` or `off`",
    "new_name": "new name",
    "old_channel_id": "old channel's ID",
    "old_id": "old ID",
    "operation": "reference",
    "options": "choices",
    "panel": "channel",
    "panel_id": "panel's message ID",
    "phrase": "word or phrase",
    "reference": "reference",
    "selected": "role",
    "state": "`on` or `off`",
    "target": "member or role",
    "text": "message",
    "user": "member",
    "user_id": "person's ID",
    "when": "date and time",
}
# "You didn't say who to mute" reads better than "You left out the member".
ACTS_ON_SOMEONE = {"ban", "kick", "mute", "unmute", "unban", "warn"}
# Errors that start like this are about what was typed, so an example helps.
ABOUT_TYPING = re.compile(
    r"(?:Add|Choose|Enter|Give(?! Actualic)|List|Name|Pick|Put|Say|Start with|Type|Use|Write|You left out|You didn't say|I couldn't find|"
    r"That isn't|There was more|Something in that)\b"
)


def plain_reason(error, otherwise="One part of that isn't in the form Actualic expects. Compare it with the example."):
    """The message we wrote for this error, or a general one if the text is Python's own."""
    text = str(error)
    if not text or re.match(r"invalid literal|could not convert|not enough values|too many values|unsupported|'", text):
        return otherwise
    return text


def missing_option(command, name):
    root = getattr(command, "name", "")
    if root in ACTS_ON_SOMEONE and name in {"member", "user", "user_id"}:
        return f"You didn't say who to {root}."
    label = OPTION_NAMES.get(name, str(name).replace("_", " "))
    return f"You left out the **{label}**." if not label.startswith("`") else f"You left out {label}."


def example_for(command, prefix):
    name = getattr(command, "qualified_name", None)
    return f"{prefix}{EXAMPLES[name]}" if name in EXAMPLES else None


def problem_embed(title, message, *, command=None, prefix="?", example=None):
    """example: True adds one, False leaves it out, None adds it when the message is about what was typed."""
    prefix = prefix if isinstance(prefix, str) and prefix else "?"
    message = with_prefix(prefix, message)
    if example is None:
        example = bool(ABOUT_TYPING.match(message)) or "retry this command" in message
    sample = example_for(command, prefix) if example else None
    if sample and sample not in message:
        message += f"\n\n**For example**\n`{sample}`\n-# See everything it can do with `{prefix}help {command.qualified_name}`."
    return discord.Embed(
        title=icons.prefix("mod_warn", title, limit=256), description=message[:4096], colour=theme.WARNING,
    )
