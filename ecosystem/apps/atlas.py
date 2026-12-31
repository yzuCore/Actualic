import csv
from datetime import datetime
import io
import json
from pathlib import Path

from textual.binding import Binding

from ecosystem.simulation import FLAGS, atlas

from .glyphs import fbm
from .kit import Ask, Card, Find, StudioApp, plain
from .prefs import ON_OFF, Option
from .sheet import cut, wrap

import numpy as np

EMPTY = [{"name": "Not connected", "roles": {"@everyone": []}, "channels": []}]
WORDS = {"view_channel": "see", "send_messages": "write", "connect": "join", "manage_channels": "manage"}
LETTERS = {"view_channel": "V", "send_messages": "S", "connect": "C", "manage_channels": "M"}
MODES = ("Chart", "Table", "Audit")
ROSE = (
    "       N       ",
    "       ┃       ",
    "    ╲  ┃  ╱    ",
    "     ╲ ┃ ╱     ",
    " W━━━━━◆━━━━━E ",
    "     ╱ ┃ ╲     ",
    "    ╱  ┃  ╲    ",
    "       ┃       ",
    "       S       ",
)
SERPENT = ("  ▄▄                      ", " ▐◦██▖   ▄██▄    ▄██▄     ", "  ▀▜█▌  ▟█▘▝█▙  ▟█▘▝█▙  ▗▖", "    █▙▄▟█▘  ▝█▙▟█▘  ▝█▄▟▛ ")
WAVES = " ∽   ~  ⌢    ~   ∽ "
EVERYONE = "@everyone"


def place(channel):
    return channel["category"], channel["name"], channel["kind"]


def access(channel, who):
    return channel["roles"].get(who) or channel["members"].get(who) or []


def audit(plan, raw):
    found = []
    roles = raw["roles"]
    open_to_all = [role for role, flags in roles.items() if role != EVERYONE and "administrator" in flags]
    for role in open_to_all:
        found.append(("warn", f"{role} can do everything", "Administrator skips every channel rule below.", None))
    if "administrator" in roles.get(EVERYONE, []):
        found.append(("bad", "Everyone is an administrator", "Anyone who joins can change the whole server.", None))
    originals = {(channel["category"], channel["name"], channel["kind"]): channel for channel in raw["channels"]}
    private = {}
    for channel in plan["channels"]:
        private.setdefault(channel["category"], []).append(not access(channel, EVERYONE))
    for channel in plan["channels"]:
        name, seen = f"#{channel['name']}", access(channel, EVERYONE)
        ordinary = [role for role, flags in roles.items() if "administrator" not in flags]
        if "manage_channels" in seen:
            found.append(("bad", f"Everyone can manage {name}", "Any member can rename or delete it.", channel))
        siblings = private[channel["category"]]
        if seen and len(siblings) > 1 and sum(siblings) >= len(siblings) - 1:
            found.append(
                (
                    "bad",
                    f"{name} is open in a private category",
                    f"Everything else in {channel['category']} is hidden from everyone.",
                    channel,
                )
            )
        if not any(access(channel, role) for role in ordinary):
            found.append(("info", f"Only administrators see {name}", "No other role can open it.", channel))
        for who, flags in originals.get(place(channel), {}).get("overwrites", {}).items():
            if who in raw.get("members", {}):
                found.append(("info", f"{who} has a rule of their own in {name}", "It stays when their roles change.", channel))
            elif (
                who != EVERYONE
                and flags.get("view_channel")
                and not seen
                and "send_messages" not in roles.get(who, [])
                and channel["kind"] == "text"
                and "send_messages" not in access(channel, who)
            ):
                found.append(("info", f"{who} can read {name} but not write", "Fine if that's the plan.", channel))
        lowly = [role for role in ordinary if role != EVERYONE and set(roles[role]) <= {"view_channel", "send_messages"}]
        shown = [role for role in lowly if access(channel, role)]
        if not seen and shown and sum(siblings) == len(siblings) and len(siblings) > 1:
            found.append(
                ("warn", f"{', '.join(shown[:3])} can see {name}", f"The rest of {channel['category']} is staff only.", channel)
            )
    order = {"bad": 0, "warn": 1, "info": 2}
    return sorted(found, key=lambda row: order[row[0]])


