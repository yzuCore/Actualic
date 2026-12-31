from io import BytesIO
import random
from time import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image

from core.command_ui import BriefUsageError, card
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
        self.ctx.clean_prefix = "."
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
        self.assertIn("<@2> has the better taste · 2 to 0", sent.embeds[0].fields[-1].value)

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


class GuessTests(LastFmCase):
    def test_answers_forgive_small_typing_mistakes(self):
        for guess, answer in (("the weeknd", "The Weeknd"), ("weeknd", "The Weeknd"), ("beyonce", "Beyoncé"), ("pink", "P!nk"),
                              ("lana dle rey", "Lana Del Rey"), ("tyler the creator", "Tyler, The Creator"), ("abba", "ABBA")):
            self.assertTrue(games.matches(guess, [answer]), guess)
        for guess, answer in (("abbo", "ABBA"), ("1988", "1989"), ("blink 183", "blink-182"), ("drake", "Lana Del Rey"), ("", "ABBA")):
            self.assertFalse(games.matches(guess, [answer]), guess)

    def test_albums_can_be_named_without_their_edition(self):
        for name, short in (("Midnights (3am Edition)", "Midnights"), ("Blue - EP", "Blue"), ("Red [Deluxe] (Live)", "Red"),
                            ("(untitled)", "(untitled)")):
            self.assertEqual(games.album_title(name), short)

    def test_jumbled_names_keep_their_letters_and_shape(self):
        for seed in range(20):
            mixed = games.jumbled("Lana Del Rey-X", random.Random(seed))
            self.assertEqual(sorted(mixed), sorted("LANA DEL REY-X"))
            self.assertEqual([mixed[4], mixed[8], mixed[12]], [" ", " ", "-"])
            self.assertFalse(set(mixed.split()) & {"LANA", "DEL", "REY-X"})

    def test_hints_never_say_the_answer_outright(self):
        info = {"tags": {"tag": [{"name": "Aurora"}, {"name": "art pop"}]}, "stats": {"listeners": "9000"},
                "similar": {"artist": [{"name": "Aurora & Friends"}, {"name": "Sigrid"}]}}
        tracks = {"toptracks": {"track": [{"name": "Aurora Theme"}, {"name": "Runaway"}]}}
        clues = games.artist_clues("Aurora", {"playcount": "1"}, 4, info, tracks, {})
        self.assertFalse([clue for clue in clues if "aurora" in clue.casefold()])
        self.assertIn("**1** time,", clues[0])
        self.assertIn("**#4**", clues[0])
        text = " ".join(clues)
        for expected in ("art pop", "9,000", "Fans also like **Sigrid**", "Runaway", "Starts with **A**"):
            self.assertIn(expected, text)

    def test_covers_get_sharper_with_every_hint(self):
        self.assertEqual(len(games.BLOCKS), games.SPARE + 1)
        self.assertEqual(sorted(set(games.BLOCKS)), list(games.BLOCKS))
        picture = BytesIO()
        Image.effect_noise((300, 300), 90).convert("RGB").save(picture, "PNG")
        with Image.open(games.pixelated(picture.getvalue(), 7)) as hidden:
            self.assertLessEqual(len(hidden.getcolors(262144)), 49)


class GameCase(LastFmCase):
    def setUp(self):
        super().setUp()
        self.service.bot = NS(lastfm_service=self.service)
        self.cog = games.GuessingGames(self.service.bot, self.root)
        self.ctx.author, self.ctx.clean_prefix, self.ctx.channel = person(1, "Mocha"), ".", NS(id=5)
        self.sent = self.ctx.send.return_value = NS(edit=AsyncMock())

        async def answer(method, **params):
            return {"user.getTopArtists": {"topartists": {"artist": [{"name": "Lana Del Rey", "playcount": "50"}]}},
                    "artist.getInfo": {"artist": {"stats": {"listeners": "5000"}}}}.get(method, {})
        self.request.side_effect = answer

    def tearDown(self):
        for running in self.cog.rounds.values():
            running.clock.cancel()

    async def say(self, number, text):
        message = NS(author=person(number), content=text, channel=self.ctx.channel, add_reaction=AsyncMock())
        await self.cog.on_message(message)
        return [call.args[0] for call in message.add_reaction.await_args_list]



