"""Embed previews: terminal rendering, Discord limit checks and module previews. No Discord connection."""

import io
import unittest
from argparse import Namespace
from unittest import mock

import discord

from management.embed_preview import problems, readable, render, summary


class LimitTests(unittest.TestCase):
    def test_a_normal_embed_has_no_problems(self):
        embed = discord.Embed(title="Hello", description="World").add_field(name="a", value="b")
        self.assertEqual(problems(embed), [])
        self.assertEqual(summary(embed), "12/6,000 characters · 1/25 fields")

    def test_each_limit_is_reported(self):
        embed = discord.Embed(title="t" * 257, description="d" * 4097)
        for n in range(26):
            embed.add_field(name=f"n{n}", value="v" * 100)
        embed.add_field(name="x" * 257, value="y" * 1025)
        embed.set_footer(text="f" * 2049)
        found = " | ".join(problems(embed))
        for expected in ("title is 257", "description is 4,097", "27 fields (limit 25)", "field name is 257",
                         "field value is 1,025", "footer is 2,049", "in all (limit 6,000)"):
            self.assertIn(expected, found)

    def test_empty_field_values_are_reported(self):
        embed = discord.Embed(title="x")
        embed._fields = [{"name": "Votes", "value": "", "inline": True}]
        self.assertEqual(problems(embed), ["field 1 has an empty name or value"])


class RenderTests(unittest.TestCase):
    def test_markup_reads_as_discord_shows_it(self):
        self.assertEqual(readable("<:starboard_star:123> <@45> <@&6> <#7> <t:0:D>"),
                         ":starboard_star: @member @role #channel 01 Jan 1970")

    def test_inline_fields_sit_side_by_side_and_bold_markers_go(self):
        embed = discord.Embed(title="Card", description="**Bold** words", colour=0x5865F2)
        embed.add_field(name="From", value="@Sam").add_field(name="Status", value="Open")
        embed.add_field(name="Note", value="A longer note", inline=False)
        embed.set_footer(text="Footer")
        lines = render(embed, width=60)
        self.assertEqual(lines[1], "│ Bold words")
        row = next(line for line in lines if "From" in line)
        self.assertIn("Status", row)
        self.assertNotIn("Note", row)
        self.assertEqual(lines[-1], "│ Footer")

    def test_colour_draws_the_embed_colour(self):
        lines = render(discord.Embed(title="x", colour=0x112233), colour=True)
        self.assertIn("\x1b[38;2;17;34;51m▌", lines[0])
        self.assertIn("\x1b[1mx", lines[0])


class ModulePreviewTests(unittest.TestCase):
    def test_built_in_previews_fit_discord(self):
        from core.modules import builtin_modules

        modules = [module for module in builtin_modules() if module.previews]
        self.assertGreaterEqual(len(modules), 2)
        for module in modules:
            built = module.previews()
            self.assertTrue(built, module.name)
            for label, embed in built:
                with self.subTest(module=module.name, preview=label):
                    self.assertIsInstance(embed, discord.Embed)
                    self.assertEqual(problems(embed), [])

    def test_command_shows_previews_and_fails_on_a_broken_limit(self):
        from management import cli
        from core.modules import Module

        good = Module(name="demo", title="Demo", previews=lambda: [("Card", discord.Embed(title="Hi"))])
        bad = Module(name="demo", title="Demo", previews=lambda: [("Card", discord.Embed(title="t" * 300))])
        broken = Module(name="demo", title="Demo", previews=lambda: 1 / 0)
        for module, code, text in ((good, 0, "│ Hi"), (bad, 1, "title is 300"), (broken, 1, "ZeroDivisionError")):
            out = io.StringIO()
            registry = Namespace(modules=[module])
            with mock.patch.object(cli, "registry", return_value=registry):
                self.assertEqual(cli.module_preview(Namespace(name="demo", width=60, plain=True), out), code)
            self.assertIn(text, out.getvalue())
        self.assertEqual(cli.preview_problems(bad), ["preview 'Card': title is 300 characters (limit 256)"])
        self.assertEqual(cli.preview_problems(Module(name="none", title="None")), [])


if __name__ == "__main__":
    unittest.main()
