"""Temporary, in-memory access to fixed diagnostic expressions."""

import asyncio
import logging
import math
import time

import discord
from discord.ext import commands

AUDIT = logging.getLogger("actualic.diagnostics")
ACTIVATION_SECONDS = 300
OUTPUT_LIMIT = 200


def install_diagnostics(bot):
    active_until = 0.0
    cooldown = commands.Cooldown(3, 15)
    expressions = {
        "gateway.ready": lambda: bot.is_ready(),
        "gateway.latency_ms": lambda: (
            round(bot.latency * 1000) if math.isfinite(bot.latency) else "Unavailable"
        ),
        "servers.count": lambda: len(bot.guilds),
        "maintenance.enabled": lambda: bool(bot.feature_state.data.get("maintenance")),
    }

    async def authorized(ctx):
        if (
            ctx.guild is None
            and isinstance(ctx.channel, discord.DMChannel)
            and await bot.is_owner(ctx.author)
        ):
            return True
        AUDIT.warning("Diagnostic access denied")
        return False

    @bot.command(name="eval", aliases=("diagnostics",), hidden=True, rest_is_raw=True)
    @commands.check(authorized)
    async def diagnostic(ctx, *, expression: str = ""):
        nonlocal active_until
        query = expression.strip()
        if query == "off":
            active_until = 0.0
            AUDIT.info("Diagnostics disabled")
            await ctx.send("Diagnostics disabled.")
            return
        if cooldown.update_rate_limit():
            AUDIT.warning("Diagnostic rate limited")
            await ctx.send("Wait a few seconds before trying again.")
            return
        if query == "enable":
            active_until = time.monotonic() + ACTIVATION_SECONDS
            AUDIT.info("Diagnostics enabled")
            await ctx.send("Diagnostics enabled in owner DMs for 5 minutes.")
            return
        prefix = ctx.clean_prefix
        if query in ("", "status"):
            state = "enabled" if time.monotonic() < active_until else "disabled"
            await ctx.send(
                f"Diagnostics are {state}. Use `{prefix}eval enable` or `{prefix}eval off`. "
                "Expressions: " + ", ".join(f"`{name}`" for name in expressions)
            )
            return
        if time.monotonic() >= active_until:
            AUDIT.warning("Diagnostic expression blocked")
            await ctx.send(
                f"Diagnostics are disabled. Use `{prefix}eval enable` to activate."
            )
            return
        reader = expressions.get(query) if len(query) <= 64 else None
        if reader is None:
            AUDIT.warning("Diagnostic expression rejected")
            await ctx.send(
                f"That isn't one of the checks. Use `{prefix}eval status` to see the allowed expressions."
            )
            return
        deadline = active_until
        try:
            value = await asyncio.wait_for(asyncio.to_thread(reader), timeout=1)
        except TimeoutError:
            AUDIT.warning("Diagnostic expression timed out")
            await ctx.send("The diagnostic timed out.")
            return
        if deadline != active_until or time.monotonic() >= active_until:
            return
        AUDIT.info("Diagnostic expression completed")
        await ctx.send(f"`{query}` → {str(value)[:OUTPUT_LIMIT]}")

    @diagnostic.error
    async def diagnostic_error(ctx, error):
        # Keep this hidden for unauthorized callers and omit raw input from logs.
        if not isinstance(error, commands.CheckFailure):
            AUDIT.error("Diagnostic command failed")
            await ctx.send("The diagnostic could not complete.")