class RoundTests(GameCase):
    async def test_jumble_marks_answers_and_the_first_right_one_wins(self):
        await self.cog.play(self.ctx, "jumble")
        embed, running = self.ctx.send.await_args.kwargs["embed"], self.cog.rounds[5]
        self.assertNotIn("lana del rey", embed.description.casefold())
        self.assertEqual(embed.description.count("\n- ") + embed.description.startswith("- "), 3)
        self.assertLessEqual(abs(running.ends - time() - 25), 2)
        self.assertEqual(await self.say(2, "drake"), ["❌"])
        self.assertEqual(await self.say(2, ".help"), [])
        self.assertEqual(await self.say(3, "lana del ray"), ["✅"])
        await running.finish("Got it", person(3))
        for _ in range(100):
            if self.sent.edit.await_count:
                break
            await games.asyncio.sleep(0.01)
        self.assertIn("Lana Del Rey", self.sent.edit.await_args.kwargs["embed"].description)
        self.assertEqual([item.label for item in self.sent.edit.await_args.kwargs["view"].children], ["Play again"])
        self.assertEqual(self.cog.rounds, {})
        self.assertEqual(games.member_scores(self.root, 100, 3)["jumble"][:4], (1, 1, 1, 1))
        self.assertEqual(games.member_scores(self.root, 100, 1)["jumble"][:4], (1, 0, 0, 0))
        self.assertEqual(await self.say(2, "lana del rey"), [])

    async def test_hints_run_out_and_only_the_starter_can_use_them(self):
        await self.cog.play(self.ctx, "jumble")
        running = self.cog.rounds[5]
        running.puzzle.clues = [f"Clue {number}" for number in range(20)]
        self.assertFalse(await running.interaction_check(press(2)))
        for _ in range(10):
            await running.hint.callback(NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock()))
        self.assertEqual(running.asked, 8)
        self.assertTrue(running.hint.disabled)
        self.assertIn("Clue 10", running.embed().description)
        self.assertNotIn("Clue 11", running.embed().description)

    async def test_giving_up_or_running_out_of_time_shows_the_answer(self):
        await self.cog.play(self.ctx, "jumble")
        with self.assertRaises(BriefUsageError):
            await self.cog.play(self.ctx, "jumble")
        await self.cog.rounds[5].give_up.callback(NS(response=NS(defer=AsyncMock())))
        self.assertIn("gave up", self.sent.edit.await_args.kwargs["embed"].title)
        await self.cog.play(self.ctx, "jumble")
        running = self.cog.rounds[5]
        running.clock.cancel()
        running.ends = 0
        running.clock = games.asyncio.create_task(running.run_out())
        await running.clock
        self.assertIn("Time's up", self.sent.edit.await_args.kwargs["embed"].title)
        self.assertEqual(self.cog.rounds, {})

    async def test_a_failed_start_leaves_the_channel_free(self):
        self.request.side_effect = LastFmError("No answer")
        for _ in range(2):
            with self.assertRaises(BriefUsageError) as caught:
                await self.cog.play(self.ctx, "jumble")
            self.assertEqual(str(caught.exception), "No answer")
        self.assertEqual(self.cog.rounds, {})

    async def test_pixel_hides_the_cover_until_the_end(self):
        picture = BytesIO()
        Image.new("RGB", (300, 300), "teal").save(picture, "PNG")
        cover = "https://lastfm.freetls.fastly.net/i/u/300x300/abc.png"
        albums = {"topalbums": {"album": [{"name": "Quiet Rooms (Deluxe)", "playcount": "7", "artist": {"name": "Ferry"},
                                           "image": [{"#text": cover, "size": "extralarge"}]}]}}
        self.request.side_effect = [albums, {"album": {"tracks": {"track": [{"name": "Hall"}, {"name": "Quiet Rooms"}]}}}]
        with patch.object(self.service.artwork_colours, "lookup", AsyncMock(return_value=(picture.getvalue(), 300, 0x008080))), \
                patch.object(games, "sharper_cover", AsyncMock(return_value=cover)):
            await self.cog.play(self.ctx, "pixel")
        sent, running = self.ctx.send.await_args.kwargs, self.cog.rounds[5]
        shown = [(sent["embed"], sent["files"])]
        for left in range(8, 0, -1):
            self.assertEqual(running.hint.label, f"Hint ({left} left)")
            press = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
            await running.hint.callback(press)
            edit = press.edit_original_response.await_args.kwargs
            shown.append((edit["embed"], edit["attachments"]))
        self.assertTrue(running.hint.disabled)
        self.assertNotIn(cover, str(sent["embed"].to_dict()))
        self.assertNotIn("quiet rooms", " ".join(running.puzzle.clues).casefold())
        await running.finish("Got it", person(1))
        final = self.sent.edit.await_args.kwargs
        self.assertEqual((final["embed"].image.url, final["attachments"]), (cover, []))
        for embed, (file,) in shown:
            self.assertEqual(embed.image.url, f"attachment://{file.filename}")
            with Image.open(file.fp) as picture:
                self.assertEqual(picture.size, (640, 640))
        self.assertEqual(len({files[0].filename for _, files in shown}), 9)


