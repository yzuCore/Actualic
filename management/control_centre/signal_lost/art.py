"""Signal Lost's pictures, drawn from characters. Rows of (text, rich style) runs; no terminal code here."""
import math
import random

SKIN, SKIN_DARK = "#2b2620", "#1d1915"
SCLERA = "#c8c0a0"
TEETH = "#d8d0b8"


class Grid:
    def __init__(self, width, height, fill=" ", style="#000000"):
        self.width, self.height = width, height
        self.chars = [[fill] * width for _ in range(height)]
        self.styles = [[style] * width for _ in range(height)]

    def put(self, x, y, char, style):
        if 0 <= x < self.width and 0 <= y < self.height:
            self.chars[y][x] = char
            self.styles[y][x] = style

    def text(self, x, y, words, style):
        for i, char in enumerate(words):
            self.put(x + i, y, char, style)

    def rows(self):
        out = []
        for chars, styles in zip(self.chars, self.styles):
            runs, start = [], 0
            for i in range(1, len(chars) + 1):
                if i == len(chars) or styles[i] != styles[start]:
                    runs.append(("".join(chars[start:i]), styles[start]))
                    start = i
            out.append(runs)
        return out


def _static(g, rng, density=0.25):
    for y in range(g.height):
        for x in range(g.width):
            if rng.random() < density:
                shade = rng.choice(("#151515", "#222222", "#303030", "#454545"))
                g.put(x, y, rng.choice("▓▒░·:"), shade)


