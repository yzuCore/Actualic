import asyncio
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import unittest
from unittest import mock
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse

from ecosystem.history import archive_store, event_rows, listening_summary
from ecosystem.simulation import atlas
from ecosystem.studio.sources import RemoteError, Sources, bot_events, bot_rules, discord_plan

RULE = {"trigger": "command", "match": "rules", "action": "reply", "text": "Read the rules.", "channel": None,
        "min_days": 0, "cooldown": 30}


def bot_database(path):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE moderation_cases (guild INTEGER, member INTEGER, number INTEGER, payload TEXT)")
        db.execute("CREATE TABLE ops_records (id INTEGER PRIMARY KEY, guild INTEGER, kind TEXT, actor INTEGER, "
                   "subject INTEGER, created INTEGER, expires INTEGER, value TEXT)")
        db.execute("CREATE TABLE ops_settings (guild INTEGER PRIMARY KEY, value TEXT)")
        db.execute("INSERT INTO moderation_cases VALUES (1, 2, 1, ?)",
                   (json.dumps({"action": "mute", "timestamp": "2026-12-01T10:00:00+00:00"}),))
        day = int(datetime(2026, 12, 2, 12).timestamp())
        for kind, value in (("audit", {"setting": "x"}), ("incident", {"event": "Deletion recovery"}),
                            ("incident", {"event": "Quarantine applied"}), ("incident", {"event": "Host lost"}),
                            ("ticket", {})):
            db.execute("INSERT INTO ops_records (guild, kind, created, value) VALUES (1, ?, ?, ?)",
                       (kind, day, json.dumps(value)))
        db.execute("INSERT INTO ops_settings VALUES (1234567890, ?)",
                   (json.dumps({"automation": {"enabled": True, "rules": [RULE]}}),))
        db.execute("INSERT INTO ops_settings VALUES (99, ?)", (json.dumps({"staff": {}}),))


class FakeWeb:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def __call__(self, url, headers=None, timeout=8):
        self.asked.append((url, headers or {}))
        for prefix, answer in self.answers.items():
            if url.startswith(prefix):
                result = answer(url) if callable(answer) else answer
                if isinstance(result, Exception):
                    raise result
                return result
        raise RemoteError("couldn't connect (no answer in this test)")


def sources(folder, fetch=None, keys="", **settings):
    env = Path(folder) / "test.env"
    env.write_text(keys, encoding="utf-8")
    found = Sources(Path(folder), home=Path(folder) / "studio", environ={}, fetch=fetch or FakeWeb({}))
    found.save(env_file=str(env), **settings)
    return found


class SettingsTests(unittest.TestCase):
    def test_settings_round_trip_and_only_the_needed_keys_are_read(self):
        with TemporaryDirectory() as folder:
            found = sources(folder, keys="DISCORD_TOKEN=abc\nOTHER_SECRET=nope\nLASTFM_API_KEY=k\n",
                            lastfm_user="someone")
            self.assertEqual(found.secrets(), {"DISCORD_TOKEN": "abc", "LASTFM_API_KEY": "k"})
            again = Sources(Path(folder), home=Path(folder) / "studio", environ={"DISCORD_TOKEN": "env"})
            self.assertEqual(again.settings["lastfm_user"], "someone")
            self.assertEqual(again.secrets()["DISCORD_TOKEN"], "env")
            found.save(lastfm_user="")
            self.assertNotIn("lastfm_user", found.settings)
            with self.assertRaises(KeyError):
                found.save(token="x")
            names = [name for name, _, _ in found.connections()]
            self.assertEqual(names, ["Bot database", "Last.fm", "Lavalink", "Discord"])
            text = json.dumps(found.connections())
            self.assertNotIn("abc", text)


class SettingsShapeTests(unittest.TestCase):
    def test_a_settings_file_of_the_wrong_shape_is_ignored_not_fatal(self):
        for text in ("[1, 2]", "42", '"text"', "null"):
            with self.subTest(text=text), TemporaryDirectory() as folder:
                home = Path(folder) / "studio"
                home.mkdir()
                (home / "settings.json").write_text(text, encoding="utf-8")
                found = Sources(Path(folder), home=home, environ={}, fetch=FakeWeb({}))
                self.assertEqual(found.settings, {})


