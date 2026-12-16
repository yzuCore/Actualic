"""Atlas: who can see and use each channel in a server, and what changed between two snapshots."""

from functools import partial
import asyncio

from rich.text import Text
from textual import on
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import DataTable, Select, Static

from ecosystem.simulation import FLAGS, atlas

from ..parts import Box, ChoiceScreen, Panel
from ..style import AMBER_HEX, DIM, FAINT, GREEN, RED, RULE, TEXT, plural, tint
from .base import NO_DATA, Room

TEAL = "#5cc8d6"
LETTERS = {"view_channel": "V", "send_messages": "S", "connect": "C", "manage_channels": "M"}
LEVELS = (None, tint(TEAL, 0.10), tint(TEAL, 0.22), tint(TEAL, 0.38))  # none, view, take part, manage
WORDS = {"view_channel": "view", "send_messages": "send", "connect": "connect", "manage_channels": "manage"}


def words(flags):
    return " · ".join(WORDS[flag] for flag in FLAGS if flag in flags) or "no access"


class Atlas(Room):
    key = "atlas"
    title = "Atlas"
    accent = TEAL
    summary = "Map channel access"
    audience = "for server admins"
    about = ("See who can view, send, connect and manage in every channel, worked out with Discord's own "
             "permission rules. With the bot token in the bot's .env, Studio reads a real server's roles and "
             "channels (it only reads) and saves each snapshot on this device, so you can compare today with "
             "last week. You can also open a plan file to check a change before you make it.")
    accepts = "an Atlas plan: a JSON list of snapshots with roles, members and channels"
    HINTS = (("tab", "move"), ("↑↓", "channels"), ("g", "server"), ("r", "new snapshot"))
    BINDINGS = [Binding("g", "server", "Server"), Binding("r", "snapshot", "New snapshot")]

    DEFAULT_CSS = """
    Atlas #atlas-summary { height: 1; margin-bottom: 1; padding: 0 1; }
    Atlas #atlas-main { height: 1fr; }
    Atlas #grid-box { width: 1fr; }
    Atlas #access { width: 42; height: 1fr; margin-left: 1; }
    Atlas.narrow #atlas-main { layout: vertical; height: auto; }
    Atlas.narrow #grid-box { height: 16; }
    Atlas.narrow #access { width: 1fr; margin: 1 0 0 0; height: auto; max-height: 14; }
    """

    def __init__(self, snapshots):
        super().__init__()
        self.snapshots = atlas(snapshots)
        self.rows = []
        self.changed = 0
        self.fetching = False

    def compose(self):
        with Horizontal(classes="controls"):
            yield Select(self.choices(), value=len(self.snapshots) - 1, allow_blank=False, id="snapshot")
            yield Select(self.choices(), prompt="No comparison", value=self.default_compare(), id="compare")
        yield Static(id="atlas-summary")
        with Horizontal(id="atlas-main"):
            with Box("Access", id="grid-box"):
                yield DataTable(id="grid", cursor_type="row", zebra_stripes=True)
            yield Panel("Channel", id="access")

    def choices(self):
        return [(Text(snapshot["name"]), i) for i, snapshot in enumerate(self.snapshots)]

    def default_compare(self):
        # Select.NULL is the blank value. (Select.BLANK is False, which would pick the first snapshot.)
        return len(self.snapshots) - 2 if len(self.snapshots) > 1 else Select.NULL

    def on_mount(self):
        self.query_one("#grid-box").border_subtitle = "V view · S send · C connect · M manage"
        self.redraw()

    def load(self, payload, source):
        self.show_snapshots(payload)
        self.live = False

    # Live ----------------------------------------------------------------------------------------

    def connect(self, sources):
        super().connect(sources)
        guild = sources.settings.get("guild")
        token = sources.secrets().get("DISCORD_TOKEN")
        if guild:
            name, saved = sources.saved_snapshots(guild)
            if saved:
                try:
                    self.show_snapshots(saved)
                except ValueError as error:
                    self.notify(f"The saved snapshots don't fit: {error}", title="Atlas", severity="error")
                else:
                    self.went_live(f"Discord · {name or guild} · {saved[-1]['name']}")
                    return
        if token and not guild and self.source == NO_DATA:
            # Nothing has been chosen yet, so start with a server the bot is in. g changes it.
            self.run_worker(self.first_server(), exclusive=True, group="discord", exit_on_error=False)
            return
        self.hint = ("press g to read one of the bot's servers" if token else
                     "add DISCORD_TOKEN to the bot's .env to read a real server")
        self.announce()

    def status(self):
        if self.fetching:
            return Text("reading", style=AMBER_HEX)
        if self.source == NO_DATA:
            return None
        if self.changed:
            return Text(f"{self.changed} changed", style=self.accent)
        return Text(plural(len(self.snapshots[-1]["channels"]), "channel"), style=DIM)

    def glance(self):
        if self.source == NO_DATA:
            return Text("Waiting for a server", style=DIM)
        total = len(self.snapshots[-1]["channels"])
        if self.changed:
            return Text(f"Access changed in {plural(self.changed, 'channel')} of {total}", style=self.accent)
        return Text(f"{plural(total, 'channel')} mapped", style=DIM)

    def find(self):
        def show(key):
            if key in self.rows:
                table = self.query_one("#grid", DataTable)
                table.move_cursor(row=self.rows.index(key))
                table.focus()
        return [(("# " if key[2] == "text" else "◖ ") + key[1], f"channel in {key[0]}", partial(show, key))
                for key in self.rows if key]

    def action_server(self):
        if self.sources is None or not self.sources.secrets().get("DISCORD_TOKEN"):
            self.notify("Add DISCORD_TOKEN to the bot's .env first.", title="Atlas", severity="warning")
            return
        self.run_worker(self.pick_server(), exclusive=True, group="discord", exit_on_error=False)

    async def pick_server(self):
        try:
            guilds = await asyncio.to_thread(self.sources.discord_guilds)
        except Exception as error:  # Discord being unreachable must leave the room usable
            self.notify(f"Couldn't list the bot's servers: {error}", title="Atlas", severity="error")
            return
        if not guilds:
            self.notify("The bot isn't in any servers yet.", title="Atlas", severity="warning")
            return

        def chosen(guild):
            if guild:
                self.sources.save(guild=guild)
                self.action_snapshot()

        self.app.push_screen(ChoiceScreen("Choose a server", "Atlas reads its roles and channels. Nothing "
                                          "on the server changes.", [(g, name) for g, name in guilds]), chosen)

    async def first_server(self):
        try:
            guilds = await asyncio.to_thread(self.sources.discord_guilds)
        except Exception as error:  # Discord being unreachable must leave the room usable
            self.hint = f"couldn't read Discord: {error} · g to retry"
            self.announce()
            return
        if not guilds:
            self.hint = "the bot isn't in any servers yet"
            self.announce()
            return
        self.sources.save(guild=guilds[0][0])
        self.action_snapshot()

    def action_snapshot(self):
        guild = self.sources and self.sources.settings.get("guild")
        if not guild:
            self.action_server()
            return
        if not self.fetching:
            self.fetching = True
            self.announce()
            self.run_worker(self.take_snapshot(guild), exclusive=True, group="discord", exit_on_error=False)

    async def take_snapshot(self, guild):
        try:
            name, saved, notes = await asyncio.to_thread(self.sources.snapshot_guild, guild)
            self.show_snapshots(saved)
        except Exception as error:  # a missing permission or a network problem is reported, not raised
            self.hint = "r to try again · g for another server"
            self.notify(f"Couldn't read the server: {error}", title="Atlas", severity="error")
            return
        finally:
            self.fetching = False
            self.announce()
        self.went_live(f"Discord · {name} · {saved[-1]['name']}")
        extra = f" ({', '.join(notes)})" if notes else ""
        self.notify(f"Saved a snapshot of {name}{extra}.", title="Atlas", timeout=4)

    def show_snapshots(self, payload):
        snapshots = atlas(payload)
        if not any(snapshot["channels"] for snapshot in snapshots):
            raise ValueError("That plan has no channels.")
        self.snapshots = snapshots
        for ident in ("#snapshot", "#compare"):
            select = self.query_one(ident, Select)
            select.set_options(self.choices())
        self.query_one("#snapshot", Select).value = len(snapshots) - 1
        self.query_one("#compare", Select).value = self.default_compare()
        self.redraw()

    # Data ----------------------------------------------------------------------------------------

    def picked(self, ident):
        value = self.query_one(ident, Select).value
        return self.snapshots[value] if type(value) is int else None

    def rooms(self, snapshot):
        if snapshot is None:
            return {}
        return {(room["category"], room["name"], room["kind"]): room for room in snapshot["channels"]}

    def people(self, current, baseline):
        roles = [role for role in current["roles"] if role != "@everyone"]
        if "@everyone" in current["roles"]:
            roles.insert(0, "@everyone")
        members = sorted({name for room in current["channels"] for name in room["members"]} |
                         {name for room in (baseline or {}).get("channels", []) for name in room["members"]})
        return roles, members

    # Drawing -------------------------------------------------------------------------------------

    @on(Select.Changed)
    def redraw(self):
        current, baseline = self.picked("#snapshot"), self.picked("#compare")
        if current is baseline:
            baseline = None
        now, before = self.rooms(current), self.rooms(baseline)
        roles, members = self.people(current, baseline)
        self.columns = [("roles", name) for name in roles] + [("members", name) for name in members]
        table = self.query_one("#grid", DataTable)
        table.clear(columns=True)
        table.add_column("Channel", key="channel")
        for group, name in self.columns:
            label = name if len(name) <= 10 else name[:9] + "…"
            table.add_column(Text(label, style=f"italic {DIM}" if group == "members" else f"bold {TEXT}"))
        self.rows = []
        changed = 0
        category = None
        for key in sorted(now.keys() | before.keys()):
            if key[0] != category:
                category = key[0]
                table.add_row(Text(category.upper(), style=f"bold {self.accent}"), *[""] * len(self.columns))
                self.rows.append(None)
            room, old = now.get(key), before.get(key)
            marker, style = "  ", TEXT
            if baseline is not None and room is None:
                marker, style = "− ", RED
            elif baseline is not None and old is None:
                marker, style = "+ ", GREEN
            elif baseline is not None and room != old:
                marker = "~ "
            if marker.strip():
                changed += 1
            label = Text(marker, style=style if marker != "~ " else self.accent)
            label.append(("# " if key[2] == "text" else "◖ ") + key[1], style=style)
            table.add_row(label, *(self.cell(room, old, group, name, baseline is not None)
                                   for group, name in self.columns))
            self.rows.append(key)
        summary = Text()
        summary.append(plural(len(now), "channel"), style=f"bold {TEXT}")
        summary.append(f" · {plural(len(roles), 'role')} · {plural(len(members), 'member')}", style=DIM)
        if baseline is not None:
            summary.append("   ")
            summary.append(f"{changed:,} changed", style=f"bold {self.accent}")
            summary.append(" since ", style=DIM)
            summary.append(baseline["name"], style=TEXT)
        self.query_one("#atlas-summary").update(summary)
        self.changed = changed if baseline is not None else 0
        self.show_channel(next((key for key in self.rows if key), None))
        self.announce()

    def cell(self, room, old, group, name, comparing):
        after = set(room[group].get(name, ())) if room else set()
        before = set(old[group].get(name, ())) if old else set()
        level = (3 if "manage_channels" in after else
                 2 if after & {"send_messages", "connect"} else 1 if after else 0)
        text = Text(style=f"on {LEVELS[level]}" if level else "")
        for flag in FLAGS:
            letter = LETTERS[flag]
            if comparing and flag in after - before:
                text.append(letter, style=f"bold {GREEN}")
            elif comparing and flag in before - after:
                text.append(letter.lower(), style=f"strike {RED}")
            elif flag in after:
                text.append(letter, style=TEXT)
            else:
                text.append("·", style=RULE)
        return text

    @on(DataTable.RowHighlighted, "#grid")
    def highlighted(self, event):
        if 0 <= event.cursor_row < len(self.rows) and self.rows[event.cursor_row]:
            self.show_channel(self.rows[event.cursor_row])

    def show_channel(self, key):
        panel = self.query_one("#access", Panel)
        if key is None:
            panel.update(Text("This snapshot has no channels.", style=DIM))
            return
        current, baseline = self.picked("#snapshot"), self.picked("#compare")
        if current is baseline:
            baseline = None
        room, old = self.rooms(current).get(key), self.rooms(baseline).get(key)
        text = Text(("# " if key[2] == "text" else "◖ ") + key[1], style=f"bold {TEXT}")
        text.append(f"\n{key[0]} · {key[2]} channel\n", style=DIM)
        if room is None:
            text.append("\nRemoved in this snapshot.", style=RED)
            panel.update(text)
            return
        if baseline is not None and old is None:
            text.append("\nNew in this snapshot.\n", style=GREEN)
        for group, title in (("roles", "Roles"), ("members", "Members")):
            names = [name for g, name in self.columns if g == group]
            if not names:
                continue
            text.append(f"\n{title}\n", style=f"bold {self.accent}")
            for name in names:
                after = room[group].get(name, [])
                text.append(f"{name[:12]:<13}", style=TEXT)
                text.append(words(after) + "\n", style=TEXT if after else FAINT)
                if old is not None and set(old[group].get(name, [])) != set(after):
                    text.append(f"{'':<13}was {words(old[group].get(name, []))}\n", style=DIM)
        panel.update(text)

