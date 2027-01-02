import base64
import binascii
import copy
import hashlib
import hmac
import logging
from collections import deque
from contextvars import ContextVar

import discord

PURPOSE = b"guise-command-v1"
AGE = 300
log = logging.getLogger(__name__)
current = ContextVar("signed_command", default=None)
used = deque(maxlen=500)


class Signed:
    def __init__(self, bot_id):
        self.bot_id, self.open = bot_id, True


def proof(token, channel_id, content, seconds):
    key = hmac.new(token.encode(), PURPOSE, hashlib.sha256).digest()
    return hmac.new(key, f"{seconds}\n{channel_id}\n{content}".encode(), hashlib.sha256).digest()[:14]


def signed(bot, message):
    nonce, token = message.nonce, bot.http.token
    if bot.user is None or message.author.id != bot.user.id or message.webhook_id or not token:
        return False
    if not isinstance(nonce, str) or len(nonce) != 24 or nonce in used:
        return False
    try:
        mark = base64.b64decode(nonce, altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return False
    seconds = int.from_bytes(mark[:4])
    if abs(message.created_at.timestamp() - seconds) > AGE:
        return False
    if not hmac.compare_digest(mark[4:], proof(token, message.channel.id, message.content, seconds)):
        return False
    used.append(nonce)
    return True


def as_owner(user):
    now = current.get()
    return now is not None and now.open and getattr(user, "id", None) == now.bot_id


class Asker(discord.Member):
    __slots__ = ()

    @property
    def guild_permissions(self):
        return discord.Permissions.all() if as_owner(self) else super().guild_permissions


async def context(bot, message):
    from core.aliases import apply

    if isinstance(message.author, discord.Member):
        message = copy.copy(message)
        message.author = Asker._copy(message.author)
    ctx = await bot.get_context(message)
    prefixes = await bot.get_prefix(message)
    for prefix in [prefixes] if isinstance(prefixes, str) else prefixes:
        if ctx.view.skip_string(prefix):
            ctx.prefix, ctx.invoked_with = prefix, ctx.view.get_word()
            ctx.command = bot.all_commands.get(ctx.invoked_with)
            return apply(ctx)
    return ctx


async def run(bot, message):
    ctx = await context(bot, message)
    if not ctx.invoked_with:
        return
    now = Signed(bot.user.id)
    before = current.set(now)
    try:
        if ctx.command is not None:
            ctx.permissions = discord.Permissions.all()
            log.info("The owner ran a command as the bot: %s", ctx.command.qualified_name)
        await bot.invoke(ctx)
    finally:
        now.open = False
        vars(ctx).pop("permissions", None)
        current.reset(before)