class DayGroupingTests(unittest.TestCase):
    def test_every_timestamp_style_lands_on_its_utc_day(self):
        from ecosystem.studio.reader import day_of

        cases = {"2026-12-19 10:00:00 UTC": "2026-12-19", "2026-12-19T23:30:00Z": "2026-12-19",
                 "2026-12-19T23:30:00-05:00": "2026-12-20", "2026-12-20T00:30:00+02:00": "2026-12-19",
                 "2026-12-19T10:00:00": "2026-12-19", 1_766_188_800: "2025-12-20", "not a time": None,
                 True: None, None: None}
        for stamp, day in cases.items():
            with self.subTest(stamp=stamp):
                self.assertEqual(day_of(stamp), day)


class ServerTests(unittest.TestCase):
    def read(self, returncode=0, stdout=b"{}", error=None):
        from types import SimpleNamespace

        from ecosystem.studio.server import Server

        def run(command, **options):
            self.command, self.options = command, options
            if error:
                raise error
            return SimpleNamespace(returncode=returncode, stdout=stdout)

        return Server(["-o", "BatchMode=yes", "bot@example.test"], run=run).read("production", "events")

    def test_the_reader_is_sent_over_ssh_and_its_answer_returned(self):
        self.assertEqual(self.read(stdout=b'{"data": [[], 0]}'), [[], 0])
        self.assertEqual(self.command[0], "ssh")
        self.assertIn('sudo -n -u "$u"', self.command[-1])
        self.assertIn(b"mode=ro", self.options["input"])
        with self.assertRaises(ValueError):
            from ecosystem.studio.server import Server

            Server([]).read("production", "restart")

    def test_connection_problems_are_explained_without_details(self):
        import subprocess

        for options, words in (({"returncode": 255}, "couldn't reach the server"), ({"stdout": b"oops"}, "couldn't run"),
                               ({"error": subprocess.TimeoutExpired("ssh secret", 1)}, "too long"),
                               ({"stdout": b'{"error": "no node"}'}, "no node")):
            with self.subTest(words=words), self.assertRaises(RemoteError) as caught:
                self.read(**options)
            self.assertIn(words, str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))

    def test_only_an_operators_pc_has_a_connection(self):
        from ecosystem.studio.server import connection

        with TemporaryDirectory() as folder:
            self.assertIsNone(connection(folder))
            config = Path(folder) / "config"
            config.mkdir()
            (config / "vps-console.local.json").write_text(json.dumps({"entrypoint": str(config / "console.py")}))
            self.assertIsNone(connection(folder))
            (config / "vps_common.py").write_text('OPTS = ["-v"]\nHOST = "bot@example.test"\n')
            self.assertEqual(connection(folder), ["-v", "bot@example.test"])

    def test_the_reader_runs_by_itself_and_never_returns_the_password(self):
        import subprocess
        import sys

        from ecosystem.studio.server import READER

        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "runtime").mkdir()
            (root / "config").mkdir()
            bot_database(root / "runtime" / "actualic.sqlite3")
            (root / "config" / ".env").write_text("LAVALINK_PASSWORD=hidden-word\nACTUALIC_LAVALINK_PORT=1\n")
            for what, words in (("rules", b"1234567890"), ("events", b"recovery"), ("node", b"isn't answering")):
                done = subprocess.run([sys.executable, "-I", "-B", "-", what, folder], input=READER.read_bytes(),
                                      capture_output=True, timeout=30)
                self.assertIn(words, done.stdout)
                self.assertNotIn(b"hidden-word", done.stdout + done.stderr)


