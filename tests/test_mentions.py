import re
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from community.settings import render_mention
from core.command_ui import with_names
from dashboard.settings import plain
from dashboard.tools import xp_roles_change, xp_roles_response
from tests.support import Guild
from utilities.fun_commands import FunCommands

ROOT = Path(__file__).resolve().parents[1]
FOLDERS = ("community", "core", "lastfm", "moderation", "security", "utilities")
NAMED = re.compile(r"""\{(?:safe\()?[\w.]*\b(?:voice|channel|room|role|verified)\.name\b|["'][#@]["'] \+ [\w.]*\.name\b""")
NAMES_NEEDED = {"onboarding.py": 1, "privacy.py": 1, "quarantine_records.py": 2, "permission_doctor.py": 4}


class MentionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.guild = Guild()
        self.guild.get_channel = lambda number: NS(name="general") if number == 20 else None

    def test_replies_mention_channels_and_roles_instead_of_naming_them(self):
        found = {}
        for folder in FOLDERS:
            for path in (ROOT / folder).glob("*.py"):
                if count := len(NAMED.findall(path.read_text(encoding="utf-8-sig"))):
                    found[path.name] = count
        self.assertEqual(found, NAMES_NEEDED, "Use .mention, or add the file here if Discord can't show one there.")

    def test_mentions_become_names_outside_discord(self):
        self.assertEqual(with_names(self.guild, "<@4> <@!4> <@&10> <#20> *hi*"), "Member 4 Member 4 @Role 10 #general *hi*")
        self.assertEqual(with_names(self.guild, "<@7> <@&7> <#7>"), "someone @someone #someone")
        self.assertEqual(plain(self.guild, "✅ **Saved** in <#20>."), "Saved in #general.")

    def test_level_up_messages_mention_the_member(self):
        member = NS(display_name="{level}", mention="<@4>", guild=NS(name="Here", member_count=2))
        self.assertEqual(render_mention("{user} reached level {level} in {server}", member, level=3),
                         "<@4> reached level 3 in Here")

    async def test_dashboard_shows_names_for_xp_roles(self):
        row = {"level": 5, "problems": ["Remove the overrides in <#20>."]}
        service = NS(rows=AsyncMock(return_value=[row]), choices=Mock(return_value=[dict(row, name="Cool")]),
                     set=AsyncMock(return_value="Members who reach level 5 will get <@&10>."))
        bot = NS(level_rewards=service, community=NS(enabled=lambda *_: True, config=lambda _: {}))
        page = (await xp_roles_response(bot, self.guild, 99)).text
        self.assertEqual(page.count("#general"), 2)
        self.assertNotIn("<#", page)
        saved = await xp_roles_change(bot, self.guild, 99, {"op": "set", "level": 5, "role": "10"}, None)
        self.assertIn("will get @Role 10.", saved.text)

    async def test_hugs_mention_both_people_without_a_ping(self):
        cog = FunCommands(None, None)
        ctx = NS(author=self.guild.members[4], guild=self.guild, send=AsyncMock())
        await cog.act(ctx, "hug", ctx.author)
        sent = ctx.send.await_args
        self.assertIn("<@4>", sent.kwargs["embed"].description)
        self.assertEqual(sent.args, ())


if __name__ == "__main__":
    unittest.main()
