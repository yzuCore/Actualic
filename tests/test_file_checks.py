import hashlib
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

from core.command_input import OwnerSettingsRequired
from core.command_ui import BriefUsageError
from database.storage import _connection
from security import file_card, file_checks as checks, virustotal as vt
from tests.fixtures import CommunityCase, TempFolderCase

DATA = b"not really a virus"
SHA = hashlib.sha256(DATA).hexdigest()
GOOD = ("Kaspersky", "BitDefender", "ESET-NOD32", "Malwarebytes", "Microsoft", "Sophos", "Symantec", "Avast", "Avira (no cloud)",
        "WithSecure", "TrendMicro", "McAfeeD", "Fortinet", "DrWeb", "Google")


def results(against=0, others=0, *, judges=GOOD, total=50):
    rows = {name: {"category": "malicious" if n < against else "undetected", "result": "Trojan.Test" if n < against else None}
            for n, name in enumerate(judges)}
    return rows | {f"Small {n}": {"category": "malicious" if n < others else "undetected", "result": "Bad" if n < others else None} for n in range(total)}


class VerdictTests(TempFolderCase):
    def test_the_big_names_decide_and_many_small_ones_are_only_tricky(self):
        for against, others, kind in ((0, 0, "clean"), (0, 2, "probably"), (0, 10, "tricky"), (0, 25, "suspicious"), (1, 0, "suspicious"),
                                      (2, 1, "suspicious"), (2, 6, "malicious"), (3, 0, "malicious"), (15, 50, "malicious")):
            with self.subTest(against=against, others=others):
                self.assertEqual(vt.judge(results(against, others)).kind, kind)
        self.assertGreater(vt.judge(results(0, 10)).score, vt.judge(results(1, 0)).score)
        self.assertEqual((vt.judge(results()).score, vt.judge(results(15, 50)).score), (99, 0))

    def test_every_spelling_counts_as_one_engine(self):
        verdict = vt.judge(results(15))
        self.assertEqual((verdict.against, verdict.heard, verdict.answered), (15, 15, 50))
        both = vt.judge(results(0, judges=(*GOOD, "Avast-Mobile")) | {"McAfee": {"category": "malicious", "result": "x"}})
        self.assertEqual((both.against, both.heard, both.answered), (1, 15, 51))

    def test_no_answer_is_never_counted_as_clean(self):
        silent = {name: {"category": "timeout", "result": None} for name in GOOD}
        self.assertEqual(vt.judge(silent).kind, "unknown")
        self.assertEqual(vt.judge(silent | results(0, 5, judges=())).kind, "suspicious")
        for strange in (None, {}, {"Kaspersky": None}, {"Kaspersky": {}}, []):
            self.assertEqual(vt.judge(strange).kind, "unknown")

    def test_every_verdict_can_be_drawn(self):
        for rows in (results(), results(0, 10), results(15, 50), results(1, 6), {}):
            for name in ("setup.exe", "x" * 200 + ".zip", "ファイル.exe", ""):
                with Image.open(file_card.draw(vt.judge(rows), name, "4.2 MB")) as picture:
                    self.assertEqual((picture.format, picture.size), ("PNG", (1200, 675)))


class ServiceTests(CommunityCase):
    async def test_requests_stay_inside_the_free_limits(self):
        service = vt.VirusTotal("key")
        for _ in range(vt.A_MINUTE):
            service.take()
        with self.assertRaisesRegex(BriefUsageError, "seconds"):
            service.take()
        service.recent.clear()
        service.used = vt.A_DAY
        with self.assertRaisesRegex(BriefUsageError, "tomorrow"):
            service.take()

    async def ask(self, status, body=b"{}"):
        async def chunks(_):
            yield body

        @asynccontextmanager
        async def request(*args, **kwargs):
            yield NS(status=status, content=NS(iter_chunked=chunks))

        @asynccontextmanager
        async def session(**kwargs):
            yield NS(request=request)
        with patch.object(vt.aiohttp, "ClientSession", session):
            return await vt.VirusTotal("secret-key").look_up(SHA)

    async def test_problems_are_explained_without_showing_the_key(self):
        with self.assertRaises(vt.NotSeen):
            await self.ask(404)
        for status, body in ((401, b""), (429, b""), (500, b""), (200, b"nonsense"), (200, b'{"data": 3}')):
            with self.subTest(status=status), self.assertRaises(BriefUsageError) as caught:
                await self.ask(status, body)
            self.assertNotIn("secret-key", str(caught.exception))
        found, when = await self.ask(200, b'{"data": {"attributes": {"last_analysis_results": {"A": {}}, "last_analysis_date": 5}}}')
        self.assertEqual((found, when), ({"A": {}}, 5))