class DatabaseTests(unittest.TestCase):
    def test_events_and_rules_are_read_without_changing_the_database(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "actualic.sqlite3"
            bot_database(path)
            before = (path.read_bytes(), sorted(p.name for p in Path(folder).iterdir()))
            rows, servers = bot_events(path)
            self.assertEqual(servers, 1)
            checked = event_rows(rows)
            self.assertIn(("2026-12-01", "moderation", 1), checked)
            self.assertIn(("2026-12-02", "configuration", 1), checked)
            self.assertIn(("2026-12-02", "recovery", 1), checked)
            self.assertIn(("2026-12-02", "moderation", 1), checked)
            self.assertIn(("2026-12-02", "availability", 1), checked)
            self.assertEqual(sum(count for _, _, count in checked), 5)
            self.assertEqual(bot_rules(path), [("1234567890", [RULE])])
            self.assertEqual((path.read_bytes(), sorted(p.name for p in Path(folder).iterdir())), before)

    def test_the_database_setting_can_name_its_folder(self):
        with TemporaryDirectory() as folder:
            bot_database(Path(folder) / "actualic.sqlite3")
            self.assertEqual(sources(folder, database=folder).database(), Path(folder) / "actualic.sqlite3")

    def test_a_missing_database_is_never_created(self):
        with TemporaryDirectory() as folder:
            found = sources(folder, database=str(Path(folder) / "nowhere.sqlite3"))
            self.assertIsNone(found.database())
            with self.assertRaises(sqlite3.Error):
                bot_events(Path(folder) / "nowhere.sqlite3")
            self.assertFalse((Path(folder) / "nowhere.sqlite3").exists())


class DiscordTests(unittest.TestCase):
    def test_a_server_becomes_an_atlas_snapshot(self):
        roles = [{"id": "1", "name": "@everyone", "position": 0, "permissions": str(1 << 10)},
                 {"id": "2", "name": "Mods", "position": 5, "permissions": str((1 << 10) | (1 << 11) | (1 << 4))},
                 {"id": "3", "name": "Admins", "position": 9, "permissions": str(1 << 3)},
                 {"id": "4", "name": "Mods", "position": 2, "permissions": "0"}]
        channels = [
            {"id": "10", "type": 4, "name": "Staff", "position": 1},
            {"id": "11", "type": 0, "name": "mod-log", "parent_id": "10", "position": 0,
             "permission_overwrites": [{"id": "1", "type": 0, "allow": "0", "deny": str(1 << 10)},
                                       {"id": "2", "type": 0, "allow": str(1 << 10), "deny": "0"},
                                       {"id": "77", "type": 1, "allow": str(1 << 10), "deny": "0"},
                                       {"id": "88", "type": 1, "allow": str(1 << 10), "deny": "0"}]},
            {"id": "12", "type": 2, "name": "lounge", "position": 2, "permission_overwrites": []},
            {"id": "13", "type": 0, "name": "lounge", "position": 3, "permission_overwrites": []},
            {"id": "14", "type": 0, "name": "lounge", "position": 4, "permission_overwrites": []},
        ]
        members = [{"user": {"id": "77", "username": "rae"}, "nick": "Mods", "roles": ["4"]}]
        snapshot, notes = discord_plan("Test", roles, channels, members, datetime(2026, 12, 15, 9, 30))
        self.assertEqual(notes, [])
        self.assertEqual(snapshot["name"], "15 Dec 2026 09:30")
        self.assertEqual(list(snapshot["roles"]), ["@everyone", "Mods", "Admins", "Mods (2)"])
        self.assertEqual(snapshot["members"], {"Mods (3)": ["Mods (2)"]})
        log = next(c for c in snapshot["channels"] if c["name"] == "mod-log")
        self.assertEqual(log["category"], "Staff")
        self.assertEqual(log["overwrites"], {"@everyone": {"view_channel": False}, "Mods": {"view_channel": True},
                                             "Mods (3)": {"view_channel": True}})
        lounges = sorted((c["kind"], c["name"]) for c in snapshot["channels"] if c["category"] == "No category")
        self.assertEqual(lounges, [("text", "lounge"), ("text", "lounge (2)"), ("voice", "lounge")])
        checked = atlas([snapshot])[0]
        room = next(c for c in checked["channels"] if c["name"] == "mod-log")
        self.assertEqual(room["roles"]["@everyone"], [])
        self.assertIn("manage_channels", room["roles"]["Mods"])
        self.assertEqual(room["members"]["Mods (3)"], ["view_channel"])

    def test_big_servers_are_trimmed_to_what_atlas_holds(self):
        roles = [{"id": "0", "name": "@everyone", "position": 0, "permissions": "0"}] + [
            {"id": str(n), "name": f"role {n}", "position": n, "permissions": "0"} for n in range(1, 61)]
        channels = [{"id": str(1000 + n), "type": 0, "name": f"c{n}", "position": n,
                     "permission_overwrites": [{"id": "3", "type": 0, "allow": "0", "deny": "0"}]}
                    for n in range(210)]
        snapshot, notes = discord_plan("Big", roles, channels, [], datetime(2026, 12, 15))
        self.assertEqual(len(snapshot["roles"]), 50)
        self.assertIn("role 3", snapshot["roles"])
        self.assertEqual(len(snapshot["channels"]), 200)
        self.assertEqual(notes, ["11 roles left out", "10 channels left out"])
        atlas([snapshot])

    def test_snapshots_are_saved_and_kept_to_twelve(self):
        answers = {
            "https://discord.com/api/v10/guilds/5/roles": [{"id": "5", "name": "@everyone", "permissions": "1024"}],
            "https://discord.com/api/v10/guilds/5/channels": [{"id": "6", "type": 0, "name": "general"}],
            "https://discord.com/api/v10/guilds/5": {"id": "5", "name": "Home"},
        }
        with TemporaryDirectory() as folder:
            web = FakeWeb(answers)
            found = sources(folder, web, keys="DISCORD_TOKEN=secret\n")
            for minute in range(14):
                name, kept, _ = found.snapshot_guild("5", now=datetime(2026, 12, 15, 9, minute))
            self.assertEqual((name, len(kept)), ("Home", 12))
            self.assertEqual(found.saved_snapshots("5")[1][-1]["name"], "15 Dec 2026 09:13")
            self.assertTrue(all(headers["Authorization"] == "Bot secret" for url, headers in web.asked))
            self.assertTrue(all(url.startswith("https://discord.com/api/v10/") for url, _ in web.asked))


    def test_odd_snapshot_files_never_stop_studio(self):
        answers = {
            "https://discord.com/api/v10/guilds/5/roles": [{"id": "5", "name": "@everyone", "permissions": "1024"}],
            "https://discord.com/api/v10/guilds/5/channels": [{"id": "6", "type": 0, "name": "general"}],
            "https://discord.com/api/v10/guilds/5": {"id": "5", "name": "Home"},
        }
        good = {"name": "Kept", "roles": {"@everyone": ["view_channel"]}, "channels": [{"name": "a", "category": "b", "kind": "text"}]}
        for data, names in (([], []), (None, []), (7, []), ("text", []), ({}, []), ({"snapshots": None}, []),
                            ({"snapshots": {"a": 1}}, []), ({"name": [], "snapshots": [None, 3, {}, good]}, ["Kept"]),
                            ({"snapshots": [{**good, "channels": [{"name": "a", "category": "b", "kind": []}]}, good]}, ["Kept"])):
            with self.subTest(data=data), TemporaryDirectory() as folder:
                found = sources(folder, FakeWeb(answers), keys="DISCORD_TOKEN=secret\n", guild="5")
                found.home.mkdir(parents=True, exist_ok=True)
                text = json.dumps(data)
                found.atlas_file("5").write_text(text, encoding="utf-8")
                name, kept = found.saved_snapshots("5")
                self.assertIsNone(name)
                self.assertEqual([snapshot["name"] for snapshot in kept], names)
                _, saved, _ = found.snapshot_guild("5", now=datetime(2026, 12, 15, 9))
                self.assertEqual([snapshot["name"] for snapshot in saved], [*names, "15 Dec 2026 09:00"])
                self.assertEqual(found.atlas_file("5").with_suffix(".unreadable.json").read_text(encoding="utf-8"), text)


class LastfmTests(unittest.TestCase):
    @staticmethod
    def page(stamps, pages):
        return {"recenttracks": {"@attr": {"totalPages": str(pages)}, "track": [
            {"name": f"Song {s}", "artist": {"#text": "Band"}, "album": {"#text": "LP"}, "date": {"uts": str(s)}}
            for s in stamps] + [{"name": "Now", "artist": {"#text": "Band"}, "@attr": {"nowplaying": "true"}}]}}

    def test_syncs_fetch_everything_once_then_only_whats_new(self):
        history = {1: [1_800_000_300, 1_800_000_200], 2: [1_800_000_100]}

        def answer(url):
            query = parse_qs(urlparse(url).query)
            self.assertEqual(query["api_key"], ["key"])
            if "from" in query:
                return self.page([1_800_000_400], 1)
            return self.page(history[int(query["page"][0])], 2)

        with TemporaryDirectory() as folder:
            web = FakeWeb({"https://ws.audioscrobbler.com/2.0/": answer})
            found = sources(folder, web, keys="LASTFM_API_KEY=key\n", lastfm_user="listener")
            seen = []
            rows = found.lastfm_sync("listener", lambda *step: seen.append(step), pause=0)
            self.assertEqual([row[0] for row in rows], [1_800_000_100, 1_800_000_200, 1_800_000_300])
            self.assertEqual(seen, [(1, 2, 2), (2, 2, 3)])
            rows = found.lastfm_sync("listener", pause=0)
            self.assertEqual(len(rows), 4)
            self.assertEqual(parse_qs(urlparse(web.asked[-1][0]).query)["from"], ["1800000301"])
            self.assertEqual(found.cached_plays("listener"), rows)

    def test_an_interrupted_first_sync_starts_again_rather_than_leaving_a_gap(self):
        with TemporaryDirectory() as folder:
            calls = []

            def answer(url):
                page = int(parse_qs(urlparse(url).query)["page"][0])
                calls.append("from" in parse_qs(urlparse(url).query))
                if page == 2 and len(calls) == 2:
                    return RemoteError("dropped")
                return self.page([1_800_000_300] if page == 1 else [1_800_000_100], 2)

            found = sources(folder, FakeWeb({"https://ws.audioscrobbler.com/": answer}), keys="LASTFM_API_KEY=key\n")
            with self.assertRaises(RemoteError):
                found.lastfm_sync("listener", pause=0)
            rows = found.lastfm_sync("listener", pause=0)
            self.assertEqual(len(rows), 2)
            self.assertNotIn(True, calls)

    def test_a_full_cache_still_fetches_new_plays(self):
        newest = 1_800_000_000

        def answer(url):
            self.assertEqual(parse_qs(urlparse(url).query)["from"], [str(newest + 1)])
            return self.page([newest + 60, newest + 30], 1)

        with TemporaryDirectory() as folder, mock.patch("ecosystem.studio.sources.MAX_PLAYS", 5):
            found = sources(folder, FakeWeb({"https://ws.audioscrobbler.com/": answer}), keys="LASTFM_API_KEY=key\n")
            found.home.mkdir(parents=True, exist_ok=True)
            archive_store(found.lastfm_cache("listener"), [(newest - n, "Band", "LP", f"Song {n}") for n in range(8)], limit=None)
            found.lastfm_cache("listener").with_suffix(".complete").touch()
            rows = found.lastfm_sync("listener", pause=0)
            self.assertEqual((len(rows), rows[-1][0]), (10, newest + 60))
            self.assertEqual(found.cached_plays("listener"), rows)

    def test_more_than_a_hundred_thousand_plays_are_kept_and_shown(self):
        plays = [(1_500_000_000 + n, "Band", "LP", "Song") for n in range(100_002)]
        with TemporaryDirectory() as folder:
            found = sources(folder)
            found.home.mkdir(parents=True, exist_ok=True)
            store = found.lastfm_cache("listener")
            self.assertEqual(len(archive_store(store, plays, limit=None)), 100_002)
            self.assertEqual(len(found.cached_plays("listener")), 100_002)
            self.assertEqual(listening_summary(plays, limit=None)[0]["Band"], 100_002)
            for refused in (lambda: archive_store(store), lambda: listening_summary(plays)):
                with self.assertRaisesRegex(ValueError, "100,000"):
                    refused()

    def test_a_later_sync_that_drops_out_leaves_no_gap(self):
        first, answers = 1_800_000_000, []

        def answer(url):
            page = int(parse_qs(urlparse(url).query)["page"][0])
            answers.append(page)
            if len(answers) == 2:
                return RemoteError("dropped")
            return self.page([first + 5_000 - n for n in range(5_000)] if page == 1 else [first + 1], 2)

        with TemporaryDirectory() as folder:
            found = sources(folder, FakeWeb({"https://ws.audioscrobbler.com/": answer}), keys="LASTFM_API_KEY=key\n")
            found.home.mkdir(parents=True, exist_ok=True)
            archive_store(found.lastfm_cache("listener"), [(first, "Band", "LP", "Song")])
            found.lastfm_cache("listener").with_suffix(".complete").touch()
            with self.assertRaises(RemoteError):
                found.lastfm_sync("listener", pause=0)
            self.assertEqual(len(found.cached_plays("listener")), 1)

    def test_bad_usernames_and_missing_keys_are_explained(self):
        with TemporaryDirectory() as folder:
            found = sources(folder)
            with self.assertRaises(ValueError):
                found.lastfm_sync("../etc")
            with self.assertRaises(LookupError):
                found.lastfm_sync("listener")


NODE = {"version": {"semver": "4.2.2"}, "lavaplayer": "2.2.6", "sourceManagers": ["soundcloud"],
        "plugins": [{"name": "dizzybot-sources", "version": "1.1.1"}]}
STATS = {"players": 4, "playingPlayers": 3, "uptime": 90_000_000, "memory": {"used": 400 * 1_048_576},
         "cpu": {"lavalinkLoad": 0.12}, "frameStats": {"deficit": 2}}


def studio(start, found):
    from ecosystem.__main__ import ROOT
    from ecosystem.studio.launch import build

    return build(start, root=ROOT, reduced_motion=True, sources=found)


@unittest.skipUnless(all(find_spec(name) for name in ("numpy", "textual")), "needs console dependencies")
class LiveRoomTests(unittest.TestCase):
    def test_rooms_switch_to_the_bot_database_and_say_so(self):
        async def drive():
            with TemporaryDirectory() as folder:
                path = Path(folder) / "actualic.sqlite3"
                bot_database(path)
                app = studio("timeline", sources(folder, database=str(path)))
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    timeline, composer = app.rooms["timeline"], app.rooms["composer"]
                    self.assertTrue(timeline.live)
                    self.assertEqual(timeline.source, "bot database · 1 server")
                    self.assertEqual(len({day for day, _, _ in timeline.rows}), 2)
                    self.assertIn("2 days", app.query_one("#lanes").border_subtitle)
                    self.assertTrue(composer.live)
                    self.assertEqual(composer.payload["rules"][0]["match"], "rules")
                    self.assertEqual(composer.source, "bot database · server …7890")
                    archive = app.rooms["archive"]
                    self.assertFalse(archive.live)
                    self.assertEqual(archive.hint, "press u to use your Last.fm")

        asyncio.run(drive())

    def test_frequencies_reads_the_node_and_shows_when_it_stops_answering(self):
        async def drive():
            with TemporaryDirectory() as folder:
                web = FakeWeb({"http://127.0.0.1:2333/v4/info": NODE, "http://127.0.0.1:2333/v4/stats": STATS})
                app = studio("frequencies", sources(folder, web, keys="LAVALINK_PASSWORD=pw\n"))
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    room = app.rooms["frequencies"]
                    self.assertTrue(room.live)
                    self.assertEqual(room.source, "Lavalink · 127.0.0.1:2333")
                    self.assertEqual(list(room.history), [{"playing": 3, "players": 4, "cpu": 12.0, "memory": 400,
                                                           "deficit": 2}])
                    self.assertEqual(str(room.status()), "3 playing")
                    self.assertFalse(app.query_one("#queue-box").display)
                    self.assertIn("frames dropped", str(app.query_one("#load").content))
                    self.assertTrue(all(h["Authorization"] == "pw" for _, h in web.asked))
                    web.answers.clear()
                    room.poll()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertEqual(str(room.status()), "offline")
                    self.assertIn("UNREACHABLE", str(app.query_one("#health").content))

        asyncio.run(drive())

    def test_a_node_that_never_answers_shows_no_samples_and_says_why(self):
        async def drive():
            with TemporaryDirectory() as folder:
                app = studio("frequencies", sources(folder, keys="LAVALINK_PASSWORD=pw\n"))
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    room = app.rooms["frequencies"]
                    self.assertFalse(room.live)
                    self.assertEqual(room.source, "no live data")
                    self.assertEqual((len(room.history), room.report["queue"]), (0, []))
                    self.assertEqual(str(room.status()), "no node")
                    self.assertIn("no node at 127.0.0.1:2333", room.hint)
                    self.assertIn("NOT CONNECTED", str(app.query_one("#health").content))

        asyncio.run(drive())

    def test_no_room_shows_samples_when_nothing_can_be_reached(self):
        async def drive():
            with TemporaryDirectory() as folder:
                app = studio("home", sources(folder))
                async with app.run_test(size=(140, 44)) as pilot:
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    rooms = app.rooms
                    self.assertNotIn("sample data", {room.source for room in rooms.values()})
                    self.assertEqual((rooms["archive"].rows, rooms["timeline"].rows, rooms["museum"].versions), ([], [], []))
                    self.assertEqual(rooms["composer"].payload["rules"], [])
                    self.assertEqual(rooms["atlas"].snapshots[-1]["channels"], [])
                    for number in range(1, 9):
                        await pilot.press(str(number))
                        await pilot.pause()

        asyncio.run(drive())

    def test_a_bot_on_the_server_fills_its_rooms(self):
        class Server:
            def read(self, bot, what):
                return {"events": [[{"date": "2026-12-01", "kind": "recovery", "count": 2}], 1],
                        "rules": [["1234567890", [RULE]]], "node": {"info": NODE, "stats": STATS}}[what]

        async def drive():
            with TemporaryDirectory() as folder:
                found = sources(folder)
                found.server = Server()
                app = studio("frequencies", found)
                async with app.run_test(size=(140, 44)) as pilot:
                    await pilot.pause()
                    await app.workers.wait_for_complete()
                    await pilot.pause()
                    shown = {key: app.rooms[key].source for key in ("frequencies", "timeline", "composer")}
                    self.assertEqual(shown, {"frequencies": "Lavalink · production server", "timeline": "production · 1 server",
                                             "composer": "production · server …7890"})
                    self.assertTrue(all(app.rooms[key].live for key in shown))
                    room = app.rooms["frequencies"]
                    readings = len(room.history)
                    await pilot.press("7")
                    await pilot.pause()
                    room.tick()
                    await app.workers.wait_for_complete()
                    self.assertEqual(len(room.history), readings)
                    await pilot.press("5")
                    await pilot.pause()
                    room.tick()
                    await app.workers.wait_for_complete()
                    self.assertEqual(len(room.history), readings + 1)
                    found.save(bot="this pc")
                    self.assertIsNone(found.bot())

        asyncio.run(drive())

    def test_atlas_starts_with_a_server_the_bot_is_in(self):
        async def drive():
            with TemporaryDirectory() as folder:
                web = FakeWeb({"https://discord.com/api/v10/users/@me/guilds": [{"id": "5", "name": "Home"}],
                               "https://discord.com/api/v10/guilds/5/roles": [{"id": "5", "name": "@everyone",
                                                                              "permissions": "1024"}],
                               "https://discord.com/api/v10/guilds/5/channels": [{"id": "7", "type": 0, "name": "chat"}],
                               "https://discord.com/api/v10/guilds/5": {"name": "Home"}})
                app = studio("atlas", sources(folder, web, keys="DISCORD_TOKEN=t\n"))
                async with app.run_test(size=(140, 40)) as pilot:
                    for _ in range(3):
                        await pilot.pause()
                        await app.workers.wait_for_complete()
                    await pilot.pause()
                    self.assertTrue(app.rooms["atlas"].source.startswith("Discord · Home · "))

        asyncio.run(drive())

    def test_atlas_opens_saved_snapshots_and_compares_the_last_two(self):
        from ecosystem import samples
        from textual.widgets import Select

        async def drive():
            with TemporaryDirectory() as folder:
                found = sources(folder, keys="DISCORD_TOKEN=t\n", guild="5")
                found.home.mkdir(parents=True, exist_ok=True)
                found.atlas_file("5").write_text(json.dumps({"name": "Home", "snapshots": samples.server_plan()}),
                                                 encoding="utf-8")
                app = studio("atlas", found)
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause()
                    room = app.rooms["atlas"]
                    self.assertTrue(room.live)
                    self.assertTrue(room.source.startswith("Discord · Home · "))
                    self.assertEqual(str(room.status()), "5 changed")
                    room.show_snapshots(samples.server_plan()[-1:])
                    await pilot.pause()
                    self.assertTrue(app.query_one("#compare", Select).is_blank())
                    self.assertNotIn("changed", str(app.query_one("#atlas-summary").content))

        asyncio.run(drive())

    def test_settings_are_saved_from_the_settings_screen(self):
        from textual.widgets import Input

        async def drive():
            with TemporaryDirectory() as folder:
                found = sources(folder)
                app = studio("home", found)
                async with app.run_test(size=(140, 40)) as pilot:
                    await pilot.pause()
                    await pilot.press("s")
                    await pilot.pause()
                    app.screen.query_one("#set-lastfm_user", Input).value = "listener"
                    await pilot.press("ctrl+s")
                    await pilot.pause()
                    self.assertEqual(found.settings["lastfm_user"], "listener")
                    saved = json.loads((found.home / "settings.json").read_text(encoding="utf-8"))
                    self.assertEqual(saved["lastfm_user"], "listener")
                    self.assertIn("Connections", str(app.query_one("#welcome-text").content))

        asyncio.run(drive())


if __name__ == "__main__":
    unittest.main()
