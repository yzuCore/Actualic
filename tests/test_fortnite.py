"""Fortnite drops, shop pages and player stats."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import discord

from core.command_ui import BriefUsageError
from utilities.fortnite import DropView, Fortnite, image, named_locations, shop_pages


class FortniteTests(unittest.IsolatedAsyncioTestCase):
    async def test_fortnite_deduplicates_locations_and_paginates_shop(self):
        data = {"pois": [{"name": "Canyon"}, {"name": "CANYON"}, {"name": "Town"}],
                "images": {"pois": "https://fortnite-api.com/images/map_en.png"}}
        self.assertEqual(named_locations(data), ["Canyon", "Town"])
        view = DropView(NS(author=NS(id=1)), data, named_locations(data))
        old = view.location
        await view.reroll.callback(NS(response=AsyncMock()))
        self.assertNotEqual(old, view.location)
        view.stop()
        entries = [{"finalPrice": 300, "brItems": [{"name": f"Cosmetic {index}"}]} for index in range(12)]
        self.assertEqual(len(shop_pages({"entries": entries})), 2)
        embed = discord.Embed()
        image(embed, "https://fortnite-api.com@elsewhere.example/unsafe.png")
        self.assertIsNone(embed.image.url)

    async def test_the_map_picture_gets_a_new_address_every_hour(self):
        address = "https://fortnite-api.com/images/map_en.png"
        cog, ctx = Fortnite(), NS(send=AsyncMock(), author=NS(id=1))
        data = {"pois": [{"name": "Canyon"}, {"name": "Town"}], "images": {"pois": address}}
        shown = []
        with patch.object(cog, "fetch", AsyncMock(return_value=data)):
            for moment in (3600, 7199, 7200):
                with patch("utilities.fortnite.time", return_value=moment):
                    for command in (cog.map_command, cog.drop):
                        await command.callback(cog, ctx)
                        shown.append(ctx.send.await_args.kwargs["embed"].image.url)
            self.assertEqual(shown, [f"{address}?v=1"] * 4 + [f"{address}?v=2"] * 2)
            data["images"] = {}
            with self.assertRaisesRegex(BriefUsageError, "isn't available"):
                await cog.map_command.callback(cog, ctx)

    async def test_fortnite_stats_missing_key_skips_network(self):
        cog = Fortnite()
        with patch.dict("os.environ", {"ACTUALIC_FORTNITE_API_KEY": ""}), \
             patch.object(cog, "fetch", new_callable=AsyncMock) as fetch:
            with self.assertRaisesRegex(BriefUsageError, "aren't set up"):
                await cog.stats.callback(cog, NS(), name="Fixture")
            fetch.assert_not_awaited()
