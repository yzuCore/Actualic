import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from lavalink import Equalizer

from community import equalizer as eq
from community.player_controls import set_audio_filter
from core.command_ui import UsageError


class Player:
    is_connected = True

    def __init__(self):
        self.kept, self.sent = {}, None

    def fetch(self, key):
        return self.kept.get(key)

    def store(self, key, value):
        self.kept[key] = value

    async def set_filter(self, sound):
        self.sent = sound

    async def remove_filter(self, kind):
        assert kind is Equalizer
        self.sent = None


class LevelTests(unittest.TestCase):
    def test_every_preset_has_fifteen_levels_in_range(self):
        self.assertGreaterEqual(len(eq.PRESETS), 30)
        for title, bands in eq.PRESETS.values():
            self.assertTrue(eq.valid_levels(list(bands)), title)
            self.assertTrue(all(-0.25 <= gain <= 1 for gain in eq.gains(bands)), title)

    def test_no_menu_is_longer_than_discord_allows(self):
        self.assertLessEqual(len(eq.QUICK), 25)
        self.assertLessEqual(len(eq.SOUNDS) + eq.SAVED, 25)
        self.assertLessEqual(len(eq.GENRES), 25)
        self.assertLessEqual(len(eq.RANGES) + len(eq.BANDS), 25)

    def test_a_big_boost_turns_the_rest_down_to_avoid_crackling(self):
        self.assertEqual(eq.gains([0] * 15), [0] * 15)
        self.assertLess(eq.gains([12] + [0] * 14)[1], 0)
        self.assertEqual(eq.gains([-12] + [0] * 14)[1], 0)

    def test_presets_are_found_however_they_are_written(self):
        for text, key in (("R&B", "rnb"), ("Bass Boost", "bass"), ("hip hop", "hiphop"), ("off", "flat"), ("EDM", "electronic")):
            self.assertEqual(eq.find(text)[0], key)
        self.assertIsNone(eq.find("nothing like it"))
        self.assertEqual(eq.find("my mix", {"My Mix": [1] * 15})[:2], ("saved:My Mix", "My Mix"))

    def test_bands_are_chosen_by_word_or_nearest_frequency(self):
        self.assertEqual(eq.bands_for("bass"), range(0, 5))
        self.assertEqual([eq.bands_for(text)[0] for text in ("60hz", "1k", "15000", "2.5khz")], [2, 8, 14, 10])
        self.assertIsNone(eq.bands_for("5"))
        self.assertIsNone(eq.bands_for("loud"))

    def test_the_website_cannot_send_odd_levels(self):
        for value in (None, [0] * 14, [0] * 14 + [13], [0] * 14 + [True], [0] * 14 + ["1"], [float("nan")] * 15):
            self.assertFalse(eq.valid_levels(value))

    def test_the_picture_is_a_png_for_every_kind_of_curve(self):
        for key in ("flat", "bigbass", "oldradio"):
            title, bands = eq.PRESETS[key]
            self.assertTrue(eq.draw({"title": title, "bands": bands}).read(8).startswith(b"\x89PNG"))


class ChangeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.player, self.saved = Player(), {}
        self.guild = NS(id=10, me=object())
        self.channel = NS(guild=self.guild)
        self.member = NS(id=3, voice=NS(channel=object()))

        async def change_entries(guild_id, section, *, set_values=None, remove=()):
            for key in remove:
                self.saved.pop(key, None)
            self.saved.update(set_values or {})

        self.bot = NS(feature_state=NS(data={}), audio=NS(player_manager=NS(get=lambda _: self.player)),
                      community=NS(config=lambda _: {eq.SECTION: self.saved}, change_entries=change_entries))
        self.dj = Mock()
        self.sound = eq.Equaliser(self.bot, {}, lambda *_: True, self.dj)
        rules = patch.object(eq, "require_music")
        self.rules = rules.start()
        self.addCleanup(rules.stop)

    async def ask(self, text):
        return await self.sound.change(self.guild, self.member, self.channel, self.sound.wanted(self.guild, text))

    async def test_a_preset_a_part_and_one_band_reach_the_player(self):
        self.assertEqual((await self.ask("rock"))["title"], "Rock")
        self.assertEqual(self.player.sent.values, eq.gains(eq.PRESETS["rock"][1]))
        await self.ask("flat")
        self.assertIsNone(self.player.sent)
        await self.ask("bass 4")
        state = await self.ask("100 -3")
        self.assertEqual((state["key"], state["bands"][:6]), ("custom", [4, 4, 4, -3, 4, 0]))
        with self.assertRaisesRegex(UsageError, "from -12 to 12"):
            await self.ask("bass 13")

    async def test_saving_uses_and_deletes_a_servers_own_sound(self):
        await self.ask("bass 5")
        self.assertEqual((await self.ask("save Party"))["key"], "saved:Party")
        await self.ask("flat")
        self.assertEqual((await self.ask("party"))["bands"][0], 5)
        await set_audio_filter(self.player, "saved:Party", self.saved)
        self.assertEqual((await self.ask("delete party"))["key"], "custom")
        self.assertFalse(self.saved)
        with self.assertRaisesRegex(UsageError, "already used"):
            await self.ask("save Rock")
        self.saved.update({f"Sound {n}": [0] * 15 for n in range(eq.SAVED)})
        with self.assertRaisesRegex(UsageError, "saved sounds"):
            await self.ask("save Another")

    async def test_dj_and_access_rules_stop_a_change_before_it_happens(self):
        self.dj.side_effect = UsageError("DJ only")
        with self.assertRaisesRegex(UsageError, "DJ only"):
            await self.ask("rock")
        self.dj.side_effect = None
        self.rules.side_effect = lambda *args: (_ for _ in ()).throw(UsageError("Limited")) if args[-1] == "filter" else None
        with self.assertRaisesRegex(UsageError, "Limited"):
            await self.ask("rock")
        self.rules.side_effect, self.member.voice = None, None
        with self.assertRaisesRegex(UsageError, "voice channel"):
            await self.ask("rock")
        self.assertIsNone(self.player.sent)

    async def test_the_panel_marks_the_preset_and_moves_the_chosen_part(self):
        ctx = NS(author=self.member, guild=self.guild)
        panel = eq.Panel(ctx, self.sound, eq.current(self.player))
        self.channel.permissions_for = lambda _: NS(attach_files=False)
        press = NS(guild=self.guild, user=self.member, channel=self.channel, response=NS(defer=AsyncMock()),
                   edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))
        panel.part = "treble"
        await panel.step(press, 3)
        self.assertEqual(eq.current(self.player)["bands"][11:], [3] * 4)
        self.assertIn("**16k** +3", press.edit_original_response.await_args.kwargs["embed"].description)
        await self.ask("jazz")
        panel.arrange(eq.current(self.player))
        self.assertEqual([option.label for option in panel.genres.options if option.default], ["Jazz"])
        self.dj.side_effect = UsageError("DJ only")
        await panel.step(press, 3)
        press.followup.send.assert_awaited_once_with("DJ only", ephemeral=True)
        self.assertIsInstance(panel.sounds, discord.ui.Select)
