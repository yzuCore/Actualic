import asyncio
from datetime import date, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from core.command_ui import BriefUsageError, card
from database.storage import _connection
from tests.fixtures import CommunityCase
from utilities import fun_games as games

DAY = date(2026, 12, 20)


def person(number, **changes):
    values = dict(id=number, display_name=f"P{number}", mention=f"<@{number}>", top_role=1, guild_permissions=discord.Permissions.none(),
                  is_timed_out=lambda: False, timeout=AsyncMock())
    return NS(**{**values, **changes})


class DailyWordTests(CommunityCase):
    def test_answers_are_unique_five_letter_words(self):
        self.assertGreaterEqual(len(games.ANSWERS), 365)
        self.assertEqual(len(set(games.ANSWERS)), len(games.ANSWERS))
        self.assertTrue(all(len(word) == 5 and word.isalpha() and word.islower() for word in games.ANSWERS))
        days = [games.answer_for(games.FIRST_DAY + timedelta(days=n)) for n in range(len(games.ANSWERS))]
        self.assertEqual(len(set(days)), len(days))

    def test_repeated_letters_are_marked_once_each(self):
        self.assertEqual(games.marks("crane", "crane"), "ggggg")
        self.assertEqual(games.marks("allow", "label"), "yyyxx")
        self.assertEqual(games.marks("geese", "eagle"), "yyxxg")
        self.assertEqual(games.marks("llama", "apple"), "yxyxx")

    def play(self, member, day, *guesses, guild=9):
        for guess in guesses:
            result = games.add_guess(self.root, guild, member, day, guess)
        return result

    def test_streaks_grow_daily_and_end_after_a_missed_day(self):
        for offset in range(3):
            day = DAY + timedelta(days=offset)
            self.play(1, day, "zzzzz", games.answer_for(day))
        self.assertEqual(games.read_stats(self.root, 1, DAY + timedelta(days=3)), (3, 3, 3, 3))
        self.assertEqual(games.read_stats(self.root, 1, DAY + timedelta(days=4)), (3, 3, 0, 3))
        later = DAY + timedelta(days=6)
        self.play(1, later, games.answer_for(later))
        self.assertEqual(games.read_stats(self.root, 1, later), (4, 4, 1, 3))
        self.assertEqual(games.server_wins(self.root, 9), [(1, 4, 7)])

    def test_losing_ends_the_streak_and_a_finished_game_takes_no_more_guesses(self):
        guesses, finished = self.play(1, DAY, *["zzzzz"] * 6)
        self.assertTrue(finished)
        self.assertEqual(self.play(1, DAY, games.answer_for(DAY)), (guesses, True))
        self.assertEqual(games.read_stats(self.root, 1, DAY), (1, 0, 0, 0))
        self.assertEqual(games.server_wins(self.root, 9), [])

    def test_public_result_never_shows_letters(self):
        shown = games.board(["crane", "slate"], "slate", letters=False)
        self.assertFalse(any(character.isalpha() for character in shown))

    def test_member_data_can_be_erased(self):
        self.play(1, DAY, games.answer_for(DAY))
        with _connection(self.root) as db:
            games.forget_member(db, 1)
        self.assertEqual(games.read_stats(self.root, 1, DAY), (0, 0, 0, 0))
        self.assertEqual(games.load_game(self.root, 1, DAY), ([], False))
        self.assertEqual(games.server_wins(self.root, 9), [])

    async def test_winning_guess_updates_the_private_board_and_tells_the_channel_once(self):
        cog = games.FunGames(self.bot, self.root)
        channel = NS(send=AsyncMock(), guild=self.guild)
        interaction = NS(user=person(1), guild_id=9, response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))
        modal = games.GuessModal(cog, channel, DAY)
        modal.guess._value = "ab1de"
        await modal.on_submit(interaction)
        interaction.response.send_message.assert_awaited_once()
        modal.guess._value = games.answer_for(DAY).upper()
        with patch.object(games, "today", return_value=DAY + timedelta(days=1)):
            await modal.on_submit(interaction)
        interaction.response.edit_message.assert_not_awaited()
        with patch.object(games, "today", return_value=DAY):
            await modal.on_submit(interaction)
            await modal.on_submit(interaction)
        self.assertIsNone(interaction.response.edit_message.await_args.kwargs["view"])
        channel.send.assert_awaited_once()
        self.assertIn("1/6", channel.send.await_args.kwargs["embed"].title)


class ColourTests(CommunityCase):
    async def test_one_try_each_and_first_right_answer_wins(self):
        view = games.ColourGame(2)

        def press(user):
            return NS(user=person(user), client=self.bot, guild=self.guild, message=NS(embeds=[card("Which one?")]),
                      response=NS(send_message=AsyncMock(), edit_message=AsyncMock()))
        wrong = press(1)
        await view.children[0].callback(wrong)
        again = press(1)
        await view.children[2].callback(again)
        self.assertIsNone(view.winner)
        right = press(2)
        await view.children[2].callback(right)
        self.assertEqual(view.winner.id, 2)
        self.assertTrue(all(button.disabled for button in view.children))
        late = press(3)
        await view.children[2].callback(late)
        late.response.edit_message.assert_not_awaited()

    def test_colours_are_easy_to_tell_apart(self):
        for _ in range(20):
            colours = games.make_colours()
            self.assertEqual(len(set(colours)), 4)


class RouletteTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = games.FunGames(self.bot, self.root)
        self.cog.pause = 0
        self.members = {n: person(n) for n in (1, 2, 3)}
        self.group = NS(id=9, owner_id=50, get_member=self.members.get,
                        me=NS(top_role=5, guild_permissions=discord.Permissions.all()))
        self.ctx = NS(guild=self.group, author=self.members[1], clean_prefix=".", channel=NS(id=7),
                      send=AsyncMock(return_value=NS(edit=AsyncMock())))

    async def test_off_until_staff_turn_it_on(self):
        with self.assertRaises(BriefUsageError):
            await games.FunGames.russianroulette.callback(self.cog, self.ctx)
        self.ctx.send.assert_not_awaited()

    async def test_exactly_one_player_is_timed_out_for_a_minute(self):
        await self.cog.pull(self.ctx, list(self.members.values()))
        hit = [member for member in self.members.values() if member.timeout.await_count]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0].timeout.await_args.args[0], timedelta(minutes=1))

    async def test_people_who_cannot_be_timed_out_are_left_alone(self):
        for changes in ({"id": 50}, {"top_role": 5}, {"guild_permissions": discord.Permissions(administrator=True)},
                        {"is_timed_out": lambda: True}):
            member = person(1, **changes)
            self.group.get_member = lambda number, member=member: member
            await self.cog.time_out(self.group, member)
            member.timeout.assert_not_awaited()

    async def test_nobody_joining_cancels_the_game(self):
        self.svc.change(9, russianroulette=True)
        with patch.object(games.Lobby, "wait", AsyncMock(return_value=True)):
            await games.FunGames.russianroulette.callback(self.cog, self.ctx)
        self.assertEqual(self.ctx.send.await_args.kwargs["embed"].title, "Game cancelled")
        self.members[1].timeout.assert_not_awaited()
        self.assertEqual(self.cog.playing, set())


class BlackteaTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.cog = games.FunGames(self.bot, self.root)
        self.ctx = NS(guild=self.guild, channel=NS(id=5), author=person(1), send=AsyncMock(return_value=NS(edit=AsyncMock())))

    def titles(self):
        return [call.kwargs["embed"].title for call in self.ctx.send.await_args_list]

    def test_word_list_knows_real_words_and_nothing_else(self):
        for word in ("strength", "aa", "banana", "zyzzyvas"):
            self.assertTrue(games.is_word(word), word)
        for word in ("qwzx", "", "ban ana", "caf\u00e9", "\n", "don't"):
            self.assertFalse(games.is_word(word), word)

    def test_letters_always_have_plenty_of_words(self):
        for _ in range(20):
            letters = games.pick_letters({"ing"})
            self.assertGreaterEqual(games.word_list().count(letters), games.TEA_WORDS)
            self.assertNotIn(letters, {"ing"} | games.RUDE)

    def test_a_word_counts_once_and_only_from_players_still_waiting(self):
        tea = games.TeaRound("ing", [person(1), person(2)], set())
        self.assertIsNone(tea.answer(3, "ring"))
        self.assertIsNone(tea.answer(1, "banana"))
        self.assertIsNone(tea.answer(1, "xing"))
        self.assertEqual(tea.answer(1, " RING "), "✅")
        self.assertIsNone(tea.answer(1, "sing"))
        self.assertEqual(tea.answer(2, "ring"), "❌")
        self.assertFalse(tea.finished.is_set())
        self.assertEqual(tea.answer(2, "sing"), "✅")
        self.assertTrue(tea.finished.is_set())

    async def say(self, member, text):
        message = NS(channel=self.ctx.channel, author=NS(id=member, bot=False), content=text, add_reaction=AsyncMock())
        await self.cog.on_message(message)
        return message

    async def test_last_player_standing_wins_the_game(self):
        async def play():
            while 5 not in self.cog.rounds:
                await asyncio.sleep(0)
            reply = await self.say(1, "ring")
            reply.add_reaction.assert_awaited_once_with("✅")
        with patch.object(games, "pick_letters", return_value="ing"), patch.multiple(games, TEA_SECONDS=0.05, TEA_FASTEST=0.05):
            await asyncio.gather(self.cog.pour(self.ctx, [person(1), person(2)]), play())
        self.assertEqual(self.titles(), ["Round 1 · ING", "Blacktea"])
        self.assertIn("<@1>", self.ctx.send.await_args.kwargs["embed"].description)
        self.assertEqual(self.cog.rounds, {})

    async def test_two_silent_rounds_end_the_game_without_a_winner(self):
        with patch.multiple(games, TEA_SECONDS=0.01, TEA_FASTEST=0.01):
            await self.cog.pour(self.ctx, [person(1), person(2)])
        self.assertEqual(self.titles()[-1], "Nobody wins")

    async def test_one_game_at_a_time_and_nobody_joining_cancels(self):
        self.cog.playing.add(5)
        with self.assertRaises(BriefUsageError):
            await games.FunGames.blacktea.callback(self.cog, self.ctx)
        self.cog.playing.clear()
        with patch.object(games.TeaLobby, "wait", AsyncMock()):
            await games.FunGames.blacktea.callback(self.cog, self.ctx)
        self.assertEqual(self.titles()[-1], "Game cancelled")
        self.assertEqual(self.cog.playing, set())
