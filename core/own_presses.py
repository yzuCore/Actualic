import asyncio
import base64
import hashlib
import hmac
import json
import logging
import mimetypes
import secrets
import zlib
from collections import OrderedDict, deque
from types import SimpleNamespace

import discord
from discord.http import MultipartParameters
from discord.webhook.async_ import AsyncWebhookAdapter, async_context

from core.own_commands import AGE, Asker, Signed, current

PURPOSE, PREFIX, PACKET = b"guise-press-v1", "guise:", "guise.bin"
TO_BOT, TO_GUISE = "to-bot", "to-guise"
SHORT = 1400
BIGGEST, FILES = 1 << 20, 8 << 20
UNCOLLECTED = 20
HIDDEN, QUIET = 1 << 6, 1 << 12
NOBODY = {"parse": []}
ENTITIES = {5: "users", 6: "roles", 7: "mentionable", 8: "channels"}
log = logging.getLogger(__name__)
used = deque(maxlen=500)
presses, hidden, sweeping = OrderedDict(), OrderedDict(), set()


def _cipher(token):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    return AESGCM(hmac.new(token.encode(), PURPOSE, hashlib.sha256).digest())


def seal(token, way, channel_id, data, nonce=None):
    nonce = nonce or secrets.token_bytes(12)
    words = zlib.compress(json.dumps(data, separators=(",", ":")).encode())
    return nonce + _cipher(token).encrypt(nonce, words, f"{way}\n{channel_id}".encode())


def unseal(token, way, channel_id, packet):
    from cryptography.exceptions import InvalidTag

    try:
        return json.loads(zlib.decompress(_cipher(token).decrypt(packet[:12], packet[12:], f"{way}\n{channel_id}".encode())))
    except (InvalidTag, ValueError, zlib.error):
        return None


def _keep(store, key, value, most):
    store[key] = value
    while len(store) > most:
        store.popitem(last=False)


def _parts(components):
    for part in components or ():
        yield part
        inside = [part[name] for name in ("accessory", "component") if part.get(name)]
        yield from _parts([*inside, *(part.get("components") or ())])


def _allowed(message, asked):
    part = next((part for part in _parts(message.get("components")) if part.get("custom_id") == asked["custom_id"]), None)
    if part is None or part.get("disabled") or part["type"] != asked["component_type"]:
        return False
    if part["type"] == 2:
        return True
    values = asked.get("values") or []
    known = {option["value"] for option in part.get("options") or ()}
    fewest, most = part.get("min_values", 1), part.get("max_values", 1)
    return (1 if fewest is None else fewest) <= len(values) <= (most or 1) and (part["type"] != 3 or known.issuperset(values))


def _body(payload, multipart):
    if payload is not None:
        return payload
    return json.loads(next((part["value"] for part in multipart or () if part["name"] == "payload_json"), "{}"))


async def heard(bot, message):
    token = bot.http.token
    if bot.user is None or message.author.id != bot.user.id or message.webhook_id or not token \
            or not message.content.startswith(PREFIX):
        return False
    files = list(message.attachments)
    try:
        if len(message.content) > len(PREFIX):
            packet = base64.b64decode(message.content[len(PREFIX):], validate=True)
        elif files and files[0].filename == PACKET and files[0].size <= BIGGEST:
            packet = await files.pop(0).read()
        else:
            return False
    except (ValueError, discord.HTTPException):
        return False
    asked = unseal(token, TO_BOT, message.channel.id, packet)
    if asked is None or asked["id"] in used or abs(message.created_at.timestamp() - asked["at"]) > AGE:
        return False
    used.append(asked["id"])
    if not files:
        await _delete(bot, message.channel.id, message.id)
    if asked["type"] == "status":
        if presence := bot.get_cog("Presence"):
            await presence.choose(asked.get("status"), asked.get("text") or "")
        return True
    try:
        await Press(bot, message, asked, files).run()
    finally:
        if files:
            await _delete(bot, message.channel.id, message.id)
    return True


async def _delete(bot, channel_id, message_id):
    try:
        await bot.http.delete_message(channel_id, message_id)
    except discord.HTTPException:
        pass


class Desk(AsyncWebhookAdapter):
    async def request(self, route, session, **given):
        press = presses.get(route.webhook_token)
        return await (super().request(route, session, **given) if press is None else press.answer(route, **given))


desk = Desk()


