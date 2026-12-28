import asyncio
import json
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

import discord
from core import update_announcer as module
from database.storage import load_json, save_json

ROOT = Path(__file__).resolve().parent


class FakeChannel:
    def __init__(self):
        self.id = 123
        self.guild = NS(id=456, me=None)
        self.messages = []
        self.send = AsyncMock(side_effect=self._send)
        self.history_calls = 0

    async def _send(self, **kwargs):
        message = NS(
            id=1000 + len(self.messages), author=NS(id=789), embeds=[kwargs["embed"]]
        )
        self.messages.append(message)
        return message

    async def history(self, **kwargs):
        self.history_calls += 1
        for message in reversed(self.messages):
            yield message


class AnnouncerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT.parent)
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)
        self.channel = FakeChannel()
        self.client = NS(
            user=NS(id=789),
            get_channel=lambda _: self.channel,
            fetch_channel=AsyncMock(return_value=self.channel),
        )
        self.type_patch = patch.object(module.discord, "TextChannel", FakeChannel)
        self.type_patch.start()
        self.addCleanup(self.type_patch.stop)
        save_json(
            self.root / "update_config.json", {"channel_id": "123", "guild_id": "456"}
        )
        save_json(
            self.root / "release_notes.json",
            {
                "version": "1",
                "title": "A release",
                "description": "Details",
                "sections": [{"name": "Changes", "value": "A meaningful improvement"}],
            },
        )
        (self.root / "main.py").write_text("version = 1", encoding="utf-8")

    def announcer(self):
        return module.UpdateAnnouncer(self.client, self.root)

    async def test_send_once_across_calls_and_restart(self):
        a = self.announcer()
        self.assertEqual(await a.publish(), "sent")
        self.assertEqual(await a.publish(), "unchanged")
        self.assertEqual(await self.announcer().publish(), "unchanged")
        self.channel.send.assert_awaited_once()
        self.assertEqual(load_json(a.state_path)["delivered"]["message_id"], 1000)
        mentions = self.channel.send.call_args.kwargs["allowed_mentions"]
        self.assertFalse(mentions.everyone or mentions.users or mentions.roles)

    async def test_concurrent_calls_do_not_duplicate(self):
        a = self.announcer()
        results = await asyncio.gather(a.publish(), a.publish())
        self.assertEqual(sorted(results), ["sent", "unchanged"])
        self.channel.send.assert_awaited_once()

    async def test_changed_source_announces_after_restart_only(self):
        a = self.announcer()
        await a.publish()
        (self.root / "main.py").write_text("version = 2")
        self.assertEqual(await a.publish(), "unchanged")
        b = self.announcer()
        self.assertEqual(await b.publish(), "sent")
        self.assertIn(
            "Actualic has been updated.",
            self.channel.messages[-1].embeds[0].description,
        )
        self.assertNotIn(
            "A meaningful improvement",
            str(self.channel.messages[-1].embeds[0].to_dict()),
        )

    async def test_new_release_notes_announced(self):
        await self.announcer().publish()
        notes = load_json(self.root / "release_notes.json")
        notes["version"] = "2"
        notes["title"] = "New release"
        save_json(self.root / "release_notes.json", notes)
        self.assertEqual(await self.announcer().publish(), "sent")
        self.assertEqual(self.channel.messages[-1].embeds[0].title, "New release")

    async def release(self, version, *sections, **changes):
        notes = {**load_json(self.root / "release_notes.json"), "version": version, **changes,
                 "sections": [{"name": name, "value": name + " works"} for name in sections]}
        save_json(self.root / "release_notes.json", notes)
        self.assertEqual(await self.announcer().publish(), "sent")
        embed = self.channel.messages[-1].embeds[0]
        return embed.title, [item.name for item in embed.fields]

    async def test_notes_added_to_across_releases_only_post_what_is_new(self):
        self.assertEqual(await self.release("1", "Aliases"), ("A release", ["Aliases"]))
        self.assertEqual(await self.release("2", "Petpet", "Aliases"), ("Actualic | Bot update", ["Petpet"]))
        self.assertEqual(await self.release("3", "Links", "Petpet", "Aliases"), ("Actualic | Bot update", ["Links"]))
        self.assertEqual(await self.release("4", "Links", "Petpet", "Aliases"), ("Actualic | Bot update", []))
        self.assertEqual(await self.release("5", "Links", title="Next"), ("Next", []))

    async def test_updates_command_still_shows_the_whole_release(self):
        await self.release("1", "Aliases")
        await self.release("2", "Petpet", "Aliases")
        shown = self.announcer().current_embed()
        self.assertEqual((shown.title, [item.name for item in shown.fields]), ("A release", ["Petpet", "Aliases"]))

    async def test_posts_saved_before_this_change_are_not_repeated(self):
        await self.release("1", "Aliases")
        state = load_json(self.root / "update_state.json")
        del state["delivered"]["told"]
        save_json(self.root / "update_state.json", state)
        self.assertEqual(await self.release("2", "Petpet", "Aliases"), ("Actualic | Bot update", ["Petpet"]))

    async def test_secrets_state_and_tests_do_not_trigger_or_leak(self):
        a = self.announcer()
        await a.publish()
        (self.root / ".env").write_text("DISCORD_TOKEN=do-not-publish-this-fixture")
        save_json(
            self.root / "user_data.json", {"private": "do-not-publish-this-fixture"}
        )
        (self.root / "test_extra.py").write_text("value = 1")
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "cache.pyc").write_bytes(b"bytes")
        b = self.announcer()
        self.assertEqual(a.revision, b.revision)
        self.assertNotIn(
            "do-not-publish-this-fixture", str(b.current_embed().to_dict())
        )
        self.assertEqual(await b.publish(), "unchanged")

    async def test_configured_channel_only_and_no_name_search(self):
        self.client.get_channel = lambda _: None
        await self.announcer().publish()
        self.client.fetch_channel.assert_awaited_once_with(123)

    async def test_update_is_not_posted_in_the_wrong_server(self):
        self.channel.guild.id = 999
        with self.assertRaises(ValueError):
            await self.announcer().publish()
        self.channel.send.assert_not_awaited()

    async def test_update_is_not_posted_in_the_wrong_channel(self):
        self.channel.id = 999
        with self.assertRaises(ValueError):
            await self.announcer().publish()
        self.channel.send.assert_not_awaited()

    async def test_missing_permissions_block_send(self):
        self.channel.guild.me = NS(id=789)
        self.channel.permissions_for = lambda _: NS(
            view_channel=True,
            send_messages=False,
            embed_links=True,
            read_message_history=True,
        )
        with self.assertRaises(PermissionError):
            await self.announcer().publish()
        self.channel.send.assert_not_awaited()

    async def test_send_failure_keeps_pending_for_retry(self):
        self.channel.send.side_effect = OSError("network unavailable")
        a = self.announcer()
        with self.assertRaises(OSError):
            await a.publish()
        self.assertIn("pending", load_json(a.state_path))
        self.channel.send.side_effect = self.channel._send
        self.assertEqual(await self.announcer().publish(), "sent")
        self.assertEqual(len(self.channel.messages), 1)

    async def test_ambiguous_send_recovered_without_duplicate(self):
        async def accepted_then_disconnected(**kwargs):
            await self.channel._send(**kwargs)
            raise OSError("connection lost after acceptance")

        self.channel.send.side_effect = accepted_then_disconnected
        a = self.announcer()
        with self.assertRaises(OSError):
            await a.publish()
        self.channel.send.reset_mock()
        self.channel.send.side_effect = self.channel._send
        self.assertEqual(await self.announcer().publish(), "recovered")
        self.channel.send.assert_not_awaited()
        self.assertNotIn("pending", load_json(a.state_path))

    async def test_history_failure_does_not_resend_ambiguous_delivery(self):
        self.channel.send.side_effect = OSError("network unavailable")
        a = self.announcer()
        with self.assertRaises(OSError):
            await a.publish()

        async def failed_history(**kwargs):
            raise PermissionError("no history permission")
            yield

        self.channel.history = failed_history
        self.channel.send.reset_mock()
        with self.assertRaises(PermissionError):
            await self.announcer().publish()
        self.channel.send.assert_not_awaited()

    async def test_state_save_failure_before_send_prevents_send(self):
        with patch.object(module, "save_json", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                await self.announcer().publish()
        self.channel.send.assert_not_awaited()

    async def test_state_save_failure_after_send_recovers(self):
        original = module.save_json
        calls = 0

        def fail_second(*args):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("disk unavailable")
            return original(*args)

        with patch.object(module, "save_json", side_effect=fail_second):
            with self.assertRaises(OSError):
                await self.announcer().publish()
        self.assertEqual(await self.announcer().publish(), "recovered")
        self.channel.send.assert_awaited_once()

    async def test_corrupt_state_is_preserved(self):
        a = self.announcer()
        a.state_path.write_text("{broken")
        with self.assertRaises(RuntimeError):
            await a.publish()
        self.assertEqual(a.state_path.read_text(), "{broken")
        self.channel.send.assert_not_awaited()

    async def test_oversized_notes_rejected_before_send(self):
        notes = load_json(self.root / "release_notes.json")
        notes["description"] = "x" * 3001
        save_json(self.root / "release_notes.json", notes)
        with self.assertRaises(ValueError):
            self.announcer()

    async def test_current_updates_matches_post(self):
        a = self.announcer()
        await a.publish()
        self.assertEqual(
            a.current_embed().to_dict(), self.channel.messages[0].embeds[0].to_dict()
        )

    async def test_new_helper_source_triggers_revision(self):
        before = self.announcer().revision
        (self.root / "new_helper.py").write_text("value = 1")
        self.assertNotEqual(before, self.announcer().revision)

    async def test_invalid_channel_id_rejected(self):
        save_json(
            self.root / "update_config.json",
            {"channel_id": "bot-updates", "guild_id": "456"},
        )
        with self.assertRaises(ValueError):
            self.announcer()


if __name__ == "__main__":
    unittest.main()
