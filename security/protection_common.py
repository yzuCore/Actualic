import discord
from database.configuration import Configuration as StateFile
from core.permissions import has_permission


def encode_overwrites(channel):
    return [
        {
            "id": target.id,
            "role": isinstance(target, discord.Role)
            or getattr(target, "type", None) is discord.Role,
            "allow": overwrite.pair()[0].value,
            "deny": overwrite.pair()[1].value,
        }
        for target, overwrite in channel.overwrites.items()
    ]


def administrator(member):
    return has_permission(member, "administrator")


def private_overwrites(guild, staff_roles=()):
    result = {
        guild.default_role: discord.PermissionOverwrite(
            view_channel=False, send_messages=False
        )
    }
    for role in staff_roles:
        if role != guild.default_role:
            result[role] = discord.PermissionOverwrite(
                view_channel=True, send_messages=True, read_message_history=True
            )
    return result


def same_overwrites(channel, expected):
    def packed(mapping):
        return {
            target.id: (value.pair()[0].value, value.pair()[1].value)
            for target, value in mapping.items()
        }

    return packed(channel.overwrites) == packed(expected)


def compatible_private_overwrites(channel, expected):
    """Accept additional deny-only quarantine entries without allowing extra viewers."""
    actual = {target.id: value for target, value in channel.overwrites.items()}
    for target, value in expected.items():
        if target.id not in actual or actual.pop(target.id).pair() != value.pair():
            return False
    return all(value.pair()[0].value == 0 for value in actual.values())
