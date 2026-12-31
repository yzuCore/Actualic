import sys
from math import cos, radians, sin
from pathlib import Path

from PIL import Image, ImageDraw

SCALE = 8
DARK = (40, 37, 56, 255)
CLEAR = (0, 0, 0, 0)
LILAC, GREEN, RED, AMBER, CYAN, GREY = (tuple(bytes.fromhex(value)) + (255,) for value in (
    "ddd1ff", "9ff5c3", "ff718f", "ffd263", "60d9fa", "85819c"))
FULL, EMPTY = (167, 139, 250, 255), (62, 58, 82, 255)


class Icon:
    def __init__(self):
        self.image = Image.new("RGBA", (128 * SCALE, 128 * SCALE), CLEAR)
        self.pen = ImageDraw.Draw(self.image)

    def circle(self, x, y, r, colour):
        self.pen.ellipse([(x - r) * SCALE, (y - r) * SCALE, (x + r) * SCALE, (y + r) * SCALE], fill=colour)

    def oval(self, x, y, rx, ry, colour):
        self.pen.ellipse([(x - rx) * SCALE, (y - ry) * SCALE, (x + rx) * SCALE, (y + ry) * SCALE], fill=colour)

    def line(self, points, width, colour):
        self.pen.line([(x * SCALE, y * SCALE) for x, y in points], fill=colour, width=int(width * SCALE))
        for x, y in points:
            self.circle(x, y, width / 2, colour)

    def shape(self, points, colour, round_by=0):
        self.pen.polygon([(x * SCALE, y * SCALE) for x, y in points], fill=colour)
        if round_by:
            self.line([*points, points[0]], round_by * 2, colour)

    def box(self, x, y, right, bottom, r, colour, **corners):
        self.pen.rounded_rectangle([x * SCALE, y * SCALE, right * SCALE - 1, bottom * SCALE - 1], r * SCALE, fill=colour, **corners)

    def arc(self, x, y, r, start, end, width, colour):
        self.pen.arc([(x - r) * SCALE, (y - r) * SCALE, (x + r) * SCALE, (y + r) * SCALE], start, end, fill=colour, width=int(width * SCALE))
        for angle in (start, end):
            self.circle(x + (r - width / 2) * cos(radians(angle)), y + (r - width / 2) * sin(radians(angle)), width / 2, colour)

    def save(self, path):
        self.image.resize((128, 128), Image.LANCZOS).save(path, optimize=True)


def tag(icon):
    icon.shape([(16, 16), (62, 16), (108, 62), (62, 108), (16, 62)], LILAC, 8)
    icon.circle(38, 38, 10, DARK)


def channel(icon):
    for points in ([(46, 14), (34, 110)], [(88, 14), (76, 110)], [(18, 42), (108, 42)], [(14, 82), (104, 82)]):
        icon.line(points, 15, CYAN)


def member(icon, x=54, colour=LILAC):
    icon.circle(x, 38, 27, colour)
    icon.pen.pieslice([(x - 46) * SCALE, 70 * SCALE, (x + 46) * SCALE, 162 * SCALE], 180, 360, fill=colour)


def message(icon):
    icon.box(8, 16, 116, 92, 20, AMBER)
    icon.shape([(28, 84), (60, 84), (30, 112)], AMBER, 4)


def bin_icon(icon):
    icon.box(26, 40, 102, 118, 14, RED)
    icon.box(14, 22, 114, 38, 8, RED)
    icon.box(46, 8, 82, 26, 7, RED)
    for x in (50, 64, 78):
        icon.line([(x, 58), (x, 98)], 7, DARK)


def symbol(icon, kind, x, y, size, width):
    if kind == "edit":
        for step in (-1, 0, 1):
            icon.circle(x + step * size * 0.95, y, width * 0.62, DARK)
        return
    icon.line([(x - size, y), (x + size, y)], width, DARK)
    if kind == "add":
        icon.line([(x, y - size), (x, y + size)], width, DARK)


def badge(icon, kind):
    colour = {"add": GREEN, "remove": RED, "edit": AMBER}[kind]
    icon.circle(94, 94, 40, CLEAR)
    icon.circle(94, 94, 32, colour)
    symbol(icon, kind, 94, 94, 15, 10)


def with_badge(base, kind):
    def draw(icon):
        base(icon)
        badge(icon, kind)
    return draw


def arrow(icon, inwards):
    colour = GREEN if inwards else RED
    member(icon, 46)
    tip, tail = (84, 121) if inwards else (121, 84)
    back = 18 if inwards else -18
    icon.line([(tail, 40), (tip, 40)], 12, colour)
    icon.line([(tip + back, 22), (tip, 40), (tip + back, 58)], 12, colour)


def edited(icon):
    message(icon)
    badge(icon, "edit")


def busy(icon):
    for y, colour in ((84, GREY), (64, CYAN), (44, LILAC)):
        points = [(64, y - 30), (116, y), (64, y + 30), (12, y)]
        icon.shape([(x, py + 7) for x, py in points], CLEAR, 5)
        icon.shape(points, colour, 5)


def note(icon):
    icon.box(20, 10, 108, 118, 16, LILAC)
    for y, right in ((40, 86), (64, 86), (88, 64)):
        icon.line([(42, y), (right, y)], 9, DARK)


def package(icon):
    icon.box(16, 44, 112, 116, 12, AMBER)
    icon.box(8, 16, 120, 48, 10, (255, 226, 150, 255))
    icon.box(54, 16, 74, 76, 5, DARK)
    icon.box(8, 48, 54, 53, 0, DARK)
    icon.box(74, 48, 120, 53, 0, DARK)


