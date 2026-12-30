import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
from PIL import Image

from community import ask
from community.ask_card import draw_chat, lines_of, mono, pieces, plain
from core.command_ui import BriefUsageError, UsageError
from tests.fixtures import CommunityCase


class PictureTests(CommunityCase):
    def test_code_and_words_are_told_apart(self):
        parts = pieces("Here:\n```python\nprint('hi')\n```\nDone, **mate**")
        self.assertEqual([(kind, language) for kind, language, _ in parts], [("words", ""), ("code", "python"), ("words", "")])
        self.assertEqual(plain(parts[2][2]).strip(), "Done, mate")
        self.assertEqual(pieces("```\nnever closed")[0][0], "code")

    def test_code_keeps_its_spaces_when_cut(self):
        lines = lines_of("    return value", mono(23), 2000, spaces=True)
        self.assertEqual(lines, ["    return value"])
        self.assertTrue(all(mono(23).getlength(line) <= 200 for line in lines_of("x" * 90, mono(23), 200, spaces=True)))

    def test_pictures_grow_with_the_answer_and_have_a_limit(self):
        short, longer = (Image.open(draw_chat("hi", "word " * count)) for count in (3, 90))
        self.assertEqual((short.width, longer.width), (1000, 1000))
        self.assertGreater(longer.height, short.height)
        self.assertIsNone(draw_chat("hi", "word " * 1500))

    def test_letters_the_fonts_lack_are_sent_as_text(self):
        for reply in ("こんにちは", "مرحبا", "😂"):
            with self.subTest(reply=reply):
                self.assertIsNone(draw_chat("hi", reply))
        self.assertIsNotNone(draw_chat("hi", "Привет, café 😂"))


class Reply:
    def __init__(self, body, status=200):
        self.status, self.body = status, body if isinstance(body, bytes) else json.dumps(body).encode()
        self.content = NS(iter_chunked=self.chunks)

    async def chunks(self, size):
        yield self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *error):
        return False


class BrainTests(CommunityCase):
    def session(self, answer="Hello.", *, asleep=()):
        self.asked = []

        def request(method, url, **options):
            self.asked.append((method, url, options.get("json")))
            if any(f":{port}/" in url for port in asleep):
                raise ask.aiohttp.ClientConnectionError
            if url.endswith("/models"):
                return Reply({"data": [{"id": "Small"}, {"id": "Ready", "status": {"value": "loaded"}}]})
            if url.endswith("personality.txt"):
                return Reply(b"Be cheeky.")
            return Reply({"choices": [{"message": {"content": answer}}]})


        return patch.object(ask.aiohttp, "ClientSession", return_value=Session(NS(request=request)))

    async def test_the_loaded_model_answers_with_the_personality(self):
        brain = ask.Brain("http://127.0.0.1:8131", "Small")
        with self.session("<think>hmm</think> Hello."):
            said, model, _ = await brain.answer([{"role": "user", "content": str(n)} for n in range(30)])
        self.assertEqual((said, model), ("Hello.", "Ready"))
        sent = self.asked[-1][2]["messages"]
        self.assertEqual(sent[0], {"role": "system", "content": "Be cheeky."})
        self.assertEqual((len(sent), sent[-1]["content"]), (ask.TURNS + 1, "29"))

    async def test_a_held_port_moves_to_the_next_one(self):
        brain = ask.Brain("http://127.0.0.1:8131")
        with self.session(asleep=(8131, 8132)):
            await brain.answer([])
            self.assertEqual(brain.last, "http://127.0.0.1:8133")
        with self.session(asleep=range(8131, 8135)), self.assertRaises(ask.Asleep):
            await brain.answer([])

    def cloud(self, *replies, local=True):
        brain = ask.Brain("http://127.0.0.1:8131" if local else "", account="a" * 32, token="test-token")
        self.sent = []

        def request(method, url, **options):
            self.sent.append((url, options))
            if "cloudflare" in url:
                return replies[min(len([u for u, _ in self.sent if "cloudflare" in u]), len(replies)) - 1]
            if url.endswith("/models"):
                return Reply({"data": [{"id": "Home"}]})
            return Reply(b"Hi.") if url.endswith(".txt") else Reply({"choices": [{"message": {"content": "From home."}}]})

        return brain, patch.object(ask.aiohttp, "ClientSession", return_value=Session(NS(request=request)))

    async def test_cloudflare_answers_first_and_is_never_told_who_asked(self):
        brain, session = self.cloud(Reply({"choices": [{"message": {"content": "Hello."}}]}))
        with session:
            said, model, _ = await brain.answer([{"role": "user", "content": "hi"}])
        self.assertEqual((said, model), ("Hello.", "gemma-4-26b-a4b-it"))
        ((url, options),) = self.sent
        self.assertEqual(url, ask.CLOUD.format("a" * 32))
        self.assertEqual(options["headers"], {"Authorization": "Bearer test-token"})
        self.assertEqual([set(message) for message in options["json"]["messages"]], [{"role", "content"}] * 2)
        self.assertFalse(options["json"]["chat_template_kwargs"]["enable_thinking"])

    async def test_the_computer_takes_over_when_the_allowance_runs_out(self):
        brain, session = self.cloud(Reply({"errors": [{"code": 4006, "message": "daily free allocation used"}]}, 429))
        with session, patch.object(ask.time, "time", return_value=ask.DAY * 10 + 5):
            for _ in range(2):
                self.assertEqual((await brain.answer([]))[0], "From home.")
        self.assertEqual(sum("cloudflare" in url for url, _ in self.sent), 1)
        self.assertEqual(brain.rest, ask.DAY * 11)

    async def test_an_empty_or_refused_answer_moves_on_too(self):
        for reply in (Reply({"choices": [{"message": {"content": None}}]}), Reply({}, 403), Reply(b"broken")):
            brain, session = self.cloud(reply)
            with session:
                self.assertEqual((await brain.answer([]))[0], "From home.")
        brain, session = self.cloud(Reply({}, 500), local=False)
        with session, self.assertRaises(ask.Asleep):
            await brain.answer([])

    async def test_only_this_computer_can_be_the_address(self):
        for address in ("", "http://example.com:80", "https://127.0.0.1:8131", "http://127.0.0.1:8131@example.com"):
            with self.subTest(address=address), self.assertRaises(BriefUsageError):
                self.assertEqual(ask.Brain(address).places, [])
                await ask.Brain(address).answer([])