class ReportTests(TempFolderCase):
    def setUp(self):
        super().setUp()
        checks.create(self.root)
        self.now = int(time.time())

    def report(self, sha, reporter=1, against=1, now=None):
        return checks.report(self.root, sha, 10, reporter, against, 0, now or self.now)

    def test_a_report_alone_never_blocks_a_file(self):
        self.assertEqual(self.report("a"), "waiting")
        self.assertEqual((checks.blocked(self.root), self.report("a", 2)), ({}, "again"))
        self.assertEqual(self.report("b", against=vt.SURE), "blocked")
        self.assertEqual(checks.blocked(self.root), {10: {"b"}})
        checks.decide(self.root, "a", "blocked", self.now)
        self.assertEqual(checks.blocked(self.root), {10: {"a", "b"}})
        checks.decide(self.root, "a", "dismissed", self.now)
        self.assertEqual((checks.blocked(self.root), self.report("a")), ({10: {"b"}}, "dismissed"))

    def test_one_person_cannot_fill_the_list(self):
        self.assertEqual([self.report(str(n)) for n in range(4)], ["waiting"] * 3 + ["full"])
        self.assertEqual(self.report("9", 2), "waiting")

    def test_reporters_are_forgotten_and_old_reports_go(self):
        self.report("a")
        self.report("b", against=9)
        with _connection(self.root) as db:
            self.assertEqual([row["sha256"] for row in checks.reported_by(db, 1)], ["a"])
            checks.forget_member(db, 1)
            self.assertEqual(checks.reported_by(db, 1), [])
            checks.tidy(db, self.now + checks.KEEP + 1)
        self.assertEqual((checks.pending(self.root), checks.blocked(self.root)), ([], {10: {"b"}}))


