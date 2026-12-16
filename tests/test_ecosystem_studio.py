"""Actualic Studio: the shared shell, each room's interactions and the sample data."""

import asyncio
import contextlib
import copy
import io
import json
import os
import unittest
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from ecosystem import samples
from ecosystem.history import event_rows
from ecosystem.simulation import atlas
from ecosystem.workflows import composer, frequencies


class SampleDataTests(unittest.TestCase):
    def test_every_sample_passes_its_engine_and_is_repeatable(self):
        plays = samples.listening()
        self.assertEqual(len(plays), 2400)
        self.assertEqual(plays, sorted(plays))
        self.assertTrue(all(len(row) == 4 and isinstance(row[0], int) for row in plays))
        self.assertEqual(plays, samples.listening())
        plan = atlas(samples.server_plan())
        self.assertEqual(len(plan), 2)
        self.assertTrue(all(snapshot["channels"] for snapshot in plan))
        self.assertEqual(len(composer(samples.workflow())["rules"]), 4)
        report = frequencies(samples.node_report())
        self.assertIsNone(report["warning"])
        self.assertEqual(len(report["queue"]), 12)
        rows = event_rows(samples.events())
        self.assertEqual(len({day for day, _, _ in rows}), 30)
        self.assertEqual(rows[-1][0], "2026-12-14")


