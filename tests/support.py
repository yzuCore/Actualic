"""A stand-in Discord server, with members, roles and channels, for tests that need one."""
import copy
from unittest.mock import AsyncMock, Mock

import discord


class Role:
    def __init__(self, id, position=0, *, admin=False, managed=False, name=None):
        self.id, self.position, self.managed = id, position, managed
        self.name = name or f"Role {id}"
        self.permissions = discord.Permissions(administrator=admin)
        self.mention = f"<@&{id}>"

    def __lt__(self, other):
        return self.position < other.position

    def is_default(self):
        return self.id == 100

    def __ge__(self, other):
        return self.position >= other.position


class Member:
    def __init__(self, guild, id, roles):
        self.guild, self.id, self.roles = guild, id, roles
        self.name = self.display_name = f"Member {id}"
        self.mention = f"<@{id}>"
        self.bot = id == 3
        self.avatar = self.default_avatar = None
        self.send = AsyncMock()
        self.edit = AsyncMock(side_effect=self.change)

    @property
    def top_role(self):
        return max(self.roles, key=lambda r: r.position)

    @property
    def guild_permissions(self):
        value = 0
        for role in self.roles:
            value |= role.permissions.value
        return (
            discord.Permissions.all()
            if discord.Permissions(value).administrator
            else discord.Permissions(value)
        )

    async def change(self, *, roles, reason):
        self.roles = [self.guild.default_role] + list(roles)
        return self


class Guild:
    def __init__(self):
        self.id = 100
        self.owner_id = 99
        self.name = "Fixture"
        self.default_role = Role(100)
        self.mod = Role(10, 10)
        self.mod.permissions.manage_channels = True
        self.admin = Role(80, 80, admin=True)
        self.botrole = Role(90, 90, admin=True)
        self.roles = [self.default_role, self.mod, self.admin, self.botrole]
        self.members = {}
        for uid, role in [
            (1, self.admin),
            (3, self.botrole),
            (4, self.mod),
            (5, self.mod),
            (99, self.admin),
        ]:
            self.members[uid] = Member(self, uid, [self.default_role, role])
        self.me = self.members[3]
        self.channels = []
        self.categories = []
        self.nextid = 200
        self.fetch_member = AsyncMock(side_effect=lambda uid: self.members[uid])
        self.fetch_channel = AsyncMock(side_effect=lambda uid: self.get_channel(uid))
        self.create_category = AsyncMock(side_effect=self.category)
        self.create_text_channel = AsyncMock(side_effect=self.text)
        self.create_role = AsyncMock(side_effect=self.role)

    def get_member(self, uid):
        return self.members.get(uid)

    def get_role(self, rid):
        return next((r for r in self.roles if r.id == rid), None)

    def get_channel(self, cid):
        return next((c for c in self.channels if c.id == cid), None)

    async def category(self, name, *, overwrites, reason):
        return self.channel(name, overwrites=overwrites, category=True)

    async def text(self, name, *, category=None, overwrites, reason, topic=None):
        return self.channel(name, parent=category, overwrites=overwrites)

    async def role(self, *, name, permissions, reason):
        role = Role(300 + len(self.roles), 1, name=name)
        role.permissions = permissions
        self.roles.append(role)
        return role

    def channel(self, name="general", *, parent=None, overwrites=None, category=False):
        c = Mock(spec=discord.CategoryChannel if category else discord.TextChannel)
        c.id = self.nextid
        self.nextid += 1
        c.guild = self
        c.name = name
        c.mention = f"<#{c.id}>"
        c.category = parent
        c.category_id = parent.id if parent else None
        c.position = len(self.channels)
        c.type = discord.ChannelType.category if category else discord.ChannelType.text
        c.overwrites = dict(overwrites or {})
        c.channels = []
        c.overwrites_for = lambda member: discord.PermissionOverwrite.from_pair(
            *c.overwrites.get(member, discord.PermissionOverwrite()).pair()
        )
        c.permissions_for = lambda member: (
            discord.Permissions.all()
            if member is not self.default_role
            and member.guild_permissions.administrator
            else discord.Permissions(
                view_channel=member is not self.default_role
                or c.overwrites_for(member).view_channel is True,
                send_messages=True,
                embed_links=True,
            )
        )

        async def permissions(member, *, overwrite, reason):
            if overwrite is None:
                c.overwrites.pop(member, None)
            else:
                c.overwrites[member] = copy.copy(overwrite)

        async def edit(**kwargs):
            if "category" in kwargs:
                if c.category and c in c.category.channels:
                    c.category.channels.remove(c)
                c.category = kwargs["category"]
                c.category_id = c.category.id if c.category else None
                if c.category:
                    c.category.channels.append(c)
            if "overwrites" in kwargs:
                c.overwrites = dict(kwargs["overwrites"])
            if "position" in kwargs:
                c.position = kwargs["position"]
            return c

        async def clone(**kwargs):
            return self.channel(
                kwargs.get("name", c.name),
                parent=kwargs.get("category", c.category),
                overwrites=c.overwrites,
            )

        c.set_permissions = AsyncMock(side_effect=permissions)
        c.edit = AsyncMock(side_effect=edit)
        c.clone = AsyncMock(side_effect=clone)
        c.delete = AsyncMock()
        c.send = AsyncMock()
        self.channels.append(c)
        if category:
            self.categories.append(c)
        if parent:
            parent.channels.append(c)
        return c


def off_loop_database():
    """Fail the test if a database connection opens on the event loop, where it would hold up the bot."""
    import asyncio
    from unittest.mock import patch

    from database import storage

    connection = storage._connection

    def checked(root):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return connection(root)
        raise AssertionError("The database was used on the event loop.")

    return patch.object(storage, "_connection", checked)
