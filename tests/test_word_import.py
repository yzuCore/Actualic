"""Importing and exporting blocked word lists."""
from copy import deepcopy
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from types import SimpleNamespace as NS

import discord

from core.command_ui import UsageError
from security.badwords import FilterPanel, normalise
from security.word_import import ImportWords, apply_words, parse_words, word_file
import unittest


class WordImportTests(IsolatedAsyncioTestCase):
    def test_preview_and_atomic_apply(self):
        result = parse_words(
            "priority: cool / normal: hello\nNORMAL: Hello / invalid", normalise
        )
        self.assertEqual(result.words, {"normal": ["hello"], "priority": ["cool"]})
        self.assertEqual(result.duplicates, 1)
        self.assertEqual(len(result.invalid), 1)
        cfg = {"normal": {"words": ["nice"], "roles": [42]}, "priority": {"words": []}}
        expected = {"normal": ["nice"], "priority": []}
        with self.assertRaises(UsageError):
            apply_words(deepcopy(cfg), result, expected, replace=True)
        self.assertEqual(apply_words(cfg, result, expected, replace=False), (2, 1))
        self.assertEqual(cfg["normal"]["roles"], [42])
        with self.assertRaises(UsageError):
            apply_words(cfg, result, expected, replace=False)

    def test_exported_words_import_back_unchanged(self):
        file = word_file(
            {"normal": {"words": ["yes/no"]}, "priority": {"words": ["cool"]}}
        )
        self.addCleanup(file.close)
        self.assertEqual(
            parse_words(file.fp.read().decode(), normalise).words,
            {"normal": ["yes/no"], "priority": ["cool"]},
        )

    async def test_panel_requires_guild_and_current_owner(self):
        member = NS(id=7, guild_permissions=discord.Permissions(administrator=True))
        guild = NS(id=9, owner_id=7, fetch_member=AsyncMock(return_value=member))
        bot = NS(get_guild=lambda _: guild, feature_state=NS(data={}))
        panel = FilterPanel(
            NS(guild=guild, author=NS(id=7), clean_prefix="?"),
            NS(bot=bot, config=lambda _: {}),
            overview=True,
        )
        self.assertEqual(len(panel.children), 4)
        self.assertEqual(len(ImportWords(panel).children), 2)
        for guild_id in (None, 10):
            with self.assertRaises(UsageError):
                await panel.authorise(NS(guild_id=guild_id, user=NS(id=7)))
        self.assertIs(await panel.authorise(NS(guild_id=9, user=NS(id=7))), guild)
        guild.owner_id = 8
        with self.assertRaisesRegex(UsageError, "server owner"):
            await panel.authorise(NS(guild_id=9, user=NS(id=7)))


class ImportFormTimeoutTests(IsolatedAsyncioTestCase):
    async def test_the_upload_form_waits_long_enough_to_choose_a_file(self):
        from security.word_import import ImportWords

        self.assertGreaterEqual(ImportWords(panel=None).timeout, 600)


class WordFileFormatTests(unittest.IsolatedAsyncioTestCase):
    def test_escape_round_trip_and_legacy_continuation(self):
        slash = chr(92)
        phrases = ["a/b", slash + "/", "abc" + slash, "a" + slash * 2 + "b"]
        file = word_file({"normal": {"words": phrases}})
        self.addCleanup(file.close)
        result = parse_words(file.fp.read().decode(), normalise)
        self.assertEqual(result.words["normal"], phrases)
        result = parse_words("normal: hello" + slash + "\npriority: cool", normalise)
        self.assertEqual(result.words, {"normal": ["hello"], "priority": ["cool"]})
