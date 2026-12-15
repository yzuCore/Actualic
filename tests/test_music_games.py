"""Taste battles, listening roasts and guess whose song."""
from time import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from core.command_ui import card
from database.storage import _connection
from lastfm import music_games as games
from lastfm.lastfm_client import LastFmError
from lastfm.listening import clear_index, prepare
from tests.fixtures import LastFmCase


def person(number, name=None, bot=False):
    return NS(id=number, display_name=name or f"P{number}", bot=bot, mention=f"<@{number}>")


def press(number, embeds=()):
    return NS(user=person(number), message=NS(embeds=list(embeds)), edit_original_response=AsyncMock(),
              response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))


def chart(*names):
    return {"topartists": {"artist": [{"name": name, "playcount": "9"} for name in names]}}


class MusicGameTests(LastFmCase):
    def setUp(self):
        super().setUp()
        self.commands = {}

        def register(name, help_text, aliases=()):
            def keep(callback):
                self.commands[name] = callback
                return callback
            return keep
        games.register_music_games(register, self.service)
        self.ctx.author = person(1, "Mocha")
        self.ctx.clean_prefix = "?"
        self.ctx.guild = NS(id=100, chunked=True, members=[person(n) for n in (1, 2, 3, 4)] + [person(9, bot=True)])
        self.ctx.send.return_value = NS(edit=AsyncMock(), embeds=[])

    def listens(self, *members, joined=True):
        now = int(time())
        with _connection(self.root) as db:
            prepare(db)
            for member in members:
                db.execute("INSERT INTO fm_participants VALUES(?,?,?,?,0,'g')", (str(member), f"u{member}", now, now))
                db.execute("INSERT INTO fm_reconciled VALUES(?,'g')", (str(member),))
                db.execute("INSERT INTO fm_listens VALUES(?,?,'aurora',?,'',?)", (str(member), now - 60, f"song {member}", 6))
                db.execute("INSERT INTO fm_listens VALUES(?,?,'old','older song','',99)", (str(member), now - 90 * 86400))
        if joined:
            for member in members:
                games.set_player(self.root, member, True)

    def test_songs_only_come_from_members_who_joined(self):
        self.listens(1, 2)
        self.listens(3, joined=False)
        songs = games.song_choices(self.root, ["1", "2", "3", "4"], int(time()) - 86400 * 30)
        self.assertEqual({row[0]: row[2:] for row in songs}, {"1": ("song 1", 6), "2": ("song 2", 6)})
        with _connection(self.root) as db:
            clear_index(db, 1)
        self.assertFalse(games.set_player(self.root, 1, False))

    async def test_whosong_needs_three_players_then_hides_the_answer(self):
        self.listens(1, 2)
        with self.assertRaises(LastFmError):
            await self.commands["whosong"](self.ctx)
        self.listens(3)
        await self.commands["whosong"](self.ctx)
        sent = self.ctx.send.await_args.kwargs
        self.assertEqual(len(sent["view"].children), 3)
        self.assertNotIn(sent["view"].answer.display_name, sent["embed"].description)

    async def test_joining_needs_the_listening_index(self):
        with self.assertRaises(LastFmError):
            await self.commands["whosong"](self.ctx, "join")
        self.listens(1, joined=False)
        await self.commands["whosong"](self.ctx, "join")
        self.assertTrue(games.set_player(self.root, 1, False))

    async def test_first_right_guess_wins_and_the_listener_cannot_answer(self):
        view = games.WhoseSong([person(1), person(2)], person(1))
        own = press(1)
        await view.children[0].callback(own)
        own.response.send_message.assert_awaited_once()
        wrong = press(3)
        await view.children[1].callback(wrong)
        await view.children[0].callback(wrong)
        self.assertIsNone(view.winner)
        await view.children[0].callback(press(4, [card("Whose?")]))
        self.assertEqual(view.winner.id, 4)

    async def test_battle_shows_nothing_until_accepted(self):
        self.users["2"] = {"lastfm_username": "other", "verified": True}
        await self.commands["tastebattle"](self.ctx, person(2, "Sam"))
        view = self.ctx.send.await_args.kwargs["view"]
        self.request.assert_not_awaited()
        stranger = press(3)
        await view.accept.callback(stranger)
        self.request.assert_not_awaited()
        self.request.side_effect = [chart("Aurora"), chart("Björk")]
        accepted = press(2)
        sent = NS(embeds=[card("Battle", "text")], edit=AsyncMock())
        accepted.edit_original_response.return_value = sent
        await view.accept.callback(accepted)
        view.closing.cancel()
        self.assertEqual([item.label for item in view.children], ["Mocha", "Sam"])
        for voter, choice in ((1, view.vote_first), (3, view.vote_first), (3, view.vote_second), (4, view.vote_second)):
            await choice.callback(press(voter))
        self.assertEqual(view.score(), (0, 2))
        await view.finish()
        self.assertIn("**Sam** has the better taste · 2 to 0", sent.embeds[0].fields[-1].value)

    async def test_battle_needs_two_linked_people(self):
        for target in (person(1), person(2), person(9, bot=True)):
            with self.assertRaises(LastFmError):
                await self.commands["tastebattle"](self.ctx, target)
        self.ctx.send.assert_not_awaited()

    def test_roasts_match_the_listening(self):
        def top(*counts):
            return [{"name": f"Artist {n}", "playcount": str(count)} for n, count in enumerate(counts)]
        text = " ".join(games.roast_lines([{"name": "Song", "playcount": "400"}], top(400, 10), [2] * 12))
        for expected in ("400", "Are you okay?", "98%", "Go to bed"):
            self.assertIn(expected, text)
        self.assertIn("60** artists", " ".join(games.roast_lines([], top(*[2] * 60), [])))
        self.assertEqual(games.roast_lines([], [], []), [])

    async def test_roast_uses_only_your_own_account(self):
        self.request.side_effect = [{"toptracks": {"track": {"name": "Song", "playcount": "9"}}}, chart("Aurora"),
                                    {"recenttracks": {"track": [{"name": "Song", "date": {"uts": "7200"}}]}}]
        await self.commands["fmroast"](self.ctx)
        self.assertEqual({call.kwargs["user"] for call in self.request.await_args_list}, {"tester"})
        self.assertIn("**Song** 9 times", self.ctx.send.await_args.kwargs["embed"].description)