class TownCard(Card):
    wide = 72

    def __init__(self, channel, raw):
        super().__init__()
        self.heading = f"{'#' if channel['kind'] == 'text' else '♪ '}{channel['name']}"
        self.channel, self.raw = channel, raw
        self.people = [*channel["roles"], *channel["members"]]
        self.top = 0

    def height_wanted(self):
        return len(self.people) + 8

    def body(self, sheet):
        ink, flags = (
            sheet.ink,
            [flag for flag in FLAGS if flag != ("connect" if self.channel["kind"] == "text" else "send_messages")],
        )
        sheet.put(4, 2, f"In {self.channel['category']}", ink.dim)
        for i, flag in enumerate(flags):
            sheet.right(48 + i * 10, 4, WORDS[flag], ink.second, bold=True)
        room = sheet.height - 7
        self.top = max(0, min(self.top, len(self.people) - room))
        rules = next((ch["overwrites"] for ch in self.raw["channels"] if place(ch) == place(self.channel)), {})
        for y, who in enumerate(self.people[self.top : self.top + room], 5):
            can = access(self.channel, who)
            sheet.put(4, y, who, ink.text if can else ink.faint, limit=26)
            for i, flag in enumerate(flags):
                sheet.right(48 + i * 10, y, "●" if flag in can else "·", ink.ok if flag in can else ink.line)
            if who in rules:
                sheet.put(31, y, "rule", ink.warn)

    def on_key(self, event):
        if event.key in ("up", "down"):
            self.top += 1 if event.key == "down" else -1
            self.paint()

    def scrolled(self, by, event):
        self.top += by
        self.paint()


