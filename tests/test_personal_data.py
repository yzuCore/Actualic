"""What people can export, and what stays private."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from database.storage import update_record
from tests.fixtures import TempFolderCase


class PersonalDataTests(TempFolderCase):
    def test_personal_export_allows_profile_fields_and_never_loads_sessions(self):
        from community.privacy import export_profile
        from database.storage import update_record

        update_record(self.root / "user_data.json", 1, lambda _: {
            "lastfm_username": "test", "verified": True, "secret": "secret-fixture",
        })
        update_record(self.root / ".lastfm_sessions.json", 1, lambda _: {"token": "session-fixture"})
        update_record(self.root / "passport.json", 1, lambda _: {"bio": "Hello", "private": True})
        data = export_profile(self.root, 1)
        self.assertEqual(data["lastfm_account"], {
            "lastfm_username": "test", "verified": True, "allow_linked_comparison": False,
        })
        self.assertEqual(data["passport"]["bio"], "Hello")
        self.assertIsNone(data["birthday"])
        self.assertNotIn("fixture", str(data))
        update_record(self.root / "birthdays.json", 1, lambda _: {"month": 3, "day": 14})
        self.assertEqual(export_profile(self.root, 1)["birthday"], {"day": 14, "month": 3})

    async def test_private_passport_does_not_query_linked_lastfm(self):
        import json
        from dashboard.tools import passport_response
        from database.storage import update_record

        avatar = NS(with_size=lambda _: NS(url="https://cdn.discordapp.com/avatars/example"))
        member = NS(id=2, display_name="Member", display_avatar=avatar, joined_at=None)
        guild = NS(id=10, unavailable=False, owner_id=1, get_member=lambda _: member)
        bot = NS(user=NS(id=500), get_guild=lambda _: guild, is_owner=AsyncMock(return_value=False),
                 community=NS(enabled=lambda *_: False), lastfm_features=NS(request=AsyncMock()))
        update_record(self.root / "passport.json", 2, lambda _: dict(
            private=True, bio="Personal", artist="Private artist", lastfm=True))
        with patch("dashboard.tools.RUNTIME", self.root):
            result = json.loads((await passport_response(bot, guild, 1, "2")).text)
        self.assertEqual(result["profile"], {})
        self.assertIsNone(result["scrobbles"])
        bot.lastfm_features.request.assert_not_awaited()