class CommandTests(CommunityCase):
    def setUp(self):
        super().setUp()
        checks.create(self.root)
        self.cog = checks.FileChecks(self.bot, self.root, key="key")
        self.cog.service = NS(look_up=AsyncMock(return_value=(results(0, 10), 5)), upload=AsyncMock(return_value="id"), finished=AsyncMock())
        self.file = NS(size=len(DATA), filename="my-real-name.exe", read=AsyncMock(return_value=DATA))
        self.author, self.channel = self.guild.members[5], self.guild.channel("bots")
        self.message = NS(guild=self.guild, author=self.author, channel=self.channel, id=77, attachments=[self.file], reference=None, delete=AsyncMock())

        @asynccontextmanager
        async def typing():
            yield
        self.ctx = NS(guild=self.guild, author=self.author, channel=self.channel, clean_prefix="?", bot=self.bot, message=self.message,
                      send=AsyncMock(), typing=typing)

    def press(self, member):
        return NS(user=member, response=NS(defer=AsyncMock(), edit_message=AsyncMock(), send_message=AsyncMock()),
                  edit_original_response=AsyncMock(), followup=NS(send=AsyncMock()))

    async def check(self):
        await checks.FileChecks.virustotal.callback(self.cog, self.ctx)
        return self.ctx.send.await_args.kwargs

    async def test_only_the_fingerprint_is_sent_and_asking_twice_costs_one_request(self):
        self.assertIn("Tricky one", (await self.check())["embed"].title)
        await self.check()
        self.cog.service.look_up.assert_awaited_once_with(SHA)
        self.cog.service.upload.assert_not_awaited()

    async def test_nothing_to_check_or_no_key_is_explained(self):
        self.cog.key = ""
        with self.assertRaisesRegex(BriefUsageError, "aren't set up"):
            await self.check()
        self.file.size = vt.MAX_FILE + 1
        self.cog.key = "key"
        with self.assertRaisesRegex(BriefUsageError, "most Actualic can check"):
            await self.check()
        self.message.attachments = []
        with self.assertRaisesRegex(BriefUsageError, "Attach a file"):
            await self.check()

    async def test_uploading_takes_a_press_from_the_poster_or_a_moderator(self):
        self.cog.service.look_up.side_effect = vt.NotSeen
        self.cog.service.finished.side_effect = [None, results(3)]
        view = (await self.check())["view"]
        view.poster = 4
        stranger = self.press(self.author)
        with patch.object(checks, "has_permission", return_value=False):
            await view.upload.callback(stranger)
        self.cog.service.upload.assert_not_awaited()
        view.poster = self.author.id
        with patch.object(checks.asyncio, "sleep", AsyncMock()):
            await view.upload.callback(press := self.press(self.author))
            await view.upload.callback(self.press(self.author))
        self.cog.service.upload.assert_awaited_once_with(DATA, "file.exe")
        self.assertIn("Malicious", press.edit_original_response.await_args.kwargs["embed"].title)

    async def test_a_clean_file_cannot_be_reported(self):
        self.assertIn("Report", str([getattr(item, "label", "") for item in (await self.check())["view"].children]))
        self.cog.known.clear()
        self.cog.service.look_up.return_value = results(), 5
        self.assertNotIn("Report", str([getattr(item, "label", "") for item in (await self.check())["view"].children]))

    async def blocking(self, action):
        self.svc.change(self.guild.id, virustotal={"block": action})
        checks.report(self.root, SHA, len(DATA), 1, 9, 9, int(time.time()))
        await self.cog.refresh()

    async def test_blocking_is_off_until_the_owner_turns_it_on(self):
        await self.blocking("off")
        await self.cog.on_message(self.message)
        self.file.read.assert_not_awaited()
        with self.assertRaises(OwnerSettingsRequired):
            await checks.FileChecks.block.callback(self.cog, self.ctx, "delete")
        self.assertEqual(self.cog.action(self.guild.id), "off")

    async def test_a_blocked_file_is_removed_and_anything_else_is_not_downloaded(self):
        await self.blocking("delete")
        self.bot.protection = NS(bounded=Mock(), deleted={}, alert=AsyncMock())
        other = NS(size=5, filename="a.txt", read=AsyncMock())
        self.message.attachments = [other]
        await self.cog.on_message(self.message)
        other.read.assert_not_awaited()
        self.message.attachments = [self.file]
        with patch.object(checks, "protected", return_value=None), patch.object(checks, "post", AsyncMock()), \
                patch.object(checks, "punish", AsyncMock()) as punish:
            await self.cog.on_message(self.message)
            self.message.delete.assert_awaited_once()
            punish.assert_not_awaited()
            await self.blocking("quarantine")
            await self.cog.on_message(self.message)
        self.assertEqual(punish.await_args.args[3], "quarantine")
        self.file.read = AsyncMock(return_value=b"x" * len(DATA))
        self.message.delete.reset_mock()
        await self.cog.on_message(self.message)
        self.message.delete.assert_not_awaited()

    async def test_staff_are_told_instead_when_the_member_is_protected(self):
        await self.blocking("quarantine")
        self.bot.protection = NS(bounded=Mock(), deleted={}, alert=AsyncMock())
        with patch.object(checks, "protected", return_value="is an administrator"):
            await self.cog.on_message(self.message)
        self.message.delete.assert_not_awaited()
        self.assertIn("is an administrator", self.bot.protection.alert.await_args.args[2])

    async def test_only_the_person_who_runs_the_bot_decides_reports(self):
        checks.report(self.root, SHA, len(DATA), 1, 1, 0, int(time.time()))
        view = checks.ReviewView(self.ctx, self.cog, checks.pending(self.root))
        self.bot.is_owner = AsyncMock(return_value=False)
        await view.block.callback(self.press(self.author))
        self.assertEqual(self.cog.sizes, {})
        self.bot.is_owner = AsyncMock(return_value=True)
        await view.block.callback(self.press(self.author))
        self.assertEqual(self.cog.sizes, {len(DATA): {SHA}})
