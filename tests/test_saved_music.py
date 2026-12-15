"""Saved queues, playlists and listening history."""
from community.music_library import LIBRARY, add_favourite, edit_playlist, record_play, save_queue
from community.privacy import erase_profile
from core.command_ui import UsageError
from database.storage import _connection, get_record, update_record
from tests.fixtures import CommunityCase, TempFolderCase


class SavedQueueTests(CommunityCase):
    def test_playlist_cannot_overwrite_a_saved_queue(self):
        from community.music_library import save_queue, playlist_name
        from database.storage import get_record

        path = self.root / "music_library.json"
        save_queue(path, 1, "mix", [["track", "Title"]])
        with self.assertRaisesRegex(UsageError, "already exists"):
            save_queue(path, 1, "mix", [["new", "Replacement"]])
        self.assertEqual(get_record(path, 1)["queues"]["mix"], [["track", "Title"]])
        with self.assertRaisesRegex(UsageError, "already used for your favourite tracks"):
            playlist_name("Favourites")


class MusicLibraryTests(TempFolderCase):
    def test_music_library_is_private_bounded_and_history_is_opt_in(self):
        path = self.root / LIBRARY
        save_queue(path, 15, "mix", [("audio", "Track")])
        add_favourite(path, 15, ("audio", "Track"))
        add_favourite(path, 15, ("audio", "Track"))
        record_play(path, 15, "Untracked")
        self.assertIsNone(get_record(path, 16))
        self.assertNotIn("history", get_record(path, 15))
        self.assertEqual(len(get_record(path, 15)["favourites"]), 1)
        update_record(path, 15, lambda current: dict(current, keep_history=True))
        for play in range(22):
            record_play(path, 15, str(play))
        self.assertEqual(len(get_record(path, 15)["history"]), 20)
        with _connection(self.root) as db:
            db.execute("CREATE TABLE activity(member INTEGER)")
        erase_profile(self.root, 15)
        self.assertIsNone(get_record(path, 15))

    def test_library_edit_keeps_other_playlists_and_users(self):
        path = self.root / "music_library.json"
        save_queue(path, 1, "original", [["id1", "One"], ["id2", "Two"]])
        save_queue(path, 2, "original", [["id3", "Three"]])
        edit_playlist(path, 1, "original", rename="new")
        edit_playlist(path, 1, "new", position=1)
        self.assertEqual(get_record(path, 1)["queues"], {"new": [["id2", "Two"]]})
        self.assertEqual(
            get_record(path, 2)["queues"], {"original": [["id3", "Three"]]}
        )