class EntryPointTests(unittest.TestCase):
    def test_the_command_line_keeps_its_rules(self):
        from ecosystem.__main__ import main

        for argv in (["--out", "x"], ["all"], ["laboratory", "--input", "x.json"], ["atlas", "--compare", "HEAD"],
                     ["atlas", "--store", "x.db"], ["atlas", "--export", "x.json"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), \
                    contextlib.redirect_stderr(io.StringIO()):
                main(argv)

    @unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
    def test_live_sources_unless_samples_are_asked_for(self):
        from types import SimpleNamespace

        from ecosystem.__main__ import studio_app

        plain = dict(app=None, compare=None, input=None, store=None, export=None, reduced_motion=True)
        self.assertIsNone(studio_app(SimpleNamespace(**plain, sample=True), None).sources)
        self.assertIsNotNone(studio_app(SimpleNamespace(**plain, sample=False), None).sources)
        self.assertIsNone(studio_app(SimpleNamespace(**plain), None).sources)  # scripted callers get samples


def studio(start="home", payload=None, **options):
    from ecosystem.__main__ import ROOT
    from ecosystem.studio.launch import build

    return build(start, payload, root=ROOT, reduced_motion=True, **options)


def text(app, selector):
    return str(app.query_one(selector).content)


@unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
class StudioShellTests(unittest.TestCase):
    def test_number_keys_move_between_rooms_and_keep_the_room_list_in_charge(self):
        from ecosystem.studio.parts import Rail

        async def drive():
            app = studio()
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                self.assertEqual(app.room.key, "home")
                for key, room in (("3", "blueprint"), ("5", "frequencies"), ("7", "timeline"), ("0", "home")):
                    await pilot.press(key)
                    await pilot.pause()
                    self.assertEqual(app.room.key, room)
                    self.assertEqual(app.theme, f"studio-{room}")
                    self.assertIsInstance(app.focused, Rail)
                await pilot.press("down", "enter")
                await pilot.pause()
                self.assertEqual(app.room.key, "laboratory")
                self.assertIn(app.room, app.focused.ancestors_with_self)
                await pilot.press("escape")
                self.assertIsInstance(app.focused, Rail)

        asyncio.run(drive())

    def test_starting_in_a_room_works_and_the_list_can_still_go_home(self):
        async def drive():
            app = studio("archive")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                self.assertEqual(app.room.key, "archive")
                self.assertIn("2,400", text(app, "#stat-plays"))
                await pilot.press("escape")
                for _ in range(4):
                    await pilot.press("up")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(app.room.key, "home")

        asyncio.run(drive())

    def test_a_narrow_terminal_hides_the_list_and_sends_focus_into_the_room(self):
        async def drive():
            app = studio()
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                self.assertFalse(app.query_one("#rail").display)
                await pilot.press("6")
                await pilot.pause()
                self.assertEqual(app.room.key, "composer")
                self.assertIn(app.room, app.focused.ancestors_with_self)
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(app.room.key, "home")

        asyncio.run(drive())

    def test_help_opens_and_closes_and_rooms_without_files_say_so(self):
        from ecosystem.studio.parts import HelpScreen, PathScreen

        async def drive():
            app = studio("laboratory")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                await pilot.press("question_mark")
                self.assertIsInstance(app.screen, HelpScreen)
                await pilot.press("escape")
                self.assertNotIsInstance(app.screen, HelpScreen)
                await pilot.press("o")
                await pilot.pause()
                self.assertNotIsInstance(app.screen, PathScreen)

        asyncio.run(drive())

    def test_search_finds_things_in_every_room_and_goes_to_them(self):
        from textual.widgets import DataTable, Input

        from ecosystem.studio.parts import FindScreen

        async def drive():
            app = studio()
            async with app.run_test(size=(140, 40)) as pilot:
                await pilot.pause()

                async def find(words):
                    await pilot.press("escape", "f")
                    await pilot.pause()
                    self.assertIsInstance(app.screen, FindScreen)
                    await app.workers.wait_for_complete()
                    await pilot.pause(0.6)  # Blueprint's results arrive once it has read the source
                    app.screen.query_one(Input).value = words
                    await pilot.pause()
                    await pilot.press("enter")
                    await pilot.pause()
                    await pilot.pause()
                    return app.room.key

                self.assertEqual(await find("?ban"), "blueprint")
                self.assertEqual(app.room.current, "moderation.commands")
                self.assertEqual(await find("mod-log"), "atlas")
                self.assertIn("mod-log", text(app, "#access"))
                self.assertEqual(await find("glass harbour"), "archive")
                self.assertEqual(app.query_one("#rankings", DataTable).cursor_row, 1)
                self.assertEqual(await find("2026-12-06"), "timeline")
                self.assertIn("06 December 2026", text(app, "#day"))
                self.assertEqual(await find("corgi"), "museum")
                self.assertEqual(app.room.current.title, "Corgi")
                self.assertEqual(await find("server owner"), "laboratory")
                self.assertEqual(app.room.selected, "Server owner")
                self.assertEqual(await find("studio"), "home")

        asyncio.run(drive())

    def test_search_explains_no_results_and_escape_changes_nothing(self):
        from textual.widgets import OptionList

        async def drive():
            app = studio("timeline")
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                await pilot.press("ctrl+p")
                await pilot.pause()
                await pilot.press(*"zzqx", "enter")
                await pilot.pause()
                listing = app.screen.query_one(OptionList)
                self.assertIn("Nothing matches", str(listing.get_option_at_index(0).prompt))
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(app.room.key, "timeline")

        asyncio.run(drive())

    def test_the_start_screen_says_what_each_room_found(self):
        async def drive():
            app = studio()
            async with app.run_test(size=(140, 44)) as pilot:
                await pilot.pause()
                app.home.refresh_text()
                await pilot.pause()
                page = text(app, "#welcome-text")
                for words in ("8 failures ready", "Access changed in 5 channels", "2,400 plays", "4 automation rules",
                              "Music node healthy", "back to Corgi"):
                    self.assertIn(words, page)

        asyncio.run(drive())

    def test_eye_keys_on_the_start_screen_are_saved_for_both_apps(self):
        from management.control_centre import eye_preferences

        async def drive():
            app = studio()
            async with app.run_test(size=(140, 44)) as pilot:
                await pilot.pause()
                await pilot.press("w", "i", "u")
                await pilot.pause()
                self.assertEqual((app.home.motion.theme, app.home.motion.form, app.home.motion.background),
                                 ("sentinel", "feline", "none"))

        with TemporaryDirectory() as folder:
            with patch.dict(os.environ, ACTUALIC_EYE_PREFERENCES=str(Path(folder) / "theme")):
                asyncio.run(drive())
                self.assertEqual(eye_preferences.load_theme(), "sentinel")
                self.assertEqual(eye_preferences.load_scene(), ("feline", "none"))

    def test_text_colours_stay_readable_on_every_panel(self):
        from management.control_centre import palette

        def light(name):
            parts = [int(getattr(palette, name)[i:i + 2], 16) / 255 for i in (1, 3, 5)]
            parts = [part / 12.92 if part <= 0.04045 else ((part + 0.055) / 1.055) ** 2.4 for part in parts]
            return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

        for name in ("TEXT", "DIM", "FAINT", "PURPLE", "AMBER", "RED", "GREEN", "CYAN"):
            for panel in ("BG", "PANEL", "RAISED"):
                with self.subTest(text=name, panel=panel):
                    self.assertGreaterEqual((light(name) + 0.05) / (light(panel) + 0.05), 4.5)

    def test_opening_a_file_replaces_the_sample_and_a_bad_file_changes_nothing(self):
        async def drive(folder):
            good, bad = folder / "events.json", folder / "broken.json"
            good.write_text(json.dumps([{"date": "2026-01-02", "kind": "recovery", "count": 3}]), encoding="utf-8")
            bad.write_text("{", encoding="utf-8")
            app = studio("timeline")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                room = app.room
                app.open_file(room, bad)
                await pilot.pause()
                self.assertEqual(room.source, "sample data")
                self.assertIn("December 2026", text(app, "#day"))
                app.open_file(room, good)
                await pilot.pause()
                self.assertEqual(room.source, "events.json")
                self.assertIn("Friday 02 January 2026", text(app, "#day"))

        with TemporaryDirectory() as folder:
            asyncio.run(drive(Path(folder)))


@unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
class StudioRoomTests(unittest.TestCase):
    def test_laboratory_explains_why_a_hierarchy_check_is_blocked(self):
        from textual.widgets import Input, Switch

        async def drive():
            app = studio("laboratory")
            async with app.run_test(size=(140, 40)) as pilot:
                await app.workers.wait_for_complete()
                app.query_one("#owner", Switch).value = True
                await pilot.pause()
                self.assertIn("owner can't be moderated", text(app, "#ladder-view"))
                app.query_one("#owner", Switch).value = False
                app.query_one("#bot", Input).value = "5"
                await pilot.pause()
                self.assertIn("Actualic's role must be above", text(app, "#ladder-view"))

        asyncio.run(drive())

    def test_atlas_compares_snapshots_and_rejects_an_empty_plan(self):
        from textual.widgets import Select

        async def drive():
            app = studio("atlas")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                self.assertIn("changed since Before the relaunch", text(app, "#atlas-summary"))
                self.assertIn("was view", text(app, "#access"))
                app.query_one("#compare", Select).clear()
                await pilot.pause()
                self.assertNotIn("changed", text(app, "#atlas-summary"))
                with self.assertRaises(ValueError):
                    app.room.load([{"name": "Empty", "roles": [], "channels": []}], "empty.json")

        asyncio.run(drive())

    def test_blueprint_searches_follows_links_and_goes_back(self):
        from textual.widgets import DataTable, Input, OptionList

        async def drive():
            app = studio("blueprint")
            async with app.run_test(size=(120, 36)) as pilot:
                await app.workers.wait_for_complete()
                await pilot.pause()
                room = app.room
                self.assertEqual(room.current, "bot")
                app.query_one("#search", Input).value = "music_library"
                await pilot.pause()
                table = app.query_one("#modules", DataTable)
                self.assertEqual(table.row_count, 1)
                links = app.query_one("#links", OptionList)
                target = next(option.id for option in links._options if option.id)
                room.open_module(target)
                self.assertEqual(room.current, target)
                await pilot.press("escape")
                room.action_back()
                self.assertEqual(room.current, "bot")

        asyncio.run(drive())

    def test_archive_finds_milestones_and_landmarks(self):
        from textual.widgets import Input

        async def drive():
            app = studio("archive")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                ordinal = app.query_one("#ordinal", Input)
                ordinal.value = "1000"
                ordinal.focus()
                await pilot.press("enter")
                await pilot.pause()
                self.assertIn("#1,000", text(app, "#milestone"))
                self.assertIn("#2,400", text(app, "#landmarks"))
                self.assertIn("latest", text(app, "#landmarks"))
                self.assertIn("days in a row", text(app, "#streaks"))
                self.assertFalse(app.room.load_path(Path("notes.txt")))

        asyncio.run(drive())

    def test_rooms_use_the_space_of_a_big_terminal(self):
        from textual.widgets import DataTable

        from ecosystem.studio.parts import Rail

        async def drive():
            app = studio("archive")
            async with app.run_test(size=(200, 55)) as pilot:
                await pilot.pause()
                await pilot.pause()
                rhythm = text(app, "#rhythm")
                self.assertIn("███", rhythm)  # heatmap cells widen with the panel
                self.assertIn("plays per week", rhythm)  # the space below holds the weekly chart
                self.assertRegex(text(app, "#stat-plays"), "[▁-█]{6,}")  # stat cards carry a trend line
                self.assertTrue(all(table.cursor_foreground_priority == "renderable"
                                    for table in app.query(DataTable)))  # selected rows keep their colours
                await pilot.press("1")
                await app.workers.wait_for_complete()
                await pilot.pause(2.5)
                rail = app.query_one(Rail)
                self.assertIn("8/8 ✓", rail.drawn["laboratory"])
                self.assertIn("2.4k", rail.drawn["archive"])
                self.assertIn("5 changed", rail.drawn["atlas"])

        asyncio.run(drive())

    def test_frequencies_warns_about_an_unexpected_audio_stack(self):
        report = copy.deepcopy(samples.node_report())
        report["info"]["lavaplayer"] = "1.0.0"

        async def drive():
            app = studio("frequencies", report)
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                self.assertIn("CHECK VERSIONS", text(app, "#health"))
                self.assertIn("1.0.0", text(app, "#stat-player"))

        asyncio.run(drive())

    def test_composer_form_rehearsal_and_rule_keys_stay_in_step_with_the_json(self):
        from textual.widgets import Input, Select, TextArea

        async def drive():
            app = studio("composer")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                room = app.room
                editor = app.query_one("#workflow", TextArea)
                app.query_one("#rules").focus()
                await pilot.press("down", "down")
                await pilot.pause()
                self.assertEqual(room.selected, 2)
                self.assertEqual(app.query_one("#f-match", Input).value, "lfm")
                app.query_one("#f-match", Input).value = "last.fm"
                await pilot.pause()
                self.assertEqual(json.loads(editor.text)["rules"][2]["match"], "last.fm")
                app.query_one("#e-trigger", Select).value = "keyword"
                app.query_one("#e-content", Input).value = "is this FREE NITRO real"
                await pilot.pause()
                flow = text(app, "#flow")
                self.assertIn("fires", flow)
                self.assertIn("needs “last.fm” in the message", flow)
                room.selected = 3
                await pilot.press("left_square_bracket")
                await pilot.pause()
                self.assertEqual(room.payload["rules"][2]["match"], "free nitro")
                await pilot.press("a")
                await pilot.pause()
                self.assertEqual(len(room.payload["rules"]), 5)
                await pilot.press("x")
                await pilot.pause()
                self.assertEqual(len(room.payload["rules"]), 4)
                self.assertEqual(len(json.loads(editor.text)["rules"]), 4)
                for _ in range(8):
                    room.action_add()
                await pilot.pause()
                self.assertEqual(len(room.payload["rules"]), 12)
                room.action_add()
                self.assertEqual(len(room.payload["rules"]), 12)

        asyncio.run(drive())

    def test_timeline_steps_through_days_and_filters(self):
        from textual.widgets import Input, Select

        async def drive():
            app = studio("timeline")
            async with app.run_test(size=(120, 36)) as pilot:
                await pilot.pause()
                self.assertIn("day 30 of 30", text(app, "#day"))
                await pilot.press("escape", "left_square_bracket", "left_square_bracket")
                await pilot.pause()
                self.assertIn("day 28 of 30", text(app, "#day"))
                await pilot.press("right_square_bracket")
                self.assertIn("day 29 of 30", text(app, "#day"))
                app.query_one("#kind", Select).value = "availability"
                await pilot.pause()
                self.assertTrue(all(kind == "availability" for _, kind, _ in app.room.filtered))
                app.query_one("#date", Input).value = "1999"
                await pilot.pause()
                self.assertIn("No records match", text(app, "#lanes"))

        asyncio.run(drive())