class Press:
    def __init__(self, bot, message, asked, files):
        self.bot, self.http, self.asked, self.files = bot, bot.http, asked, files
        self.packet, self.channel, self.guild = message, message.channel, message.guild
        self.token, self.answered = secrets.token_urlsafe(24), asyncio.Event()
        self.original = self.waiting = None
        _keep(presses, self.token, self, 200)

    async def run(self):
        target = await self.target()
        if target is None:
            return await self.tell("failed", why="That message has changed or gone.")
        store = self.bot._connection._view_store
        now = Signed(self.bot.user.id)
        before, before_desk = current.set(now), async_context.set(desk)
        try:
            interaction = await self.interaction(target)
            had = set(store._ViewStore__tasks)
            data = interaction.data
            if self.asked["type"] == 5:
                store.dispatch_modal(data["custom_id"], interaction, data["components"], data["resolved"])
            else:
                store.dispatch_view(data["component_type"], data["custom_id"], interaction)
            self.bot.dispatch("interaction", interaction)
            log.info("The owner used a button, menu or form as the bot.")
            if running := store._ViewStore__tasks - had:
                await asyncio.wait(running)
            try:
                await asyncio.wait_for(self.answered.wait(), 3)
            except TimeoutError:
                await self.tell("failed", why="Nothing happened. That menu may have expired.")
        except discord.HTTPException:
            await self.tell("failed", why="Discord didn't allow that.")
        finally:
            now.open = False
            async_context.reset(before_desk)
            current.reset(before)

    async def target(self):
        which = int(self.asked["message"])
        try:
            message = await self.read(which)
        except discord.HTTPException:
            return None
        if int(message["author"]["id"]) != self.bot.user.id:
            return None
        return message if self.asked["type"] == 5 or _allowed(message, self.asked) else None

    async def interaction(self, target):
        state, guild = self.bot._connection, self.guild
        data = {"custom_id": self.asked["custom_id"]}
        if self.asked["type"] == 5:
            data["components"], data["resolved"] = self.asked["components"], await self.resolve(self.asked["components"])
        else:
            kind, values = self.asked["component_type"], self.asked.get("values") or []
            data |= {"component_type": kind, "values": values}
            if kind in ENTITIES:
                data["resolved"] = await self.resolve([{"type": kind, "values": values}])
        made = discord.Interaction(state=state, data={
            "id": str(self.packet.id), "type": self.asked["type"], "token": self.token, "version": 1,
            "data": data, "message": target,
            "application_id": str(self.bot.application_id or self.bot.user.id),
            "attachment_size_limit": getattr(guild, "filesize_limit", 10 << 20),
            "channel": {"id": str(self.channel.id), "type": self.channel.type.value},
            **({"guild_id": str(guild.id)} if guild else {}),
        })
        made.channel = made.message.channel = self.channel
        made.user = Asker._copy(guild.me) if guild else self.packet.author
        made._permissions = discord.Permissions.all().value
        mine = self.channel.permissions_for(guild.me) if guild else discord.Permissions.private_channel()
        made._app_permissions = mine.value
        return made

    async def resolve(self, components):
        found = {"users": {}, "members": {}, "roles": {}, "channels": {}, "attachments": {}}
        roles = None
        for part in _parts(components):
            kind, values = part["type"], part.get("values") or []
            if kind == 19:
                files = [self.files[int(at)] for at in values]
                part["values"] = [str(file.id) for file in files]
                found["attachments"] |= {str(file.id): {
                    "id": str(file.id), "filename": file.filename, "size": file.size, "url": file.url,
                    "proxy_url": file.proxy_url,
                    "content_type": file.content_type, "width": file.width, "height": file.height} for file in files}
            if kind in (6, 7) and values and roles is None:
                roles = {role["id"]: role for role in await self.http.get_roles(self.guild.id)}
            for value in values if kind in ENTITIES else ():
                if kind in (6, 7) and value in roles:
                    found["roles"][value] = roles[value]
                elif kind in (5, 7):
                    member = await self.http.get_member(self.guild.id, int(value))
                    found["users"][value] = member.pop("user")
                    found["members"][value] = member | {"permissions": "0"}
                elif kind == 8:
                    channel = await self.http.get_channel(int(value))
                    if int(channel.get("guild_id") or 0) == self.guild.id:
                        found["channels"][value] = channel | {"permissions": str(discord.Permissions.all().value)}
        return {name: what for name, what in found.items() if what}

    async def answer(self, route, *, payload=None, multipart=None, files=None, **_):
        body, last = _body(payload, multipart), route.url.rsplit("/", 1)[-1]
        if last == "callback":
            return await self.reply(body["type"], body.get("data") or {}, multipart, files)
        if route.method == "POST":
            return await self.add(body, multipart, files)
        which = self.original if last == "@original" else int(last)
        if which is None:
            if route.method == "PATCH":
                return await self.add(body, multipart, files)
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "There is no reply yet.")
        if route.method == "PATCH":
            return await self.change(which, body, multipart, files)
        return await (self.read(which) if route.method == "GET" else self.remove(which))

    async def reply(self, kind, data, multipart, files):
        message = None
        if kind == 4:
            message = await self.add(data, multipart, files)
        elif kind == 5:
            self.waiting = (data.get("flags") or 0) & HIDDEN
        elif kind == 6:
            self.original = int(self.asked["message"])
        elif kind == 7:
            self.original = int(self.asked["message"])
            message = await self.change(self.original, data, multipart, files)
        elif kind == 9:
            await self.tell("form", form=data, message=self.asked["message"])
        else:
            await self.tell("failed", why="That only works in Discord itself.")
        self.answered.set()
        said = {"interaction": {"id": str(self.packet.id), "type": self.asked["type"], "response_message_loading": kind == 5}}
        if message is not None:
            said["interaction"] |= {"response_message_id": message["id"],
                                    "response_message_ephemeral": int(message["id"]) in hidden}
            said["resource"] = {"type": kind, "message": message}
        return said

    async def add(self, body, multipart, files):
        flags = body.get("flags") or 0
        if self.original is None and self.waiting is not None:
            flags = flags & ~HIDDEN | self.waiting
        body = body | {"flags": flags & ~HIDDEN}
        if flags & HIDDEN:
            made = self.pretend(body)
            await self.show(made, body, files)
        else:
            made = await self.http.send_message(self.channel.id, params=self.posted(body, multipart, files))
        if self.original is None:
            self.original = int(made["id"])
        return made

    async def change(self, which, body, multipart, files):
        if which not in hidden:
            return await self.http.edit_message(self.channel.id, which, params=self.posted(body, multipart, files))
        message = hidden[which]
        for name in ("embeds", "components", "flags"):
            if name in body:
                message[name] = body[name] or ([] if name != "flags" else 0)
        if "content" in body:
            message["content"] = body["content"] or ""
        message["edited_timestamp"] = discord.utils.utcnow().isoformat()
        await self.show(message, body, files)
        return message

    async def read(self, which):
        if which in hidden and hidden[which]["channel_id"] == str(self.channel.id):
            return hidden[which]
        return await self.http.get_message(self.channel.id, which)

    async def remove(self, which):
        if hidden.pop(which, None) is None:
            return await self.http.delete_message(self.channel.id, which)
        return await self.tell("gone", message=str(which))

    @staticmethod
    def posted(body, multipart, files):
        body = {name: value for name, value in body.items() if name != "tts"}
        if not files:
            return MultipartParameters(payload=body, multipart=None, files=None)
        rest = [part for part in multipart if part["name"] != "payload_json"]
        form = [{"name": "payload_json", "value": json.dumps(body)}, *rest]
        return MultipartParameters(payload=None, multipart=form, files=files)

    def pretend(self, body):
        me, now = self.bot.user, discord.utils.utcnow()
        made_up = discord.utils.time_snowflake(now) + secrets.randbelow(1 << 22)
        return {
            "id": str(made_up), "channel_id": str(self.channel.id), "type": 0, "content": body.get("content") or "", "tts": False,
            "author": {"id": str(me.id), "username": me.name, "global_name": me.global_name, "discriminator": "0", "bot": True,
                       "avatar": me.avatar.key if me.avatar else None},
            "timestamp": now.isoformat(), "edited_timestamp": None, "mention_everyone": False,
            "mentions": [], "mention_roles": [],
            "pinned": False, "attachments": [], "embeds": body.get("embeds") or [], "components": body.get("components") or [],
            "flags": body["flags"] | HIDDEN,
        }

    async def show(self, message, body, files):
        new = {}
        for at, file in enumerate(files or ()):
            file.reset(seek=True)
            raw = file.fp.read()
            new[file.filename] = raw
        if "attachments" in body or new:
            kept = {str(part.get("id")) for part in body.get("attachments") or ()}
            old = [part for part in message["attachments"] if part["id"] in kept]
            message["attachments"] = old + [{
                "id": str(secrets.randbits(62) | 1 << 61), "filename": name, "size": len(raw), "url": f"attachment://{name}",
                "proxy_url": f"attachment://{name}", "content_type": mimetypes.guess_type(name)[0]} for name, raw in new.items()]
        _keep(hidden, int(message["id"]), message, 100)
        fits = sum(map(len, new.values())) <= FILES
        files = {name: base64.b64encode(raw).decode() for name, raw in new.items()} if fits else {}
        await self.tell("show", message=message, files=files)

    async def tell(self, kind, **more):
        data = {"at": int(discord.utils.utcnow().timestamp()), "id": secrets.token_hex(8),
                "for": self.asked["id"], "type": kind, **more}
        packet = seal(self.http.token, TO_GUISE, self.channel.id, data)
        body = {"content": PREFIX, "flags": QUIET, "allowed_mentions": NOBODY}
        if len(packet) <= SHORT:
            body["content"] = PREFIX + base64.b64encode(packet).decode()
            params = MultipartParameters(payload=body, multipart=None, files=None)
        else:
            from io import BytesIO

            with discord.http.handle_message_parameters(file=discord.File(BytesIO(packet), PACKET)) as made:
                form = [{"name": "payload_json", "value": json.dumps(body)},
                        *(part for part in made.multipart if part["name"] != "payload_json")]
                params = MultipartParameters(payload=None, multipart=form, files=made.files)
                sent = await self.http.send_message(self.channel.id, params=params)
                return self.sweep(sent["id"])
        self.sweep((await self.http.send_message(self.channel.id, params=params))["id"])

    def sweep(self, message_id):
        async def later():
            await asyncio.sleep(UNCOLLECTED)
            await _delete(self.bot, self.channel.id, int(message_id))

        task = asyncio.create_task(later())
        sweeping.add(task)
        task.add_done_callback(sweeping.discard)
