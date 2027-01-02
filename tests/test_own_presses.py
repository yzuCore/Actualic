import asyncio
import base64
import io
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from bot import ActualicBot, expired_panels, on_message
from core import own_presses
from core.permissions import has_permission

TOKEN, ME, OWNER, ROOM = "example", 99, 50, 10
NOW = datetime.now(timezone.utc)
ME_RAW = {"id": str(ME), "username": "lantern", "global_name": None, "discriminator": "0", "avatar": None, "bot": True}
PERSON = {"id": "51", "username": "mia", "global_name": None, "discriminator": "0", "avatar": None}


class Form(discord.ui.Modal, title="Search"):
    words = discord.ui.TextInput(label="Words", custom_id="words")
    picture = discord.ui.Label(text="Picture", component=discord.ui.FileUpload(custom_id="picture", required=False))

    def __init__(self, seen):
        super().__init__(custom_id="form")
        self.seen = seen

    async def on_submit(self, interaction):
        self.seen.append((str(self.words), [file.filename for file in self.picture.component.values]))
        await interaction.response.edit_message(content=f"Found {self.words}")


class Menu(discord.ui.View):
    def __init__(self, seen):
        super().__init__(timeout=60)
        self.seen = seen

    @discord.ui.button(label="Edit", custom_id="edit")
    async def edit(self, interaction, _):
        user = interaction.user
        self.seen.append((user.id, await interaction.client.is_owner(user), has_permission(user, "ban_members"),
                          interaction.permissions.administrator))
        self.task = asyncio.create_task(self.afterwards(interaction))
        await interaction.response.edit_message(content="Changed")

    async def afterwards(self, interaction):
        await asyncio.sleep(0.05)
        self.seen.append(await interaction.client.is_owner(interaction.user))

    @discord.ui.button(label="Secret", custom_id="secret")
    async def secret(self, interaction, _):
        view = discord.ui.View()
        view.add_item(discord.ui.Button(label="Again", custom_id="again"))
        view.children[0].callback = self.again
        await interaction.response.send_message("Only for you", view=view, ephemeral=True,
                                                file=discord.File(io.BytesIO(b"dots"), "card.png"))

    async def again(self, interaction):
        await interaction.response.edit_message(content="Still only for you", view=None)

    @discord.ui.button(label="Slow", custom_id="slow")
    async def slow(self, interaction, _):
        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.edit_original_response(content="Ready")
        await interaction.followup.send("And everyone can see this")

    @discord.ui.button(label="Form", custom_id="open")
    async def form(self, interaction, _):
        await interaction.response.send_modal(Form(self.seen))

    @discord.ui.button(label="Off", custom_id="off", disabled=True)
    async def off(self, interaction, _):
        self.seen.append("off")

    @discord.ui.select(custom_id="pick", options=[discord.SelectOption(label="One"), discord.SelectOption(label="Two")])
    async def pick(self, interaction, select):
        self.seen.append(select.values)
        await interaction.response.defer()
        await interaction.edit_original_response(content=select.values[0])

    @discord.ui.select(cls=discord.ui.UserSelect, custom_id="who")
    async def who(self, interaction, select):
        self.seen.append((type(select.values[0]).__name__, select.values[0].id))
        await interaction.response.send_message("Chosen")

    @discord.ui.select(cls=discord.ui.ChannelSelect, custom_id="where")
    async def where(self, interaction, select):
        self.seen.append(select.values[0].name)
        await interaction.response.defer()


class OwnPressTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        own_presses.used.clear()
        own_presses.hidden.clear()
        self.bot = bot = ActualicBot(command_prefix=".", help_command=None, intents=discord.Intents.none())
        bot.loop = asyncio.get_running_loop()
        self.state = state = bot._connection
        bot.http.token, bot.owner_id = TOKEN, OWNER
        state.user = discord.ClientUser(state=state, data=ME_RAW | {"verified": True, "mfa_enabled": True})
        bot.http._HTTPClient__session, state.application_id = None, ME
        bot.add_listener(expired_panels, "on_interaction")
        self.guild = discord.Guild(state=state, data={"id": "1", "name": "Home", "owner_id": str(OWNER), "roles": [
            {"id": "1", "name": "@everyone", "permissions": "0", "position": 0}],
            "channels": [{"id": str(ROOM), "name": "general", "type": 0, "position": 0}]})
        state._add_guild(self.guild)
        self.me = discord.Member(state=state, guild=self.guild, data={"user": ME_RAW, "roles": [], "flags": 0, "joined_at": None})
        self.guild._add_member(self.me)
        self.seen, self.posted, self.edited, self.deleted, self.next = [], [], [], [], 1000
        self.menu = Menu(self.seen)
        self.raw = {500: self.message_data("Menu", 500, components=self.menu.to_components())}
        state._view_store.add_view(self.menu, 500)
        http = bot.http
        http.get_message, http.send_message = AsyncMock(side_effect=self.get_message), AsyncMock(side_effect=self.send_message)
        http.edit_message = AsyncMock(side_effect=self.edit_message)
        http.delete_message = AsyncMock(side_effect=self.delete_message)
        self.addCleanup(lambda: [task.cancel() for task in own_presses.sweeping])

    def message_data(self, content, number, **more):
        return {"id": str(number), "channel_id": str(ROOM), "type": 0, "author": ME_RAW, "content": content,
                "timestamp": NOW.isoformat(),
                "edited_timestamp": None, "tts": False, "mention_everyone": False,
                "mentions": [], "mention_roles": [], "pinned": False,
                "attachments": [], "embeds": [], "components": [], **more}

    async def get_message(self, _, number):
        if number not in self.raw:
            raise discord.NotFound(NS(status=404, reason="Not Found"), "Unknown Message")
        return self.raw[number]

    async def send_message(self, _, *, params):
        body = params.payload or own_presses._body(None, params.multipart)
        self.next += 1
        self.posted.append((body, [file.fp.read() for file in params.files or ()]))
        return self.message_data(body.get("content") or "", self.next)

    async def edit_message(self, _, number, *, params):
        self.edited.append((number, params.payload))
        return self.message_data(params.payload.get("content") or "", number)

    async def delete_message(self, _, number, **__):
        self.deleted.append(number)

    def packet(self, *, token=TOKEN, room=ROOM, way=own_presses.TO_BOT, at=None, **asked):
        self.next += 1
        data = {"at": int((at or NOW).timestamp()), "id": f"press{self.next}", "type": 3, "message": "500",
                "component_type": 2, **asked}
        return own_presses.PREFIX + base64.b64encode(own_presses.seal(token, way, room, data)).decode()

    def message(self, content, **more):
        self.next += 1
        return NS(**{"id": self.next, "author": self.me, "content": content, "nonce": None, "webhook_id": None,
                     "created_at": NOW, "attachments": [],
                     "channel": self.guild.get_channel(ROOM), "guild": self.guild, "_state": self.state, **more})

    async def send(self, message):
        with patch("bot.bot", self.bot):
            await on_message(message)

    async def press(self, custom_id, files=(), **more):
        message = self.message(self.packet(custom_id=custom_id, **more), attachments=list(files))
        await self.send(message)
        self.assertIn(message.id, self.deleted, "the press is deleted once it has been read")

    def told(self):
        found = []
        for body, files in self.posted:
            if body["content"].startswith(own_presses.PREFIX):
                packet = files[0] if files else base64.b64decode(body["content"][len(own_presses.PREFIX):])
                found.append(own_presses.unseal(TOKEN, own_presses.TO_GUISE, ROOM, packet))
        return found

    def test_packets_match_the_ones_guise_makes(self):
        sealed = base64.b64decode("AAECAwQFBgcICQoLS30J4wH3j/E+dT3MrswJpP7u4xViEQH8WJ382wrfV39bh9mV/iubabpwgYlOtuFd71sLyOw=")
        self.assertEqual(own_presses.unseal(TOKEN, own_presses.TO_BOT, 10, sealed), {"type": 3, "word": "café"})

    async def test_a_press_works_with_owner_access_until_it_ends(self):
        await self.press("edit")
        self.assertEqual(self.seen, [(ME, True, True, True)])
        self.assertEqual([(number, body["content"]) for number, body in self.edited], [(500, "Changed")])
        await self.menu.task
        self.assertFalse(self.seen[-1], "work left running must lose the owner's access")
        self.assertFalse(has_permission(self.me, "ban_members"))

    async def test_hidden_answers_are_never_posted(self):
        await self.press("secret")
        self.assertFalse([body for body, _ in self.posted if "Only for you" in str(body)])
        shown, = self.told()
        self.assertEqual((shown["type"], shown["message"]["content"]), ("show", "Only for you"))
        self.assertEqual(base64.b64decode(shown["files"]["card.png"]), b"dots")
        self.assertEqual(shown["message"]["attachments"][0]["filename"], "card.png")
        await self.press("again", message=shown["message"]["id"])
        again = self.told()[-1]
        self.assertEqual((again["message"]["id"], again["message"]["content"], again["message"]["components"]),
                         (shown["message"]["id"], "Still only for you", []))
        self.assertEqual(self.edited, [])

    async def test_a_slow_answer_stays_hidden_and_later_ones_need_not(self):
        await self.press("slow")
        shown, = self.told()
        self.assertEqual(shown["message"]["content"], "Ready")
        self.assertIn("And everyone can see this", [body["content"] for body, _ in self.posted])

    async def test_forms_go_to_guise_and_come_back_with_files(self):
        await self.press("open")
        form, = self.told()
        self.assertEqual((form["type"], form["form"]["title"], form["form"]["custom_id"]), ("form", "Search", "form"))
        file = NS(id=77, filename="face.gif", size=4, url="https://x/face.gif", proxy_url="https://x/face.gif",
                  content_type="image/gif", width=1, height=1)
        await self.press("form", type=5, files=[file], components=[
            {"type": 1, "components": [{"type": 4, "custom_id": "words", "value": "music"}]},
            {"type": 18, "component": {"type": 19, "custom_id": "picture", "values": [0]}}])
        self.assertEqual(self.seen, [("music", ["face.gif"])])
        self.assertEqual(self.edited[-1][1]["content"], "Found music")

    async def test_menus_give_what_was_picked_and_nothing_else(self):
        http = self.bot.http
        http.get_member = AsyncMock(return_value={"user": PERSON, "roles": [], "flags": 0, "joined_at": None})
        http.get_channel = AsyncMock(return_value={"id": "12", "guild_id": "1", "type": 0, "name": "helpers", "position": 1})
        await self.press("pick", component_type=3, values=["Two"])
        await self.press("who", component_type=5, values=["51"])
        await self.press("where", component_type=8, values=["12"])
        self.assertEqual(self.seen, [["Two"], ("Member", 51), "helpers"])
        self.assertEqual(self.edited[0][1]["content"], "Two")
        for wrong in (["Three"], ["One", "Two"], []):
            await self.press("pick", component_type=3, values=wrong)
        self.assertEqual(len(self.seen), 3)

    async def test_what_cannot_be_pressed_says_so(self):
        self.raw[501] = self.message_data("Old", 501, components=self.raw[500]["components"])
        self.raw[502] = self.message_data("Theirs", 502, components=self.raw[500]["components"], author=PERSON)
        await self.press("off")
        await self.press("edit", message="499")
        await self.press("edit", message="502")
        await self.press("edit", message="501")
        self.assertEqual(self.seen, [])
        self.assertEqual([said["type"] for said in self.told()], ["failed"] * 3 + ["show"])

    async def test_the_owner_can_pick_a_status_in_guise(self):
        cog = NS(choose=AsyncMock())
        with patch.object(self.bot, "get_cog", lambda name: cog if name == "Presence" else None):
            await self.press("", type="status", status="dnd", text="Busy")
        cog.choose.assert_awaited_once_with("dnd", "Busy")

    async def test_nobody_can_make_or_reuse_a_press(self):
        good = self.packet(custom_id="edit")
        await self.send(self.message(good))
        self.assertEqual(len(self.seen), 1)
        for name, message in {
            "used already": self.message(good), "rubbish": self.message("guise:AAAA"),
            "not base64": self.message("guise:hello there"),
            "another token": self.message(self.packet(custom_id="edit", token="other")),
            "another channel": self.message(self.packet(custom_id="edit", room=11)),
            "an answer sent back": self.message(self.packet(custom_id="edit", way=own_presses.TO_GUISE)),
            "an old one": self.message(self.packet(custom_id="edit", at=NOW - timedelta(hours=1))),
            "another bot": self.message(self.packet(custom_id="edit"), author=NS(id=77, bot=True)),
            "a webhook": self.message(self.packet(custom_id="edit"), webhook_id=5),
        }.items():
            with self.subTest(name):
                before = len(self.deleted)
                await self.send(message)
                self.assertEqual((len(self.seen), len(self.deleted)), (1, before))

    async def test_everyone_elses_answers_still_go_to_discord(self):
        with patch.object(own_presses.AsyncWebhookAdapter, "request", AsyncMock(return_value="theirs")) as request:
            route = discord.http.Route("GET", "/webhooks/{webhook_id}/{webhook_token}", webhook_id=5, webhook_token="not ours")
            self.assertEqual(await own_presses.desk.request(route, None), "theirs")
            request.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
