import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
import discord
import bot as app


class UserInstallTests(unittest.IsolatedAsyncioTestCase):
    async def test_fm_commands_publish_both_install_types_in_all_contexts(self):
        for name in ("fm", "fmlogin"):
            command = app.bot.get_command(name)
            payload = command.app_command.to_dict(app.bot.tree)
            self.assertEqual(set(payload["integration_types"]), {0, 1})
            self.assertEqual(set(payload["contexts"]), {0, 1, 2})
            self.assertEqual(command._buckets.get_bucket(NS(author=NS(id=1))).rate, 3 if name == "fm" else 1)

    async def test_slash_link_guidance_is_private(self):
        ctx = NS(author=NS(id=987), interaction=NS(), clean_prefix="?", send=AsyncMock())
        with patch.object(app, "user_data", {}):
            await app.send_fm(ctx)
        ctx.send.assert_awaited_once_with("Use `/fmlogin` to link your Last.fm account.", ephemeral=True)

    async def test_fm_selects_visibility_in_the_real_discord_callback_payload(self):
        from discord.interactions import async_context

        for linked, guild_install, external_apps, expected_type, flags in (
            (False, True, True, 4, 64),
            (True, False, False, 5, 64),
            (True, False, True, 5, 0),
            (True, True, False, 5, 64),
            (True, True, True, 5, 0),
        ):
            adapter = NS(create_interaction_response=AsyncMock(return_value={}))
            request = NS(
                type=discord.InteractionType.application_command, guild_id=12, id=11, token="synthetic",
                _session=None, _state=NS(http=NS(proxy=None, proxy_auth=None), allowed_mentions=None),
                is_guild_integration=lambda: guild_install, permissions=discord.Permissions(use_external_apps=external_apps),
            )
            request.response = discord.InteractionResponse(request)
            async def send(content, **kwargs):
                if not request.response.is_done():
                    await request.response.send_message(content, **kwargs)
            ctx = NS(author=NS(id=987), interaction=request, clean_prefix="?", send=send)
            token = async_context.set(adapter)
            try:
                users = {"987": {"verified": True, "lastfm_username": "fixture"}} if linked else {}
                with patch.object(app, "user_data", users), patch.object(app, "currentfm", AsyncMock(return_value=None)), \
                     patch("discord.interactions.InteractionCallbackResponse"):
                    await app.send_fm(ctx)
            finally:
                async_context.reset(token)
            payload = adapter.create_interaction_response.call_args.kwargs["params"].payload
            self.assertEqual(payload["type"], expected_type)
            self.assertEqual((payload.get("data") or {}).get("flags", 0), flags)


    async def test_channel_default_deny_keeps_fm_private_even_with_effective_allow(self):
        everyone = object()
        ctx = NS(guild=NS(default_role=everyone))
        channel = NS(overwrites_for=lambda role: discord.PermissionOverwrite(use_external_apps=False))
        interaction = NS(guild_id=1, channel=channel, permissions=discord.Permissions(use_external_apps=True))
        self.assertTrue(app.fm_reply_is_private(ctx, interaction))
        interaction.guild_id = None
        self.assertFalse(app.fm_reply_is_private(ctx, interaction))
