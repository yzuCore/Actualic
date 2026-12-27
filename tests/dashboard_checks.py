import asyncio
import json
import unittest
from time import monotonic
from types import SimpleNamespace as NS

from tests.sample_server import (ACTUALIC, ALERTS, ARTISTS, GAMERS, GENERAL, GUILD, HELPER, INFO, MEMBER, MODS, OWNER, SHOWCASE, VOICE_AREA,
                                 open_sample)

from aiohttp import web

from dashboard import settings
from dashboard.server import Dashboard

A, G, S = str(ALERTS), str(GENERAL), str(SHOWCASE)
ON, OFF = {"on": True}, {"on": False}
SAVES = [
    ("alerts", {"channel": A}),
    *(("antinuke", value) for value in ({"mode": "alerts", "level": "harsh"}, {"mode": "alerts", "level": "custom"}, {"mode": "off"})),
    ("threshold", {"count": 4, "seconds": 25}),
    ("antinuke", {"mode": "alerts", "level": "custom"}),
    *(("spam", value) for value in ({"mode": "alerts"}, {"mode": "delete"}, {"mode": "timeout", "length": "1h"}, {"mode": "off"})),
    *(("raid", value) for value in ({"mode": "contain", "count": 12, "seconds": 45}, {"mode": "off"})),
    ("spam-limits", {"mentions": 5, "repeats": 5, "seconds": 10}),
    ("integrations", {"bots": True, "webhooks": True, "contain": False, "guard": True}),
    ("integrations", {"bots": False, "webhooks": False, "contain": False, "guard": False}),
    ("word-filter", ON), ("word-filter", OFF),
    ("recovery", {"mode": "approval"}), ("recovery", {"mode": "auto"}), ("recovery", {"mode": "off"}),
    ("honeypot", ON), ("honeypot-action", {"action": "timeout", "length": "2h"}), ("honeypot-action", {"action": "alert"}), ("honeypot", OFF),
    ("welcome", {"on": True, "channel": G, "message": "Hello {user}, \"welcome\" to {server}!", "style": "text"}), ("welcome", OFF),
    ("goodbye", {"on": True, "channel": G, "message": "Bye {user}", "style": "embed"}),
    ("level-message", {"message": "{user} is level {level} now"}), ("level-pace", {"seconds": 90}),
    ("applications", {"mode": "open", "questions": "Why you?\nWhat's your timezone?"}), ("applications", {"mode": "off"}),
    ("starboard", {"on": True, "channel": S, "emoji": "⭐", "count": 4}), ("starboard", OFF),
    ("clownboard", {"on": True, "channel": S, "emoji": "🤡", "count": 2}), ("clownboard", OFF),
    ("voice-setup", {"on": True, "panel": G, "category": str(VOICE_AREA)}), ("voice-name", {"name": "The {user} show"}),
    ("prefix", {"prefix": "!"}),
    ("event-log", {"on": True, "channel": A, "events": ["ban", "delete", "kick"]}), ("event-log", OFF),
    ("insights", ON), ("insights", OFF), ("snipe", ON),
    ("snipe-access", {"who": "mods"}), ("snipe-access", {"who": "roles", "roles": [str(MODS), str(ARTISTS)]}), ("snipe-access", {"who": "everyone"}),
    ("snipe-limits", {"seconds": 600, "channels": [G, S]}), ("snipe-limits", {"seconds": 300, "channels": []}), ("snipe", OFF),
    ("xp-expiry", {"days": 90}),
]
ACTIONS = [
    ("exempt", {"action": "add", "kind": "role", "role": str(ARTISTS)}, "Artists"),
    ("exempt", {"action": "add", "kind": "member", "member": str(MEMBER)}, "Alex"),
    ("exempt", {"action": "remove", "kind": "role", "role": str(ARTISTS)}, "Alex"),
    ("quarantine-staff", {"action": "add", "role": str(MODS)}, "Moderators"),
    ("saved-availability", {"mode": "off"}, ""),
    ("saved-length", {"scope": "server", "length": "7d"}, ""),
    ("saved-length", {"scope": "category", "category": str(INFO), "length": "forever"}, ""),
    ("saved-length", {"scope": "channel", "channel": G, "length": "-1"}, ""),
    ("response", {"command": "ban", "style": "title", "value": "Gone"}, "ban: title"),
    ("sticky", {"action": "set", "channel": G, "message": "Read the rules"}, "#general"),
    ("sticky", {"action": "clear", "channel": G}, "None yet"),
    ("voice-remove", {}, ""),
]
POSTS = [
    ("role-panel", {"kind": "button", "roles": [str(ARTISTS), str(GAMERS)]}),
    ("ticket-panel", {"category": str(INFO), "staff": str(MODS), "message": "Need a hand?"}),
    ("security-setup", {}), ("antinuke-setup", {}),
]


class RealCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bot, self.guild, self.posted = await open_sample()
        self.site = Dashboard(self.bot, "http://127.0.0.1:8765")
        self.site.sessions.update(owner=(monotonic() + 600, OWNER, "csrf"), helper=(monotonic() + 600, HELPER, "csrf"))
        for command in self.bot.walk_commands():
            command._buckets._cooldown = None

    async def save(self, key, values, channel="", who="owner"):
        self.site.limits.clear()
        body = {"setting": key, "values": values, "channel": channel}
        request = NS(cookies={"actualic": who}, method="POST", path=f"/api/guild/{GUILD}", match_info={"gid": str(GUILD)},
                     headers={"Origin": self.site.origin, "X-CSRF": "csrf"}, json=lambda: asyncio.sleep(0, body))
        try:
            return json.loads((await asyncio.wait_for(self.site.api(request), 10)).text)
        except web.HTTPException as error:
            error.add_note(error.text)
            raise

    def card(self, key):
        return next(card for card in settings.described(self.bot, self.guild) if card["key"] == key)

    async def test_every_setting_saves_through_its_command(self):
        shown = {card["key"] for card in settings.described(self.bot, self.guild)}
        self.assertEqual(shown, set(settings.BY_KEY), "a card's command isn't loaded")
        modules = [key for key in shown if key.startswith("module-")]
        covered = {key for key, *_ in (*SAVES, *ACTIONS, *POSTS)} | set(modules) | {"panic"}
        self.assertEqual(shown - covered, set(), "add the new card to this check")

        await self.missing_set_up_is_explained()
        await self.settings_save_and_read_back()
        await self.modules_switch_on_and_off(modules)
        await self.actions_and_posts_work()
        await self.quarantine_is_confirmed_in_discord()
        await self.problems_change_nothing()
        await self.only_the_owner_can_save()

    async def missing_set_up_is_explained(self):
        with self.subTest("a missing alert channel points at its own setting"):
            for key, values in (("spam", {"mode": "alerts"}), ("word-filter", ON), ("recovery", {"mode": "auto"}), ("antinuke", {"mode": "alerts", "level": "light"})):
                with self.assertRaises(web.HTTPBadRequest) as caught:
                    await self.save(key, values)
                self.assertIn("under Protection", caught.exception.text)
            with self.assertRaises(web.HTTPBadRequest) as caught:
                await self.save("voice-name", {"name": "Room"})
            self.assertEqual(caught.exception.text, "Turn on voice rooms first.")

    async def settings_save_and_read_back(self):
        for key, values in SAVES:
            with self.subTest(setting=key, values=values):
                self.posted.clear()
                current = self.card(key)["values"]
                reply = await self.save(key, {**current, **values})
                self.assertTrue(reply["saved"], reply["message"])
                self.assertEqual({name: self.card(key)["values"][name] for name in values}, values)
                answers = [m for m in self.posted if m.channel.id == GENERAL and key not in {"voice-setup"}]
                self.assertEqual(answers, [], "a dashboard change posted in the server")

    async def modules_switch_on_and_off(self, modules):
        for key in modules:
            for value in (ON, OFF, ON):
                with self.subTest(module=key, value=value):
                    reply = await self.save(key, value)
                    self.assertTrue(reply["saved"], reply["message"])
                    self.assertEqual(self.card(key)["values"], value)

    async def actions_and_posts_work(self):
        for key, values, state in ACTIONS:
            with self.subTest(action=key, values=values):
                reply = await self.save(key, values)
                self.assertTrue(reply["saved"], reply["message"])
                self.assertNotRegex(reply["message"], r"[`*]|<[#@]")
                if state:
                    self.assertIn(state, " ".join(self.card(key)["state"]))
        for key, values in POSTS:
            with self.subTest(post=key):
                self.posted.clear()
                with self.assertRaisesRegex(web.HTTPBadRequest, ""):
                    await self.save(key, values)
                reply = await self.save(key, values, channel=G)
                self.assertIn("#general", reply["message"])
                self.assertTrue(self.posted)

    async def quarantine_is_confirmed_in_discord(self):
        with self.subTest("quarantine is confirmed in Discord"):
            self.posted.clear()
            reply = await self.save("antinuke", {"mode": "quarantine", "level": "medium"}, channel=A)
            self.assertIn("#staff-alerts", reply["message"])
            self.assertTrue(self.posted)
            self.assertNotEqual(self.card("antinuke")["values"]["mode"], "quarantine")

    async def problems_change_nothing(self):
        with self.subTest("problems are explained and change nothing"):
            for key, values, words in (("level-pace", {"seconds": 5}, "15 to 3,600"), ("spam", {"mode": "nonsense"}, "choose from the list"),
                                       ("prefix", {"prefix": "a b"}, "spaces"), ("alerts", {"channel": str(GENERAL)}, "")):
                before = self.card(key)["values"]
                with self.assertRaises(web.HTTPBadRequest) as caught:
                    await self.save(key, values)
                self.assertIn(words, caught.exception.text)
                self.assertNotRegex(caught.exception.text, r"[`*]|^400: |That didn't work")
                self.assertEqual(self.card(key)["values"], before)
            await self.save("voice-setup", {"on": False})
            for key in ("nope", "panic", None, ["alerts"]):
                with self.assertRaises(web.HTTPBadRequest):
                    await self.save(key, {})

    async def only_the_owner_can_save(self):
        with self.subTest("only the owner can save"):
            with self.assertRaises(web.HTTPForbidden):
                await self.save("prefix", {"prefix": "$"}, who="helper")

        with self.subTest("IDs are sent as text and names are shown"):
            page = json.dumps(settings.described(self.bot, self.guild))
            self.assertNotRegex(page, r"(?<![\"\d])\d{17,}")
            self.assertEqual(self.bot.community.config(GUILD + 1), {})
            self.assertIsNotNone(self.guild.get_role(ACTUALIC))


if __name__ == "__main__":
    unittest.main()
