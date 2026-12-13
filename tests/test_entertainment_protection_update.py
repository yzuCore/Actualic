from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import discord

from core.command_ui import UsageError
from moderation.authorization import check_protected_member
from security.security_features import gained_permissions
from utilities.community_commands import CommunityCommands
from utilities.offline_games import Game, round_question


class EntertainmentTests(unittest.IsolatedAsyncioTestCase):
    async def test_wiki_success_and_direct_link_fallback(self):
        ctx = NS(send=AsyncMock(), command=None)
        cog = CommunityCommands()
        for data, suffix in [({"query": {"random": [{"id": 7, "title": "Example"}]}}, "?curid=7"),
                             ({"error":{"code":"ratelimited"}}, "/wiki/Special:Random")]:
            with patch("utilities.community_commands.public_json", AsyncMock(return_value=data)):
                await cog.randomwiki.callback(cog, ctx)
            link = ctx.send.call_args.kwargs["view"].children[0].url
            self.assertEqual(link, "https://en.wikipedia.org/" + suffix.lstrip("/"))

    async def test_hangman_stale_selection_cannot_change_round(self):
        player = NS(id=1, display_name="Test")
        game = Game("hangman", [player])
        stale = game.generation
        game.reset()
        interaction = NS(user=player, response=NS(defer=AsyncMock()), followup=NS(send=AsyncMock()))
        await game.choose(interaction, "e", stale)
        self.assertFalse(game.guesses)
        interaction.followup.send.assert_awaited_once()
        game.stop()

    async def test_memory_pair_and_old_controls(self):
        player = NS(id=1)
        game = Game("memory", [player])
        first, second = next((0, i) for i, letter in enumerate(game.memory) if i and game.memory[0] == letter)
        interaction = NS(user=player, response=NS(defer=AsyncMock()),
                         edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        previous = game.generation
        await game.choose(interaction, first, previous)
        await game.choose(interaction, second, previous)
        self.assertEqual(game.picked, [first])
        await game.choose(interaction, second, game.generation)
        self.assertEqual(game.found, {first, second})
        self.assertEqual(game.turns, 1)
        game.stop()

    def test_scramble_has_one_reconstructable_choice(self):
        for _ in range(25):
            prompt, choices, answer, _ = round_question("scramble")
            mixed = prompt.split("**")[1].casefold()
            self.assertNotEqual(mixed, choices[answer].casefold())
            self.assertEqual([i for i, choice in enumerate(choices) if sorted(choice.casefold()) == sorted(mixed)], [answer])


class ProtectionTests(unittest.TestCase):
    def test_protected_member_policy_does_not_grant_permissions(self):
        protection = NS(config=lambda _: {"protected_members": [9]})
        ctx = NS(bot=NS(protection=protection), guild=NS(id=3, owner_id=1), author=NS(id=2))
        with self.assertRaises(UsageError):
            check_protected_member(ctx, 9)
        check_protected_member(ctx, 10)
        ctx.author = NS(id=1)
        check_protected_member(ctx, 9)

    def test_escalation_only_includes_new_sensitive_flags(self):
        entry = NS(action=discord.AuditLogAction.role_update,
                   before=NS(permissions=discord.Permissions(manage_channels=True)),
                   after=NS(permissions=discord.Permissions(manage_channels=True, manage_roles=True, send_messages=True)))
        self.assertEqual(gained_permissions(entry), ["manage roles"])