class Atlas(StudioApp):
    key = "atlas"
    USES = ("guild", "env_file")
    READS = "A JSON list of server plans. The help in ecosystem/README.md shows the shape."
    ABOUT = (
        "Your server as a chart. Each category is an island and each channel a town. Choose a role to sail as, and "
        "whatever it can't see goes under fog. Atlas only reads: it never changes the server."
    )
    OWN = (
        Option("sea", "Sea", (("waves", "waves"), ("calm", "calm"), ("grid", "grid lines")), "What fills the water."),
        Option("letters", "Access letters", ON_OFF, "Show V, S, C and M beside each town: see, write, join and manage."),
        Option(
            "fog",
            "Hidden towns",
            (("fog", "under fog"), ("gone", "left off"), ("named", "named, but faint")),
            "How channels the role can't see are drawn.",
        ),
        Option(
            "order",
            "Islands in order of",
            (("server", "the server"), ("size", "size"), ("name", "name")),
            "Which category comes first.",
        ),
        Option("coast", "Coastline", (("rough", "rough"), ("smooth", "smooth")), "How islands are drawn."),
    )
    GUIDE = (
        (
            "Sailing",
            (
                ("← → ↑ ↓", "Go to the next town that way"),
                ("Enter", "Who can do what there"),
                ("a", "Choose who to sail as"),
                (", .", "The last or next role"),
            ),
        ),
        (
            "Charts",
            (
                ("v", "Chart, table or audit"),
                ("[ ]", "An older or newer snapshot"),
                ("c", "Compare with the one before: what was gained and lost"),
            ),
        ),
        ("Your server", (("g", "Choose a server Actualic is in"), ("r", "Take a new snapshot"), ("e", "Save the table as CSV"))),
    )
    BINDINGS = [
        Binding("up", "move(0,-1)", show=False),
        Binding("down", "move(0,1)", show=False),
        Binding("left", "move(-1,0)", show=False),
        Binding("right", "move(1,0)", show=False),
        Binding("enter", "look", show=False),
        Binding("a", "choose_role", show=False),
        Binding("comma", "role(-1)", show=False),
        Binding("full_stop", "role(1)", show=False),
        Binding("v", "mode", show=False),
        Binding("left_square_bracket", "snapshot(-1)", show=False),
        Binding("right_square_bracket", "snapshot(1)", show=False),
        Binding("c", "compare", show=False),
        Binding("g", "server", show=False),
        Binding("r", "fresh", show=False),
        Binding("e", "save", show=False),
    ]

    def __init__(self, plans=None, **kwargs):
        super().__init__(**kwargs)
        self.load(plans or EMPTY)
        self.at, self.top, self.mode, self.comparing = 0, 0, 0, False
        self.server_name, self.spots, self.land = "", {}, {}
        self.moving = True

    def load(self, plans):
        self.plans, self.raw = atlas(plans), plans
        self.shot = len(plans) - 1
        self.at, self.top, self.land = 0, 0, {}
        self.who = EVERYONE if EVERYONE in self.people() else (self.people() or [EVERYONE])[0]

    def opened(self, path):
        self.load(json.loads(Path(path).read_text(encoding="utf-8")))
        self.server_name = ""

    def start(self):
        if self.sources is None:
            return
        guild = self.sources.settings.get("guild")
        if not guild:
            self.state, self.source = "waiting", "no server chosen yet, press g"
            return
        try:
            name, kept = self.sources.saved_snapshots(guild)
        except ValueError:
            self.state, self.source = "waiting", "that server ID isn't a number"
            return
        if kept:
            self.arrived((name or guild, kept, []))
        else:
            self.action_fresh()

    def arrived(self, answer):
        self.server_name, kept, notes = answer
        self.load(kept)
        self.state, self.source = "live", f"{self.server_name}, {kept[-1]['name']}"
        if notes:
            self.say("Left out: " + ", ".join(notes), "warn")

    def action_fresh(self):
        guild = self.sources and self.sources.settings.get("guild")
        if not guild:
            return self.say(
                "Choose a server with g first." if self.sources else "Start without --sample to read a server.", "warn"
            )
        self.fetch("surveying the server", lambda: self.sources.snapshot_guild(guild), self.arrived)

    def action_server(self):
        if self.sources is None:
            return self.say("Start without --sample to read a server.", "warn")

        def listed(guilds):
            rows = [(name, "", guild) for guild, name in sorted(guilds, key=lambda row: row[1].casefold())]
            self.push_screen(Find("Choose a server", rows, "Servers Actualic is in."), chosen)

        def chosen(guild):
            if guild:
                self.sources.save(guild=guild)
                self.start()

        self.fetch("asking Discord", self.sources.discord_guilds, listed, lambda error: self.say(plain(error), "bad"))

    def facts(self):
        plan = self.plans[self.shot]
        if self.state == "waiting":
            return [("off", self.busy or self.source)]
        return [
            ("ok", f"{len(plan['channels'])} channels in {len({c['category'] for c in plan['channels']})} categories"),
            ("ok", f"{len(plan['roles'])} roles charted"),
        ]

    @property
    def plan(self):
        return self.plans[self.shot]

    def people(self):
        plan = self.plans[self.shot]
        members = plan["channels"][0]["members"] if plan["channels"] else {}
        return [*plan["roles"], *members]

    def channels(self):
        return [channel for _, towns in self.islands() for channel in towns]

    def islands(self):
        groups = {}
        for channel in self.plan["channels"]:
            groups.setdefault(channel["category"], []).append(channel)
        if self.comparing and self.shot:
            here = {place(channel) for channel in self.plan["channels"]}
            for channel in self.plans[self.shot - 1]["channels"]:
                if place(channel) not in here:
                    groups.setdefault(channel["category"], []).append({**channel, "gone": True})
        rows = list(groups.items())
        order = self.pref("order")
        return (
            sorted(rows, key=lambda row: -len(row[1]))
            if order == "size"
            else (sorted(rows, key=lambda row: row[0].casefold()) if order == "name" else rows)
        )

    def change(self, channel):
        if not self.comparing or not self.shot:
            return [], []
        before = next((old for old in self.plans[self.shot - 1]["channels"] if place(old) == place(channel)), None)
        was = access(before, self.who) if before else []
        now = [] if channel.get("gone") else access(channel, self.who)
        return [flag for flag in now if flag not in was], [flag for flag in was if flag not in now]

    def action_mode(self):
        self.mode, self.top = (self.mode + 1) % 3, 0
        self.changed()

    def action_snapshot(self, by):
        if len(self.plans) < 2:
            return self.say("There's only one snapshot so far. r takes another.", "warn")
        self.shot = max(0, min(len(self.plans) - 1, self.shot + by))
        if self.who not in self.people():
            self.who = EVERYONE
        self.at = min(self.at, max(0, len(self.channels()) - 1))
        self.say(f"{self.plan['name']}, {self.shot + 1} of {len(self.plans)}", seconds=3)

    def action_compare(self):
        if not self.shot:
            return self.say("This is the oldest snapshot, so there's nothing before it.", "warn")
        self.comparing = not self.comparing
        self.changed()

    def action_role(self, by):
        people = self.people()
        self.who = people[(people.index(self.who) + by) % len(people)]
        self.changed()

    def action_choose_role(self):
        channels = self.plan["channels"]
        rows = [
            (who, f"sees {sum(bool(access(channel, who)) for channel in channels)} of {len(channels)}", who)
            for who in self.people()
        ]
        self.push_screen(Find("Sail as", rows), lambda who: who and (setattr(self, "who", who), self.changed()))

    def action_move(self, across, down):
        if self.mode == 2:
            self.at = max(0, min(len(self.findings()) - 1, self.at + across + down))
            return self.changed()
        count = len(self.channels())
        if not count:
            return
        if self.mode == 1:
            if across:
                return self.action_role(across)
            self.at = (self.at + down) % count
            return self.changed()
        x, y = self.spots.get(self.at, (0, 0))
        ahead = []
        for i, (ox, oy) in self.spots.items():
            dx, dy = ox - x, (oy - y) * 2
            along, off = (dx * across, abs(dy)) if across else (dy * down, abs(dx))
            if along > (3 if across else 0) and i != self.at:
                ahead.append((along + off * 2.2, i))
        if ahead:
            self.at = min(ahead)[1]
        self.changed()

    def findings(self):
        return audit(self.plan, self.raw[self.shot])

    def go(self, channel):
        self.mode = 0
        self.at = next((i for i, other in enumerate(self.channels()) if place(other) == place(channel)), 0)
        self.changed()

    def pick(self, i):
        if i == self.at:
            self.action_look()
        self.at = i
        self.changed()

    def action_look(self):
        if self.mode == 2:
            found = self.findings()
            if found and found[min(self.at, len(found) - 1)][3]:
                self.go(found[min(self.at, len(found) - 1)][3])
            return
        channels = self.channels()
        if channels:
            channel = channels[min(self.at, len(channels) - 1)]
            self.push_screen(TownCard(channel, self.raw[self.shot]))

    def action_save(self):
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["category", "channel", "kind", *self.people()])
        for channel in self.plan["channels"]:
            row = [*place(channel), *(" ".join(WORDS[flag] for flag in access(channel, who)) for who in self.people())]
            writer.writerow([f"'{cell}" if cell[:1] in ("=", "+", "-", "@") else cell for cell in row])
        self.save_text(f"atlas-{datetime.now():%Y%m%d}.csv", out.getvalue(), "The table")

    def things(self):
        rows = [
            (f"#{channel['name']}", channel["category"], lambda channel=channel: self.go(channel))
            for channel in self.plan["channels"]
        ]
        return rows + [(who, "sail as", lambda who=who: setattr(self, "who", who)) for who in self.people()]

    def draw(self, sheet):
        if self.too_small(sheet, 60, 18):
            return
        ink, w, h = sheet.ink, sheet.width, sheet.height
        self.water(sheet, 0, 0, w, h)
        body = h - 2
        side = 30 if w >= 100 and self.mode == 0 else 0
        if not self.plan["channels"]:
            sheet.box(w // 2 - 26, h // 2 - 4, 52, 8, "Uncharted", ink.edge, back=ink.panel)
            for i, line in enumerate(wrap(self.busy or self.source, 44)[:2]):
                sheet.middle(w // 2 - 24, 48, h // 2 - 1 + i, line, ink.text)
            sheet.middle(w // 2 - 24, 48, h // 2 + 2, "g chooses a server, o opens a plan", ink.dim)
        else:
            (self.chart, self.table, self.audit)[self.mode](sheet, 0, 2, w - side, body - 2)
            if side:
                self.legend(sheet, w - side, 2, side - 1, body - 3)
        self.cartouche(sheet)
        sheet.fill(0, h - 1, w, 1, ink.panel, " ")
        self.keys(
            sheet,
            1,
            h - 1,
            (
                ("a", "sail as", "choose_role"),
                ("v", MODES[(self.mode + 1) % 3].lower(), "mode"),
                ("c", "compare", "compare"),
                ("[ ]", "snapshots", "snapshot(-1)"),
                ("Enter", "look closer", "look"),
                ("g", "server", "server"),
                ("e", "save", "save"),
                ("s", "settings", "settings"),
                ("?", "help", "help"),
            ),
        )

    def cartouche(self, sheet):
        ink, w = sheet.ink, sheet.width
        sheet.fill(0, 0, w, 1, ink.panel, " ")
        x = sheet.put(1, 0, "ATLAS", ink.accent, bold=True)
        x = sheet.put(x + 2, 0, self.server_name or self.plan["name"], ink.text, limit=w // 3)
        if self.comparing and self.shot:
            x = sheet.put(x + 2, 0, f"since {self.plans[self.shot - 1]['name']}", ink.second, limit=w // 4)
        words, tone = self.badge()
        clock = self.time_now()
        sheet.right(w - 1, 0, clock, ink.dim)
        edge = w - len(clock) - 3
        sheet.right(edge, 0, cut(words, max(0, edge - x - 3)), tone)
        sheet.across(0, 1, w, ink.edge)
        sheet.put(2, 1, f" sailing as {self.who} ", ink.accent, bold=True)
        for i, mode in enumerate(MODES):
            left = w - 26 + i * 8
            sheet.put(left, 1, f" {mode} ", ink.accent if i == self.mode else ink.dim, bold=i == self.mode)
            sheet.hit(left, 1, 8, 1, lambda i=i: (setattr(self, "mode", i), self.changed()))

    def water(self, sheet, x, y, width, height):
        ink, style = sheet.ink, self.pref("sea")
        if style == "calm":
            return
        tone = ink.tint(ink.second, 0.30)
        drift = int(self.clock_run * 1.5)
        for row in range(y, y + height):
            if style == "grid":
                line = ("┼" if row % 6 == 0 else "│").ljust(12, "─" if row % 6 == 0 else " ")
                sheet.put(x, row, (line * (width // 12 + 1))[:width], ink.tint(ink.second, 0.16))
            elif row % 2:
                shift = (row * 7 + (drift if row % 4 == 1 else -drift)) % len(WAVES)
                sheet.put(x, row, ((WAVES * (width // len(WAVES) + 3))[shift:])[:width], tone)

    def lay_out(self, width, height=0):
        placed, x, y, tall = [], 2, 1, 0
        for name, towns in self.islands():
            wide = min(max(20, len(name) + 8, *(len(town["name"]) + 15 for town in towns)), 44, width - 4)
            high = len(towns) + 5
            if x + wide > width - 1 and x > 2:
                x, y, tall = 2, y + tall, 0
            placed.append((name, towns, x, y, wide, high))
            x, tall = x + wide + 2, max(tall, high)
        spare = {}
        for name, towns, left, top, wide, high in placed:
            spare.setdefault(top, []).append(left + wide)
        gaps = {top: (width - 2 - max(ends)) // (len(ends) + 1) for top, ends in spare.items()}
        rows, result = {}, []
        lines = sorted(gaps)
        slack = max(0, height - max((top + high for *_, top, _, high in placed), default=0) - 1)
        apart = min(4, slack // (len(lines) + 1))
        for name, towns, left, top, wide, high in placed:
            rows[top] = rows.get(top, 0) + 1
            result.append((name, towns, left + min(8, gaps[top]) * rows[top], top + apart * (lines.index(top) + 1), wide, high))
        return result

    def coast(self, name, wide, high):
        key = (name, wide, high, self.pref("coast"))
        if key not in self.land:
            seed = sum(map(ord, name)) % 97
            u, v = np.meshgrid(np.linspace(-1, 1, wide), np.linspace(-1, 1, high))
            edge = (np.abs(u) ** 5 + np.abs(v) ** 5) ** 0.2
            if self.pref("coast") == "rough":
                edge = edge + 0.24 * (fbm(u * 3.5 + seed + 20, v * 2.5 + seed * 2 + 20) - 0.5)
            self.land[key] = (edge < 0.97).tolist()
        return self.land[key]

    def chart(self, sheet, x, y, width, height):
        ink, fog, letters = sheet.ink, self.pref("fog"), self.pref("letters")
        ground = ink.tint(ink.accent, 0.13)
        islands, self.spots, i = self.lay_out(width, height), {}, 0
        total = max((top + high for *_, top, _, high in islands), default=0)
        if height - total >= len(ROSE) + 1 and self.pref("sea") != "calm":
            self.rose(sheet, x + 6, y + height - len(ROSE))
            self.serpent(sheet, x + width - 34, y + height - 5)
        order = {}
        for name, towns, left, top, wide, high in islands:
            for n, _ in enumerate(towns):
                self.spots[i] = (left + 3, top + 3 + n)
                order[i] = top + 3 + n
                i += 1
        self.at = min(self.at, max(0, i - 1))
        row = order.get(self.at, 0)
        self.top = max(0, min(max(self.top, row - height + 4), max(0, row - 4), total - height + 1))
        if row - self.top < 3:
            self.top = max(0, row - 3)
        i = 0
        for name, towns, left, top, wide, high in islands:
            land = self.coast(name, wide, high)
            for r in range(high):
                at = y + top + r - self.top
                if not y <= at < y + height:
                    continue
                for c in range(wide):
                    if land[r][c]:
                        sheet.put(x + left + c, at, " ", ink.line, ground)
                        shore = (
                            r == 0
                            or r == high - 1
                            or c == 0
                            or c == wide - 1
                            or not (land[r - 1][c] and land[r + 1][c] and land[r][c - 1] and land[r][c + 1])
                        )
                        if shore:
                            sheet.put(x + left + c, at, "·" if (r + c) % 3 else ":", ink.edge, ground)
            title = y + top + 1 - self.top
            if y <= title < y + height:
                sheet.middle(x + left + 1, wide - 2, title, name.upper(), ink.second, bold=True)
            for n, town in enumerate(towns):
                self.town(sheet, i, town, x + left + 3, y + top + 3 + n - self.top, wide - 6, y, y + height, fog, letters)
                i += 1
        if total > height:
            sheet.right(
                x + width - 1, y + height - 1, f" {self.top + 1}–{min(total, self.top + height)} of {total} ", ink.dim, ink.bg
            )

    def rose(self, sheet, x, y):
        for row, line in enumerate(ROSE):
            for column, letter in enumerate(line):
                if letter != " ":
                    sheet.put(
                        x + column,
                        y + row,
                        letter,
                        sheet.ink.accent if letter in "NESW◆" else sheet.ink.edge,
                        bold=letter in "NESW",
                    )

    def serpent(self, sheet, x, y):
        dip = int(self.clock_run * 1.2) % 4
        for row, line in enumerate(SERPENT):
            sheet.put(x - dip, y + row, "", None)
            for column, letter in enumerate(line):
                if letter != " ":
                    sheet.put(x - dip + column, y + row, letter, sheet.ink.tint(sheet.ink.second, 0.65))

    def town(self, sheet, i, town, x, y, width, low, high, fog, letters):
        if not low <= y < high:
            return
        ink, can = sheet.ink, access(town, self.who)
        gained, lost = self.change(town)
        chosen = i == self.at
        back = ink.tint(ink.accent, 0.38) if chosen else None
        if back:
            sheet.fill(x - 1, y, width + 2, 1, back)
        sheet.hit(x - 1, y, width + 2, 1, lambda: self.pick(i))
        mark = "◉" if town["kind"] == "voice" else "•"
        if town.get("gone"):
            sheet.put(x, y, f"✕ {town['name']}", ink.bad, limit=width)
            return
        if not can and not (gained or lost):
            if fog == "gone" and not chosen:
                return
            if fog == "fog" and not chosen:
                drift = int(self.clock_run * 2 + i)
                sheet.put(
                    x, y, "".join("░▒░ "[(drift + c * 3 // 2) % 4] for c in range(min(width, len(town["name"]) + 4))), ink.line
                )
                return
            sheet.put(x, y, f"{mark} {town['name']}", ink.text if chosen else ink.faint, limit=width - 6)
            sheet.right(x + width, y, "fog", ink.text if chosen else ink.faint)
            return
        tone = ink.ok if gained and not lost else ink.bad if lost else ink.text
        sheet.put(x, y, mark, ink.accent if can else ink.bad)
        sheet.put(x + 2, y, town["name"], tone, bold=chosen, limit=width - 8)
        if gained or lost:
            sheet.right(
                x + width,
                y,
                "+" + "".join(LETTERS[f] for f in gained) if gained else "−" + "".join(LETTERS[f] for f in lost),
                tone,
            )
        elif letters:
            sheet.right(x + width, y, "".join(LETTERS[flag] for flag in FLAGS if flag in can), ink.text if chosen else ink.dim)

    def legend(self, sheet, x, y, width, height):
        ink, channels = sheet.ink, self.channels()
        sheet.box(x, y, width, height, "Legend", ink.edge, back=ink.panel)
        seen = [channel for channel in self.plan["channels"] if access(channel, self.who)]
        row = y + 2
        sheet.put(x + 2, row, f"{self.who}", ink.accent, bold=True, limit=width - 4)
        sheet.put(x + 2, row + 1, f"sees {len(seen)} of {len(self.plan['channels'])} channels", ink.dim)
        sheet.bar(x + 2, row + 2, width - 4, len(seen), len(self.plan["channels"]), ink.accent)
        row += 4
        if channels and self.at < len(channels):
            channel = channels[self.at]
            sheet.put(
                x + 2,
                row,
                f"{'♪ ' if channel['kind'] == 'voice' else '#'}{channel['name']}",
                ink.text,
                bold=True,
                limit=width - 4,
            )
            row += 1
            can = access(channel, self.who)
            for flag in FLAGS:
                if flag != ("connect" if channel["kind"] == "text" else "send_messages"):
                    sheet.put(x + 2, row, "●" if flag in can else "○", ink.ok if flag in can else ink.faint)
                    sheet.put(x + 4, row, WORDS[flag], ink.text if flag in can else ink.faint)
                    row += 1
            row += 1
            sheet.put(x + 2, row, "Who else sees it", ink.dim)
            for who in [who for who in self.people() if access(channel, who) and who != self.who][: max(0, y + height - row - 8)]:
                row += 1
                sheet.put(x + 3, row, who, ink.text, limit=width - 5)
        for i, (mark, words) in enumerate((("•", "text channel"), ("◉", "voice channel"), ("░", "hidden from this role"))):
            sheet.put(x + 2, y + height - 5 + i, mark, ink.accent if i < 2 else ink.line)
            sheet.put(x + 4, y + height - 5 + i, words, ink.dim)
        sheet.put(x + 2, y + height - 2, "N", ink.second, bold=True)
        sheet.put(x + 4, y + height - 2, "↑   " + self.plan["name"], ink.faint, limit=width - 7)

    def table(self, sheet, x, y, width, height):
        ink, channels, people = sheet.ink, self.channels(), self.people()
        sheet.fill(x, y, width, height, ink.bg, " ")
        left, cell = 30, 7
        fit = max(1, (width - left - 2) // cell)
        spot = people.index(self.who)
        first = max(0, min(spot - fit // 2, len(people) - fit))
        for i, who in enumerate(people[first : first + fit]):
            chosen = who == self.who
            sheet.put(x + left + i * cell, y + 1, who, ink.accent if chosen else ink.dim, bold=chosen, limit=cell - 1)
            sheet.hit(x + left + i * cell, y + 1, cell, 1, lambda who=who: (setattr(self, "who", who), self.changed()))
        room = height - 4
        self.at = min(self.at, max(0, len(channels) - 1))
        self.top = max(0, min(max(self.top, self.at - room + 1), self.at, max(0, len(channels) - room)))
        for r, channel in enumerate(channels[self.top : self.top + room]):
            row, i = y + 3 + r, self.top + r
            chosen = i == self.at
            if chosen:
                sheet.fill(x, row, width, 1, ink.tint(ink.accent, 0.25))
            sheet.put(
                x + 1,
                row,
                f"{'♪ ' if channel['kind'] == 'voice' else '#'}{channel['name']}",
                ink.bad if channel.get("gone") else ink.text,
                bold=chosen,
                limit=left - 3,
            )
            sheet.hit(x, row, width, 1, lambda i=i: self.pick(i))
            for c, who in enumerate(people[first : first + fit]):
                can = access(channel, who)
                words = "".join(LETTERS[flag] if flag in can else "·" for flag in FLAGS) if can else "────"
                sheet.put(
                    x + left + c * cell, row, words, (ink.ok if "manage_channels" in can else ink.text) if can else ink.line
                )
        sheet.put(x + 1, y + height - 1, "V see   S write   C join   M manage", ink.faint)

    def audit(self, sheet, x, y, width, height):
        ink, found = sheet.ink, self.findings()
        sheet.fill(x, y, width, height, ink.bg, " ")
        if not found:
            sheet.middle(x, width, y + height // 2, "Nothing stands out in this plan.", ink.ok)
            return
        self.at = min(self.at, len(found) - 1)
        room = (height - 3) // 3
        self.top = max(0, min(max(self.top, self.at - room + 1), self.at))
        counts = {kind: sum(row[0] == kind for row in found) for kind in ("bad", "warn", "info")}
        sheet.put(x + 2, y + 1, f"{counts['bad']} to fix, {counts['warn']} to check, {counts['info']} to know about", ink.dim)
        for r, (kind, title, detail, channel) in enumerate(found[self.top : self.top + room]):
            row, i = y + 3 + r * 3, self.top + r
            tone = {"bad": ink.bad, "warn": ink.warn, "info": ink.second}[kind]
            if i == self.at:
                sheet.fill(x + 1, row, width - 2, 2, ink.tint(ink.accent, 0.20))
            sheet.put(x + 2, row, {"bad": "▲", "warn": "◆", "info": "●"}[kind], tone)
            sheet.put(x + 4, row, title, ink.text, bold=True, limit=width - 6)
            sheet.put(
                x + 4,
                row + 1,
                detail + ("  Enter shows it on the chart." if channel and i == self.at else ""),
                ink.dim,
                limit=width - 6,
            )
            sheet.hit(x, row, width, 2, lambda i=i: self.pick(i))

    def scrolled(self, by, event):
        self.action_move(0, by)


__all__ = ["Atlas", "Ask", "audit"]
