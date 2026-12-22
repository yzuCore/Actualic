"""The inspirations and credits menu."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from community import inspirations as ins
from core.command_ui import PagesView, embed_limits


def interaction(user_id=1):
    return NS(user=NS(id=user_id), response=NS(edit_message=AsyncMock(), send_message=AsyncMock()))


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

    def test_each_idea_names_its_source_and_nothing_else(self):
        ideas = [idea for _, _, listed in ins.AREAS for idea in listed]
        lines = [line for field in ins.inspirations_page().fields for line in field.value.splitlines()]
        self.assertEqual(lines, [f"**{name}** · {source}" for name, source in ideas])
        self.assertNotIn("take", str(ins.inspirations_page().to_dict()))

    def test_built_with_lists_licences_including_the_adapted_plugin(self):
        lines = ins.built_with().description.splitlines()
        self.assertTrue(any("DizzyBot (john-9474)" in line and "GPL-3.0" in line for line in lines))
        self.assertIn("**discord.py** · MIT", lines)

    async def test_command_opens_the_overview_with_controls(self):
        ctx = self.ctx()
        await ins.Inspirations(NS()).inspirations.callback(ins.Inspirations(NS()), ctx)
        kwargs = ctx.send.await_args.kwargs
        self.assertIn("Inspirations", kwargs["embed"].title)
        self.assertIsInstance(kwargs["view"], PagesView)

    async def test_the_next_button_opens_what_it_is_built_with(self):
        view = PagesView(self.ctx(), ins.pages())
        click = interaction()
        await view.next.callback(click)
        self.assertIn("Built with", click.response.edit_message.await_args.kwargs["embed"].title)

    async def test_only_the_person_who_ran_it_can_use_the_controls(self):
        view = PagesView(self.ctx(), ins.pages())
        click = interaction(user_id=2)
        self.assertFalse(await view.interaction_check(click))
        click.response.send_message.assert_awaited_once()


    def test_credits_link_protection_and_keep_new_influences(self):
        fields = {idea: source for _, _, ideas in ins.AREAS for idea, source in ideas}
        for title in ("Anti-nuke and raid protection", "Quarantine", "Staff infractions"):
            self.assertIn("[Aegis / Exorion](https://exorion.xyz)", fields[title])
        self.assertIn("Greed", fields["Personas"])
        self.assertIn("Rythm", fields["Queues and playback"])
        self.assertNotIn("Jockie", fields["Queues and playback"])
        self.assertNotIn("MEE6", fields["Levels"])


if __name__ == "__main__":
    unittest.main()
