import asyncio
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from database.storage import load_json
from lastfm.listening import ListeningIndex, clear_index
from lastfm.lastfm_client import LastFmError
from database.storage import _connection


def scrobble(name, stamp):
    return {"artist": {"#text": "Artist"}, "name": name, "album": {"#text": "Album"}, "date": {"uts": str(stamp)}}


def paged_history(tracks):
    async def provider(method, **args):
        rows = [item for item in tracks if args["from"] < int(item["date"]["uts"]) < args["to"]]
        page = args["page"]
        return {"recenttracks": {
            "@attr": {"totalPages": str((len(rows) + 99) // 100), "page": str(page)},
            "track": rows[(page - 1) * 100 : page * 100],
        }}
    return provider


class ListeningTests(unittest.IsolatedAsyncioTestCase):
    async def test_empty_review_requires_two_matching_scans_and_clears_only_window(self):
        from lastfm.listening import PAGE_SIZE, parse_page, prepare

        await self.index.participation(7, True)
        await asyncio.to_thread(self.index.checkpoints.begin, str(7), self.index.read_participant(7)[4], 100)
        with _connection(self.root) as db:
            prepare(db)
            db.executemany("INSERT INTO fm_listens VALUES (?,?,?,?,?,?)", [
                ("7", 10, "a", "track", "", 1), ("7", 35, "a", "track", "", 1),
            ])
            db.execute("INSERT OR REPLACE INTO fm_review(member,due,first_stamp,last_stamp,page) VALUES ('7',0,1,20,1)")
            current = self.index.checkpoints.read(db, "7", self.index.read_participant(7)[4])
        result = {"recenttracks": {"@attr": {"page": "1", "perPage": PAGE_SIZE, "total": "0", "totalPages": "0"}, "track": []}}
        counts, more, expected = parse_page(result, 1, 1, 20, strict=True)
        current, _ = self.index.checkpoints.commit_page(current, "review", counts, more, 100, expected)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM fm_listens").fetchone(), (2,))
        self.index.checkpoints.commit_page(current, "review", counts, more, 100, expected)
        with _connection(self.root) as db:
            self.assertEqual(db.execute("SELECT stamp FROM fm_listens").fetchall(), [(35,)])
        del result["recenttracks"]["track"]
        with self.assertRaises(LastFmError):
            parse_page(result, 1, 1, 20, strict=True)

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[2])
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.users = {"7": {"authenticated": True, "lastfm_username": "Tester"}}
        self.service = NS(
            root=self.root,
            users=lambda: self.users,
            write_lock=asyncio.Lock(),
            request=AsyncMock(),
        )
        self.index = ListeningIndex(self.service)

    async def test_opt_in_single_owner_persistence_and_deletion(self):
        import time

        now = int(time.time()) - 20
        entry = {
            "artist": {"#text": "Artist"},
            "name": "Track",
            "album": {"#text": "Album"},
            "date": {"uts": str(now)},
        }
        self.service.request.return_value = {
            "recenttracks": {"@attr": {"totalPages": "1"}, "track": [entry, entry]}
        }
        await self.index.participation(7, True)
        self.users["8"] = {"authenticated": True, "lastfm_username": "tester"}
        with self.assertRaises(LastFmError):
            await self.index.participation(8, True)
        self.assertEqual(await self.index.sync(7), (2, False))
        restarted = ListeningIndex(self.service)
        self.assertEqual(restarted.checkpoints.status(7)["published_plays"], 2)
        for kind, title in (("artist", ""), ("track", "track"), ("album", "album")):
            self.assertEqual(restarted.totals("artist", title, kind)[0][2], 2)
        with _connection(self.root) as db:
            clear_index(db, 7)
        self.assertFalse(restarted.totals("artist", "track", "track"))

    async def test_opt_out_and_rejoin_inflight_sync_cannot_commit(self):
        await self.index.participation(7, True)

        async def result(*args, **kwargs):
            await self.index.participation(7, False)
            await self.index.participation(7, True)
            return {"recenttracks": {"@attr": {"totalPages": "1"}, "track": []}}

        self.service.request.side_effect = result
        with self.assertRaisesRegex(LastFmError, "participation changed"):
            await self.index.sync(7)
        self.assertEqual(self.index.read_participant(7)[2], 0)

    async def test_deleted_profile_cannot_recreate_settings_from_old_view(self):
        from lastfm.lastfm_features import LastFmFeatures

        service = LastFmFeatures(
            NS(), self.root, NS(), self.service.request, self.service.users, None
        )
        stale = service.generation(7)
        unaffected = service.generation(8)
        service.invalidate_generation(7)
        self.assertIs(service.generation(8), unaffected)
        with self.assertRaisesRegex(LastFmError, "expired"):
            await service.update_from_view(stale, 7, "layout", "compact")
        self.assertFalse(load_json(self.root / "lastfm_settings.json"))

    async def test_resumes_over_400_scrobbles_and_does_not_double_count(self):
        from unittest.mock import patch

        now = 1_700_000_000
        stamps = [now - 1 - offset for offset in range(600)]
        stamps[400] = stamps[399]
        tracks = [scrobble("Track", stamp) for stamp in stamps]
        self.service.request.side_effect = paged_history(tracks)
        await self.index.participation(7, True)
        with _connection(self.root) as db:
            db.execute(
                "UPDATE fm_participants SET through=?,partial=1 WHERE member='7'",
                (now - 1,),
            )
            db.execute(
                "INSERT INTO fm_listens VALUES ('7',?,'artist','track','album',399)",
                (now - 1,),
            )
        with patch("lastfm.listening.time.time", return_value=now):
            self.assertEqual(await self.index.sync(7), (0, True))
            tracks.insert(2, scrobble("Late Track", now - 2))
            restarted = ListeningIndex(self.service)
            for _ in range(8):
                _, pending = await restarted.sync(7)
                if not pending:
                    break
            self.assertFalse(pending)
            self.assertEqual(await restarted.sync(7), (0, False))
            self.assertEqual(restarted.totals("Artist", "Track", "track")[0][2], 600)
            self.assertEqual(restarted.totals("Artist", "Late Track", "track")[0][2], 1)
        tracks.insert(0, scrobble("Track", now + 1))
        with patch("lastfm.listening.time.time", return_value=now + 3):
            self.assertEqual(await restarted.sync(7), (1, False))
            self.assertEqual(await restarted.sync(7), (0, False))
            self.assertEqual(restarted.totals("Artist", "Track", "track")[0][2], 601)

    async def test_interruption_commits_only_successful_pages_and_retries(self):
        from unittest.mock import patch

        now = 1_700_000_000
        seen = []

        async def provider(method, **args):
            page = args["page"]
            seen.append(page)
            if page == 2 and seen.count(2) == 1:
                raise LastFmError("rate limited", code=29)
            return {
                "recenttracks": {
                    "@attr": {"totalPages": "2", "page": str(page)},
                    "track": [
                        {
                            "artist": {"#text": "Artist"},
                            "name": "Track",
                            "date": {"uts": str(now - 10 - page)},
                        }
                    ],
                }
            }

        self.service.request.side_effect = provider
        await self.index.participation(7, True)
        with patch("lastfm.listening.time.time", return_value=now):
            with self.assertRaises(LastFmError):
                await self.index.sync(7)
            self.assertEqual(self.index.checkpoints.status(7)["history_page"], 2)
            self.assertGreater(self.index.checkpoints.status(7)["retry_at"], now)
        with patch("lastfm.listening.time.time", return_value=now + 400):
            restarted = ListeningIndex(self.service)
            total = 0
            for _ in range(3):
                published, pending = await restarted.sync(7)
                total += published
                if not pending:
                    break
            self.assertFalse(pending)
            self.assertEqual(total, 2)
            self.assertEqual(restarted.totals("Artist", "Track", "track")[0][2], 2)

    async def test_old_love_interaction_cannot_use_relinked_session(self):
        from lastfm.lastfm_features import LastFmFeatures

        service = LastFmFeatures(
            NS(),
            self.root,
            NS(can_auth=True),
            self.service.request,
            self.service.users,
            None,
        )
        stale = service.generation(7)
        service.invalidate_generation(7)
        with self.assertRaisesRegex(LastFmError, "expired"):
            await service.love(7, "Artist", "Track", True, epoch=stale)
        self.service.request.assert_not_awaited()

    async def test_track_info_refuses_to_publish_controls_after_relink(self):
        from lastfm.lastfm_features import LastFmFeatures

        service = LastFmFeatures(
            NS(), self.root, NS(), self.service.request, self.service.users, None
        )

        async def track(*args, **kwargs):
            service.invalidate_generation(7)
            return {"track": {"name": "Track", "artist": {"name": "Artist"}}}

        self.service.request.side_effect = track
        ctx = NS(author=NS(id=7), send=AsyncMock())
        with self.assertRaisesRegex(LastFmError, "expired"):
            await service.track_info(ctx, "Artist | Track")
        ctx.send.assert_not_awaited()

    async def leaderboard_fixture(self):
        import time
        from lastfm.lastfm_features import LastFmFeatures

        service = LastFmFeatures(
            NS(), self.root, NS(), self.service.request, self.service.users, None
        )
        self.index = ListeningIndex(service)
        await self.index.participation(7, True)
        self.service.request.return_value = {
            "recenttracks": {
                "@attr": {"totalPages": "1"},
                "track": [
                    {
                        "artist": {"#text": "Artist"},
                        "name": "Song",
                        "date": {"uts": str(int(time.time()) - 60)},
                    }
                ],
            }
        }
        await self.index.sync(7)
        service.request.return_value = {"artist": {"name": "Artist"}}
        return NS(
            guild=NS(
                name="Home",
                id=1,
                chunked=True,
                get_member=lambda uid: NS(id=uid, display_name="Display Name"),
            ),
            author=NS(id=9),
            send=AsyncMock(),
        )

    async def test_report_counts_incomplete_participant_without_match(self):
        ctx = await self.leaderboard_fixture()
        self.users["8"] = {"authenticated": True, "lastfm_username": "Other"}
        await self.index.participation(8, True)
        await self.index.report(ctx, "artist", False, "Artist")
        embed = ctx.send.await_args.kwargs["embed"]
        self.assertIn("[Display Name](https://www.last.fm/user/tester)", embed.description)
        self.assertIn("Some members are still syncing", embed.footer.text)
        self.assertFalse(any(field.name == "Indexed lead" for field in embed.fields))

    async def picture(self, kind, query=None, *, albums=True, artist_photo=None, picture=None):
        host = "https://lastfm.freetls.fastly.net/i/u/300x300/"
        star = [{"size": "large", "#text": host + "2a96cbd8b46e442fc41c2b86b821562f.png"}]

        def art(name):
            return [{"size": "large", "#text": f"{host}{name}.jpg"}]

        async def request(method, **params):
            if method == "user.getRecentTracks":
                return {"recenttracks": {"track": [{"artist": {"#text": "Artist"}, "name": "Song",
                                                    "album": {"#text": "Record"}, "image": art("playing")}]}}
            if method == "artist.getTopAlbums":
                self.assertEqual(params["artist"], "Artist")
                return {"topalbums": {"album": [{"image": star}, {"image": art("top")}]}} if albums else {}
            kind = method.partition(".")[0]
            return {kind: {"name": "Artist" if kind == "artist" else "Song", "artist": {"#text": "Artist"},
                           "image": art(artist_photo) if artist_photo else star}}

        ctx = await self.leaderboard_fixture()
        service = self.index.service
        service.request = AsyncMock(side_effect=request)
        service.account = lambda _: "tester"
        service.artwork_colours.get = AsyncMock(side_effect=lambda url: 0x123456 if url else None)
        service.artwork_colours.resolution = AsyncMock(return_value=0)
        service.bot.stats_fm = NS(artist=AsyncMock(
            **{"side_effect": picture} if isinstance(picture, Exception) else {"return_value": (picture, [])}))
        await self.index.report(ctx, kind, False, query)
        url = ctx.send.await_args.kwargs["embed"].thumbnail.url
        return url and url.rpartition("/")[2].removesuffix(".jpg")

    async def test_artist_cards_show_the_artist_not_the_song_playing(self):
        self.assertEqual(await self.picture("artist"), "top")
        self.assertEqual(await self.picture("artist", "Artist"), "top")
        self.assertEqual(await self.picture("artist", artist_photo="photo"), "photo")
        self.assertIsNone(await self.picture("artist", albums=False))

    async def test_artist_cards_prefer_a_real_picture_over_an_album_cover(self):
        face = "https://i.scdn.co/image/face"
        self.assertEqual(await self.picture("artist", picture=face), "face")
        self.assertEqual(await self.picture("artist", picture=face, artist_photo="photo"), "photo")
        self.assertEqual(await self.picture("artist", picture=TimeoutError()), "top")
        self.assertEqual(await self.picture("track", picture=face), "playing")

    async def test_track_and_album_cards_keep_the_cover_of_the_song(self):
        self.assertEqual(await self.picture("track"), "playing")
        self.assertEqual(await self.picture("album"), "playing")

    async def test_pending_report_drops_revoked_snapshot(self):
        ctx = await self.leaderboard_fixture()
        snapshot = asyncio.Event()
        resume = asyncio.Event()
        original = asyncio.to_thread

        async def delayed(func, *args):
            result = await original(func, *args)
            if func == self.index.totals:
                self.assertEqual(result[0][:3], ("7", "tester", 1))
                snapshot.set()
                await resume.wait()
            return result

        with patch("lastfm.listening.asyncio.to_thread", side_effect=delayed):
            pending = asyncio.create_task(
                self.index.report(ctx, "artist", False, "Artist")
            )
            try:
                await asyncio.wait_for(snapshot.wait(), 3)
                await self.index.participation(7, False)
            finally:
                resume.set()
                await pending

        embed = ctx.send.await_args.kwargs["embed"]
        self.assertNotIn("tester", embed.description)
        self.assertIn("No recently synced listeners", embed.description)

    async def test_report_rejects_requester_relink_while_loading(self):
        ctx = await self.leaderboard_fixture()

        async def changed(*args):
            self.index.service.invalidate_generation(ctx.author.id)
            return None

        self.index.service.artwork_colours.get = AsyncMock(side_effect=changed)
        self.index.service.artwork_colours.resolution = AsyncMock(return_value=0)
        with self.assertRaisesRegex(LastFmError, "expired"):
            await self.index.report(ctx, "artist", False, "Artist")
        ctx.send.assert_not_awaited()


class LinkStorageTests(unittest.TestCase):
    def test_profile_and_protected_session_rollback_together(self):
        from lastfm.lastfm_features import LastFmFeatures

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            root = Path(tmp)
            target = NS(
                root=root, sessions=NS(protector=NS(protect=lambda _: "encrypted"))
            )
            with _connection(root) as db:
                db.execute("""CREATE TRIGGER fail_session BEFORE INSERT ON state
                    WHEN NEW.collection='.lastfm_sessions.json'
                    BEGIN SELECT RAISE(FAIL,'fixture'); END""")
            with self.assertRaises(OSError):
                LastFmFeatures.persist_link(
                    target, 7, "tester", "secret", {"authenticated": True}
                )
            self.assertFalse(load_json(root / "user_data.json"))
            self.assertFalse(load_json(root / ".lastfm_sessions.json"))

    def test_case_edits_are_guild_scoped_and_audited(self):
        from database import cases

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            root = Path(tmp)
            cases.append(root, 100, 7, {"reason": "before"})
            cases.append(root, 101, 7, {"reason": "before"})
            self.assertTrue(cases.edit_reason(root, 100, 7, 1, 9, "after", "timestamp"))
            self.assertEqual(cases.search_reasons(root, 100, "AFTER")[0][:2], ("7", 1))
            self.assertFalse(cases.search_reasons(root, 101, "after"))
            with _connection(root) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT prior_reason,new_reason FROM moderation_case_edits"
                    ).fetchone(),
                    ("before", "after"),
                )

    def test_edit_history_is_scoped_and_pruned(self):
        from database import cases

        with tempfile.TemporaryDirectory(
            dir=Path(__file__).resolve().parents[2]
        ) as tmp:
            root = Path(tmp)
            for guild in (100, 101):
                cases.append(root, guild, 7, {"reason": "original"})
                cases.edit_reason(root, guild, 7, 1, 9, "earlier", "2023-01-01")
                cases.edit_reason(root, guild, 7, 1, 9, "current", "2026-01-01")
            cutoff = "2025-01-01"
            cases.prune_case_history(root, cutoff)
            self.assertEqual(
                cases.read_edit_history(root, 100, 7, 1, cutoff),
                [("9", "2026-01-01", "earlier", "current")],
            )
            self.assertFalse(cases.read_edit_history(root, 102, 7, 1, cutoff))
            self.assertEqual(cases.read(root, 100, 7)[0]["reason"], "current")
