"""Profile badges."""
from core.badges import badge_labels, change_badges
from tests.fixtures import TempFolderCase


class BadgeTests(TempFolderCase):
    def test_badges_persist_and_official_badges_are_reserved(self):
        change_badges(self.root, 1, "add", "developer")
        self.assertEqual(change_badges(self.root, 1, "list"), ["developer"])
        self.assertEqual(change_badges(self.root, 2, "list"), [])
        with self.assertRaises(ValueError):
            change_badges(self.root, 1, "add", "official")
        self.assertIn("Actualic Official", badge_labels([], owner=True))
        self.assertIn("Official Bot", badge_labels([], official_bot=True))
        self.assertEqual(change_badges(self.root, 1, "remove", "developer"), [])