class HigherLowerTests(GameCase):
    async def start(self):
        rng = random.Random(3)
        with patch.object(games, "artist_picture", AsyncMock(return_value=(None, None))):
            view = games.HigherLower(self.cog, self.ctx, self.service, [(f"Artist {n}", 10 + n) for n in range(12)], 0, rng)
            await view.begin()
        self.addCleanup(view.clock.cancel)
        return view

    async def test_right_answers_carry_on_and_a_wrong_one_ends_it(self):
        view = await self.start()
        event = NS(response=NS(defer=AsyncMock()), edit_original_response=AsyncMock())
        self.assertNotIn(f"{view.other[1]:,}**", view.embed().description.split("###")[1])
        with patch.object(games, "artist_picture", AsyncMock(return_value=(None, None))):
            for _ in range(3):
                await view.answer(event, view.other[1] > view.known[1])
            self.assertEqual(view.streak, 3)
            await view.answer(event, view.other[1] < view.known[1])
        self.assertTrue(view.over)
        self.assertIn("**3** in a row", self.sent.edit.await_args.kwargs["embed"].description)
        self.assertEqual(games.member_scores(self.root, 100, 1)["fmhigherlower"], (1, 3, 3, 3, None))

    async def test_every_question_has_its_own_time_limit(self):
        view = await self.start()
        view.clock.cancel()
        view.ends = 0
        await view.run_out()
        self.assertIn("Time's up", self.sent.edit.await_args.kwargs["embed"].title)
        self.assertEqual([item.label for item in view.children], ["Play again"])

    async def test_scores_are_kept_per_server_and_can_be_erased(self):
        games.save_score(self.root, 100, 1, "jumble", 1, fastest=4000)
        games.save_score(self.root, 100, 1, "jumble", 1, fastest=9000)
        games.save_score(self.root, 100, 1, "jumble", 0)
        games.save_score(self.root, 200, 1, "pixel", 1, fastest=100)
        self.assertEqual(games.member_scores(self.root, 100, 1), {"jumble": (3, 2, 0, 2, 4000)})
        self.assertEqual(games.leaders(self.root, 100, "jumble"), [(1, 2, 4000)])
        with _connection(self.root) as db:
            self.assertEqual({row["guild_id"] for row in games.saved_scores(db, 1)}, {100, 200})
        games.forget_guild(self.root, 100)
        self.assertEqual(games.member_scores(self.root, 100, 1), {})
        with _connection(self.root) as db:
            games.forget_member(db, 1)
            self.assertEqual(games.saved_scores(db, 1), [])