def _station(g, t, rng, motion):
    for _ in range(g.width * g.height // 90):
        g.put(rng.randrange(g.width), rng.randrange(g.height), ".", "#1c1c1c")
    w, h = max(12, g.width // 3), max(5, g.height // 3)
    x0, y0 = (g.width - w) // 2, g.height - h - 1
    for x in range(x0, x0 + w):
        g.put(x, y0, "─", "#2a2a2a")
        g.put(x, y0 + h - 1, "─", "#2a2a2a")
    for y in range(y0, y0 + h):
        g.put(x0, y, "│", "#2a2a2a")
        g.put(x0 + w - 1, y, "│", "#2a2a2a")
    for corner, (x, y) in zip("┌┐└┘", ((x0, y0), (x0 + w - 1, y0), (x0, y0 + h - 1), (x0 + w - 1, y0 + h - 1))):
        g.put(x, y, corner, "#2a2a2a")
    for row in range(1, h - 2, 2):
        wave = "".join("▁▂▃▂"[(i + int(t * 3 * motion)) % 4] for i in range(w - 4))
        g.text(x0 + 2, y0 + row, wave, "#1f1f1f")
    if int(t * 1.3) % 3 == 0 or not motion:
        g.put(x0 + w - 3, y0 + 1, "●", "#8a0010")
    word = "СМОТРИ" if motion and rng.random() < 0.02 else "СТАНЦИЯ 7"
    g.text(3, 1, word, "#3a0000" if word == "СМОТРИ" else "#151515")


def _corridor(g, t, rng, motion):
    dark = motion and rng.random() < 0.08
    cx, cy = g.width / 2, g.height / 2
    for depth in range(1, 8):
        s = 1 / (1 + depth * 0.55)
        hw, hh = cx * 0.95 * s, cy * 0.95 * s
        shade = max(16, 70 - depth * 8) // (3 if dark else 1)
        style = f"#{shade:02x}{shade:02x}{shade:02x}"
        for x in range(int(cx - hw), int(cx + hw) + 1):
            g.put(x, int(cy - hh), "·", style)
            g.put(x, int(cy + hh), "·", style)
        for y in range(int(cy - hh), int(cy + hh) + 1):
            g.put(int(cx - hw), y, "·", style)
            g.put(int(cx + hw), y, "·", style)
    s = 1 / (1 + 8 * 0.55)
    door_w, door_h = max(2, int(cx * 0.5 * s)), max(2, int(cy * 1.2 * s))
    for y in range(int(cy - door_h / 2), int(cy + door_h)):
        for x in range(int(cx - door_w), int(cx + door_w) + 1):
            g.put(x, y, "░", "#222222" if not dark else "#0b0b0b")
    if motion and t % 11 < 0.3:  # someone stands in the doorway for a moment
        for y in range(int(cy - door_h / 2) + 1, int(cy + door_h)):
            g.put(int(cx), y, " ", "#000000")
        g.put(int(cx) - 1, int(cy) + 1, " ", "#000000")
        g.put(int(cx) + 1, int(cy) + 1, " ", "#000000")


def watcher_eyes(seed, count, width, height):
    """Where the Watcher's eyes sit: (x, y, phase, wrong-way). The same for the same seed."""
    rng = random.Random(seed)
    eyes = []
    for k in range(count):
        x = int(width * rng.uniform(0.18, 0.80))
        y = int(height * rng.uniform(0.10, 0.58))
        eyes.append((x, y, rng.uniform(0, 7), k == 2))
    return eyes


def _feeding(g, t, rng, motion, level, chewing):
    cx, cy = g.width / 2, g.height * 0.52
    rx, ry = g.width * 0.42, g.height * 0.50
    for y in range(g.height):
        for x in range(g.width):
            d = ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2
            if d < 1:
                g.put(x, y, "▒" if d > 0.72 else "░", SKIN_DARK if d > 0.72 else SKIN)
    if motion and rng.random() < 0.04:
        g.text(int(cx + rx * rng.uniform(-0.5, 0.3)), int(cy + ry * rng.uniform(-0.6, 0.2)), "ДАЙ", "#3a2a20")
    for x, y, phase, wrong in watcher_eyes(7, 5 + 3 * level, g.width, g.height):
        shut = motion and (t * 0.7 + phase) % (2.5 + phase / 3) < 0.15
        g.put(x - 1, y, "(", SCLERA)
        g.put(x + 1, y, ")", SCLERA)
        g.put(x, y, "─" if shut else "●", SCLERA if shut else f"#000000 on {SCLERA}")
        if wrong and not shut:  # one looks somewhere else, always
            g.put(x, y, "◖", f"#000000 on {SCLERA}")
    open_by = (math.sin(t * 7) + 1) / 2 if chewing and motion else 0.25 + 0.1 * math.sin(t * 0.8 * motion)
    mw = max(6, int(g.width * 0.36))
    mx, my = int(cx - mw / 2), int(g.height * 0.70)
    gap = 1 + int(open_by * max(1, g.height * 0.16))
    for x in range(mx, mx + mw):
        g.put(x, my, "▼", TEETH)
        g.put(x, my + gap + 1, "▲", TEETH)
        for y in range(my + 1, my + gap + 1):
            g.put(x, y, "█", "#1a0000")


def _bells(g, t, since_bell, motion):
    cx, cy = g.width / 2, g.height / 2
    strength = math.exp(-since_bell * 1.2)
    for y in range(g.height):
        for x in range(g.width):
            d = math.hypot((x - cx) / 2, y - cy)
            wave = math.cos(d * 0.6 - since_bell * 9) * strength if motion else 0
            if wave > 0.35:
                level = int(0x40 + 0x80 * min(1.0, wave))
                g.put(x, y, "○" if wave > 0.7 else "·", f"#{level:02x}{int(level * 0.8):02x}20")
            elif (x * 7 + y * 13) % 97 == 0:
                g.put(x, y, "·", "#1a1608")


def _end(g, t, motion):
    if int(t * 2) % 2 == 0 or not motion:
        g.put(g.width // 2, g.height // 2, "_", "#5a5a5a")


def _scare(g, rng):
    for y in range(g.height):
        for x in range(g.width):
            g.put(x, y, rng.choice("█▓▒"), rng.choice(("#ff1020", "#ffffff", "#600008", "#200000")))
    words = "СМОТРИ НА МЕНЯ"
    g.text(max(0, (g.width - len(words)) // 2), g.height // 2, words, "bold #000000 on #ffffff")


def draw(scene, width, height, t, *, motion=True, scare=False, level=0, chewing=False, since_bell=99.0, frame=0):
    """One frame of a scene. Without motion the picture holds still and never flashes."""
    width, height = max(1, int(width)), max(1, int(height))
    rng = random.Random(frame)
    t = t if motion else 0.0
    g = Grid(width, height)
    if scare and motion:
        _scare(g, rng)
    elif scene == "connect":
        _static(g, rng, 0.28 if motion else 0.12)
    elif scene == "station":
        _station(g, t, rng, motion)
    elif scene == "corridor":
        _corridor(g, t, rng, motion)
    elif scene == "feeding":
        _feeding(g, t, rng, motion, level, chewing)
    elif scene == "bells":
        _bells(g, t, since_bell, motion)
    elif scene == "end":
        _end(g, t, motion)
    return g.rows()