class Session:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *error):
        return False


class AskTests(CommunityCase):
    def setUp(self):
        super().setUp()
        self.svc.change(self.guild.id, modules={"ask": True})
        self.bot = NS(community=self.svc, get_cog=lambda name: None, user=NS(id=55, mention="<@55>"), invoke=AsyncMock())
        self.brain = NS(answer=AsyncMock(return_value=("NaN, mate.", "Small", 0.4)))
        self.cog = ask.Ask(self.bot, self.brain)
        self.member = NS(id=7, roles=[], guild_permissions=discord.Permissions.none(), guild=self.guild)
        self.guild.me = NS(id=55)
        self.channel = NS(id=9, guild=self.guild, permissions_for=lambda who: discord.Permissions.all(), send=AsyncMock(return_value=NS(id=500)))
        allowed = patch.object(ask, "require")
        self.require = allowed.start()
        self.addCleanup(allowed.stop)

    async def think(self, words="how much is the universe", **options):
        talk = ask.Talk(7, self.guild.id, **options)
        self.cog.add(talk, words)
        return talk, *(await self.cog.think(talk, self.channel))

    async def test_an_answer_is_a_picture_with_buttons(self):
        talk, view, files = await self.think()
        self.assertEqual([file.filename for file in files], ["answer.png"])
        self.assertEqual([entry["role"] for entry in talk.messages], ["user", "assistant"])
        self.assertEqual([button.label for button in view.buttons.children], ["Copy", "Again", "Reply", None])
        self.assertIn("Small · 0.4s · AI gets things wrong", str(view.to_components()))
        self.assertEqual(view.said, "NaN, mate.")

    async def test_text_is_sent_when_pictures_are_not_allowed(self):
        self.brain.answer.return_value = ("[free](https://example.com) @everyone", "Small", 1)
        self.channel.permissions_for = lambda who: discord.Permissions(attach_files=False)
        _, view, files = await self.think()
        words = str(view.to_components())
        self.assertEqual(files, [])
        self.assertNotIn("](", words)
        self.assertNotIn("@everyone", words)

    async def test_blocked_words_stop_questions_and_answers(self):
        with patch.object(ask, "has_slur", side_effect=lambda text: "rude" in text):
            with self.assertRaises(BriefUsageError):
                await self.think("something rude")
            self.brain.answer.assert_not_awaited()
            self.brain.answer.return_value = ("rude", "Small", 1)
            with self.assertRaises(BriefUsageError):
                await self.think()
        with self.assertRaises(BriefUsageError):
            await self.think("x" * (ask.LONGEST + 1))

    async def test_each_person_has_a_limit(self):
        for _ in range(ask.EACH):
            self.cog.check(self.guild, self.member, self.channel)
        with self.assertRaises(BriefUsageError):
            self.cog.check(self.guild, self.member, self.channel)
        self.cog.check(self.guild, NS(id=8), self.channel)
        self.svc.change(self.guild.id, modules={"ask": False})
        with self.assertRaises(UsageError):
            self.cog.check(self.guild, NS(id=9), self.channel)

    async def test_a_long_queue_turns_people_away(self):
        self.cog.waiting = ask.QUEUE
        with self.assertRaises(BriefUsageError):
            await self.think()
        self.assertEqual(self.cog.waiting, ask.QUEUE)

    async def heard(self, content, *, author=7, reply_to=None, command=None, prefix=None):
        message = NS(guild=self.guild, content=content, author=NS(id=author), reference=reply_to and NS(message_id=reply_to))
        self.ctx = NS(command=command, prefix=prefix)
        self.bot.get_context = AsyncMock(return_value=self.ctx)
        return await self.cog.heard(message)

    async def test_it_only_listens_to_mentions_and_replies_to_itself(self):
        talk, _, _ = await self.think()
        self.cog.keep(500, talk)
        self.assertTrue(await self.heard("<@55> hello there", prefix="<@55> "))
        self.assertEqual((self.ctx.view.buffer, self.ctx.talk), ("hello there", None))
        self.assertTrue(await self.heard("and why?", reply_to=500))
        self.assertIs(self.ctx.talk, talk)
        self.assertEqual(self.bot.invoke.await_count, 2)
        for ignored in ({"content": "hello"}, {"content": "hello <@55>"}, {"content": "why?", "reply_to": 501}, {"content": "<@55>"},
                        {"content": "why?", "reply_to": 500, "author": 8}, {"content": "<@55> help", "command": object()},
                        {"content": ".hlep", "reply_to": 500, "prefix": "."}):
            with self.subTest(ignored=ignored):
                self.assertFalse(await self.heard(**ignored))
        self.svc.change(self.guild.id, modules={"ask": False})
        self.assertFalse(await self.heard("<@55> hello there"))
        self.assertEqual(self.bot.invoke.await_count, 2)

    async def test_chats_are_forgotten_after_a_while(self):
        old = ask.Talk(7, self.guild.id)
        self.cog.keep(1, old)
        old.touched = time.monotonic() - ask.KEPT_FOR - 1
        self.assertFalse(await self.heard("why?", reply_to=1))
        self.cog.keep(2, ask.Talk(7, self.guild.id))
        self.assertEqual(list(self.cog.talks), [2])

    async def test_only_the_person_who_asked_can_use_the_buttons(self):
        _, view, _ = await self.think()
        for person, allowed in ((7, True), (8, False)):
            click = NS(user=NS(id=person), response=NS(send_message=AsyncMock()))
            with self.subTest(person=person):
                self.assertEqual(await view.interaction_check(click), allowed)
                self.assertEqual(click.response.send_message.await_count, not allowed)

    async def test_asking_again_replaces_the_last_answer(self):
        talk, view, _ = await self.think()
        self.brain.answer.return_value = ("Still NaN.", "Small", 0.2)
        click = NS(guild=self.guild, user=self.member, channel=self.channel, response=NS(defer=AsyncMock()),
                   edit_original_response=AsyncMock(return_value=NS(id=500)))
        await view.again(click)
        self.assertEqual([entry["content"] for entry in self.cog.talks[500].messages], ["how much is the universe", "Still NaN."])
        self.assertEqual(talk.messages[-1]["content"], "NaN, mate.")
        self.require.assert_called_with(self.bot, self.guild, self.member, self.channel, "ask")

    async def test_the_command_says_when_the_computer_is_off(self):
        typing = Mock()
        typing.return_value.__aenter__, typing.return_value.__aexit__ = AsyncMock(), AsyncMock(return_value=False)
        ctx = NS(guild=self.guild, author=self.member, channel=self.channel, typing=typing, message=Mock())
        await self.cog.ask.callback(self.cog, ctx, question="hi")
        self.assertIn(500, self.cog.talks)
        self.brain.answer.side_effect = ask.Asleep
        with self.assertRaisesRegex(BriefUsageError, "brain's asleep"):
            await self.cog.ask.callback(self.cog, ctx, question="hi")
