"""Saved countdowns."""
from tests.fixtures import TempFolderCase
from utilities.service_commands import countdown_jobs


class CountdownTests(TempFolderCase):
    def test_older_countdown_and_retry_cannot_replace_newer_one(self):
        for sequence in [(2, 200, 3000), (2, 199, 3000), (2, 201, 2999)]:
            countdown_jobs(self.root, schedule=sequence)
        countdown_jobs(self.root, finish=(2, 199, 4000))
        self.assertEqual(countdown_jobs(self.root, now=3000), [(2, 200, 3000)])
