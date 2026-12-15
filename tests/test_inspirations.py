"""The inspirations and credits menu."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord

from community import inspirations as ins
from core.command_ui import embed_limits


def interaction(user_id=1, embed_links=True):
    channel = NS(permissions_for=lambda me: discord.Permissions(embed_links=embed_links))
    return NS(user=NS(id=user_id), guild=NS(me=object()), channel=channel,
              response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))


class InspirationsTests(unittest.IsolatedAsyncioTestCase):
    def test_retired_opplist_is_not_registered(self):
        commands = ins.Inspirations(NS()).get_commands()
        self.assertFalse(any("opplist" in (command.name, *command.aliases) for command in commands))

    def ctx(self):
        return NS(author=NS(id=1), clean_prefix="?", send=AsyncMock(return_value=NS()))

    def test_every_page_fits_discord_limits(self):
        for page in ins.pages():
            self.assertLessEqual(len(page.fields), 25)
            self.assertEqual(embed_limits(page).to_dict(), page.to_dict())
            self.assertTrue(page.footer.text)

    def test_each_area_credits_the_idea_and_actualics_take(self):
        for page in ins.pages()[1:-1]:
            for item in page.fields:
                self.assertIn("**Inspired by**", item.value)
                self.assertIn("**Actualic's take**", item.value)

    def test_built_with_lists_licences_including_the_adapted_plugin(self):
        values = {item.name: item.value for item in ins.pages()[-1].fields}
        self.assertIn("GPL-3.0", values["DizzyBot (john-9474)"])
        self.assertIn("MIT", values["discord.py"])

    def test_every_inspirations_page_has_a_menu_label_and_icon(self):
        self.assertEqual(len(ins.LABELS), len(ins.pages()))
        self.assertEqual(len(ins.ICONS), len(ins.pages()))

    async def test_command_opens_the_overview_with_controls(self):
        ctx = self.ctx()
        await ins.Inspirations(NS()).inspirations.callback(ins.Inspirations(NS()), ctx)
        kwargs = ctx.send.await_args.kwargs
        self.assertIn("inspirations", kwargs["embed"].title)
        self.assertIn("Page 1/", kwargs["embed"].footer.text)
        self.assertIsInstance(kwargs["view"], ins.InspirationsView)

    async def test_navigation_and_jump_menu(self):
        view = ins.InspirationsView(self.ctx(), ins.pages())
        self.assertTrue(view.previous.disabled)
        await view.next.callback(interaction())
        self.assertEqual(view.page, 1)
        view.jump._values = [str(len(view.pages) - 1)]
        click = interaction()
        await view.jumped(click)
        self.assertTrue(view.next.disabled)
        self.assertIn("Built with", click.response.edit_message.await_args.kwargs["embed"].title)
        self.assertTrue(next(o for o in view.jump.options if o.default).label == "Built with")

    async def test_falls_back_to_text_without_embed_links(self):
        view = ins.InspirationsView(self.ctx(), ins.pages())
        click = interaction(embed_links=False)
        await view.next.callback(click)
        sent = click.response.edit_message.await_args.kwargs
        self.assertIsNone(sent["embed"])
        self.assertIn("Inspired by", sent["content"])

    async def test_only_the_person_who_ran_it_can_use_the_controls(self):
        view = ins.InspirationsView(self.ctx(), ins.pages())
        click = interaction(user_id=2)
        self.assertFalse(await view.interaction_check(click))
        click.response.send_message.assert_awaited_once()


    def test_credits_link_protection_and_keep_new_influences(self):
        pages = {embed.title: embed for embed in ins.pages()}
        fields = {field.name: field.value for embed in pages.values() for field in embed.fields}
        for title in ("Anti-nuke and raid protection", "Quarantine", "Staff infractions"):
            self.assertIn("[Aegis / Exorion](https://exorion.xyz)", fields[title])
        self.assertIn("Greed", fields["Personas"])
        self.assertIn("Rythm", fields["Queues and playback controls"])
        self.assertNotIn("Jockie", fields["Queues and playback controls"])
        self.assertNotIn("MEE6", fields["Levels and rewards"])


if __name__ == "__main__":
    unittest.main()
