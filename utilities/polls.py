"""Polls: the buttons, the votes and the results card."""

import asyncio
import time

import discord

from core import theme
from core.command_ui import card, safe


class PollView(discord.ui.View):
    def __init__(self, ctx, question, options, *, duration=600, record=None):
        super().__init__(timeout=None)
        self.ctx, self.question, self.options = ctx, question, options
        self.record = record
        self.votes = dict((record or {}).get("votes", {}))
        self.message = None
        self.closed = False
        self.guard = asyncio.Lock()
        self.deadline = (record or {}).get("deadline", int(time.time()) + duration)
        for index in range(len(options)):
            button = discord.ui.Button(
                label=str(index + 1), style=discord.ButtonStyle.primary,
                custom_id=f"actualic:poll:vote:{index}",
            )

            async def vote(interaction, choice=index):
                if interaction.user.bot:
                    await interaction.response.send_message("Bots cannot vote.", ephemeral=True)
                    return
                async with self.guard:
                    if self.closed or time.time() >= self.deadline:
                        await interaction.response.send_message("This poll has closed.", ephemeral=True)
                        return
                    voter = str(interaction.user.id) if self.record is not None else interaction.user.id
                    if voter not in self.votes and len(self.votes) >= 5000:
                        await interaction.response.send_message("This poll has reached 5,000 voters.", ephemeral=True)
                        return
                    if self.record is not None:
                        await interaction.response.defer()
                    votes = dict(self.votes)
                    votes[voter] = choice
                    await self.persist(votes=votes)
                    self.votes = votes
                    if self.record is not None:
                        await interaction.edit_original_response(embed=self.embed(), view=self)
                    else:
                        await interaction.response.edit_message(embed=self.embed(), view=self)

            button.callback = vote
            self.add_item(button)
        close = discord.ui.Button(
            label="Close poll", style=discord.ButtonStyle.secondary,
            custom_id="actualic:poll:close",
        )
        close.callback = self.close_poll
        self.add_item(close)

    async def persist(self, *, votes):
        if self.record is None:
            return
        updated = dict(self.record, votes=votes)
        await asyncio.to_thread(self.ctx.poll_state.put, self.record["message"], updated)
        self.record = updated

    def embed(self):
        voters = len(self.votes)
        end = "Voting closed" if self.closed else f"Closes <t:{self.deadline}:R>"
        lines = [f"-# {end} · {voters:,} voter{'s' if voters != 1 else ''}"]
        for i, option in enumerate(self.options):
            count = sum(v == i for v in self.votes.values())
            fraction = count / voters if voters else 0
            filled = round(fraction * 8)
            bar = "▰" * filled + "▱" * (8 - filled)
            lines.append(f"`{i+1}` **{safe(option, 150)}**\n`{bar}`  {count:,} · {fraction:.0%}")
        return card(safe(self.question, 256), "\n\n".join(lines),
                    colour=theme.NEUTRAL if self.closed else theme.COMMUNITY)

    def disable(self):
        self.closed = True
        for child in self.children:
            child.disabled = True

    async def close_poll(self, interaction):
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("Only the poll creator can close it.", ephemeral=True)
            return
        async with self.guard:
            if self.record is not None:
                await interaction.response.defer()
                if self.message is None:
                    self.message = interaction.message
                await self.finish()
            else:
                self.disable()
                await interaction.response.edit_message(embed=self.embed(), view=self)
                self.stop()

    async def finish(self):
        self.disable()
        if self.message is not None:
            try:
                await self.message.edit(embed=self.embed(), view=self)
            except discord.NotFound:
                pass
        if self.record is not None:
            await asyncio.to_thread(self.ctx.poll_state.remove, self.record["message"])
            self.ctx.poll_views.pop(self.record["message"], None)
        self.stop()

    async def on_timeout(self):
        async with self.guard:
            try:
                await self.finish()
            except discord.HTTPException:
                if self.record is None:
                    self.stop()