def dot(colour, kind):
    def draw(icon):
        icon.circle(64, 64, 52, colour)
        symbol(icon, kind, 64, 64, 25, 15)
    return draw


def done(icon):
    icon.circle(64, 64, 52, GREEN)
    icon.line([(40, 66), (57, 83), (89, 48)], 15, DARK)


def now(icon):
    icon.arc(64, 64, 52, 0, 359.9, 15, EMPTY)
    icon.arc(64, 64, 52, -90, 130, 15, CYAN)
    icon.circle(64, 64, 15, CYAN)


def waiting(icon):
    icon.arc(64, 64, 46, 0, 359.9, 11, GREY)


def stopped(icon):
    icon.circle(64, 64, 52, AMBER)
    icon.box(44, 44, 84, 84, 8, DARK)


def bar(end, filled):
    corners = {"left": (True, False, False, True), "mid": (False,) * 4, "right": (False, True, True, False)}[end]

    def draw(icon):
        icon.box(0, 38, 128, 90, 0 if end == "mid" else 24, FULL if filled else EMPTY, corners=corners)
    return draw


def bar_with_circle(end, step):
    at = (28, 64, 100)[step]

    def draw(icon):
        bar(end, False)(icon)
        done = Icon()
        bar(end, True)(done)
        done.pen.rectangle([at * SCALE, 0, 128 * SCALE, 128 * SCALE], fill=CLEAR)
        icon.image.alpha_composite(done.image)
        icon.circle(at, 64, 28, (255, 255, 255, 255))
    return draw


def notes(icon):
    icon.shape([(42, 24), (108, 12), (108, 36), (42, 48)], LILAC, 4)
    icon.line([(43, 30), (43, 98)], 11, LILAC)
    icon.line([(107, 18), (107, 86)], 11, LILAC)
    for x, y in ((29, 99), (93, 87)):
        icon.oval(x, y, 21, 16, LILAC)


def gift(icon):
    for side in (-1, 1):
        icon.line([(64, 40), (64 + side * 12, 16), (64 + side * 32, 14), (64 + side * 34, 30), (64, 40)], 10, AMBER)
    icon.box(20, 60, 108, 118, 12, LILAC)
    icon.box(10, 38, 118, 66, 10, LILAC)
    icon.box(10, 64, 118, 69, 0, DARK)
    icon.box(54, 38, 74, 118, 0, AMBER)


def hammer(icon):
    def turned(points):
        c, s = cos(radians(45)), sin(radians(45))
        return [(64 + (x - 64) * c - (y - 64) * s, 64 + (x - 64) * s + (y - 64) * c) for x, y in points]
    icon.line(turned([(64, 40), (64, 122)]), 17, AMBER)
    icon.shape(turned([(34, 12), (94, 12), (94, 40), (34, 40)]), LILAC, 6)
    icon.line(turned([(46, 9), (46, 43)]), 5, DARK)
    icon.line(turned([(82, 9), (82, 43)]), 5, DARK)


def repeat(icon, colour, once=False):
    icon.line([(16, 62), (16, 50), (30, 34), (92, 34)], 13, colour)
    icon.line([(112, 66), (112, 78), (98, 94), (36, 94)], 13, colour)
    icon.shape([(86, 14), (86, 54), (112, 34)], colour, 4)
    icon.shape([(42, 74), (42, 114), (16, 94)], colour, 4)
    if once:
        icon.circle(98, 30, 34, CLEAR)
        icon.circle(98, 30, 27, colour)
        icon.line([(92, 22), (100, 16), (100, 44)], 8, DARK)


def sync(icon):
    for turn in (0, 180):
        icon.arc(64, 64, 49, 200 + turn, 318 + turn, 13, CYAN)
        tip = [(cos(radians(turn)) * x - sin(radians(turn)) * y + 64, sin(radians(turn)) * x + cos(radians(turn)) * y + 64)
               for x, y in ((48, -46), (48, -10), (14, -14))]
        icon.shape(tip, CYAN, 4)


ICONS = {
    "giveaway_gift": gift,
    "music_sync": sync,
    "staff_hammer": hammer,
    "music_lyrics": notes,
    "music_repeat_on": lambda icon: repeat(icon, GREEN),
    "music_repeat_one": lambda icon: repeat(icon, GREEN, once=True),
    **{f"log_role_{kind}": with_badge(tag, kind) for kind in ("add", "remove", "edit")},
    **{f"log_channel_{kind}": with_badge(channel, kind) for kind in ("add", "remove", "edit")},
    "log_member_edit": with_badge(member, "edit"),
    "log_member_join": lambda icon: arrow(icon, True),
    "log_member_leave": lambda icon: arrow(icon, False),
    "log_message_remove": with_badge(message, "remove"),
    "log_message_edit": edited,
    "log_message_clear": bin_icon,
    "log_busy": busy, "log_by": member, "log_note": note,
    "log_plus": dot(GREEN, "add"), "log_minus": dot(RED, "remove"),
    "backup_box": package, "step_done": done, "step_now": now, "step_wait": waiting, "step_stop": stopped,
    **{f"bar_{end}_{'full' if filled else 'empty'}": bar(end, filled) for end in ("left", "mid", "right") for filled in (True, False)},
    **{f"bar_{end}_at{step + 1}": bar_with_circle(end, step) for end in ("left", "mid", "right") for step in range(3)},
}

if __name__ == "__main__":
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent
    for name, draw in ICONS.items():
        icon = Icon()
        draw(icon)
        icon.save(folder / f"{name}.png")
    print(len(ICONS), "drawn")
