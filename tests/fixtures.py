from datetime import timedelta
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

import discord
from discord.ext import commands

import bot as app
from community import levels
from community.settings import Community
from core import at_rest
from database.storage import _connection
from lastfm.lastfm_client import SessionStore
from lastfm.lastfm_features import LastFmFeatures
from security.security_features import Protection
from tests.support import Guild, Member, Role



def use_private_key():
    from cryptography.fernet import Fernet

    folder = tempfile.TemporaryDirectory()
    key = Path(folder.name) / "session.key"
    key.write_bytes(Fernet.generate_key())
    if os.name != "nt":
        key.chmod(0o600)
    patcher = patch.dict(os.environ, ACTUALIC_SESSION_KEY_FILE=str(key))
    patcher.start()
    at_rest.cipher.cache_clear()
    for undo in (patcher.stop, at_rest.cipher.cache_clear, folder.cleanup):
        unittest.addModuleCleanup(undo)


PROJECT = Path(__file__).resolve().parent.parent


def context():
    author = NS(
        id=1,
        mention="<@1>",
        avatar=None,
        default_avatar=NS(url="https://example.com/a.png"),
        top_role=10,
        guild_permissions=NS(
            administrator=True,
            ban_members=True,
            kick_members=True,
            moderate_members=True,
            manage_messages=True,
        ),
        display_avatar=NS(url="https://example.com/a.png"),
    )
    guild = NS(
        id=100,
        owner_id=99,
        me=NS(
            id=3,
            top_role=20,
            guild_permissions=NS(ban_members=True, moderate_members=True),
        ),
    )
    guild.get_member = lambda uid: author if uid == 1 else None
    return NS(
        author=author,
        bot=app.bot,
        guild=guild,
        channel=NS(id=200),
        send=AsyncMock(),
        clean_prefix=".",
    )


def menu_text(view):
    return "\n".join(item.content for item in view.walk_children() if isinstance(item, discord.ui.TextDisplay))


def member():
    return NS(
        id=4,
        top_role=2,
        mention="<@4>",
        send=AsyncMock(return_value=NS(edit=AsyncMock(return_value=object()))),
        timeout=AsyncMock(),
        ban=AsyncMock(),
    )


class FakeProtector:
    def protect(self, value):
        return "protected:" + value[::-1]

    def unprotect(self, value):
        return value.removeprefix("protected:")[::-1]


class TempFolderCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()


class CommunityCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=PROJECT)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.svc = Community(self.root)
        self.guild = Guild()
        self.bot = commands.Bot(command_prefix=".", intents=discord.Intents.all())
        self.bot.community = self.svc
        self.svc.bot = self.bot
        self.addAsyncCleanup(self.bot.close)

    def level_fixture(self, *, xp=90):
        levels.install(self.bot, self.root)
        guild, user = self.guild, self.guild.members[5]
        guild.member_count = 7
        user.roles = [guild.default_role]
        user.add_roles = AsyncMock()
        role = guild.mod
        role.guild = guild
        role.permissions = discord.Permissions.none()
        guild.me.guild_permissions.manage_roles = True
        self.bot.protection = NS(
            config=lambda gid: dict(exempt_roles=[], staff_roles=[]),
            legacy=lambda: {},
            exemption_ids=lambda *_: set(),
            quarantine=NS(state=NS(data={}), active=lambda *args: False),
        )
        self.svc.change(guild.id, modules={"levels": True}, rewards={"1": role.id}, xp_cooldown=20)
        with _connection(self.root) as db:
            db.execute("INSERT INTO activity VALUES (?,?,?,100)", (guild.id, user.id, xp))
        message = NS(guild=guild, author=user, content="activity", channel=NS(send=AsyncMock()))
        return guild, user, role, message

    def pending_rewards(self):
        with _connection(self.root) as db:
            return db.execute(
                """SELECT reward.level, attempt.attempted FROM pending_level_rewards AS reward
                   LEFT JOIN level_reward_attempts AS attempt USING(guild,member,level)"""
            ).fetchall()


class ProtectionCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=PROJECT)
        self.root = Path(self.temp.name)
        self.guild = Guild()
        self.channel = self.guild.channel(
            overwrites={
                self.guild.default_role: discord.PermissionOverwrite(view_channel=False)
            }
        )
        self.bot = NS(user=self.guild.me)
        self.service = Protection(self.bot, self.root, lambda: {})
        self.ctx = NS(
            guild=self.guild,
            author=self.guild.members[1],
            channel=self.channel,
            send=AsyncMock(),
            bot=self.bot,
        )
        self.service.update(self.guild.id, alert_channel=self.channel.id)
        self.service.started = discord.utils.utcnow() - timedelta(seconds=60)

    def tearDown(self):
        self.temp.cleanup()

    def marker(self):
        return self.guild.get_role(self.service.quarantine.state.data["100"]["role_id"])

    def entry(
        self, id, *, actor=4, age=0, action=discord.AuditLogAction.channel_delete
    ):
        return NS(
            id=id,
            guild=self.guild,
            user_id=actor,
            target=NS(id=500 + id),
            action=action,
            created_at=discord.utils.utcnow() - timedelta(seconds=age),
        )

    def message(self, id, *, actor=4, text="spam", mentions=0):
        return NS(
            id=id,
            guild=self.guild,
            author=self.guild.members[actor],
            webhook_id=None,
            channel=self.channel,
            content=text,
            mentions=[NS(id=1000 + i) for i in range(mentions)],
            role_mentions=[],
            mention_everyone=False,
            delete=AsyncMock(),
        )

    def added_bot(self, *, admin=True, position=50):
        managed = Role(70, position, admin=admin, managed=True)

        async def edit(*, permissions, reason):
            managed.permissions = permissions

        managed.edit = AsyncMock(side_effect=edit)
        self.guild.roles.append(managed)
        bot = Member(self.guild, 7, [self.guild.default_role, managed])
        bot.bot = True
        self.guild.members[7] = bot
        return bot, managed

    def bot_entry(self, id, actor=4):
        return NS(id=id, guild=self.guild, user_id=actor, target=NS(id=7),
                  action=discord.AuditLogAction.bot_add, created_at=discord.utils.utcnow())


class LastFmCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=PROJECT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.users = {"1": {"lastfm_username": "tester", "verified": True}}
        self.client = NS(can_auth=True, api_key="public-fixture-key", invalidate=Mock())
        self.request = AsyncMock()
        self.save_users = Mock()
        self.service = LastFmFeatures(
            None,
            self.root,
            self.client,
            self.request,
            lambda: self.users,
            self.save_users,
        )
        self.service.sessions = SessionStore(
            self.root / ".lastfm_sessions.json", FakeProtector()
        )
        self.ctx = NS(
            author=NS(id=1, send=AsyncMock()), guild=NS(id=100), send=AsyncMock()
        )

    def interaction(self, user_id=1):
        return NS(
            user=NS(id=user_id),
            response=NS(
                send_message=AsyncMock(), defer=AsyncMock(), is_done=lambda: True
            ),
            followup=NS(send=AsyncMock()),
            edit_original_response=AsyncMock(),
        )


def shown(send):
    call = send.call_args
    embed = call.kwargs.get("embed")
    parts = [call.args[0] if call.args else call.kwargs.get("content")]
    if embed is not None:
        parts += [embed.title, embed.description, *(f"{item.name}\n{item.value}" for item in embed.fields), embed.footer.text]
    return "\n".join(str(part) for part in parts if part)
