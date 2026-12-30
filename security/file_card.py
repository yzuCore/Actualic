from community.stats_card import DOWN, HEIGHT, SCALE, UP, WIDTH, Card, writable
from lastfm.wrapped_card import BORDER, MUTED, SECONDARY, SURFACE, TEXT

UNSURE = "#e0a33a"
TITLES = {
    "malicious": "Malicious", "suspicious": "Suspicious", "tricky": "Tricky one", "probably": "Probably fine",
    "clean": "Nothing found", "unknown": "Can't tell",
}
COLOURS = {"malicious": DOWN, "suspicious": UNSURE, "tricky": UNSURE, "probably": UP, "clean": UP, "unknown": MUTED}


def sign(card, x, y, flagged):
    lines = {True: ((-6, -6, 6, 6), (-6, 6, 6, -6)), False: ((-7, 0, -2, 6), (-2, 6, 7, -6)), None: ((-6, 0, 6, 0),)}[flagged]
    for a, b, c, d in lines:
        card.draw.line([n * SCALE for n in (x + a, y + b, x + c, y + d)], fill={True: DOWN, False: UP, None: MUTED}[flagged], width=3 * SCALE)


def draw(verdict, name, size):
    card = Card(TITLES[verdict.kind], f"{card_name(name)} · {size}")
    foot, middle = HEIGHT - 32, 400
    card.box(40, 124, middle, 292, SURFACE, 18)
    card.text(64, 142, "Trust score", 18, SECONDARY)
    if verdict.kind == "unknown":
        card.text(64, 168, "–", 60, bold=True)
    else:
        card.text(64, 168, str(verdict.score), 60, bold=True)
        card.text(376, 208, "out of 100", 17, MUTED, anchor="ra")
        card.box(64, 254, 376, 266, BORDER, 6)
        if verdict.score:
            card.box(64, 254, 64 + max(12, 312 * verdict.score / 100), 266, COLOURS[verdict.kind], 6)

    card.box(40, 306, middle, foot, SURFACE, 18)
    card.text(64, 322, "Everyone else", 19, bold=True)
    card.text(64, 350, f"{len(verdict.others)} of {verdict.answered} flagged it", 17, SECONDARY)
    shown = verdict.others if len(verdict.others) <= 6 else verdict.others[:5]
    for index, (engine, called) in enumerate(shown):
        y = 402 + index * 40
        sign(card, 74, y, True)
        card.text(94, y, card.fitted(writable(engine, "An engine"), 17, 280), 17, anchor="lm")
    if len(shown) < len(verdict.others):
        card.text(94, 602, f"and {len(verdict.others) - len(shown)} more", 17, MUTED, anchor="lm")

    card.box(middle + 14, 124, WIDTH - 40, foot, SURFACE, 18)
    card.text(middle + 38, 142, "The big names", 19, bold=True)
    card.text(middle + 38, 170, f"{verdict.against} of {verdict.heard} flagged it. These count for most.", 17, SECONDARY)
    rows = sorted(verdict.judges, key=lambda row: {True: 0, False: 1, None: 2}[row[1]])
    half = -(-len(rows) // 2)
    for index, (engine, flagged, called) in enumerate(rows):
        x, y = middle + 48 + (index // half) * 362, 228 + (index % half) * 52
        sign(card, x, y, flagged)
        card.text(x + 22, y - 10, engine, 18, TEXT if flagged is not None else MUTED, bold=bool(flagged), anchor="lm")
        words = writable(called, "Flagged") if flagged else "Nothing found" if flagged is False else "Didn't answer"
        card.text(x + 22, y + 12, card.fitted(words, 15, 310), 15, SECONDARY if flagged else MUTED, anchor="lm")
    return card.png()


def card_name(name):
    name = writable(name, "file")
    return name if len(name) <= 60 else f"{name[:40]}…{name[-18:]}"
