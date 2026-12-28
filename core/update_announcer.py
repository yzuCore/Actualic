from core import theme
import asyncio
from datetime import timedelta
import hashlib
import json
from pathlib import Path
import uuid

import discord
from database.storage import load_json, save_json


class UpdateAnnouncer:
    def __init__(self, client, root, *, config_dir=None, runtime_dir=None):
        self.client = client
        self.root = Path(root).resolve()
        self.config_dir = config_dir or self.root
        self.state_path = (runtime_dir or self.root) / "update_state.json"
        self.lock = asyncio.Lock()
        config = load_json(self.config_dir / "update_config.json")
        self.channel_id = self._snowflake(config.get("channel_id"))
        self.guild_id = self._snowflake(config.get("guild_id"))
        self.notes = load_json(self.config_dir / "release_notes.json")
        self.notes_hash = self._hash_json(self.notes)
        self.revision = self._fingerprint()
        self._validate_notes()

    @staticmethod
    def _snowflake(value):
        if isinstance(value, bool) or not str(value).isdecimal() or int(value) <= 0:
            raise ValueError(
                "Update channel and guild IDs must be positive Discord IDs"
            )
        return int(value)

    @staticmethod
    def _hash_json(value):
        return hashlib.sha256(
            json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    def _fingerprint(self):
        paths = [
            path for path in self.root.glob("*.py") if not path.name.startswith("test_")
        ]
        for package in (
            "core",
            "security",
            "moderation",
            "lastfm",
            "utilities",
            "database",
            "management",
            "community",
        ):
            paths.extend((self.root / package).glob("*.py"))
        paths.append(self.config_dir / "requirements.txt")
        scripts = self.root / "scripts"
        paths.extend(scripts.glob("*.bat"))
        files = {}
        for path in sorted(paths):
            if path.is_file():
                if path.is_symlink() or path.resolve() != path:
                    raise ValueError(
                        "Update fingerprint cannot follow links outside the project"
                    )
                files[path.relative_to(self.root).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
        return self._hash_json({"files": files, "notes_hash": self.notes_hash})

    def _validate_notes(self):
        if not self.notes:
            return
        for key, limit in (("version", 80), ("title", 256), ("description", 3000)):
            if (
                not isinstance(self.notes.get(key), str)
                or not 1 <= len(self.notes[key]) <= limit
            ):
                raise ValueError("Invalid release notes text")
        sections = self.notes.get("sections", [])
        if not isinstance(sections, list) or len(sections) > 10:
            raise ValueError("Invalid release notes sections")
        total = len(self.notes["title"]) + len(self.notes["description"]) + 180
        for section in sections:
            if not isinstance(section, dict):
                raise ValueError("Invalid release notes section")
            for key, limit in (("name", 256), ("value", 1024)):
                if (
                    not isinstance(section.get(key), str)
                    or not 1 <= len(section[key]) <= limit
                ):
                    raise ValueError("Invalid release notes field")
                total += len(section[key])
        if total > 6000:
            raise ValueError("Release notes exceed Discord embed limits")

    def _load_state(self):
        state = load_json(self.state_path)
        for key in ("delivered", "pending"):
            if key in state and not isinstance(state[key], dict):
                raise ValueError(
                    "Invalid update delivery state; inspect it before retrying"
                )
        return state

    def _matches(self, entry):
        return (
            entry.get("revision") == self.revision
            and entry.get("channel_id") == self.channel_id
            and entry.get("guild_id") == self.guild_id
        )

    def _told(self):
        if not self.notes:
            return []
        return [self._hash_json([self.notes["title"], self.notes["description"]])] + [
            self._hash_json([section["name"], section["value"]]) for section in self.notes.get("sections", [])
        ]

    def _already_told(self, previous):
        if isinstance(previous.get("told"), list):
            return set(previous["told"])
        embed = previous.get("embed") or {}
        return {self._hash_json([embed.get("title"), embed.get("description")])} | {
            self._hash_json([item.get("name"), item.get("value")]) for item in embed.get("fields", [])
        }

    def _make_embed(self, previous):
        told = self._already_told(previous)
        heading, *marks = self._told() or [None]
        sections = [section for section, mark in zip(self.notes.get("sections", []), marks) if mark not in told]
        embed = discord.Embed(title="Actualic | Bot update", color=theme.PRIMARY, timestamp=discord.utils.utcnow())
        if heading and heading not in told:
            embed.title, embed.description = self.notes["title"], self.notes["description"]
        elif not sections:
            embed.description = "Actualic has been updated."
        for section in sections:
            embed.add_field(name=section["name"], value=section["value"], inline=False)
        embed.set_footer(text="Actualic updates")
        return embed

    def current_embed(self):
        state = self._load_state()
        for key in ("delivered", "pending"):
            entry = state.get(key, {})
            if self._matches(entry) and isinstance(entry.get("embed"), dict):
                posted = discord.Embed.from_dict(entry["embed"])
                break
        else:
            posted = None
        embed = self._make_embed({})
        if posted is not None:
            embed.timestamp = posted.timestamp
            embed.set_footer(text=posted.footer.text)
        return embed

    async def _channel(self):
        channel = self.client.get_channel(self.channel_id)
        if channel is None:
            channel = await self.client.fetch_channel(self.channel_id)
        if (
            not isinstance(channel, discord.TextChannel)
            or channel.id != self.channel_id
            or channel.guild.id != self.guild_id
        ):
            raise ValueError(
                "Configured updates destination is not the expected server text channel"
            )
        if channel.guild.me is not None:
            permissions = channel.permissions_for(channel.guild.me)
            if not all(
                getattr(permissions, key)
                for key in (
                    "view_channel",
                    "send_messages",
                    "embed_links",
                    "read_message_history",
                )
            ):
                raise PermissionError(
                    "Bot updates needs View Channel, Send Messages, Embed Links and Read Message History"
                )
        return channel

    async def _recover_pending(self, channel, pending):
        created = discord.utils.parse_time(pending["created_at"])
        if created is None:
            raise ValueError("Invalid pending update timestamp")
        footer = pending["embed"]["footer"]["text"]
        scanned = 0
        async for message in channel.history(
            limit=100, after=created - timedelta(seconds=5)
        ):
            scanned += 1
            if message.author.id == self.client.user.id:
                if any(embed.footer.text == footer for embed in message.embeds):
                    return message
        if scanned >= 100:
            raise RuntimeError("Pending announcement needs manual review.")
        return None

    def _finish(self, state, pending, message):
        delivered = dict(pending)
        delivered["message_id"] = message.id
        state["delivered"] = delivered
        state.pop("pending", None)
        save_json(self.state_path, state)

    async def publish(self):
        async with self.lock:
            state = await asyncio.to_thread(self._load_state)
            if self._matches(state.get("delivered", {})):
                return "unchanged"
            channel = await self._channel()
            pending = state.get("pending", {})
            if self._matches(pending):
                recovered = await self._recover_pending(channel, pending)
                if recovered is not None:
                    await asyncio.to_thread(self._finish, state, pending, recovered)
                    return "recovered"
            else:
                embed = self._make_embed(state.get("delivered", {}))
                version = self.notes.get("version", "update")
                embed.set_footer(text=f"Actualic | {version} | {uuid.uuid4().hex[:12]}")
                pending = {
                    "revision": self.revision,
                    "notes_hash": self.notes_hash,
                    "told": self._told(),
                    "channel_id": self.channel_id,
                    "guild_id": self.guild_id,
                    "created_at": discord.utils.utcnow().isoformat(),
                    "embed": embed.to_dict(),
                }
                state["pending"] = pending
                await asyncio.to_thread(save_json, self.state_path, state)
            message = await channel.send(
                embed=discord.Embed.from_dict(pending["embed"]),
                allowed_mentions=discord.AllowedMentions.none(),
            )
            await asyncio.to_thread(self._finish, state, pending, message)
            return "sent"

    async def run(self):
        await self.client.wait_until_ready()
        last_error = None
        while not self.client.is_closed():
            try:
                result = await self.publish()
                print(f"Bot updates: {result}.")
                return
            except (
                discord.HTTPException,
                OSError,
                RuntimeError,
                ValueError,
                KeyError,
                TypeError,
                asyncio.TimeoutError,
            ) as error:
                error_type = type(error).__name__
                if error_type != last_error:
                    print(
                        f"Bot updates: {error_type}; check channel permissions/configuration. Retrying in 5 minutes."
                    )
                    last_error = error_type
                await asyncio.sleep(300)
